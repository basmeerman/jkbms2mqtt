# BLE BMS management — complete monitoring, settings and safe command specification

> **OWNER DECISIONS v3 (authoritative, 2026-12-15):** Read **[OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md)** first. Exactly ONE `serial` / `tcp` / `bluetooth` data source per bridge instance; **NO BLE sidecar or data blending**. Bluetooth must supply all supported BLE measurements/settings/controls, with independently gated basic/safety/critical writes; six **permanent** BLE links on ONE LOLIN D32 are the test target (no scheduled rotation). Serial/TCP must also add missing RS485 V1.1 fields. Any earlier conflicting architecture text below is **superseded**; retained as historical design exploration, not implementation instructions.


**Specification version:** 0.2 (2026-12-15)  
**Status:** implementation handoff; firmware behavior, memory footprint and safety must be validated before enabling writes.  
**Related:** [PLAN.md](PLAN.md), [SPEC.md](SPEC.md), [README.md](README.md), draft [PR #44](https://github.com/basmeerman/jkbms2mqtt/pull/44).

## 1. Expanded product goal

The goal is NOT just BLE measurement: **jkbms2mqtt shall expose the fullest *verified* JK-BMS data and configuration model via serial/TCP/BLE, using a single MQTT and Home Assistant dashboard contract.** BLE via ESPHome should remain connected alongside **native JK master–slave RS485 communications and JK master CAN→Victron Cerbo** where validated. The bridge should support read-only monitoring, full settings readback, settings editing, and selected maintenance actions **with explicit independent authorization and verification**.

Important: concurrent *independent monitoring* (BLE, RS485, CAN) is not evidence that concurrent *writes* are safe; no protocol-level transactional locking exists across the JK mobile app, RS485 commands and ESPHome BLE. Conflicting writes must be serialized by our bridge, external writers warned against and detected via readback and configuration drift; **we cannot lock out the JK mobile app or vendor firmware**.

The existing ESPHome YAML prototypes remain **read-only until command path integration has safeguards, testing and separate opt-in flags**. Do not silently add exposed ESPHome write entities that bypass the Python bridge.

### Sources and confidence

- Source JK BLE implementation: https://github.com/syssi/esphome-jk-bms/blob/main/esp32-ble-v15-example.yaml (actual V15 template: `number`, `switch`, `select`, `text`, `button`, `sensor`, `binary_sensor`, `text_sensor`; command support varies by firmware).
- Source BLE decoder/command support: https://github.com/syssi/esphome-jk-bms/blob/main/components/jk_bms_ble/jk_bms_ble.cpp ; decodes **supported commands bitmap**, numerous settings and protocol selections. The library may log unsupported writes and attempt them; **our bridge MUST fail closed instead**.
- Source BLE protocol notes: https://github.com/syssi/esphome-jk-bms/blob/main/docs/protocol-design-ble.md
- Existing local dashboard metadata: `src/jkbms2mqtt/settings_meta.py`, `docs/bbc/SPEC_v1.3.md`, `src/jkbms2mqtt/frontend/setting-row.js`.
- Existing local write safety: `src/jkbms2mqtt/write_executor.py`, `write_ledger.py`, `protocol/jk_settings.py`; leverage their invariants, not an unrestricted new write API.

**Claim boundary:** these demonstrate *library support and exposed fields*, not verified capability on the user's actual six JK-PB HW V15A/FW15.41 devices. Determine actual supported commands, readbacks and side effects per firmware/hardware.

## 2. Functional requirement expansion

| ID | Priority | Requirement |
|---|---|---|
| M01 | Must | Discover **all supported BLE fields**, including diagnostics, per-cell voltages/resistances, warning/error flags, cumulative counters, temperatures, charge stage/timer, configuration and capability bitmap. |
| M02 | Must | Match BLE fields to existing canonical `entities.py`, `settings_meta.py` and MQTT suffixes; extend those schemas when BLE-only fields are discovered. Preserve existing entities and stable unique IDs. |
| M03 | Must | Display all valid supported fields in existing Battery Bank Compact **Bank / Overview / Capacity / Pack detail** structure; pack detail includes complete settings grouped in **one column**, original JK app names as secondary labels, and light/dark contrast. |
| M04 | Must | Display **current value, unit, source (BLE/Modbus), freshness, verified/unsupported status, pending requested value, write result and timestamp** per editable setting. |
| M05 | Must | BLE readback and BLE writes possible **while Cerbo CAN and JK master/slave native RS485 remain operational**, subject to hardware tests and no modification of the working native bus. |
| M06 | Must | Every BLE write goes through centralized authenticated **bridge command API**, not direct HA→ESPHome BMS write entity or unguarded MQTT `/set` forwarded to ESPHome. |
| M07 | Must | Tier-based authorization **OFF by default**, plus critical-action classification and read-before-write / write / read-after-write / audit lifecycle. |
| M08 | Must | Safe per-pack serial write queue; exactly one pending write per pack, with timeout and retry rules **that do not blindly resend non-idempotent operations**. |
| M09 | Must | Explicitly manage effective capability on each firmware: read-only, BLE-writable, serial-writable, unsafe/unsupported. Do not advertise a writeable control if command support cannot be established. |
| M10 | Must | Firmware/app/ESP source version and both transport readings can be compared; report configuration drift rather than overwrite source truth. |
| M11 | Must | Missing BLE-only fields on serial transport are shown as **unsupported/unknown**; no fabricated default/zero and no stale retained settings presented as current. |
| M12 | Must | Never expose BMS login/settings passwords via HA state, MQTT retained values, diagnostics or log files; secret entry and protected storage only when essential. |
| M13 | Must | High-risk commands (disable charge/discharge, emergency, shutdown, restart, factory reset, protocol/address change, calibration) remain **disabled by default**, with additional explicit privileged workflow or prohibited where safe control cannot be assured. |
| M14 | Must | Emergency/protective commands never treated as generic dashboard toggles. Existing physical battery protections remain authoritative. |
| M15 | Should | Snapshot/diff/export all pack settings with firmware and timestamps; optional reviewed multi-pack configuration apply, **sequentially**, per-pack preflight and independent rollback plan. |
| M16 | Should | Distinguish configuration requested vs actual observed vs applied/verified and version each change. |
| M17 | Must | Backward-compatible transport selection: serial/TCP/RS485 monitor + BLE management sidecar; BLE-only monitoring/management where supported, with source priority and no duplicate bank integration. |
| M18 | Should | Add battery logbook/events from BLE if support on FW15.41 is validated. |

## 3. Full BLE data and settings inventory (starting point)

The code agent MUST build a machine-readable `BLE_FIELD_MATRIX` covering **EVERY declared item** in the exact pinned syssi V15 configuration and components, not just the examples below. For each item: `ble_field`, BMS firmware capability, raw unit/scaling, read/write, write command ID, readback semantics, corresponding `RegisterDef` or `ReadOnlyEntity`, MQTT topic, HA entity, dashboard section, validation status, safety tier, tests.

### 3.1 Telemetry and diagnostics (read-only)

| Family | BLE fields / examples | Dashboard placement |
|---|---|---|
| Cells | all cell 1–16 voltage and internal/wire resistances, min/max index, avg/delta | Overview, Pack → Cells |
| Electrical | total V, I, DC energy/power (retain DC A and kWh usage conventions), SoC, SoH, remaining/full Ah | Bank / Overview / Pack |
| Temperature | MOS, temperature sensors 1–5, heating current/status | Pack diagnostics |
| State | charge/discharge/balancing/precharge/heating, dry contacts, charger plugged | Pack live state |
| Life | charging cycles, lifetime charged/discharged amount, total runtime, power-on count | Pack history / diagnostics |
| Charge FSM | `charge_status_id` 0/1/2, textual status, `charge_status_time_elapsed`, float transition | Pack settings and O12 diagnostics |
| Alerts | alarm bitmap, readable errors, balancing state, wire resistance warning bitmap | Pack alerts |
| Identity | model, device address, HW, SW, serial, manufacture date, protocol capability bitmask | Pack identity |
| Advanced | emergency/sleep/overcurrent recovery countdowns, detailed logbook where firmware supports | Pack diagnostics / event history |

Do not equate reported `power` to AC output; voltage/current on BMS side are DC. Existing user dashboard requirement remains: **for DC display current in A and energy in kWh; do not clutter pack overview with redundant DC W where already showing A**. Preserve separate AC W and AC A where relevant.

### 3.2 Settings and commands (capability-dependent)

| Class | BLE V15 example fields | Safety policy |
|---|---|---|
| Basic setting | balancing voltage and delta, capacity Ah, SoC100/0 voltage, RCV/RFV voltage, RCV/RFV times, balance max current | Normal settings gate + confirm/readback |
| Safety thresholds | cell OVP/OVPR, UVP/UVPR, charge/discharge current and overcurrent delays, temp cutoffs/recoveries, MOS protections, short-circuit delays | Protected `safety` tier + engineering approval + cross-field validation |
| Calibration | voltage calibration, current calibration | Critical; separately gated, not ordinary number controls |
| Operations | charge, discharge, balance, heat, smart sleep, float mode, emergency, precharge-related flags | Depending on impact, safety/critical tier; no unguarded toggles |
| Communication | UART/CAN protocol selection and enable masks, ports and bus/device address if BLE provides | Critical: can break Cerbo or native master; disabled by default, protected maintenance flow |
| Identity/security | Bluetooth name, device password, settings password, user data fields | Restrict, redact credentials; changing BLE identity can disconnect; no plain MQTT retained secrets |
| Presets | load configuration preset, multiplexed port | Critical, preflight diff, never generic unconfirmed button |
| Actions | retrieve settings/info/logbook, restart, shutdown, factory reset | Retrieval read-only; reboot/shutdown critical; factory reset **not offered in normal UI** and disabled unless separately designed under controlled maintenance |
| Advanced | emergency button trigger, dry contact alarm behavior, discharge OCP2, LCD, user choices | Capability gated per FW; safety classification individually |

**Do not assume all fields can be written on V15.41.** The V15 source's `supported_commands_bitmask_hex` is advisory capability evidence, not proof that a write succeeded. Required outcome is **actual read-after-write and validation**, including persistence when appropriate. For unknown commands disable.

## 4. Bridge/BLE write path and message contract

**Commands MUST originate at the Python bridge.** Proposed broker-isolated, authenticated topics:

```text
# Upstream BLE producer → bridge (state, capabilities, settings, acknowledgements)
jkbms2mqtt/ingest/ble/v2/<address>/telemetry
jkbms2mqtt/ingest/ble/v2/<address>/settings
jkbms2mqtt/ingest/ble/v2/<address>/capabilities
jkbms2mqtt/ingest/ble/v2/<address>/ack

# Bridge → authenticated ESPHome node (commands; never retained)
jkbms2mqtt/control/ble/v2/<address>/request

# Existing bridge-owned outward interface, unchanged:
BMS_<address>/<legacy field suffix>
BMS_<address>/control/<setting>/set  (only when tier enabled and supported)
BMS_<address>/error
homeassistant/.../config
```

This is a **proposed v2 protocol**. The previously committed `v1` parser and read-only ESPHome YAML are proofs of concept, NOT sufficient for write support; agent must implement, test, version/migrate and update docs consistently before deployment.

### 4.1 Request example

```json
{
  "schema_version": 2,
  "command_id": "uuid-unique-request",
  "address": 3,
  "operation": "set",
  "parameter": "cell_soc100_voltage",
  "value": 3.43,
  "expected_current": 3.449,
  "expected_configuration_revision": "settings-hash-before-read",
  "expires_at": "2026-12-15T20:00:00Z"
}
```

**Example only — not an instruction to change installed values.** Strongly typed fields, units and allowed ranges from unified metadata, not client strings. Use per-parameter native value encoding and BMS-supported command only. For MQTT, commands non-retained, QoS1 with idempotent command IDs. Only the intended ESP gateway for a pack subscribes; enforce per-pack authorization at broker ACL and app levels.

### 4.2 Ack and state machine

```text
REQUESTED
 → VALIDATED (authenticated, mode/write tier, supported command, expected current, ranges)
 → PRECHECKED (BMS link healthy, source fresh, allowed operating state, backup)
 → DISPATCHED → DEVICE_ACKED → VERIFIED (read-after-write matches)
                                      ↘ FAILED / TIMED_OUT / UNKNOWN_OUTCOME
```

A BLE component accepting a command **is NOT proof the BMS applied it**. **Do not publish the requested value as actual** until successful fresh readback; existing Modbus echo-on-write behavior must be assessed for unified semantics.

Response `ack`: `command_id`, address, actual command and channel, status, device reply where available, verified observed value and timestamp, error and verification source; NEVER include credentials. Every transition goes to an audit log. Add `source`, `method`, `actor`, `before`, `requested`, `observed_after` and firmware/hardware version.

On timeout after dispatch, **do not blindly retry** restart/shutdown/protocol changes/non-idempotent commands. Return UNKNOWN_OUTCOME; prompt operator to reconnect and inspect/read actual state. For idempotent settings, retry only after confirmed preconditions and fresh observed mismatch. On reboot/offline no stale UI success.

## 5. Multi-interface concurrency and Cerbo invariants

- BLE reading/setting target should coexist with JK master native RS485 and master CAN to Cerbo, but **must be verified** under ordinary charging, discharge and transition to float. BLE cannot guarantee electrical continuity by software alone; all BMS safety paths remain independent.
- Reads may be parallel if link and firmware permit. Writes must be serialized **per BMS** in our bridge, including requests from HA, CLI/API and existing Modbus MQTT controls; two controls for same physical BMS cannot issue simultaneous commands.
- No way to guarantee serialization with an external JK phone app or direct third-party BMS clients. Implement drift detection and compare-before-write; display external change detected.
- Avoid simultaneous write paths across both RS485 and BLE for same BMS. Pick **one write channel per pack** (e.g. `ble` or `modbus`) and reject an alternative while an operation is pending. BLE sidecar can be assigned as preferred write channel when RS485 primary is passive receive-only.
- Never change CAN protocol, UART communication settings, BMS address, charge/discharge MOSFET state, protection thresholds or emergency settings simply to test BLE. Such operations need explicit maintenance workflows and measured safety preconditions.
- Do not let ESP32 automatically 'repair' settings after reconnect. No hidden desired-state reconciliation for safety-critical fields. UI requested changes only.
- If readback differs after a successful operation, do **not** substitute the request as truth; surface discrepancy and hold further writes to the pack until reviewed.
- While changing linked thresholds, validate ordering/invariants (OVPR below OVP, UVP below UVPR, temperature recovery versus trip direction, RCV/SoC100/float relationships, max current consistency). Constraints vary by BMS firmware and must be unit-tested, not guessed.
- Settings snapshots: before any write, preserve all available current settings (raw and interpreted), BMS identity, source, timestamp, firmware. After change compare complete diff and expose side effects from firmware.

## 6. Dashboard implementation requirements

Keep current `Battery Bank Compact` tab structure and UI invariants from `docs/bbc/SPEC_v1.3.md`: English UI; bank/overview/capacity/pack detail; mobile friendly; theme contrast; **pack settings in a single column with human-readable heading and subtitled original BMS app label**.

Enhance Pack Detail with:
1. **Live diagnostics**: BLE stage/elapsed, raw per-cell voltage/resistance, errors and warning bits, firmware/capabilities, sensor source/freshness.
2. **All available settings** grouped by Basic, Charging, Balancing, Safety, Temperature, Communications, Operations, Advanced/Identity. Prefer existing `settings_meta.py` as canonical label registry; add verified new labels with evidence.
3. **Per-row source and writeability**: current confirmed value, BLE/Modbus provenance, last read time, disabled/unavailable reason, pending request and explicit changed-value confirmation.
4. **Read-only default**: controls do not appear/are disabled unless corresponding tier authorized and firmware capability+link verified. Separate normal, safety and critical gates; critical operations kept out of ordinary settings panel.
5. **Explicit compare and commit UX**: edit → diff → warnings (including Cerbo/CAN implications) → confirm → request → VERIFIED / FAILED / UNKNOWN; do not advertise success before readback.
6. **Settings exports/diffs** per BMS and optional reviewed multi-pack apply (sequential). Maintain evidence with version/time and original raw values.
7. **No credential leakage**: password-related fields rendered masked/never written to ordinary HA state topics or browser diagnostics. No sensitive BLE MAC/serial as security credential; avoid unnecessary public exposure.
8. Preserve existing HA Discovery IDs, history and readings when BLE is added; no second device tree.

## 7. Test plan — mandatory before enabling BLE writes

| Test ID | Evidence |
|---|---|
| W01 | Read ALL supported BLE fields and settings from HW V15A/FW V15.41; compare app/Modbus; comprehensive capability matrix, source/scale verified |
| W02 | ESPHome firmware compiles with real BLE write functionality on LOLIN D32; connection/heap/reconnect stable with Cerbo and RS485 simultaneously |
| W03 | Test safe reversible parameter on isolated/nonproduction BMS if available, then controlled maintenance window on live pack only after owner approves; read-before/write/read-after/persist and rollback |
| W04 | Wrong pack/address, unsupported firmware/command, bad ranges, stale sample, disconnected BLE, unauthorized tier -> zero device writes |
| W05 | Concurrent Modbus and BLE requests same pack -> exactly one permitted; external mobile-app drift detected without silent overwrite |
| W06 | Retained/replayed command rejected; duplicate command_id idempotent; broker/ESP reset does not replay a hazardous action |
| W07 | Confirm read-after-write; mismatched current, unexpected side effect, timeout -> failure/UNKNOWN, no success state, explicit alert |
| W08 | Power / charge / discharge / JK master native RS485 / Cerbo CVL/CCL/DCL telemetry continues unaffected under BLE reads and approved low-risk writes |
| W09 | BMS 0,2,3,4,5,6 identity; all settings map to one canonical HA entity each; no double energy counting |
| W10 | Dashboard complete per-pack settings and diagnostics, dark/light, 1-column setting fields, 100% BLE-only fields where supported |
| W11 | High-risk operations not in ordinary dashboard, disabled by default; password masked; access audit correctly recorded |
| W12 | Existing serial/TCP/passive tests and old topics/entity IDs identical with feature disabled; migration/rollback tested |

## 8. Required delivery for code agent

- `BLE_FIELD_MATRIX.md`: exhaustive table extracted from pinned syssi component and its V15 YAML, source evidence, read/write capability, command mapping, metadata, actual HW15A/FW15.41 validation state.
- Updated `PLAN.md` and `SPEC.md` referencing this document; old read-only constraints replaced with **default read-only + explicitly gated, verified BLE management**.
- `SOURCE_AND_WRITE_POLICY.md` if implementation requires detailed arbitration; ensure a single source of truth for approved operation.
- A validated **ESPHome command-handling mechanism**: ESPHome `number`/`switch` components are HA surfaces but are not automatically callable from arbitrary MQTT JSON. Agent must create an explicit, authenticated, allowlisted command dispatcher to those component methods, with code-level security review; or choose a tested bridge/ESPHome API with equivalent guardrails. Do not assume YAML `mqtt.publish_json` enables writes by itself.
- Python protocol/normalization, strict v2 contract, tests (including negative/safety tests), dashboard UI and release notes.
- No modifications to live hardware settings under this documentation request.

**Acceptance:** one maintainable stack where the operator can observe and, when explicitly enabled and safe, manage verified JK-BMS parameters through the existing UI while Cerbo and native RS485 continue their duties. Unsupported/critical actions must never be treated as ordinary editable settings.


## Transport-aware fields, credentialed command routing and six-link BLE topology

**Normative extension:** [TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md](TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md). Per-field availability/HA dashboard controls derive from selected serial/RS485, RTU/TCP, native passive or BLE primary/sidecar capability, real firmware support and sample freshness. Preserve the same output entities/history; unsupported/stale values must not silently become zero or current. Basic/safety write tiers remain independent; BLE management is a separately enabled, bridge-owned permission and command pathway, with private BMS password provisioning, per-pack serialization, freshness/expected-value checks, full read-after-write verification and audit. Passwords must never be MQTT retained states or HA entities. Comparison of six persistent BLE connections on one WROOM, rotating 1–2 links, and two ESP32s at 3+3 is required: measured heap and connection-cycle stress; no memory leak assumed without evidence. BLE coexistence with JK native RS485/Cerbo CAN must be confirmed on hardware.
