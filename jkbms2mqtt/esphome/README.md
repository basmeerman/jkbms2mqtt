# ESPHome BLE source for JK-PB: architecture and six-pack pilot

> **OWNER DECISIONS v3 (authoritative, 2026-12-15):** Read **[OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md)** first. Exactly ONE `serial` / `tcp` / `bluetooth` data source per bridge instance; **NO BLE sidecar or data blending**. Bluetooth must supply all supported BLE measurements/settings/controls, with independently gated basic/safety/critical writes; six **permanent** BLE links on ONE LOLIN D32 are the test target (no scheduled rotation). Serial/TCP must also add missing RS485 V1.1 fields. Any earlier conflicting architecture text below is **superseded**; retained as historical design exploration, not implementation instructions.


> **Coding-agent handoff:** [PLAN.md](PLAN.md) (phased development and tests) · [SPEC.md](SPEC.md) (functional/transport contract) · **[MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md)** (full BLE data, BMS setting readback, dashboard editing, gated writes, audit and safe coexistence with Cerbo and RS485). All are specifications; the BLE receiver and write executor are **not implemented**. Start with WP0 and do not merge PR #44 until acceptance criteria pass.

**Status: prototype on feature branch; NOT production-integrated.** The configuration in [jk-pb-v15-ble-ingest.yaml](jk-pb-v15-ble-ingest.yaml) is a ready-to-customize **read-only BLE→MQTT telemetry producer**. The jkbms2mqtt Python service **does not currently subscribe** to the new ingest namespace. This branch is **not** a working alternative transport until the receiver, tests and end-to-end commissioning are completed. Do not disable your working master/CAN and existing jkbms2mqtt monitoring on the basis of this branch.

## Goal

Offer serial RS485, RTU-over-TCP, passive master-bus listening, and Bluetooth/ESPHome as independent acquisition paths feeding **one** canonical normalization, catalog, history and MQTT/HA Discovery publisher.

```text
JK-BMS hardware
    | RS485/USB      | RS485/TCP        | BLE per pack
    v                v                  v
  Modbus         Modbus RTU        ESPHome / ESP32 (syssi)
    \                /                 |
     native RS485 passive listener      | MQTT ingest/v1 per pack
              \      /                 /
              jkbms2mqtt transport / source adapters
                                |
                 canonical normalized pack sample
                                |
              catalog + histories + bank aggregations
                                |
                   existing MQTT publisher ONLY
               BMS_0/... BMS_2/... ... Home Assistant
```

**Critical design principles:**
1. **No direct writes by ESPHome** to legacy `BMS_<n>/...` topics, `homeassistant/.../config`, or bank topics. The bridge remains the sole owner of existing entity IDs, MQTT state topics and HA Discovery.
2. Use input-only `jkbms2mqtt/ingest/ble/v1/<JK_BUS_ADDRESS>/state` with compact JSON, QoS0, **retain=false**, and dedicated ACLs. This does **not** create separate ESPHome entities in HA (`mqtt.discovery: false`, no `api:`). Keep ESPHome device-management separate from canonical pack entities.
3. **Current ESPHome examples are read-only by design**, not as a permanent product limitation. The expanded design supports complete BLE parameter readback and **explicitly gated BMS settings management** through the single bridge command channel, with authentication, capability checks, read-before/write/read-after and audit. Do NOT expose unguarded ESPHome `number`, `button`, `switch` or `select` actions directly in HA. The upstream BLE component itself necessarily exchanges protocol requests to retrieve status, so do not equate read-only mode with passive radio sniffing.
4. BLE acquisition must **not interfere with native JK master-to-slave RS485/CAN**. If BLE connection causes app disconnect, bus control should still be independently functional.
5. A single physical pack has a stable **logical address** (`0,2,3,4,5,6`) regardless of link MAC or ESPHome node name. Preserve the current `BMS_<address>` entity convention.
6. Only **one selected upstream** owns *core* live state for each pack at a time; when BLE is used as an **additional O12 diagnostics source** alongside existing Modbus, do **not** inject duplicate SoC/current/voltage samples into the bank-energy accumulator. Keep phase/time in an **auxiliary diagnostic channel** until source-priority rules exist.
7. For BLE disconnect use per-pack timeout (last genuine BLE sample, not the ESP uptime/heartbeat). The sample JSON emitted here is every 5 seconds **while the connection is on**; cached ESPHome sensor values could outlive BLE live refresh, so receiver **must** independently enforce freshness and device reachability; a later pilot should add a protocol-frame sample timestamp/counter or age metadata.
8. No support guarantee for 6 simultaneous BLE clients on a **single ESP32-WROOM-32E LOLIN D32**. The YAML is parametrized for **one BMS per ESP32** to validate V15.41 fields first. Six-pack deployment can use multiple devices/ESP32 nodes or later a measured, connection-scheduled multi-client firmware. A one-ESP pilot on BMS3, then move to BMS2/6, meets O12 diagnostic need without additional hardware.

## Six pack mapping

| Physical unit | JK bus address | BLE MAC secret to collect | Suggested ESPHome node |
|---|---:|---|---|
| Master | 0 | MAC of master | `jk-ble-0` |
| Slave | 2 | MAC of JK BMS 2 | `jk-ble-2` |
| Slave | 3 | MAC of JK BMS 3 | `jk-ble-3` |
| Slave | 4 | MAC of JK BMS 4 | `jk-ble-4` |
| Slave | 5 | MAC of JK BMS 5 | `jk-ble-5` |
| Slave | 6 | MAC of JK BMS 6 | `jk-ble-6` |

For each node, copy the YAML, set `device_name`, `friendly_name`, `bus_address` and `bms_mac`. Never publish one device's BLE measurements with another device's bus address. MAC addresses deliberately **not** committed; use a private local override or file excluded from source control.

## Setup with your LOLIN D32

1. Install ESPHome Device Builder. This example uses `esp32: board: lolin_d32` and `framework: type: esp-idf`. Confirm actual board and USB serial driver.
2. Copy the YAML locally; fill MQTT/Wi-Fi credentials in ESPHome `secrets.yaml`, and BMS BLE MAC in the local substitutions. Compile first; the external component is from `syssi/esphome-jk-bms` at `main`, **not version-pinned**. After validation, pin to a tested commit, record ESPHome version, and add compile tests in CI.
3. Flash a **single** node for BMS3. Shut the mobile JK app's live BLE connection to that BMS, otherwise concurrent BLE sessions may conflict.
4. Verify `charge_status` (0 Bulk, 1 Absorption, 2 Float), `charge_status_time_elapsed`, pack voltage/current and SOC as shown by the JK app. Compare firmware/hardware strings. Some V15 firmware variants may omit fields.
5. Subscribe with an MQTT client to `jkbms2mqtt/ingest/ble/v1/+/state`. Confirm `address=3`, non-retained JSON and a 5s cadence while online. The ESPHome system has **not** yet been added as a selectable input mode for the Python add-on.
6. For investigating the 13 Dec missed resets, repeat the pilot sequentially on BMS2 and BMS6 (comparison against reset-positive slave) or add independent BLE gateways for simultaneous recording. No JK settings changes required.

## Input JSON v1

Example (illustration only, NOT measured data):
```json
{
  "schema_version": 1,
  "source": "esphome-jk-pb-ble",
  "address": 3,
  "uptime_ms": 1020304,
  "total_voltage_v": 55.193,
  "total_current_a": 0.76,
  "soc_percentage": 95,
  "remaining_capacity_ah": 298.3,
  "cell_voltage_min_v": 3.444,
  "cell_voltage_max_v": 3.452,
  "charge_status_id": 1,
  "charge_status": "Absorption",
  "charge_status_elapsed_s": 2145,
  "firmware_version": "V15.41",
  "hardware_version": "V15A"
}
```

**Input contract (receiver implementation needed):** validate topic address = payload address, version = 1, nonnegative elapsed seconds, finite voltage/current/capacity numbers, SoC between 0 and 100, phase ID in 0..2, strictly configured MAC-to-address mapping where possible, and expiry (e.g. 15–30 s). Never trust incoming MQTT JSON to issue BMS writes. Reject duplicate/out-of-order and stale samples; never extrapolate from retained MQTT on reconnect. Include source provenance in catalog. If BLE is *secondary* diagnostics, only publish newly supported status/time topics and avoid counting measurements twice.

## Mapping to legacy MQTT

Existing output suffixes are defined in `src/jkbms2mqtt/entities.py` and published by `src/jkbms2mqtt/mqtt.py`, for example:

| Canonical field | Existing bridge output | BLE input |
|---|---|---|
| `total_voltage_v` | `BMS_3/Total_Voltage_V` | JSON `total_voltage_v` |
| `total_current_a` | `BMS_3/Total_Current_A` | JSON `total_current_a` |
| `soc_percentage` | `BMS_3/SOC_percentage` | JSON `soc_percentage` |
| `remaining_capacity_ah` | bridge-derived field topic | JSON `remaining_capacity_ah` |
| `charge_status` | **new bridge-owned diagnostic sensor** | JSON `charge_status` |
| `charge_status_elapsed_s` | **new bridge-owned diagnostic sensor** | JSON `charge_status_elapsed_s` |

The MQTT ingest format is **not** an alternate name for existing published topics. It is an upstream transport format to preserve one output contract.

## Remaining code work before release

- Add `Transport.ESP_BLE_MQTT` / `Topology.MQTT_INGEST` (or a small `input_mode` enum), schema and HA add-on option migrations.
- Add a consumer through the already-open aiomqtt session in `app.py`, with strict input validation, topic/address allowlist, timeouts, retain-message refusal, unique source selection and settings write gating.
- Normalize BLE observations into a model that the existing `Catalog`, bank/usage pipelines and MQTT publisher can consume. Existing `JkRealtime` has fields unavailable over BLE and BLE adds `charge_status`: introduce a sparse optional telemetry model instead of filling unknown attributes with zeros.
- Extend read-only entities for phase/timer with provenance and no duplicate HA entity registration. Expose status sensors as diagnostics without interfering with power/SOC bank aggregation.
- Unit tests: validation and routing, freshness/disconnect, master address 0, duplicate ownership, bad frames, missing fields, no write topics, matching legacy entity identity. Integration tests: ESP disconnect, BLE app conflict, HA/MQTT restart, multiple ESP gateways.
- Pin ESPHome external component commit and run on-hardware V15.41 pilot for true field/time semantics.

**Current implementation status:** ESPHome producer prototype & wire contract documented. **Receiver not implemented, no production-ready six-pack ingestion claim.**

## Experimental **six connections on one ESP32-WROOM-32E**

[jk-pb-v15-ble-six-experimental.yaml](jk-pb-v15-ble-six-experimental.yaml) declares all six addresses `0,2,3,4,5,6`, six explicit `ble_client` instances, `esp32_ble.max_connections: 6`, 10s per-client JK throttling, and six independent v1 input MQTT topics. Define the six confidential `bms_0_mac`, `bms_2_mac`, `bms_3_mac`, `bms_4_mac`, `bms_5_mac`, `bms_6_mac` secrets locally.

**This is an experimental resource-stress configuration, NOT a validated supported six-pack firmware.** Modern ESPHome BLE stack defaults to three connection slots, configurable up to nine; official documentation warns memory use increases sharply and generally recommends no more than five connections. The ESP32-WROOM-32E in your LOLIN D32 has no PSRAM by default. Compile, boot and observe free heap/reboots, BLE connection uptime, message throughput, Wi-Fi stability and watchdog logs **before** using six-client mode for time-sensitive O12 tests. Simultaneous per-BMS samples are not guaranteed and may be staggered.

Reference: https://esphome.io/components/esp32_ble/ and https://docs.espressif.com/projects/esp-idf/en/latest/esp32/api-guides/ble/ble-multiconnection-guide.html . **Preferred reliable path:** one BMS per ESP32, or two/three clients per ESP32 after validating those separately; for simultaneous six-pack diagnostic measurements, at least two gateways may be more stable. A Raspberry Pi Zero W can be an alternative BLE host but requires a separate collector implementation and its own stability tests.

## Expanded target: whole-BMS management, not only monitoring

The owner explicitly requires all additional BLE-only values and **readable/editable JK settings** to appear through **jkbms2mqtt's existing topics and Battery Bank Compact dashboard**, with the BLE path usable for settings management while JK master RS485 and CAN→Cerbo continue operating. Read **[MANAGEMENT_SPEC.md](MANAGEMENT_SPEC.md)** (normative requirements M01–M18). The existing ESPHome producers, MQTT v1 parser and initial tests are strictly **monitoring prototypes**; no BLE command receiver or safe write executor has yet been implemented. Agent must build a capability/field inventory, versioned v2 payloads, authenticated bridge→ESP commands, careful write/readback and logging, safety tiers and UI workflows before enabling device writes. This is a new feature scope, **not permission to change the owner's BMS settings now**.


## Transport-aware fields, credentialed command routing and six-link BLE topology

**Normative extension:** [TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md](TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md). Per-field availability/HA dashboard controls derive from selected serial/RS485, RTU/TCP, native passive or BLE primary/sidecar capability, real firmware support and sample freshness. Preserve the same output entities/history; unsupported/stale values must not silently become zero or current. Basic/safety write tiers remain independent; BLE management is a separately enabled, bridge-owned permission and command pathway, with private BMS password provisioning, per-pack serialization, freshness/expected-value checks, full read-after-write verification and audit. Passwords must never be MQTT retained states or HA entities. Comparison of six persistent BLE connections on one WROOM, rotating 1–2 links, and two ESP32s at 3+3 is required: measured heap and connection-cycle stress; no memory leak assumed without evidence. BLE coexistence with JK native RS485/Cerbo CAN must be confirmed on hardware.
