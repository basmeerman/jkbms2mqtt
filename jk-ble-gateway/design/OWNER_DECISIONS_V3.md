# DECISIONS v3 — single selected bridge protocol, full field coverage, permanent BLE links

**Date:** 2026-12-15. **Owner-approved requirements.** Applies to PR #44 / `feature/esphome-ble-ingest`. No code change to production settings or physical BMS is authorized by this specification.

## D1 — exactly one protocol/source mode per running bridge instance

Select **exactly one** bridge protocol in configuration:

- `serial` — Modbus RS485/USB (either active polling or native passive listener, subject to physical topology).
- `tcp` — RTU-over-TCP gateway for RS485 (active/passive where hardware permits).
- `bluetooth` — BLE via ESPHome ESP32→MQTT ingress, handling **all** supported BLE data, BMS setting readback and authorized setting writes.

`serial`, `tcp`, `bluetooth` are owner-facing protocol choices; implement mappings/migrations for current `usb_serial`/`tcp_gateway` and `active_polling`/`passive_listening` without silently breaking configs.

**Hard rule:** NO BLE sidecar, no RS485+BLE blend, no primary/secondary per-field fusion and no duplicate bank samples in a single bridge instance. If Bluetooth is selected, all BMS values/settings/controls come exclusively from BLE. If Serial/TCP is selected, all values/settings/controls come exclusively from its RS485 stack. Victron Cerbo independently continues to receive native JK-CAN (hardware operation): this is **not** a second `jkbms2mqtt` source.

One selected mode may still consume **six distinct BMSs**, addresses `0,2,3,4,5,6`, over the same protocol. Preserve durable `Catalog.pack_id` and original `BMS_<address>/...` MQTT/HA discovery IDs across protocol changes.

## D2 — capability-based entities and dashboards, not fixed transport intersections

- One canonical **field catalog** (measurements, statuses, configuration, commands) with metadata `source availability`, `source read support`, `writeability`, `risk tier`, `unit`, `HA entity type`, `dashboard section`, `BMS app label`.
- **Bluetooth selected:** publish **all actually supported and validated BLE fields**, including *BLE-only* and BLE-readable settings. Do not restrict the BLE implementation to the RS485 intersection.
- **Serial/TCP selected:** expose **all spec-backed and hardware-validated RS485 fields**, including additional documented fields absent from the current bridge decoder. Do not silently drop fields merely because BLE uses different names.
- Preserve legacy suffixes/entity unique IDs. Additional fields get new bridge-owned MQTT topics under existing `BMS_<address>/...` namespace and stable HA Discovery under the same logical BMS device. No ESPHome-originated HA discovery, no direct `BMS_n/...` publishing by ESPHome.
- On protocol switch, unsupported fields become `unavailable`/not newly discovered as appropriate, never fake `0`; don't delete existing entity or Recorder history solely because transport changed. For intermittently disconnected BMS mark stale/unavailable. New capabilities should appear after verified firmware detection, not fabricated.
- **Settings readback is a first-class part of *each* protocol**; emit readable settings as read-only state entities even when writes are disabled. Original JK app names as secondary subtitles, labels/units from `settings_meta.py`.
- No retaining passwords, credentials or sensitive fields in standard state/attributes/historical MQTT/HA.

## D3 — priority dashboard fields (all six packs)

The existing Battery Bank Compact **Bank**, **Overview**, **Capacity** and **Pack Detail** architecture stays. Rework **Pack Detail**, with optional compact bank comparison, to make these first class:

| Display | Canonical field | Input | History requirement |
|---|---|---|---|
| Balancer status (state + details) | `balancer_status` (plus flags/bitmask if supported) | BLE rich status, RS485 supported flags/current | Record transitions |
| Charge status | `charge_status`, `charge_status_id` | BLE FSM (not asserted on RS485 if absent) | Record every phase transition |
| Charge Status Time Elapsed | `charge_status_elapsed_s` | BLE FW V15.41 if available, verify unit | Record near charge end at >= one update per BLE fresh sample |
| Cell RCV target | `cell_request_charge_voltage` | BLE/RS485 corresponding setting | Show current **readback** and config-change audit |
| Cell RFV target | `cell_request_float_voltage` | BLE/RS485 corresponding setting | Likewise |
| SoC100 voltage | `cell_soc100_voltage` | BLE/RS485 corresponding setting | Likewise |
| RCV Time (absorption) | `cell_request_charge_voltage_time` / `rcv_time` | BLE; RS485 V1.1 `RCVTime` info block | Likewise; verify scaling (0.1h) |
| RFV Time | `cell_request_float_voltage_time` / `rfv_time` | BLE; RS485 V1.1 `RFVTime` info block | Likewise |
| SoC, remaining Ah, pack V, min/max cells, current | Existing normalized metrics | Chosen transport | Existing history, no duplicate integrations |

Display **setpoint**, **time elapsed**, and **actual charging phase** as different kinds of data. Do not confuse RCV Time configured duration with Charge Status Time Elapsed measured timer. For RS485, omit/mark unavail if actual FSM phase is unverified. Dashboard retains English labels, original JK app names as smaller second line, settings in **one column**, dark/light contrast and compact bank overview. Add an O12 diagnostic history visualization: aligned six-pack charge phase timeline + elapsed time + SoC/remaining Ah + voltage and min/max cell V, with synchronized timestamps and exact source provenance. Recorder stores numeric time-series and text state changes. External configuration change audit separately persists before/after state.

## D4 — write tiers preserved and extended per protocol

- **basic** and **safety** gates remain independent as currently in bridge. Additional settings discovered via BLE or RS485 must each have a **reviewed tier**, including **critical** where required; `critical` default off and high-risk maintenance operations may remain deliberately unsupported. Do not classify unknown fields as basic.
- Bluetooth **may write settings** when the bridge is set to bluetooth, the per-tier permission is enabled, credentials provided securely if firmware requires, BLE capability verified for the exact BMS/FW, and per-pack fresh readback successful.
- No separate automatic 'BLE management' mode: bluetooth is the sole selected protocol, with normal **tiered write authorization** and an optional independent backend enable flag as defense-in-depth; transport selection *does not* imply write authorization.
- Serial/TCP writes continue through existing Modbus pipeline under basic/safety gates. Extend supported RS485 fields and settings only with verified read/write/register addressing and rollback.
- BLE ESP32 is a **protocol translator**. Bridge owns `/set` authority, type/range/cross-field safety checks, per-pack serialization, operation ID, read-before-write, command/ack, read-after-write verification, audit, timeout and 'unknown outcome'. ESPHome publishes no HA commands/controls directly.
- Dangerous operations (charger/discharger switching, MOSFET emergency, calibration, communication/CAN/RS485 protocols, BMS address, shutdown/restart/factory reset, passwords) **must not** be exposed as ordinary basic toggles. Either critical maintenance flow with independent explicit authorization and procedures or disabled entirely until tested.
- Credential provisioning remains protected bridge→gateway, never retained or emitted as HA state; see [CONTRACT_V2.md](../CONTRACT_V2.md) §4.
- BLE write changes must not interrupt CAN or native JK-master RS485 communication to Cerbo, verified with on-hardware tests. Never claim these guarantees from source code alone.

## D5 — permanent BLE links

Every pack keeps a **permanent** BLE link with bounded backoff on unexpected loss; no planned disconnects while the
gateway has a free link. The target hardware is the Waveshare ESP32-S3-ETH.

**Outcome (2026-12-18):** the ESP32-S3 radio keeps five streaming links stable and refuses the sixth
([ESP_MEMORY_BUDGET_S3.md](ESP_MEMORY_BUDGET_S3.md)). A bank of six therefore uses two gateways with three packs each;
one gateway with six packs configured rotates ([GATEWAY_SETUP.md](../GATEWAY_SETUP.md) §6b).

## D6 — extra RS485 fields MUST be supported on serial and TCP, not just compared

**Source:** `jkbms2mqtt/docs/FIELD_MATRIX.md` and `docs/specifications/BMS.RS485.Modbus.V1.1.pdf`. These fields already have named locations in RS485 V1.1 or V1.0, though some were not decoded in current `jk_modbus.py`. Agent must add **actual decoder + metadata + publishing + dashboard tests**, but only mark verified after on-hardware capture. Do not mistake PDF register location for proven firmware support or verified modbus offset.

| Category | JK RS485 spec field(s) | Why implement / QA |
|---|---|---|
| Charging durations | `RCVTime / RFVTime`, info `0x1400` byte `0x0104` (0.1h) | **Top priority**: current RCV/RFV time settings for all BMSs; verify read address/scale |
| Battery identity/metadata | `PWROnTimes`, `ODDRunTime`, info `0x1400` bytes `0x0024`/`0x0020` | Counters, identity |
| Communications | `UART1MPRTOLNbr / CANMPRTOLNbr`, `UART2MPRTOLNbr / UART2MPRTOLEnable`, `CANMPTLVer`, info V1.1 bytes `0x00B2`, `0x00D4`, `0x0106` | Read-only first; critical to Cerbo native CAN, prohibit routine edits |
| Dry contacts/alarms | `LCDBuzzerTrigger / DRY1Trigger`, `DRY2Trigger`, trigger/release values V1.1 info `0x00E4–0x00FC` | New device-state/diagnostic/settings fields |
| Runtime protection counters | `TimeDcOCPR`, `TimeDcSCPR`, `TimeCOCPR`, `TimeCSCPR`, `TimeUVPR`, `TimeOVPR`, `TimeEmergency`, RT bytes `0x00C4–0x00D4` | Recovery/emergency countdowns; verify scaling |
| Sleep/runtime | `TimeEnterSleep`, `SysRunTicks`, `RTCTicks`, `TIMSmartSleep` | Show diagnostics where useful, no fake BLE-only distinction |
| Cell/cable health | `CellWireResSta`, `UserAlarm`, `UserAlarm2`, `MaxVolCellNbr / MinVolCellNbr` | Expose warnings/status and cell indices |
| Aux hardware status | `RVD / ChargerPlugged`, `PCLModuleSta / RVD`, `TempSensorAbsent / Heating` | Normalize richer binary status |
| Energy/measurement calibrations | `BatVolCorrect`, `VolChargCur`, `VolDischargCur`, `BatDisCurCorrect` (V1.1 variants) | Read-only diagnostic until verification; critical calibration editing |
| System/config | `TIMProdischarge`, `TIMSmartSleep`, packed bits `0x0114`, `DataStoredPeriod` | Settings readback, proper risk tiers; beware firmware-specific address deviations |

**Not promised for RS485:** `charge_status`, `charge_status_elapsed_s` in JK BLE FSM. In prior full hardware sweep BLE app displayed Abs/320s while no corresponding Modbus register was identified. Do **not** invent their RS485 values. Existing RS485 spec does contain some related recovery timers, which are NOT the charge-stage elapsed timer.

**Implementation/test specifics:** read info block beyond current `INFO_BLOCK_WORDS=0x50` where necessary using bounded chunked requests, not a single >125-word Modbus read; `RCVTime` spec byte 0x104 is register `0x1482` under byte-offset convention, but current hardware has known deviations for other settings. Carefully validate raw bytes/read values vs JK app. Consider the `0x1400` info block as packed fields; avoid assuming all settings are ordinary `0x1000` 32-bit words. Update `jk_modbus.py`, `jk_settings.py`, `bms_runner.py`, `passive_listener.py` where source supports readback, `entities.py`, `mqtt.py`, `settings_meta.py`, HA dashboards, fixtures and tests. Passive native RS485 may not carry info frames, so **availability depends on actual frames**; no active reads on a passively observed bus.

## D7 — implementation work packages / acceptance

**WP1: Protocol/migration:** one exclusive source setting serial/tcp/bluetooth, map old config, no sidecar or mixed data. Tests for all three and stable HA IDs.

**WP2: Expanded RS485:** implement and verify D6 list in serial/TCP decoder, relevant settings readbacks and extra live data, static info chunking, field availability and risk tier. Unit fixture tests + on-hardware V15.41 evidence.

**WP3: BLE ingress:** persistent BLE connections on the ESP32-S3 gateway(s), fresh-frame provenance, all BLE fields and settings, reconnection bounded, no duplicate bank counts. Firmware compile/hardware metrics.

**WP4: BLE management:** central safe tiered write pipeline and secure credential flow; all commands bridge-owned, no direct ESPHome HA controls, ack/readback/audit.

**WP5: Dashboards/Recorder:** prioritize balancer state, charge status, elapsed phase time, RCV/RFV/SoC100/RCV Time/RFV Time; complete settings per selected protocol; historical stage timeline and user-facing stale/support states. Do not regress tabs or themes.

**WP6: Verification:** E2E automated tests, 24h/7d six-link soak, CAN/RS485 unaffected, security negative tests and rollback. PR remains draft until evidenced.

**Acceptance:** one mutually exclusive bridge protocol at a time; all supported fields and permitted controls of that protocol; a permanent connection to each of the six packs; improved serial/TCP RS485 register coverage; stable HA entities/history; unchanged Victron native control.

## Owner decisions 2026-12-17

Appended; recorded on branch `ble/wp5-dashboard`.

1. **Tiers of the 16 BLE-only settings — approved as proposed.** basic: RCV time, RFV time, Re-Bulk SoC, charging float mode, display always on, smart sleep delay. safety: heating, heating start/stop temperature, disable temperature sensors, discharge precharge time, discharge UTP / UTPR, discharge OCP II / III, DRY contact alarm intermittent. Read-only (never written, command denied): communication protocols, multiplexed port mode, emergency, GPS locks.
2. **Supported-commands bitmask stays a hard gate.** A write whose command the BMS does not list is refused; the setting shows read-only with the reason "Not supported by this BMS".
3. **JK02_24S layout stays read-only** (no write table ported); documented, not changed.
4. **Write audit is not persisted in the store** (MQTT `write_audit` / `write_result` + log only).
5. **Protocol switch:** BLE-only retained states are *not* cleared from the broker. With `install_dashboard` on, the Battery Bank dashboard is regenerated for the active protocol's capabilities: fields the protocol does not read are not shown (never as 0).
6. **Lost pending write:** a BLE write pending when an MQTT broker reconnect or a bridge restart ends its session finishes with an explicit `UNKNOWN_OUTCOME` (published like any outcome, audit entry, write lock until a fresh settings read) — never silently dropped.
