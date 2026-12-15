# BLE/ESPHome source — functional and technical specification (v0.2)

> **OWNER DECISIONS v3 (authoritative, 2026-12-15):** Read **[OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md)** first. Exactly ONE `serial` / `tcp` / `bluetooth` data source per bridge instance; **NO BLE sidecar or data blending**. Bluetooth must supply all supported BLE measurements/settings/controls, with independently gated basic/safety/critical writes; six **permanent** BLE links on ONE LOLIN D32 are the test target (no scheduled rotation). Serial/TCP must also add missing RS485 V1.1 fields. Any earlier conflicting architecture text below is **superseded**; retained as historical design exploration, not implementation instructions.


**Date:** 2026-12-15. **State:** proposed specification; not an operationally validated feature. See [PLAN.md](PLAN.md) for milestones and acceptance tests, and **[MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md)** for complete BLE data, BMS setting readback, dashboard editing, audited BLE commands, and multi-interface coexistence. The code agent MUST use this contract for implementation decisions, updating it when tests establish a safer or more precise alternative.

## 1. Scope, terminology and device mappings

- **Primary source:** owns pack status, voltage, current, SoC, cell data and accepted bank/energy calculation events.
- **Sidecar source:** additional diagnostics ONLY, cannot drive bank energy or override primary state.
- **Producer:** ESPHome firmware on user's ESP32-WROOM-32E LOLIN D32 using `syssi/esphome-jk-bms` BLE decode.
- **Bridge:** Python jkbms2mqtt; one MQTT/HA discovery authority per broker/installation.
- **Pack ID:** durable `Catalog.pack_id` e.g. `p003`; NOT a bus address or BLE MAC. `Catalog` binds to current logical address.
- **Bus address:** JK ID 0,2,3,4,5,6 in owner's six-pack installation. Address 0 is master on JK native bus, special broadcast in active Modbus, but a normal **identity label** for BLE.
- **Source identity:** configured ESP node name / authenticated MQTT principal plus assigned BLE MAC; do not infer identity solely from untrusted JSON `address`.

Initial target: six JK-PB2A16S20P, HW V15A, FW V15.41 as documented but firmware version to be confirmed per pack. All six 16S/314Ah EVE MB31 packs. Existing JK master native RS485->CAN to Victron stays authoritative.

## 2. Functional requirements

| ID | Priority | Requirement |
|---|---|---|
| F01 | Must | Existing `tcp_gateway`, `usb_serial`, `active_polling`, `passive_listening` work exactly as before when BLE disabled. |
| F02 | Must | BLE telemetry ingest through MQTT, not through direct ESP-to-legacy-MQTT topics. |
| F03 | Must | Single bridge owns all legacy `BMS_n/...` and HA discovery unique IDs. |
| F04 | Must | Enable BLE **primary** OR **diagnostic sidecar** for chosen pack IDs. |
| F05 | Must | BLE management **disabled by default**; when explicitly authorized, supported BMS setting writes are routed through the bridge's centrally controlled command path, verified and audited. No direct ESPHome HA control bypass, automatic SoC resets or inverter controls. |
| F06 | Must | Six target addresses map to persistent pack identity and survive reconnect/transport change. |
| F07 | Must | Phase `Bulk/Absorption/Float` and time elapsed (s) reported with source and freshness if supported on device. |
| F08 | Must | MQTT credentials/MAC mappings are secrets, never committed to public repository or discovery payloads. |
| F09 | Must | Fail safe on duplicate address owner, stale data, missing required values or changed firmware interpretation. |
| F10 | Must | Sidecar live measurements not re-integrated into `UsagePipeline` or `BankPublisher`; no double-count. |
| F11 | Must | Read-only HA phase diagnostics under existing pack device where available. |
| F12 | Must | Firmware/app/ESP source version and observation time are traceable in diagnostics/logs. |
| F13 | Should | Support multiclient ESP source with explicitly mapped MACs and independent link health. |
| F14 | Should | Provide online/offline and BMS-source metadata without creating duplicate HA devices. |
| F15 | Could | Pi Zero W or other BLE collectors implementing same ingress contract without ESPHome. |

## 3. Transport matrix / coexistence

| Primary | Sidecar | Allowed? | Notes |
|---|---|---|---|
| USB serial Modbus | None | Yes | Existing |
| TCP RTU gateway | None | Yes | Existing |
| Passive native RS485 | None | Yes | Existing |
| BLE MQTT | None | **Target** | Future primary mode |
| USB / TCP / passive | BLE diagnostics | **Target** | Preferred O12 user pilot |
| BLE primary | BLE diagnostics same pack | No | Duplicate source; explicit disallow |
| USB/TCP + BLE both primary same pack | No | Avoid double count and identity conflicts |
| Any primary | Two ESP gateways claiming same address | Reject second claimant / deterministic configured owner | Do not merge samples |

Topology and physical interface must remain orthogonal where meaningful. The existing `Transport` × `Topology` model supports USB/TCP active/passive; agent can introduce `primary_source` and `ble_diagnostics` rather than attempting to treat MQTT as a serial transport. Existing settings migrate automatically; default BLE OFF.

## 4. Ingress wire contract (prototype v1)

Topic: `jkbms2mqtt/ingest/ble/v1/<address>/state`; addresses 0–15 only. Each message contains a **single physical BMS observation** (not a bank aggregate).

MQTT settings: QoS 0 initially; retain **false** mandatory. Device producer discovery **disabled**. Bridge only subscribes when feature enabled. Prefix `jkbms2mqtt/ingest/ble/` has an ACL distinct from the bridge's output topics; producer may publish only its own address. Broker TLS/auth as supported by deployment; avoid publishing MAC or credentials.

Payload as currently emitted by ESPHome producer prototype:
```json
{
  "schema_version": 1,
  "source": "esphome-jk-pb-ble",
  "address": 3,
  "uptime_ms": 12345678,
  "total_voltage_v": 55.193,
  "total_current_a": 0.760,
  "soc_percentage": 95,
  "remaining_capacity_ah": 290.37,
  "cell_voltage_min_v": 3.444,
  "cell_voltage_max_v": 3.452,
  "charge_status_id": 1,
  "charge_status": "Absorption",
  "charge_status_elapsed_s": 2145,
  "firmware_version": "V15.41",
  "hardware_version": "V15A"
}
```

All values are illustrative (not measured) and do NOT establish that V15.41 always exposes those fields. This is the committed `ble_ingest.py` v1 parser's declared field set. Under current pure parser, **`total_voltage_v` and `soc_percentage` required**, others optional; do not synthesize missing fields as zero.

**Mandatory next revision before production:** add `source_id` (broker-authenticated), `boot_id`, monotonic `sample_seq`, and `source_sample_uptime_ms` measured when a **fresh JK BLE frame** was received. `uptime_ms` at MQTT-publish time is **not** evidence of fresh data. It is acceptable for an initial debug producer only. Agent must evolve schema with compatibility/versioning; if changed incompatible, publish `v2` and maintain a deliberate migration path rather than silently changing v1.

### Field mapping

| BLE ingress | Unit | Canonical internal | Legacy output |
|---|---|---|---|
| `total_voltage_v` | V | `total_voltage_v` | `BMS_<addr>/Total_Voltage_V` |
| `total_current_a` | A | `total_current_a` | `BMS_<addr>/Total_Current_A` |
| `soc_percentage` | % | `soc_percentage` | `BMS_<addr>/SOC_percentage` |
| `remaining_capacity_ah` | Ah | `remaining_capacity_ah` | Use existing `entities.py` mapping; do not invent suffix |
| `cell_voltage_min_v` | V | `cell_voltage_min_v` | Use existing `entities.py` mapping |
| `cell_voltage_max_v` | V | `cell_voltage_max_v` | Use existing `entities.py` mapping |
| `charge_status_id` | integer 0..2 | new optional phase enum | **New bridge-owned diagnostic** |
| `charge_status` | string | new optional phase text | **New bridge-owned diagnostic** |
| `charge_status_elapsed_s` | seconds | new optional elapsed time | **New bridge-owned diagnostic** |
| `firmware_version` | text | `JkStaticInfo` or optional metadata | Same unique IDs as native if already present |
| `hardware_version` | text | `JkStaticInfo` or optional metadata | Same unique IDs as native if already present |

**Phase:** 0 Bulk, 1 Absorption, 2 Float expected from syssi V15 ESPHome decoder, to be verified against app, not inferred from voltage alone. Reject phase ID/text contradictions when both present. When elapsed timer resets or phase changes, that is **normal**; do not assume sequence of stages without observation.

### Additional data needed for *full BLE primary* parity

The initial read-only producer contains only O12 diagnostic subset. The **expanded scope explicitly requires all verified BLE fields, BMS settings, BLE command capability and UI controls**, per [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md). The agent must inventory **all** existing fields used by `mqtt.py` / `entities.py`, dashboard, catalog, bank and usage, then extend producer + normalized model to include cells 1–16, balance, alarm bits, temperatures, pack capacity, charge/discharge flags, and other supported values. Unsupported BLE fields remain unknown; coverage disclosed to users. No fabricated zero placeholders.

## 5. Lifecycle, freshness and availability

- Receiver validates topic, producer principal/address allowlist, schema version, numeric ranges and physical consistency. Reject payloads `>8192` bytes or retained=1.
- Track last fresh **BMS** BLE frame and its source boot epoch/sequence. A publishing interval that repeats sensor cache **is not a new battery sample**.
- Recommended initial stale TTL 15–30 seconds, configurable in same style as `stale_after_s`; on lapse mark diagnostics unavailable. A `mqtt connected` ESP is not necessarily a connected BMS.
- During BLE-primary stale/offline: do not continue to integrate last `total_current_a`; mark pack unavailable. Missing transport must not become fake zero current.
- On reconnect or ESP reboot, validate sequence new epoch and force fresh first frame. Do not retain input state. Do not integrate across historical gaps.
- Source conflict: explicitly configured `pack_id/address -> source_id` wins. Unrecognized or duplicate publisher's data rejected and logged; no 'latest wins' blending.
- MQTT backpressure: bounded queues; do not block CAN/RS485 operation on BLE state; diagnostics drop rather than accumulate unbounded backlog.

## 6. Write/security policies

1. **Existing diagnostic ESPHome prototypes** intentionally contain NO JK number/switch/select/button entities and no write commands. The expanded feature requires an **opt-in, authenticated BLE command executor**, never unguarded ESPHome HA control entities; see MANAGEMENT_SPEC.md. BLE retrieval still exchanges normal requests.
2. Python BLE **telemetry receiver** stays data-only; introduce a **separate, gated management command handler** that uses central permissions, per-pack serialization, request/ack/readback and audit. Do not simply forward untrusted MQTT payloads into BLE writes.
3. Independent `enable_ble_management` must default **off** and cannot be implicitly enabled by `enable_basic_writes` / `enable_safety_writes`. When explicitly enabled, reuse or strengthen tier gating and verified per-command capability with a clear physical-pack route; critical actions need separate approval.
4. Broker ACL recommended: `esp_jk_ble_3` publish `jkbms2mqtt/ingest/ble/v1/3/state`, no publish `BMS_3/#` or `homeassistant/#`, no `/set` subscribed. Bridge credentials retain normal output rights.
5. MAC addresses alone are not authorization (can be spoofed); broker principal/ACL and topic membership are part of trust model.
6. Firmware upgrades/settings experiments are out of scope. Never change JK master/slave topology, Victron CAN CVL or ESS settings to satisfy BLE tests.

## 7. HA MQTT compatibility contract

- Exactly one physical BMS device per logical pack: stable `device.identifiers`, `unique_id`, object_id (e.g. `sensor.bms_3_total_voltage`).
- Existing retained settings remain sourced only from verified bridge configuration readings; don't let absence of BLE settings overwrite retained values with zeros.
- New phase/time diagnostics should be `entity_category=diagnostic`, read-only; null/unavailable when unsupported or stale.
- Legacy outputs should not be published directly by ESPHome. Broker must not receive `homeassistant/sensor/.../config` from ESP producer.
- Sidecar does not alter source-of-truth bank SoC, bank current, energy/capacity state or `Catalog` nominal capacity. Diagnostic metadata can be attached without affecting numerical aggregation.
- Rollback removes/turns off BLE diagnostics without deleting existing pack entities or their history.

## 8. Test / traceability matrix

| Test ID | Requirement(s) | Test |
|---|---|---|
| T01 | F02, F08, F09 | Topic mismatch, invalid JSON/version, retained=true, >8KB, forged address rejected |
| T02 | F06 | Six addresses including 0; mapping to pre-existing `pack_id` stable |
| T03 | F07 | Phase 0→1→2, timer monotonic in phase, reset on stage transition; compare actual JK app |
| T04 | F04, F10 | Sidecar diagnostics visible; `UsagePipeline` input count **unchanged** |
| T05 | F04 | Primary sample enters catalog+output once; no duplicate from raw MQTT message replay |
| T06 | F09 | ESP reboot/seq reset, stale samples, missing fields, disconnect, multiple source claims |
| T07 | F01, F03 | Snapshot existing HA discovery topics/unique IDs with BLE disabled and enabled |
| T08 | F05 | With BLE management disabled, assert no BLE writes are possible; when enabled, authorized settings only, command allowlist, role/tier gates, readback and audit; critical actions blocked by default |
| T09 | F12, F13 | Hardware compile, BLE link success, free heap/stability, Wi-Fi+MQTT transitions |
| T10 | F01, F04 | HA restart and broker restart, correct republish and unavailable behavior |
| T11 | F15 | Another producer speaking same protocol (synthetic or Pi BLE) without source-specific publisher |

## 9. O12 diagnostic validation scenario

With existing JK RCV **3.450 V/cell**, SOC100 **3.449 V/cell** (=55.184 V at 16S), RCV Time 1 hour, RFV 3.350 V/cell, RFV Time 6 hours, Float Mode ON, log phases/timers on BMS0/2/3/6 while normal charge proceeds. Historical 2026-12-13 17:59 CET reset: 0/4/5/6 recalibrated; BMS2/3 did not. Pack V around event: 55.213, 55.179, 55.193, 55.209, 55.201, 55.203 V for addresses 0/2/3/4/5/6. **BMS2** 5mV below threshold; **BMS3** 9mV above but no reset. Observe whether each slave enters absorption, its own timer, and 100% jump; **do not claim a firmware algorithm solely from correlated transitions**.

Related research in user's `basmeerman/thuisaccu` repository: `99_dossier/30_o12_historie_analyse_laadsessie_2026-12-13.md`, `33_o12_packspanningshistorie_reset_2026-12-13.md`, `34_o12_firmware_v1541_master_slave_soc_reset_2026-12-15.md`.

## 10. Open engineering decisions

- BLE value update timing and frame metadata in syssi component V15.
- Whether one WROOM can compile/run 6 BLE connections without PSRAM; fallback one BMS/node, 2–3/node, or Pi Zero.
- Reconcile `address` versus `pack_id` and BLE MAC trust over readdress/migration.
- New phase/timer output suffixes and discovery availability when sidecar source is stale.
- Source modes schema compatible with Home Assistant add-on option migrations.
- Support matrix across JK-PB V14/V15/V19 BLE protocol variants; start validated V15.41, do not generalize without testing.

**No files in this spec authorize software or battery settings to be deployed.** This is a reviewed-handoff target for the code agent.


## 11. Expanded BLE management specification (normative)

**[MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md) is authoritative** for requirements M01–M18: complete BLE field inventory (including settings and supported-command bitmap), read/write capability matrix, v2 command/ack/settings contract, bridge-controlled opt-in writes with fresh readback and audit, hazard tiers, drift handling for external JK app writes, and dashboard-wide settings availability. Where an earlier section of this document refers to BLE as strictly read-only, interpret that as **the default mode and the current prototype**, not a permanent exclusion of explicitly guarded BMS management. BLE can be used in parallel with Cerbo and JK RS485 for monitoring, but safe concurrent writes and protection of inverter communications must be verified; no universal guarantee is implied.


## Transport-aware fields, credentialed command routing and six-link BLE topology

**Normative extension:** [TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md](TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md). Per-field availability/HA dashboard controls derive from selected serial/RS485, RTU/TCP, native passive or BLE primary/sidecar capability, real firmware support and sample freshness. Preserve the same output entities/history; unsupported/stale values must not silently become zero or current. Basic/safety write tiers remain independent; BLE management is a separately enabled, bridge-owned permission and command pathway, with private BMS password provisioning, per-pack serialization, freshness/expected-value checks, full read-after-write verification and audit. Passwords must never be MQTT retained states or HA entities. Comparison of six persistent BLE connections on one WROOM, rotating 1–2 links, and two ESP32s at 3+3 is required: measured heap and connection-cycle stress; no memory leak assumed without evidence. BLE coexistence with JK native RS485/Cerbo CAN must be confirmed on hardware.
