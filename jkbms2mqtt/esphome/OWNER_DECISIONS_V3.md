# DECISIONS v3 — single selected bridge protocol, full field coverage, one six-link LOLIN D32

**Date:** 2026-12-15. **Owner-approved requirements.** Applies to PR #44 / `feature/esphome-ble-ingest`. This document **supersedes any earlier references to BLE sidecars, source blending, rotating links as a selected deployment, or BLE-only diagnostic overlays** in `README.md`, `PLAN.md`, `SPEC.md`, `MANAGEMENT_SPEC.md` and `TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md`. These earlier documents remain useful for security, field mapping and benchmark details only where consistent with this decision. No code change to production settings or physical BMS is authorized by this specification.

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
- Credential provisioning remains protected bridge→gateway, never retained or emitted as HA state; see `TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md` §3 as reference **without reintroducing sidecars**.
- BLE write changes must not interrupt CAN or native JK-master RS485 communication to Cerbo, verified with on-hardware tests. Never claim these guarantees from source code alone.

## D5 — one LOLIN D32, six **permanent** BLE links: selected experiment

**Owner selected:** attempt **all six simultaneously connected to one ESP32-WROOM-32E LOLIN D32**, not alternating between devices. The committed `jk-pb-v15-ble-six-experimental.yaml` is the candidate, using `esp32_ble.max_connections: 6`. BLE connections `0,2,3,4,5,6` must stay connected persistently and independently, with bounded backoff on *unexpected* loss. **Do not implement periodic planned disconnect/reconnect/round-robin in the target design.**

ESPHome documentation indicates `max_connections` supports **1–9 slots**, default three, and recommends no more than five due to memory/stack use; six on a no-PSRAM ESP32-WROOM is an **experimental load test** with no validated reliability guarantee. See https://esphome.io/components/esp32_ble/ and https://esphome.io/components/ble_client/ .

**Validation plan:**
1. Pin exact ESPHome + syssi component commits; compile firmware for LOLIN D32 and inspect flash/RAM; compare single and six-client build.
2. Connect 1→3→6 BMS progressively on **same device**; verify identity, `JK02_32S` protocol, simultaneous BLE services, one independent source stream per BMS and fresh frame timing.
3. Log `heap_free`, `minimum_free_heap`, `largest_free_block`, connection_count, per-BMS link-up, BLE reconnect count, Wi-Fi RSSI, MQTT missed events, watchdog/OOM resets, 24-hour then ≥7-day continuous run with Cerbo and master RS485 unchanged.
4. Trigger no artificial repeated reconnection: natural loss/recovery only, bounded backoff. Show stability and *no progressive memory loss over real-world operation*, including recovery. A leak is a risk to test, not a confirmed behavior.
5. For O12, log all six phase/timer streams with timestamps and compare transitions within seconds. If six cannot remain stable, **report blocker**, evidence and recommendations; do not silently switch to rotating topology or require extra gateway hardware without user decision.
6. Write-load tests only after read-only persistent six-link validation; ensure setting reads/commands do not drop neighboring links or disrupt CAN/RS485.
7. Rollback: disable BLE source, restart bridge on old serial/TCP mode with original MQTT entities and saved catalog; do not alter BMS settings.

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

**WP3: BLE ingress:** one LOLIN D32 six persistent BLE connections, fresh-frame provenance, all BLE fields and settings, reconnection bounded, no duplicate bank counts. Firmware compile/hardware metrics.

**WP4: BLE management:** central safe tiered write pipeline and secure credential flow; all commands bridge-owned, no direct ESPHome HA controls, ack/readback/audit.

**WP5: Dashboards/Recorder:** prioritize balancer state, charge status, elapsed phase time, RCV/RFV/SoC100/RCV Time/RFV Time; complete settings per selected protocol; historical stage timeline and user-facing stale/support states. Do not regress tabs or themes.

**WP6: Verification:** E2E automated tests, 24h/7d six-link soak, CAN/RS485 unaffected, security negative tests and rollback. PR remains draft until evidenced.

**Acceptance:** one mutually exclusive bridge protocol at a time; all supported fields and permitted controls of that protocol; six permanent connections on one WROOM as test target; improved serial/TCP RS485 register coverage; stable HA entities/history; unchanged Victron native control.

## Owner decisions 2026-12-17

Appended; recorded on branch `ble/wp5-dashboard`. Implementation status: [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) "Update 2026-12-17".

1. **Tiers of the 16 BLE-only settings — approved as proposed.** basic: RCV time, RFV time, Re-Bulk SoC, charging float mode, display always on, smart sleep delay. safety: heating, heating start/stop temperature, disable temperature sensors, discharge precharge time, discharge UTP / UTPR, discharge OCP II / III, DRY contact alarm intermittent. Read-only (never written, command denied): communication protocols, multiplexed port mode, emergency, GPS locks.
2. **Supported-commands bitmask stays a hard gate.** A write whose command the BMS does not list is refused; the setting shows read-only with the reason "Not supported by this BMS".
3. **JK02_24S layout stays read-only** (no write table ported); documented, not changed.
4. **Write audit is not persisted in the store** (MQTT `write_audit` / `write_result` + log only).
5. **Protocol switch:** BLE-only retained states are *not* cleared from the broker. With `install_dashboard` on, the Battery Bank dashboard is regenerated for the active protocol's capabilities: fields the protocol does not read are not shown (never as 0).
6. **Lost pending write:** a BLE write pending when an MQTT broker reconnect or a bridge restart ends its session finishes with an explicit `UNKNOWN_OUTCOME` (published like any outcome, audit entry, write lock until a fresh settings read) — never silently dropped.
