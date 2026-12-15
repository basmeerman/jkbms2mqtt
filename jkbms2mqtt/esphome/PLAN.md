# BLE/ESPHome source — implementation plan

> **OWNER DECISIONS v3 (authoritative, 2026-12-15):** Read **[OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md)** first. Exactly ONE `serial` / `tcp` / `bluetooth` data source per bridge instance; **NO BLE sidecar or data blending**. Bluetooth must supply all supported BLE measurements/settings/controls, with independently gated basic/safety/critical writes; six **permanent** BLE links on ONE LOLIN D32 are the test target (no scheduled rotation). Serial/TCP must also add missing RS485 V1.1 fields. Any earlier conflicting architecture text below is **superseded**; retained as historical design exploration, not implementation instructions.


**Status:** design/agent handoff, revised 2026-12-15 to cover gated BLE BMS management. Read [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md) and [TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md](TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md) for expanded requirements; the existing ESPHome prototypes remain read-only. **Branch:** `feature/esphome-ble-ingest`; draft [PR #44](https://github.com/basmeerman/jkbms2mqtt/pull/44). **No production rollout authorized by this document.**

## 1. User goal and non-goals

The repository's maintainer uses a coding agent to maintain **jkbms2mqtt**. This branch is an implementation handoff, NOT a directive to deploy or change the home ESS.

**Goal:** allow acquisition from (a) USB serial/RS485, (b) RTU-over-TCP gateway, (c) existing native passive JK master-slave listening, and (d) **JK-PB BLE through ESPHome/ESP32** using the **same** downstream Home Assistant MQTT entities, pack identity, bank, energy and history. BLE adds diagnostic `charge_status` and `charge_status_elapsed_s` not supported by the standard Modbus map.

**Non-goals:** BLE/CAN inverter control; replacing JK-master's operation; introducing a second HA device tree or parallel source of canonical bank energy; automatic forced SoC resets or automatic changes to JK RCV/RFV/SOC100; introducing new hardware requirements. **New goal:** comprehensive BLE readback and explicitly authorized BMS configuration writes, with read-before/write/read-after validation and audit. No hardware settings are changed as part of this design work. See [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md).

## 2. Reality check — current branch files

| Path | Present | Verified? |
|---|---|---|
| `esphome/jk-pb-v15-ble-ingest.yaml` | one-BMS ESPHome producer | **NOT compiled or flashed** |
| `esphome/jk-pb-v15-ble-six-experimental.yaml` | 6-client single LOLIN D32 prototype | **NOT compiled / RAM / BLE validated** |
| `esphome/README.md` | architecture and mapping | documentation |
| `src/jkbms2mqtt/ble_ingest.py` | pure JSON parser | code committed, test run **not confirmed** |
| `tests/unit/test_ble_ingest.py` | parser contract tests | **not run/verified** |
| `app.py` MQTT consumer | **ABSENT** | must build |
| `config.py` + add-on `config.yaml` transport option | **ABSENT** | must build |
| canonical BLE normalization / Catalog / bank integration | **ABSENT** | must build |
| HA discovery for charge phase/timer | **ABSENT** | must build |

**Repository anchors:** `src/jkbms2mqtt/config.py` (Transport = tcp_gateway / usb_serial; Topology = active_polling / passive_listening), `app.py` (`_run_session`, `_run_passive_session`, `_run_mode`), `bms_runner.py` and `passive_listener.py` (two existing data paths), `catalog.py` (`pack_id`, address-binding, freshness), `mqtt.py` and `entities.py` (single discovery/topic output), `bank_mqtt.py` and `usage.py` (aggregation).

## 3. Design decisions (proposed; agent should implement and test)

| ID | Decision | Rationale |
|---|---|---|
| D1 | **One canonical publisher** owns `BMS_<address>/...`, `homeassistant/.../config`, catalog, energy and bank | Backward compatibility, no duplicate HA entities |
| D2 | ESPHome publishes only to a **separate, versioned ingress namespace** | Source isolation and strict ACLs |
| D3 | ESP BLE should support **primary source** or **diagnostic sidecar** mode | Sidecar is needed for current active JK master; primary offers serial/TCP/BLE choice to users |
| D4 | Exactly one **primary** telemetry source per physical pack at a time | Prevent two SoC/current samples from entering energy integrations twice |
| D5 | BLE remains **read-only by default**; optional BLE management uses the central bridge's strict write tiers, capabilities, confirmation and readback | Operator can manage BMS alongside native JK/Cerbo safely; no direct/unguarded ESPHome writes |
| D6 | Stable pack identity `Catalog.pack_id` and address binding survive transport changes | Existing dashboards and history preserved |
| D7 | Missing fields remain **unknown**, never filled with zero; sidecar data only decorates diagnostics | Avoid fabricated measurements / wrong bank totals |
| D8 | Make BLE stale based on **actual fresh BLE frames**, not ESPHome's repeating cached state | Reliability/SoC correctness |
| D9 | Start with **one LOLIN D32 ↔ BMS3**. Six concurrent BLE connections are explicitly experimental | Resource/memory and timestamp fidelity |
| D10 | All config changes default disabled, feature-flagged; maintain existing setups unchanged | No surprise regressions |

### Clarify before implementing (agent decisions + empirical experiments)

- Whether ESPHome `jk_bms_ble` reports a **fresh-frame event/counter** for status. Existing YAML publishes `uptime_ms` from ESP32 and may repeat old measurements while BLE stays connected. This is **insufficient to certify frame freshness**. Add producer-side `last_update_ms` / sequence driven by **actual new telemetry** or mark heartbeat separately. If no hook is available, implement bounded cache-age checks, compare transport callbacks, or fork a minimal event hook.
- Validate `charge_status` phase encoding and `charge_status_time_elapsed` unit on *JK-PB HW V15A FW 15.41*, especially on slaves.
- Reconcile local `bus_address` with observed BMS `device_address`, MAC allowlist and catalog persistent `pack_id`; reject conflicts rather than silently remap.
- Determine how BLE *secondary* diagnostics should appear in HA (recommend read-only discovery additions per BMS under existing device, status source/freshness included). Avoid changing existing topic formats.
- Verify ESPHome version, `lolin_d32` board, `esp32_ble.max_connections` key, `jk_bms_ble` identifiers and `mqtt.publish_json` compile in CI **before** claiming ready-to-flash.
- Decide allocation for **one ESP32 with six BLE clients** vs multiple small gateways vs Raspberry Pi BLE; deployment must be performance-driven, not assumed.

## 4. Implementation work packages — in dependency order

### WP0 — Baseline and integration tests

- [ ] Run current unit + integration suite on the feature branch **before editing existing code**.
- [ ] Capture the expected MQTT topic/discovery snapshot and bank/usage behavior for active and passive modes.
- [ ] Run `pytest tests/unit/test_ble_ingest.py`; address contract failures.
- [ ] Add ESPHome YAML static checks and compile smoke test for both producer examples; document exact ESPHome / syssi component versions and pin dependency.
- [ ] Ensure `main` remains untouched until reviewed.

**Exit:** green baseline with recorded version and failures (if any).

### WP1 — Producer correctness

- [ ] One BMS read-only prototype on LOLIN D32 (`board: lolin_d32`, `JK02_32S`), MAC in secrets, MQTT with `discovery: false`, no control entities.
- [ ] Confirm charge phase/time/firmware and all six primary measurements on actual FW V15.41; compare BLE values to JK app and RS485 data.
- [ ] Add **source epoch** (random boot ID or monotonic boot counter) and **sample sequence/timestamp from fresh BMS frame**, not just 5s loop; reject stale ESP cached telemetry.
- [ ] Ensure explicit disconnected/offline or rely on receiver TTL with loss of *actual* updates.
- [ ] Rebuild six-client YAML by generator/templates if code duplication makes correctness hard; do **not** make a generated derivative a second source of truth.
- [ ] Verify six-client slot support, heap/watchdog/throughput and BLE reconnect; if unstable split nodes.

**Exit:** valid non-retained sample with demonstrable fresh-frame semantics and correctly mapped BMS address.

### WP2 — Wire contract and robust MQTT receiver

- [ ] Expand `ble_ingest.py` with v1 contract extensions *with compatibility* (source boot/seq, precise freshness); keep strict schema versioning.
- [ ] Subscribe to `jkbms2mqtt/ingest/ble/v1/+/state` **only when enabled**; parse `retain` flag and enforce origin/address/MAC allowlist through a secure mapping.
- [ ] Add a **read-only MQTT source adapter** using `aiomqtt`, clean startup/reconnect/shutdown; leverage existing `app.py` session rather than opening a second competing MQTT broker session if possible.
- [ ] Enforce max message 8KiB, acceptable numeric ranges, finite data, sequence and boot epoch checks, replay protection, frame freshness, TTL and source-level availability. Receiver must not subscribe to or issue `/set` via BLE.
- [ ] Concurrency: one source per address, deterministic ownership and fail-closed ambiguity handling.
- [ ] Test malformed JSON, retained replay, topic spoofing, address mismatch, NaN, duplicate/old seq, reboot, disconnect, simultaneous gateway claims.

**Exit:** read-only receiver with deterministic validation, no publishing yet.

### WP3 — Normalization + dual deployment modes

- [ ] Introduce sparse normalized `PackTelemetry`/metadata and optional `ChargePhaseTelemetry` while preserving existing `JkRealtime` decoding and `Catalog` callbacks. Do **not** construct fake `JkRealtime` using zeros.
- [ ] **Primary BLE mode**: make BLE samples feed exactly the normal `Catalog` / bank / usage pipeline once per *new BMS sample*. Publish existing entities where values known; missing unsupported BLE fields unavailable/unknown, not zero.
- [ ] **BLE sidecar mode**: existing active/passive remains primary; publish only additional BLE phase/time/metadata as diagnostics. No secondary measurement injection into integration/SoC/energy counters.
- [ ] Config model: mode transport choices should not create meaningless `Topology` combinations. Consider separate `primary_source` + `auxiliary_ble_enabled` configuration, with backwards migration from current `transport` + `topology`. Expose user options in add-on `config.yaml` after tests.
- [ ] Persistent pack identities and HA entity IDs MUST remain the same for same BMS when switching transports. Verify bus address 0 is legal for BLE and passive but not active Modbus poll.
- [ ] Define how sensor availability follows source independently from the bridge-level availability.

**Exit:** both modes reproducible without regressions or duplicate accumulation.

### WP4 — HA MQTT contract & diagnostics

- [ ] Extend existing `entities.py` / `mqtt.py` with read-only `charge_status` and `charge_status_elapsed_s` diagnostics, **under the existing BMS device**. Never have ESPHome publish HA discovery.
- [ ] Do not republish all BLE settings as writable. Phase/timer unavailable when source does not support field or freshness expires.
- [ ] Expose `diagnostic_source` / `diagnostic_last_seen` (if useful), and include phase transitions in O12 logging.
- [ ] Keep original sensor suffixes and discovery `unique_id` untouched. Validate HA dashboard stable after switching modes.

**Exit:** O12 diagnostics visible with unmodified existing dashboards.

### WP5 — Six-pack and failures

- [ ] Verify all six JK addresses `0,2,3,4,5,6` and real BLE MAC-to-bus map.
- [ ] Simulate six sources, dropped source, malformed sample, phase transitions, broker restarts, Wi-Fi losses and reconnect ordering.
- [ ] Test source isolation, no two sources for one pack, no duplicated energy integration when sidecar active, exact binary/topic compatibility.
- [ ] Run ESP32 prototype test while Victron native JK CAN path remains fully operational; don't issue BMS configuration changes.
- [ ] Record sample cadence, heap, Wi-Fi RSSI, BLE uptime, reconnects and CPU/WDT resets on LOLIN D32.

**Exit:** production-grade evidence for supported hardware topology; if 6-client profile fails, document and disable it by default.

### WP6 — Documentation, migration, release

- [ ] README setup wizard, secrets, topic ACL, source mode matrix, examples and troubleshooting.
- [ ] Config migration and rollback to current active/passive; preserve state in SQLite.
- [ ] CI tests for pure parser, adapter, producer YAML compile, end-to-end fake MQTT samples, compatibility snapshots.
- [ ] CHANGELOG / version bump only after tested integration. PR remains draft until acceptance.
- [ ] No changes to home battery physical commissioning dossier as a side effect of this feature.


### WP7 — Complete BLE fields, settings and dashboard management (expanded requirement)

**Read [MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md) before implementing.** BLE is not only another data source but a richer diagnostic and optional **management channel alongside native RS485/CAN**.

- [ ] Exhaustively inventory all pinned `syssi/esphome-jk-bms` BLE V15 sensors, settings, `number`, `switch`, `select`, `text`, `button` and supported-command masks. Maintain `BLE_FIELD_MATRIX.md` with capabilities/firmware and field-to-existing-entity mappings.
- [ ] Extend the v2 BLE ingest contract with telemetry, read-only settings, supported commands, freshness, alarms/logbook and device info; maintain single-publisher existing MQTT outputs.
- [ ] Extend Battery Bank Compact Pack Detail with **all verified values/settings**, English main label + original JK app sublabel, one-column settings layout and light/dark theme behavior; display source and timestamp per field.
- [ ] Add a **separately enabled** BLE write/management route from the *central bridge* to the ESPHome gateway; authenticate/authorize requested writes, compare expected state/revision, validate cross-setting constraints, serialize per pack, use idempotent request IDs, read back and audit. Do not expose direct ESPHome command entities to HA.
- [ ] Manage conflicts: BLE reads/writes may coexist with Cerbo and master RS485 (subject to live validation), but external JK-app writes cannot be locked and require drift detection. No automatic desired-state pushes.
- [ ] Keep dangerous operations (MOSFET off, emergency, firmware/comm protocol/address changes, calibration, shutdown/reboot/factory reset) outside ordinary setting edits, separately gated or not supported until rigorous bench verification and explicit operator approval.
- [ ] Test safe reversible BLE writes under controlled conditions only after separate authorization; **do not change installed packs while implementing documents**.

**Exit:** each verified BLE setting can be read under the existing pack identity, and supported low-risk edits are executed only after permission/preflight, with independently verified readback, complete audit and no disruption of JK master or Cerbo.


### WP8 — Transport-driven entity availability, private credentials and BLE topology (owner extension)

**Normative:** [TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md](TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md).

- [ ] Design per-field/per-source capability resolver for `usb_serial`, `tcp_gateway`, native `passive_listening` and BLE primary/sidecar. Preserve existing Home Assistant unique IDs and Recorder history. Fill only supported fresh fields; when unsupported or stale mark `unavailable`, not zero, while preserving historical entities.
- [ ] Implement transport-driven Pack Detail settings sections and safe-tier write visibility. Basic and safety tiers remain separately configurable. BLE permission separate from legacy tiers; critical actions separate/prohibited. Keep setting controls disabled unless firmware, credential, BMS freshness and write route all validated.
- [ ] Design and implement bridge-owned **privileged BMS credential provisioning**. ESP is only BLE transport adapter; do not expose device/settings password to retained MQTT, Home Assistant state/attributes, logs or repo. Analyze whether syssi V15 requires runtime password exchange and can do it securely; otherwise fail closed.
- [ ] Implement authenticated bridge→MQTT→ESP→JK BLE command/ack/readback with per-pack serial queue, capability allowlist, expected-old-value + revision checking, replay suppression, unknown-outcome handling, audit and drift detection if JK app changed settings.
- [ ] Evaluate six **persistent** BLE links on one LOLIN D32; compare one/two-slot **rotating** strategy and partitioned **3+3 persistent on two ESP32s**. Measure real heap/largest contiguous memory, 24h/7d stability, >=10k reconnect cycles for rotating mode, BLE frame recency, reconnect recovery and CAN/RS485 coexistence. Do not assume a memory leak exists; test explicitly.
- [ ] Create `CAPABILITY_MATRIX.md` and `BLE_CONNECTION_BENCHMARK.md` with measurement evidence. No hardware claims without real measurements.

**Exit:** transport-capability-driven dashboard works without entity churn, protected write route is explicit and audited, and BLE topology choice is grounded in repeatable measurements.

## 5. Acceptance criteria

A1. One ESPHome JK-PB sample for BMS3 produces **exactly one** bridge-owned set of `BMS_3/...` state entities (primary mode) or *only* its extra phase/time diagnostics (sidecar), and no ESP-originated HA discovery.

A2. All six addresses map to existing logical identity, not to arbitrary ESP connection order; address 0 handled correctly.

A3. During sidecar, total bank current/energy/SoC calculations exactly match pre-BLE behavior, verified in automated regression tests.

A4. During primary BLE, one fresh sensor frame → at most one bank sample; lost BLE frame → stale after TTL; retained/old/replayed samples ignored.

A5. `charge_status` and timer values are compared to JK mobile app / validated BLE decoder; unknown never masquerades as zero.

A6. MQTT broker loss/restart, ESP reset, HA restart and BLE reconnect do not create duplicate devices, stale 'online' or duplicate energy samples.

A7. Disabled feature preserves the entire legacy serial/TCP/passive behavior and all existing entity identities/topics.

A8. BLE management is off by default. When explicitly enabled it uses an independent BLE write permission, the central authorization gate, command support checks and verified read-after-write. Critical actions remain separately gated or unsupported.

A9. Six-connection LOLIN D32 build is labelled experimental until actual heap and stability tests. A small-gateway deployment is documented as fallback.

A10. Add-on config, standalone Docker config, tests, docs and CI are updated consistently before merging PR #44.

## 6. Agent implementation instructions

1. **Read** `esphome/README.md`, `esphome/SPEC.md`, `esphome/MANAGEMENT_SPEC.md`, `esphome/TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md`, this plan, `ble_ingest.py`, `catalog.py`, `bms_runner.py`, `passive_listener.py`, `app.py`, `entities.py`, `mqtt.py`, `config.py`, `config.yaml`.
2. Work only on `feature/esphome-ble-ingest`, do not merge. Make small commits by work package.
3. Preserve existing source-specific safety behavior. Read MANAGEMENT_SPEC.md and implement separate BLE management controls with fail-closed authorization, write serialization, pre/post readback, audit and configuration migrations.
4. Implement tests with code, **actually run** them and report results; never label a generated YAML or app pipeline 'validated' before compile and hardware data.
5. Present unresolved questions/observed firmware differences separately from decisions.
6. Prefer iterative checkpoint commits and a clear PR description of implementation vs experiments.
