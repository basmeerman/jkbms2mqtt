# Transport-aware fields, credentialed BLE management and six-pack connection strategy

> **OWNER DECISIONS v3 (authoritative, 2026-12-15):** Read **[OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md)** first. Exactly ONE `serial` / `tcp` / `bluetooth` data source per bridge instance; **NO BLE sidecar or data blending**. Bluetooth must supply all supported BLE measurements/settings/controls, with independently gated basic/safety/critical writes; six **permanent** BLE links on ONE LOLIN D32 are the test target (no scheduled rotation). Serial/TCP must also add missing RS485 V1.1 fields. Any earlier conflicting architecture text below is **superseded**; retained as historical design exploration, not implementation instructions.


**Design revision:** 2026-12-15. **State:** normative coding-agent handoff, NOT implemented. Read alongside [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md), [SPEC.md](SPEC.md), [PLAN.md](PLAN.md) and [README.md](README.md). Draft [PR #44](https://github.com/basmeerman/jkbms2mqtt/pull/44). No live BMS/Cerbo configuration changes authorized.

## 1. User decisions (requirements, not hypotheses)

1. The selected bridge source **serial/RS485, RTU-over-TCP, or BLE** must determine **which data, readback settings, actions and editing controls are actually present** in MQTT/HA and Battery Bank Compact. A configured BLE **sidecar** may enrich an RS485 primary without changing the primary power/SoC/energy source. Changing transport does not change pack identity, existing MQTT suffixes, HA unique IDs or recorded history.
2. Current independent **basic** and **safety** write permissions must remain. Add explicitly gated BLE backend management, using a distinct authorization decision; an operator must not accidentally get a safety write because BLE or read-only sidecar was enabled. Critical operations require a further class or remain unavailable.
3. Bridge is the **single authoritative owner** of MQTT state and all commands. ESP32 is an **untrusted transport adapter**, translating JK BLE to MQTT/HA bridge ingress and receiving a narrowly allowed bridge-originated instruction. ESP32 must not autonomously reconcile desired settings, publish HA discovery, or write legacy `BMS_<n>/...` topics.
4. BLE is intended to coexist with the native JK master↔slaves RS485 bus and JK-master CAN→Victron Cerbo. **Continuity must be tested**; simultaneous read-only BLE is not the same as safe simultaneous write access from independent clients.
5. Study one ESP32-WROOM-32E LOLIN D32 with six always-connected JK-BMS devices versus scheduled round-robin connects. In particular evaluate *whether repeated connect/disconnect can cause growing allocated memory, fragmentation, connection handles not reclaimed or a library bug*. No such leak is proven in advance.

## 2. Truth model: per-field capability, routing, HA discovery and freshness

### 2.1 Sources and mode separation

Use an explicit composition rather than conflating transport and topology:

```text
primary_source = active_modbus_serial | active_modbus_tcp | native_rs485_passive | ble_mqtt
ble_sidecar_enabled = false | true
ble_management_enabled = false | true       # separate from data presence
write_transport[pack] = none | modbus | ble # explicit, one at a time
enable_basic_writes = false | true          # existing intent
enable_safety_writes = false | true         # existing intent
enable_critical_actions = false by default # new, possibly deliberately unsupported
```

These names are **suggested architecture**, not necessarily literal final add-on option keys. The agent must preserve legacy `Transport` and `Topology` options by migration rather than breaking existing installations.

A BLE sidecar with an RS485 primary may provide phase/timer, additional diagnostics, settings readbacks, and — if separately authorized — the **BLE write backend**. Sidecar data **must not** update canonical power/SoC/bank energy and capacity-run samples a second time.

### 2.2 Capability manifest per physical pack

For every logical `pack_id` and `bms_address`, maintain a per-source capability map:

```text
FieldCapability:
  canonical_field
  category: telemetry | diagnostic | setting | command | secret
  available_on: modbus_active | native_passive | ble
  read_supported + read_verified_for_firmware
  writable_via_modbus + writable_via_ble (independent)
  safe_tier: basic | safety | critical | blocked
  selected_value_source
  observed_utc, sample_age, quality: valid | stale | unknown | unsupported | conflict
  last_readback_hash (for settings, optional)
```

**Distinguish:** (a) field is not in the protocol, (b) in the protocol but missing in current decoder, (c) in decoder but not returned by actual HW/FW, (d) source disconnected/stale, and (e) value restricted/redacted. These must not collapse into one zero or 'false'.

**Field/source selection rule:**

1. Core live voltage/current/SoC/cells for bank calculations: **primary only**.
2. Diagnostic and settings: selected primary if fresh and fully verified; BLE sidecar can enrich with BLE-only fields and verified settings, not replace primary silently.
3. When both report the same setting, compare normalized values/timestamps with scaling tolerance; expose provenance and **drift/conflict** rather than 'last writer wins'. A conflict blocks writes until resolved.
4. BMS firmware capability determines whether an HA write control is offered, *in addition* to global write tier + BLE backend permission + physical pack online + fresh settings readback.
5. For genuinely unsupported or offline field, HA **state `unavailable`** (not 0/false). Keep stable discovery identity where possible; optional field absent on all selected devices may be left undiscovered until supported. Avoid deleting discovery configs on transient disconnect or transport switch.
6. Retained *settings readback* is allowed only when marked **last-known** and accompanied by observation time/freshness; HA actual/current value should become unavailable when stale. Never publish a requested value as observed before BMS verification.
7. Settings history is not a substitute for an audited command ledger. Record per-field before / requested / observed-after + actor / source / timestamp and BMS firmware.

### 2.3 UI requirements

Keep current Battery Bank Compact tabs Bank / Overview / Capacity / Pack Detail and one-column pack settings (English friendly title + original JK app label in subdued subtitle; light/dark). **Conditional visibility**:

- Settings grouped by Basic, Charging, Balancing, Safety, Temperatures, Communications, Operations and Advanced.
- Show a supported field when a configured source can read it; if temporarily disconnected show `Unavailable (last observed ...)` rather than deleting the card or hiding prior evidence.
- BLE-only fields visible when BLE is primary OR enabled sidecar. Hide controls if source lacks write support, credential is unavailable, tier off, BMS offline, unverified firmware or another operation pending.
- Every setting: value + unit, readback provenance, source freshness, support reason, permission level, write route, last verified revision.
- Read-only controls not confused with editable controls: existing `number`/`switch` discovery is centrally produced by bridge only if write path actually usable. To preserve entity IDs across tier/transport changes, consider permanent read-only sensor twin plus optional managed control twin as current `entities.py` already does.
- Diagnostic events and phase status should be recordable in HA Recorder. Do not publish secret/password field readbacks.

## 3. Credentials and password flow — bridge authority, ESP32 transport

**Two distinct credentials:** (a) broker/MQTT publisher identity (ESP32 ↔ bridge broker), and (b) JK BMS device/settings authorization credential. Do not conflate. Bluetooth MAC and device name are identifiers, not authentication secrets.

### 3.1 Intended onboarding

1. Configure BMS physical identity (`pack_id`, bus addr 0/2/3/4/5/6, BLE MAC, preferred ESP gateway ID) in bridge; MAC secrets need not be transmitted in regular MQTT payloads.
2. User adds JK-BMS password or settings password **through the bridge's privileged secret-input flow**. Store encrypted/protected according to add-on/platform facilities; avoid claiming encryption at rest if platform does not provide key management. Allow 'not configured' and rotate/delete; never place password in broker retained state, HA entity attributes, Recorder, debug logs, error payloads, settings snapshots or public repo.
3. Authenticate BLE session as required by the actual V15.41 BLE protocol; establish if JK app connection uses a *password in BLE payload*, GATT pairing or password sent only on write. **Do not assume** the BLE password can be substituted by BLE pairing PIN or that source library exposes a credential callback.
4. Broker authenticates ESP gateway with **unique ACL principal** and restricts publish to assigned `ingest`/ack topics, subscribe only assigned control topics. Do not place general `BMS_<n>/+/set` authority on the ESP credentials.
5. The bridge authorizes every management command based on identity, per-field capability, tier, recent value revision, source availability, explicit write route and operator action. The ESP authenticates the envelope as bridge-originated through broker ACL + expiring request ID.
6. ESP performs only an allowlisted action through the JK BLE component with the already established session/credential; returns **dispatch ack**, not a fabricated 'applied' result. Bridge independently requests a **fresh settings readback** before reporting success.
7. If the underlying library does not support runtime password setting, agent must implement a secure bridge-to-ESP secret provisioning mechanism, **not** substitute a permanent hardcoded YAML plaintext password. One-time provisioning with secrets in protected ESP storage is an alternative, but its encryption/retrieval, OTA backups and reprovisioning behavior must be documented. If no defensible secret path exists, disable password-requiring writes and provide read-only BLE.
8. Password change is a **high-risk credential operation** with explicit confirmation, verify and recovery; never handle via ordinary numeric switch or generic MQTT `/set`.

### 3.2 Minimal command state machine and v2 wire contract

Proposed bridge→ESP command (non-retained, QoS1, one assigned topic):

```text
jkbms2mqtt/control/ble/v2/<address>/request
```

Example (not an instruction to apply these values):

```json
{
  "schema_version": 2,
  "command_id": "<opaque-uuid>",
  "gateway_id": "jk-ble-bank6",
  "address": 3,
  "operation": "set_setting",
  "field": "cell_soc100_voltage",
  "requested_value": 3.430,
  "expected_value": 3.449,
  "expected_revision": "<hash-of-fresh-settings>",
  "expires_at_utc": "2026-12-15T21:59:00Z"
}
```

Never include the BMS password or MQTT credentials in ordinary command payload or acknowledgement. How the gateway acquires authorization is separately designed in §3.1.

ESP response states:

```text
ACCEPTED (validated syntax, BMS identity, command_id, correct source)
→ DISPATCHED (BLE request attempted)
→ DEVICE_ACKED / ERROR / UNKNOWN_OUTCOME
→ bridge obtains FRESH BMS readback, independently verifies
→ VERIFIED / FAILED / UNKNOWN_OUTCOME
```

**Single bridge write scheduler per physical pack** across Modbus and BLE prevents *bridge-controlled* simultaneous writes; cannot serialize a separate JK mobile app. Compare-before-write + read-after-write + detection of externally changed settings is mandatory.

On broker reconnect, BMS reconnect, password update or ESP reboot: commands do **not** replay automatically. For state-changing operations, no unconditional retries. Provide queue with bounded TTL and an explicit `command_id` idempotency ledger per gateway across reconnect if feasible. If a write took place but ack is lost, **UNKNOWN_OUTCOME** until a fresh read confirms state.

Use old BMS safety tiers basic/safety; include stricter class for calibration, charge/discharge MOSFET, communication protocols affecting Cerbo, emergency, BMS shutdown and destructive commands. Never allow these via a generic settings number UI without a separate reviewed procedure.

### 3.3 Research and required implementation spike

Agent must inspect exact `syssi/esphome-jk-bms` version source for:

- BLE authentication logic, password behavior, required request/response frames and firmware-specific supported command mask.
- ESPHome API supporting `number`, `switch`, `text`, `select` actions *without* exposing arbitrary controls to HA; code-supported private command dispatcher or custom C++ action bindings.
- Whose credentials persist on-device or bridge. Threat model: local MQTT publish spoofing, retained/replay, logged passwords, configuration downgrade, malicious/accidental remote `shutdown`.
- Whether changing settings changes JK Bluetooth session or CAN/RS485 state; test with **non-critical isolated** BMS first. For live bank, requires explicit maintenance authorization.

**Explicitly disallow simplistic design:** HA MQTT `/set` → arbitrary ESPHome MQTT `on_message` → `id(number).make_call()` without central permission/capability/secret/check/ack protection. A YAML prototype is not a secure write path.

## 4. BLE topology study: six persistent vs rotating connections

### 4.1 Documented ESPHome capabilities

Source: https://esphome.io/components/esp32_ble/ : `esp32_ble.max_connections` range **1..9**, default **3**, approximately **1 KB RAM per configured slot** *plus significantly larger BLE stack/connection-context usage*; ESPHome **recommends not exceeding 5**. The max connections setting is shared with scan/server/proxy. This is a configuration ceiling, **not proven performance for six JK-BMS** on a classic ESP32-WROOM-32E without PSRAM.

Source: https://esphome.io/components/ble_client/ : `ble_client.auto_connect: false`, `ble_client.connect`, `ble_client.disconnect` permit scheduled connection. Need advertising/scanning coordination (docs indicate scan stop/connect/start in one example). Source has multi-client syssi examples for 2 devices; 6-client field experience not established for exact V15.41.

### 4.2 Candidate A — six persistent GATT connections

- Configure six BLE clients and `esp32_ble.max_connections: 6`. Connect once, maintain each session; each JK device should deliver fresh frames at 5–10s cadence if library and RF permit.
- Benefits: low reconnection churn, phase transitions on all six observed, settings always accessible, strongest O12 diagnostic history.
- Risks: RAM and Wi-Fi coex contention, high connected-client heap, link recovery storms after ESP reboot, lack of memory for JSON/OTA, one faulty BLE link affecting all six. ESPHome official recommendation <=5 means **unsupported reliability until proved by measurement**.
- Test connection count 1→2→3→4→5→6. At each step record `heap_free`, `heap_min_free`, `largest_free_block`, internal/ESP-IDF heap fragmentation metric, BLE disconnects/reconnects, Wi-Fi RSSI, MQTT missed events, 24h and 7-day uptime, WDT resets. Run full load with settings reads and OTA readiness; compare six sample ages and phase transition gaps. Prevent unbounded BLE reconnect spin using backoff.

### 4.3 Candidate B — rotating one or two active connections

- Configure all six clients `auto_connect: false`, with `max_connections: 1` or `2`, schedule connect/read verified fresh frame/settings/disconnect in a deterministic round-robin order. For normal monitoring, choose a **bounded dwell period** by observation, not an arbitrary fixed 5s assumption.
- Estimate: if connection + GATT service discovery + acquiring first fresh notification + disconnect takes 3–10s per pack (UNMEASURED hypothesis), six packs will have per-pack sample period 18–60s plus overhead. This may miss **short phase transitions or SoC reset coincidence within 6 seconds**; not acceptable as equivalent to simultaneous high-resolution O12 measurements.
- Benefits: fewer concurrent link contexts and lower idle heap; a faulty BMS can be timed out and skipped; phone app has BLE access between scans if firmware allows.
- Risks: repeated GATT allocation and teardown, heap fragmentation, unreleased handles (leak **hypothesis**, not verified), cached values falsely republished while disconnected, broken reconnection after one bad device, accumulated latency and hardware variations.
- Must measure **minimum free heap and largest contiguous free block over >=10,000 connect/disconnect cycles**, not merely instantaneous free heap; track monotonic downward trends after warmup and repeated stable restarts. Memory growth can also be normal caching or fragmentation; distinguish leak by cycles/uptime and restart comparisons.
- Provide per-device `stale` metadata; do not mark a 60s-old sample 'live' or turn off pack BMS state when absent by design. For *primary* BLE source this polling regime may degrade bank energy/SoC integration resolution. **Prefer sidecar-only** if sample interval too slow; the RS485 primary continues supplying 5s physics data.
- If a setting edit is requested: scheduler prioritizes that BMS, pauses rotation, connects and refreshes settings, prechecks, executes, verifies; never claims success just on connect/ack. On timeout resume rotation with no unverified config effect. BMS-app concurrent connections remain uncontrolled.

### 4.4 Candidate C — partitioned persistent sessions

- **Two ESP32 gateways × 3 persistent BLE clients**, or **three ESP32 × 2** if needed, each with a unique source ID/ACL, retaining six simultaneous measurements and limiting per-device RAM.
- Benefits: stays at ESPHome's default 3 slots, no constant reconnect, isolated failure domains, preserves phase timing fidelity; extends naturally to six-pack scale.
- Drawback: extra ESP32 hardware, USB power supplies and management, optional time synchronization needed for near-simultaneous event comparison.

### 4.5 Engineering comparison

| Criterion | A: one ESP six persistent | B: one ESP rotating | C: two ESP 3+3 persistent |
|---|---|---|---|
| All six phase transitions observed at once | Best if stable | No — observations staggered | Best |
| BLE slot pressure / persistent heap | Highest | Lowest steady-state | Moderate |
| Reconnect frequency | Mostly failures/restarts | High by design | Mostly failures |
| Potential fragmentation/leak pressure | Low routine churn | Highest; must test | Low routine churn |
| Firmware and status readback latency | Low | Queue/dwell dependent | Low |
| Single gateway failure | All six | All six | Three packs |
| Added hardware | None | None | One extra ESP32 |
| Production recommendation | Only after stress test | For slow diagnostics/config, not precise history | **Preferred robust six-pack topology** |

**Recommended progression:** (i) one-BMS compile/hardware/BLE frame proof, (ii) three persistent connections 48h, (iii) six persistent *pilot* only if internal heap/stack permit, (iv) rotate as a measured alternative if six persistent unstable and user accepts slower updates, or use two ESPs at 3+3 for dependable O12 and management. Do not assert six persistent or rotation as safe/unsafe without measurements.

### 4.6 Test matrix and acceptance gates

| Test ID | Test | Acceptance criterion |
|---|---|---|
| MLT-01 | ESPHome compile 1 / 3 / 6 JK clients | No compiler/config issues; pinned ESPHome/syssi revisions |
| MLT-02 | Six live JK-PB devices connected | Per BMS fresh BLE frames, verified source and no identity mix |
| MLT-03 | Heap under six persistent | No long-term downward trend, no OOM/WDT reset, sufficient largest-free-block headroom for OTA/MQTT; establish thresholds based on measured baseline |
| MLT-04 | Rotation cycle stress | >=10k cycles with no growing unreclaimed memory, handle leakage or permanent offline state; time series heap, free contiguous block, total connects |
| MLT-05 | 24h / 7d uptime and RF interference | Measured reconnects, dropped frames, per-BMS sample ages and missing phase events |
| MLT-06 | Cerbo / JK master RS485 alongside BLE | CAN battery status and CVL/CCL/DCL uninterrupted; no BMS pack leaves normal state due to BLE interrogation |
| MLT-07 | One BMS disconnected or out of range | Other five keep working, bounded retry/backoff, correct stale/unknown status |
| MLT-08 | Two ESP gateways 3+3 | Same logical six-pack output and no duplicated publisher/discovery |
| MLT-09 | Simultaneous UI setting attempt + external JK app change | Compare-before-write catches drift; no unsafe overwrite or false success |
| MLT-10 | MQTT reboot/ESP restart during command | Command not replayed; unknown outcome requires fresh independent readback |
| MLT-11 | Security/password handling | No cleartext secrets in topics/HA/history/logs; scoped broker ACL; private provisioning verified |
| MLT-12 | Dynamic source switching | Existing HA entity IDs and Recorder history survive; unsupported/stale becomes unavailable, supported supplemental fields populate |

**Do not hardcode a `rotate` default or claim memory leak based only on intuition.** Observe actual FW15.41 behavior, ESPHome BLE stack and syssi component stability.

## 5. Agent implementation outputs

- **`CAPABILITY_MATRIX.md`**: canonical field by transport (active serial RS485, RTU/TCP, native passive, BLE), actual protocol presence, parser implementation status and FW15.41 verification, current/unknown availability.
- `BLE_CONNECTION_BENCHMARK.md`: experiment logs and comparison of 1/3/6 persistent and 1/2 rotating plus 2-gateway 3+3, with measured heap, missed packets, restart counts, per-pack age and update interval.
- Full bridge permission-aware entity registry and dashboard conditional display, preserving stable output identities.
- Safe, secret-aware management provisioning/command transport with separate BLE write enable; negative security tests.
- Config migration, integration tests, CI compile and full rollback plan, no production deployment until owner authorizes.
- Update [PLAN.md](PLAN.md), [SPEC.md](SPEC.md) and [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md) with crosslinks, resolving prior 'read-only' wording as **default and current prototype only**.

## 6. Open uncertainties

- Actual FW15.41 BLE password/settings authentication requirement and whether syssi component supports a runtime protected credential exchange.
- BLE service discovery/connection time, whether one ESP32-WROOM-32E can sustain six sessions while Wi-Fi publishing, actual JK BLE maximum connections and scanning interactions with phone app.
- Whether firmware's reported battery charge state/timer updates per BLE notification can be timestamped accurately at source; never mistake periodic cached JSON publication for fresh BMS telemetry.
- Per-field old RS485 decoder availability versus protocol mapping; do not confuse unsupported with not-yet-exposed.

**Bottom line:** capability-driven UI, bridge-only authorized BLE management, and evidence-driven connection topology. Document and implement; no live settings mutations from this plan.
