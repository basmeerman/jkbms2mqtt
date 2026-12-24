# Feature: passive listening on the JK BMS master bus

| Item | Value |
| --- | --- |
| Document | `PASSIVE_LISTENING_DESIGN.md` |
| Status | Implemented in 2.6.0; kept as design background. The add-on manual, [Passive listening](../../DOCS.md#passive-listening), describes current behaviour. Decisions of 30 November 2026 are incorporated in §5, §8 and §9. |
| Date | 29 November 2026 |
| Project | [basmeerman/jkbms2mqtt](https://github.com/basmeerman/jkbms2mqtt) |
| Baseline examined | Version 2.5.2, commit `ee86265232ecf354a1a5c85664fd24fbc0f858b0` |
| Target installation | Six JK-PB battery packs; bus addresses `0,2,3,4,5,6` |
| Control architecture | JK master → native CAN → Cerbo GX → Victron |

> **Changed since this design:** `connection.transport` is now `connection.protocol` (3.3); `dashboard_cells`,
> `bank_completeness`, `dashboard.yaml` and the template package were removed (3.2); bank figures come from the
> add-on itself (3.0); a forgotten pack stays in the pack catalog; each pack has one freshness time for live data
> and settings; the frame error counters are not published; the migration script is
> `scripts/migrate_bms_address.py`.

## 1. Goal and principles

Add an operating mode `passive_listening` to jkbms2mqtt. In this mode the software only receives the existing traffic between the JK master and its slaves. It translates that traffic to the existing MQTT and Home Assistant entities, without sending any commands to the BMS bus itself.

The JK master remains responsible for polling the other packs and for the native CAN communication with the Cerbo. Monitoring through jkbms2mqtt, MQTT and Home Assistant must not become a precondition for this control system to work.

The change must keep the existing monitoring usable after the address change of the original physical pack 1 to master address 0. In Home Assistant the packs are named after their bus address: BMS 0, 2, 3, 4, 5 and 6 (§5). The original pack 1 is migrated once to BMS 0, keeping its history (§5.1).

Development starts with local reception and replay tests. The production code is changed only once the traffic actually received, the pack identification and the field coverage are known.

### 1.1 Established context

- The installation contains six 16S packs with a nominal cell capacity of 314 Ah.
- The original physical pack 1 has the master role and now has bus address 0.
- The other packs have addresses 2, 3, 4, 5 and 6.
- The JK master supplies the battery data and limits to the Cerbo over CAN.
- The gateway endpoint used earlier is `192.168.1.100:502`. Whether this gateway passes on the native master/slave traffic unsolicited and transparently still has to be established with a reception test.
- The project documentation examined describes a JK_PB2A16S20P with hardware 15A and firmware 15.41. That does not prove that all six packs have the same version or that every firmware variant uses the same protocol.

### 1.2 Outside the first implementation

This proposal does not include any change to BMS protection values, charge or discharge limits, cell calibration, ESS settings or CAN control. Nor does it include automatic master takeover, active retrieval of missing data or new control from Home Assistant.

The existing active mode remains available for installations in which jkbms2mqtt itself is the permitted polling master. Passive mode gets a separate receive path.

## 2. Research and usable examples

The projects below were assessed from the references in the project's own documentation, supplemented with a protocol analysis. The distinction between active polling and truly passive reception determines which parts are usable.

| Project | Relevant finding | Use in this design |
| --- | --- | --- |
| [phinix-org/Multiple-JK-BMS-by-Modbus-RS485][phinix] | The integration requests data actively; the documentation also contains captures of native master/slave traffic on UART2. | Reference for the cycle of master data, slave requests and replies. |
| [ciciban/jkbms-PB2A16S20P][ciciban] | Uses active Modbus FC03 reads and documents fields and register meanings. | Reference for scale factors and field meanings; do not adopt a passive transport. |
| [syssi/esphome-jk-bms][syssi-pb] | The PB Modbus example uses active polling. The repository also contains other JK protocols. | Compare relevant PB fields only; the older `4E57` parser is no substitute for a PB master bus decoder. |
| [jean-luc1203/jkbms-rs485-addon][jeanluc] | Supports native broadcast reception and a TCP gateway, with `bms_broadcasting` among others. | The most comparable usage model for listening to existing bus traffic. |
| [basmeerman/jkbms-rs485-addon-dashboards][old-dashboard] | Contains the earlier dashboard and master/broadcast design. | Reference for presentation and migration; re-examine the meaning of `BMS_master`. |
| [mr-manuel/venus-os_dbus-serialbattery][protocol-study] | Describes native JK-PB traffic, including requests, payloads and additional acknowledgements. | Additional reference for framing and pack attribution; do not adopt the active driver as a passive control system. |

### 2.1 A sniffer can still send

The sniffer implementation examined around [syssi pull request 464][syssi-pr] and the [txubelaxu fork][sniffer-code] also contains transmit behaviour, for example for missing information or master functionality. The name "sniffer" is therefore insufficient proof that software only listens.

For this feature, zero outgoing BMS traffic is a fixed property of the mode. The software must not fetch missing data, not even incidentally or after a silent period.

### 2.2 Master pack and battery bank are different data sources

`BMS_master` in itself is an indication of a role or address. It is no proof that all fields contain bank totals. Native traffic can contain the own pack data of master 0, followed by traffic for the slaves. The aggregation that the JK master sends to CAN does not have to appear on RS485 in the same form. [Sources: phinix][phinix] and [protocol analysis][protocol-study].

The data model therefore distinguishes:

1. **Physical master pack:** BMS 0 (the original pack 1), with bus address 0.
2. **Physical slave packs:** BMS 2 to BMS 6.
3. **Derived bank data:** calculated by the software from the individual packs.
4. **Bank data actually received:** use only if the capture demonstrates that a field is a bank value.

A received master pack value must never be silently published as a bank value.

## 3. Desired architecture

```mermaid
flowchart TD
    M["JK master 0 — physical pack 1"]
    S["JK slaves 2 to 6"]
    B["Existing RS485 bus"]
    C["Cerbo and Victron control"]
    G["Transparent TCP gateway"]
    J["jkbms2mqtt — passive reception"]
    H["MQTT and Home Assistant"]

    M <-->|"Master traffic"| B
    S <-->|"Replies"| B
    M -->|"CAN: bank data and limits"| C
    B -->|"Listen in on existing traffic"| G
    G -->|"Received bytes"| J
    J -->|"Pack data and diagnostics"| H
```

| Component | Responsibility |
| --- | --- |
| JK master 0 | Native master/slave communication and CAN reporting to the Cerbo. |
| JK slaves | Own pack protection and replies according to the native protocol. |
| Gateway | Make received bus bytes available transparently, without polling or a serial heartbeat of its own. |
| jkbms2mqtt | Receive, validate, attribute, normalise and publish. |
| Home Assistant | Display, history, derived monitoring and notifications. |

Stopping or restarting jkbms2mqtt must not interrupt the native JK/Cerbo control. The actual electrical properties of the gateway must be checked separately during the test; a software receive mode does not automatically prove that the connected hardware leaves the bus undisturbed.

## 4. Operating modes and the ban on transmitting

| Item | `active_polling` | `passive_listening` |
| --- | --- | --- |
| Collecting data | Request registers itself. | Receive existing native traffic. |
| Polling loop | Existing active operation. | Do not start. |
| BMS writes | According to existing write permissions. | Always refused. |
| Missing fields | Request actively where supported. | Show as unknown or missing. |
| Silent bus | Active connection logic according to the existing mode. | Show a diagnosis; send no request. |
| Reconnection | Existing behaviour. | Restore reception, without a BMS probe. |

Version 2.5.2, the version examined, does not yet support the proposed passive mode; the current address validation must also be extended for address 0. See [configuration schema][own-config] and [configuration code][own-config-code].

### 4.1 Mandatory properties

- No scans, start queries, firmware queries, readbacks, retries of BMS requests, calibration commands or writes.
- No automatic transition to an active mode on silence or incomplete data.
- No master takeover.
- The existing active polling loop and `WriteExecutor` get no access to the bus in this mode.
- An MQTT command that arrives anyway is explicitly rejected.
- A configuration with `passive_listening` and write permissions enabled is invalid and gets a clear error message.
- There will be no separate `allow_transmit` option that can change the meaning of passive listening.

TCP connecting, reconnecting and normal TCP acknowledgements are allowed. The requirement concerns **zero outgoing BMS application bytes towards the serial bus**. MQTT publications are part of monitoring and remain allowed.

Port 502 does not prove that a gateway forwards RS485 traffic unsolicited. A gateway that only returns replies to Modbus TCP requests it has received itself does not qualify without a suitable transparent operating mode.

## 5. Pack identity is the bus address

**Decision of 30 November 2026:** the pack identity is the bus address. There will be no separate mapping between address and pack number; the previously proposed `bms_identity_map` is dropped.

A pack at bus address `x` gets:

| Item | Pattern | Example address 0 |
| --- | --- | --- |
| Device name | `<bms_name_prefix> x` | `BMS 0` |
| Home Assistant entity | `<domain>.bms_x_<object_id>` | `sensor.bms_0_total_voltage` |
| MQTT topic | `BMS_x/<field>` | `BMS_0/Total_Voltage_V` |
| Device identifier | `BMS_x_device` | `BMS_0_device` |
| Entity unique ID | `BMS_x_device_<object_id>` | `BMS_0_device_total_voltage` |

This is the existing pattern of version 2.5.2; only address 0 is newly allowed. Name and address thus match the JK app and the JK master.

| Bus address | Device | Role | Physical pack |
| --- | --- | --- | --- |
| 0 | BMS 0 | Master | The original BMS 1 |
| 2 | BMS 2 | Slave | Unchanged |
| 3 | BMS 3 | Slave | Unchanged |
| 4 | BMS 4 | Slave | Unchanged |
| 5 | BMS 5 | Slave | Unchanged |
| 6 | BMS 6 | Slave | Unchanged |

Consequence: with a future address change a pack gets a new identity. That is a deliberate choice for simplicity; such a change again requires a one-time migration as in §5.1. The master role is a diagnostic attribute, not part of the name.

### 5.1 One-time migration BMS 1 → BMS 0

Only the original pack 1 changes identity. A one-time script `scripts/migrate_bms_1_to_0.py`, set up like the existing `scripts/rename_entities.py`, keeps the history.

Proposed order:

1. **Inventory.** Record a dump of the entity registry (device `BMS_1_device`). In a dry run the script shows `bms_1_<id>` → `bms_0_<id>` per entity and stops at every target ID that already exists. Entity IDs come from the dump, not from logs or derived slug rules.
2. Keep the **add-on stopped** during the migration.
3. **Rename in the registry.** Every `bms_1_*` entity gets the entity ID `bms_0_*`. On a rename, Home Assistant carries over the recorder history and long-term statistics.
4. **Remove old discovery.** Publish empty retained config messages for `BMS_1`, so that the old registry entries disappear. The recorder data stays under `bms_0_*`.
5. **Start the add-on** with address 0. The new entities (unique ID `BMS_0_device_*`) get the freed IDs `bms_0_*` and connect to the existing history.
6. **Only then** assign an area to `BMS 0`. Otherwise a newly created entity in a device with an area gets an area prefix in its ID (#29).

**To verify before use:** that history and statistics really connect after steps 3–5. Test with one entity first and check the result in the history graph.

Hand-made dashboard cards and automations with `bms_1` must be adjusted; the script lists the references it finds but does not change them. The automatically generated dashboard follows by itself.

Packs 2–6 need no migration.

### 5.2 Automatic detection of packs (`bms_ids: auto`)

The default becomes `auto`. An explicit list, such as `"0,2,3,4,5,6"`, remains possible as an allowlist.

**Passive mode** (sends nothing):

- An address becomes a pack after a valid frame (checksum is correct and an ACK with that address follows) in at least two cycles. One stray frame does not create a device.
- Attribution is by the ACK address, not by the last request made. The capture of 30 November shows that master 0's own frames directly follow a probe to address 15; attributing by the last request would give them to address 15.
- A pack that disappears becomes unavailable after `stale_after_s`. **Implementation 2.6.0 (after review):** a remembered pack (`auto`) that is silent for an hour is forgotten: from `/data/known_packs.json`, the dashboard and the bank totals, so that a removed pack does not keep the bank totals unavailable permanently. When heard, it returns by itself. A pack in `bms_ids` is never forgotten. At a start, all expected packs are unavailable at first, until their first frame.
- With an explicit list, frames from other addresses are ignored and logged once.

**Active mode:**

- At the start, addresses 1–15 are scanned once with a short timeout (0.5 s, no retries). **Implementation 2.6.0:** no periodic rescan; a rescan would block the polling loop for seconds. If no address answers at all, the scan is repeated every 30 s. A pack that misses the scan appears at the next start; for a bank that must always be complete, put the list in `bms_ids`. With `auto`, active mode skips the cleanup of orphaned discovery: one scan does not prove that a pack is gone.
- **Address 0 is never queried in active mode.** In Modbus RTU, 0 is the broadcast address: no pack answers, and a write command to 0 reaches all packs at once. An explicit `0` in `bms_ids` in active mode is refused.

Validation: valid addresses are 0–15 in passive mode and 1–15 in active mode; duplicate addresses are refused.

## 6. Reception, framing and field coverage

### 6.1 From byte stream to validated frames

A TCP receive chunk is not a protocol frame. The receiver must buffer across several receive chunks and be able to extract several frames from one receive chunk.

The parser must handle:

- A frame that is split over several TCP chunks.
- Several frames that arrive together.
- Noise, an invalid checksum and a truncated frame.
- Unknown frame types or firmware variants.
- A connection lost during a frame or request/response cycle.

After reconnecting, incomplete buffers and any attribution context still open are discarded. An old fragment must not be combined with a new cycle.

A value is accepted only after a check of the frame integrity *and* a reliable pack attribution. Attribution can depend on a preceding request, identification in a payload or an additional acknowledgement; the exact rules follow from the validated capture. Ambiguous data is not attributed to address 0 by default.

The sources describe, among others, frames with header `55 AA EB 90`, but differ in frame variants, length and field offsets. That information is a research aid, not a reason to implement one fixed layout without verification. See [phinix][phinix], [sniffer code][sniffer-code] and [protocol analysis][protocol-study].

### 6.2 Separate decoder, shared internal model

The new native bus decoder stands next to the existing active Modbus decoder. Both supply data to a shared model for physical packs. MQTT and discovery code can thus be reused without pretending that native frames are ordinary replies to the software's own Modbus queries.

| Data group | Examples | Freshness and behaviour |
| --- | --- | --- |
| Live data | Pack and cell voltages, current, power, SoC, temperatures, status. | Own time of last valid reception. |
| Settings | Voltage thresholds, current protections, balance settings. | Own time; a live frame does not make settings current again. |
| Device information | Model, firmware, serial number. | Publish only if actually received or recognisable as previously stored information. |
| Derived | Calculated power or bank values. | Origin and packs used are explicit. |
| Not received | Fields not transmitted or not yet identified. | Unknown; never fill with zero. |

Live data and settings can be available while, for example, type 03 device information is missing. That is no reason to actively fetch additional data.

The existing units, scale factors and sign convention are kept, including negative current for discharging. The actual conversion from the native format is checked with app values and captures. Calibration values are not changed automatically.

Charge and discharge protection thresholds are no substitute for the present CAN limits CCL, DCL and CVL. Those limits must not be invented by adding up the protection settings of packs.

## 7. Freshness, availability and bank data

### 7.1 Per pack and per data group

An active TCP connection does not mean that all packs supply current data. Traffic for one pack must not refresh the freshness of another pack.

Record at least:

- Time of the last valid live data per pack.
- Time of the last received settings per pack.
- Age and availability of the data.
- Number of expected, observed and current packs.
- Counters for invalid and unattributable frames.
- Connection status and bytes received; a diagnostic counter for outgoing BMS bytes must stay zero.

Distinguish between connection lost, waiting for the first valid data, current data, stale data and partial field coverage. A pack can have current live data while certain settings are still unknown.

For Home Assistant, use separate availability of the bridge and of the pack where necessary. With several availability topics, `availability_mode: all` can combine both conditions. Retained MQTT data or a restart must not make old values appear current again. The [Home Assistant documentation][ha-mqtt] warns specifically about the combination of retained state messages and `expire_after`.

### 7.2 Bank data in the first version

For now, keep the existing Home Assistant bank templates and their entity identities. Improve the check on freshness and completeness in them. Do not introduce an unnecessary migration to new bank topics at the same time. The current templates are in [jkbms_aggregates.yaml][own-aggregates].

| Bank value | Desired meaning |
| --- | --- |
| Total current | Sum of the up-to-date current measurements of the required physical packs. |
| Total power | Sum of the validated pack powers or of `V × I` per pack. |
| Bank voltage | A clearly named representative or derived voltage; never add up parallel pack voltages. |
| Minimum/maximum cell voltage | Extreme value with pack and cell identification. |
| SoC | Keep the existing meaning; do not silently replace a minimum SoC by an average. |
| Temperature | Name cell/pack temperature and MOS temperature separately. |
| Completeness | Six of six required packs current, plus insight into the maximum age of the measurements used. |

The default is `strict`: a bank total that needs all packs becomes unknown or unavailable when a required pack is missing. An optional `partial` display must clearly mark the result as partial and state which packs were used.

Alarms need a separate rule:

- An alarm currently observed stays **true**, even when another pack is missing.
- The bank alarm sensor is **false** only if all required alarm data is current and available and none of the packs reports an alarm.
- Without an observed alarm and with missing information, the bank alarm status is **unknown**.

The packs are not read at exactly the same time. Therefore use a complete master cycle or a controlled time window and publish the maximum age. The final time limits follow from the capture.

Communication with a pack does not prove that its breaker is closed. The software must not confirm electrically available capacity, charge headroom or discharge power on the basis of presence alone. Nor is the nominal bank capacity automatically the capacity connected at that moment.

A future source `BMS_bank` can be added only when bank fields actually received have been demonstrated. That data stays separate from the physical values of `BMS_0`.

## 8. Configuration proposal

**The options and the YAML example below are a design. Version 2.5.2 does not support them yet.**

### 8.1 Grouped options with readable labels

**Decision of 30 November 2026:** the options are arranged in groups and get readable labels and descriptions.

The add-on configuration supports nested dictionaries to a depth of two. A translation file `translations/en.yaml` gives every option a `name` and `description`; nested options get them through `fields:`. Source: [add-on configuration, "Options / Schema" and "App translations"][ha-app-config]. Whether the UI shows groups as collapsible sections is not stated in that source and will be checked at the first installation.

| Group (key) | Label | Option | Label | Applies to |
| --- | --- | --- | --- | --- |
| `connection` | Connection | `transport` | Transport | both |
| | | `gateway_host` | Gateway host | both, with TCP |
| | | `gateway_port` | Gateway port | both, with TCP |
| | | `serial_device` | Serial device | both, with USB (was `jkbms_path`) |
| `bus` | BMS bus | `topology` | Operating mode | both |
| | | `bms_ids` | BMS addresses | both; `auto` or list |
| | | `bms_name_prefix` | Device name prefix | both |
| `active_polling` | Active polling | `poll_interval_s` | Poll interval (s) | active only |
| | | `min_frame_gap_ms` | Minimum frame gap (ms) | active only |
| | | `enable_basic_writes` | Allow basic setting writes | active only |
| | | `enable_safety_writes` | Allow safety setting writes | active only |
| `passive_listening` | Passive listening | `stale_after_s` | Mark pack unavailable after (s) | passive only |
| `mqtt` | MQTT | `host`, `port`, `user`, `password` | Broker host / port / user / password | both (was `mqtt_*`) |
| | | `discovery_prefix` | Discovery prefix | both |
| | | `ha_status_topic` | Home Assistant status topic | both |
| `home_assistant` | Home Assistant | `install_dashboard` | Install dashboard | both |
| | | `dashboard_cells` | Cells per pack on dashboard | both |
| | | `clean_orphaned_discovery` | Remove orphaned entities | both |
| | | `bank_completeness` | Bank totals when a pack is missing | both |
| `diagnostics` | Diagnostics | `log_level` | Log level | both |
| | | `debug_unverified_fields` | Publish unverified fields | both |
| | | `recording_enabled` | Record transactions | both |

Every description states the mode in which the option works, for example: *"Only used in Active polling mode. Ignored in Passive listening."*

An add-on schema cannot hide fields based on another option. Options for the mode not chosen therefore stay visible and are ignored at the start, with one log line.

Selection lists (`list(...)`) show the raw value; translations exist only per option. **Decision of 30 November 2026:** the values of `topology` therefore become readable themselves: `active_polling` and `passive_listening`. The description adds: *"active_polling = this add-on polls the packs and may write settings; passive_listening = listen to an existing JK master, never transmit."*

### 8.2 Startup checks

| Situation | Behaviour |
| --- | --- |
| `passive_listening` and `enable_basic_writes` or `enable_safety_writes` on | **Start refused** with a clear error (§4.1). |
| `active_polling` with address 0 in `bms_ids` | Start refused: address 0 is Modbus broadcast (§5.2). |
| Options of the other mode set | Ignored; one log line. |
| Duplicate or invalid addresses | Start refused. |

### 8.3 Migration from flat to grouped options

Existing installations have flat options such as `gateway_host` and `mqtt_host`.

**Finding during implementation:** Supervisor writes `/data/options.json` from the options *validated against the new schema* and drops unknown keys (Supervisor `apps/options.py`, `AppOptions.__call__`; `apps/app.py`, `write_options`; commit `3c77d367`). After the upgrade that file therefore contains only the new groups with default values; the user's own values are missing there.

The add-on therefore migrates at the first start, before the configuration is read:

1. `GET /addons/self/info` returns the stored options including the old flat keys (Supervisor `api/apps.py`, `info_data`).
2. The flat values are moved to their group; `master_poll` becomes `active_polling`.
3. The result is saved with `POST /addons/self/options`, as bashio `bashio::app.options` does (bashio `lib/apps.sh`, commit `77665f10`). `hassio_api: true` is already set.
4. This first start uses the migrated options directly. If saving fails, the add-on still runs with the correct values and the log asks to save the configuration once.
5. If the Supervisor cannot be read after five attempts (approx. 15 s) and `/data/options.json` contains exactly the default values, the add-on refuses to start: otherwise an upgraded installation would run with the default gateway and broker without any message.

`topology: active_polling` is the default; a migrated installation does not silently change mode.

### 8.4 Options for a later extension

| Option | Add only when |
| --- | --- |
| `bank_source: derived / observed / none` | There really are several supported bank sources; `observed` requires demonstrated bank payloads. |
| Explicit decoder profile | Several validated firmware/protocol variants make it necessary. |
| Raw capture in the add-on | The local Mac test is complete and storage limits, rotation and retention period have been worked out. |
| Additional source for metadata | Origin and freshness are explicit; never through automatic polling on the shared bus. |

Settings from other projects, such as `bms_broadcasting`, `use_gateway` or `gateway_ip_port`, are references for behaviour. They are not valid jkbms2mqtt options. See the [Jean-Luc configuration][jeanluc-config].

### 8.5 Example for this installation

```yaml
connection:
  transport: tcp_gateway
  gateway_host: 192.168.1.100
  gateway_port: 502
  serial_device: /dev/ttyUSB0

bus:
  topology: passive_listening
  bms_ids: auto          # or "0,2,3,4,5,6" as allowlist
  bms_name_prefix: BMS

active_polling:          # ignored in passive_listening
  poll_interval_s: 5.0
  min_frame_gap_ms: 50
  enable_basic_writes: false
  enable_safety_writes: false

passive_listening:
  stale_after_s: 15      # 3 measured cycles of approx. 4.84 s

mqtt:
  host: core-mosquitto.local.hass.io
  port: 1883
  user: ""
  password: ""
  discovery_prefix: homeassistant
  ha_status_topic: homeassistant/status

home_assistant:
  install_dashboard: true
  dashboard_cells: 16
  clean_orphaned_discovery: false
  bank_completeness: strict

diagnostics:
  log_level: info
  debug_unverified_fields: false
  recording_enabled: false
```

`stale_after_s: 15` is derived from the capture of 30 November 2026: 123 cycles, median 4.84 s, maximum 4.94 s. Every pack is read every cycle.

## 9. MQTT and Home Assistant

### 9.1 Keep the existing user interface

Keep topics, device identifiers, entity unique IDs, units, current direction and the meaning of existing sensors. Only pack 1 → 0 changes, through the migration in §5.1.

Add only necessary diagnostics: bus address, role, data age, connection status, completeness and parser errors. Missing data is not replaced by a seemingly valid zero value.

### 9.2 Writable settings in passive mode

**Decision of 30 November 2026:** controls always stay registered and are unavailable when writing is not allowed. This is the model of version 2.5.0 and later (#31), now also for passive mode.

| Approach | Verdict |
| --- | --- |
| Control always registered, `unavailable` if writing is not allowed | **Chosen.** Visible and greyed out; the read-only twin sensor shows the value. Entity IDs stay stable. |
| Create control only if writing is allowed | Rejected: entities appear and disappear, with the area prefix problem of #29. |
| Always operable, error only on writing | Rejected: the user sees only after a click that it is not possible. |

Details in passive mode:

- **Write tiers forced off.** The retained topics of both write tiers become `OFF`, regardless of the configuration. All controls become unavailable as a result. `binary_sensor.jkbms2mqtt_basic_writes` and `binary_sensor.jkbms2mqtt_safety_writes` show `off`.
- **New mode sensor.** `sensor.jkbms2mqtt_mode` on the bridge device, with the value `active_polling` or `passive_listening`. A dashboard can use it to explain why controls are greyed out.
- **Availability per pack.** Every entity of a pack (except `Last seen`) follows `BMS_x/availability` in addition to the bridge LWT. Passive mode sets it to `offline` after `stale_after_s` without a valid frame; active mode keeps it `online`, like the behaviour before 2.6.0.
- **Refusal in the backend.** An MQTT command that arrives anyway is refused and logged; nothing goes to the bus. Only disabling a control in the UI is insufficient. In passive mode the polling loop and the `WriteExecutor` get no access to the bus.
- **Configuration with write permissions is refused** (§8.2).

Example of a rejection:

> Change rejected: this instance uses passive_listening and sends no BMS commands.

### 9.3 Restart and migration

On a restart of Home Assistant or MQTT, discovery may be published again. The original time of reception of measurement data remains decisive for availability.

`clean_orphaned_discovery` stays off until the migration of §5.1 is complete. After that it may clean up the `BMS_1` discovery left behind.

### 9.4 Rebuilding the dashboard

**Decision of 30 November 2026:** after the switchover the generated dashboard is rebuilt completely for BMS 0, 2, 3, 4, 5 and 6.

**Current operation (2.5.2).** With `install_dashboard: true` the add-on writes two files to the Home Assistant config folder at every start:

- `jkbms2mqtt/dashboard.yaml`: overview plus a detail page per pack.
- `jkbms2mqtt/packages/jkbms_aggregates.yaml`: the bank template sensors.

Both are computed only from `bms_ids` and `dashboard_cells` ([`dashboard.py`][own-dashboard]). Entity IDs follow the pattern `<domain>.bms_<n>_<name>`. Each row of the Controls section follows the write-tier sensors: editable if the tier is on, read-only if it is off.

**Changes:**

| Item | Now | New |
| --- | --- | --- |
| Pack list | `bms_ids` from the configuration | The confirmed packs (§5.2): with `auto` the observed addresses, otherwise the allowlist |
| Time of generation | Only at the start | At the start and as soon as a new pack is confirmed |
| Pack list after a restart | — | The last confirmed set is kept in `/data`. That way a start without bus traffic does not produce an empty dashboard and no pack disappears because of a short outage. A pack disappears from the dashboard only if the user removes it (as now: "Removing a pack"). |
| Address 0 | Not allowed | `BMS 0` page and `bms_0_*` in all bank templates |
| Controls in passive mode | — | No code change needed: both write tiers are `off` (§9.2), so all rows show read-only. At the top comes one line from `sensor.jkbms2mqtt_mode`: *"Passive listening — settings are read-only."* |
| Nameplate in passive mode | Model, firmware, serial number | The master never requests `0x161C` (capture of 30 November). These fields stay unknown and show "Not available in passive listening"; no zero values. |
| Bank templates | Fixed number of packs | Expected set = confirmed set; completeness according to `bank_completeness` (§7.2) |

**Order for the switchover on this installation:**

1. Migration script BMS 1 → BMS 0 (§5.1).
2. Start the add-on in `passive_listening`. After two cycles (approx. 10 s) all six packs are confirmed and `dashboard.yaml` and the package are written again.
3. In Home Assistant: reload **Developer tools → YAML → Template entities**, so that the bank template sensors use `bms_0`. The YAML dashboard loads after a browser refresh.
4. Check with `ha-dashboards/out/verify-entities.jinja` (Developer tools → Template): every expected entity exists. Then adjust any hand-made cards with `bms_1`; the migration script lists them.

## 10. Execution: demonstrate locally first, then integrate

| Phase | Work | Concrete result / exit criterion |
| --- | --- | --- |
| 1. Check the gateway | Establish that the gateway passes on traffic transparently and unsolicited, and does not send bus requests or a serial heartbeat itself. | Substantiated choice of transport and gateway mode. |
| 2. Local reception on the Mac | A script only opens the connection and stores received bytes with time information. | Raw capture and time log; zero BMS application bytes sent. |
| 3. Offline analysis | Recognise frames, check integrity, measure cycle times and reconstruct address context. | Description of the protocol variant actually observed and uncertainties. |
| 4. Check pack attribution | Compare received cell series, voltage, current and settings with the JK app per physical pack. | All six packs reliably distinguished, including master 0's own data. |
| 5. Record field coverage | State per field: received, derived, previously stored or missing. | A coverage matrix with units, origin and freshness rules. |
| 6. Implement the receive path | Add the passive transport/decoder route and use the shared pack model and MQTT path. | Existing active mode keeps working separately. |
| 7. Replay and error cases | Replay captures with splits, merges, noise, truncations, missing packs and reconnects. | No wrong pack attribution, no rejuvenated data and no outgoing BMS commands. |
| 8. Live comparison | Compare MQTT/HA values with the six packs and the Cerbo; stop and restart the listener. | Monitoring is correct and native JK/CAN operation stays stable. |

If phase 2 yields no bytes, the gateway mode and the visibility of the bus traffic are investigated first. No wake-up query is added to get reception going anyway.

The local capture does not have to publish to the production MQTT broker in this phase. That way the decoder can be validated before existing Home Assistant entities are updated.

### 10.1 Targeted verification

The following verifications cover the concrete risks of this change:

- The same capture yields the same pack values, regardless of how it is divided over TCP receive chunks.
- Damaged, incomplete and unattributable frames do not refresh any measurements.
- A reconnect clears incomplete framing and attribution context.
- Loss of one pack leaves the other packs current, but makes required bank totals incomplete.
- A live frame does not refresh the time of settings or device information.
- Direct MQTT command attempts result in a rejection and zero BMS output.
- Address 0 publishes as `BMS_0`; the migration of §5.1 keeps the history of the original pack 1.
- In passive mode all controls are unavailable and both write-tier sensors show `off`.
- Alarm aggregation distinguishes true, false and unknown when packs are missing.
- Retained messages and restarts do not make old data current again.

### 10.2 Progress

| Phase | Status 30 November 2026 |
| --- | --- |
| 1. Check the gateway | **Done.** Waveshare RS485 TO POE ETH (B), firmware V1.452, on RS485-2 of master 0. Settings: TCP Server, port 502, Protocol None, 115200 8N1, Multi-host No, No-Data-Restart Disable. The TX LED stayed off during the captures. |
| 2. Local reception | **Done.** Captures of 2 and 10 minutes; 0 bytes sent, 0 bytes unrecognised. |
| 3. Offline analysis | **Done.** Cycle median 4.84 s (4.74–4.94 s). Per slave the master requests `0x1620` (status) and `0x161E` (settings), probes addresses 1 and 7–15, and sends its own frames with ACK address 0. `0x161C` (device info) never occurs. Frames are 300 bytes with a `sum8` checksum (1487/1487), followed by an ACK of 8 bytes, without padding. |
| 4. Pack attribution | **Done for live values.** Voltage, current and SoC per address (offsets 150, 158, 173) compared with the JK app and approved by the user. Cell series and settings not yet compared. |
| 4b. Settings | **Done.** All 34 settings of packs 0 and 2–5 from the native frames equal the baselines read over Modbus (`scripts/captures/hw_evidence/BMS_<n>_baseline.json`, address 0 = former pack 1). Pack 6 differs only in pack capacity (314 versus 360 Ah); its status frames confirm 314 Ah. |
| 5–7. Implementation and replay | **Done in 2.6.0.** `protocol/jk_native.py`, `passive_listener.py`, `passive_source.py`; the recordings are test fixtures in `tests/fixtures/passive/` and are replayed in CI (cut into arbitrary chunks, byte by byte, values and settings per pack). |
| Test runs 3 and 4 | Open: JK app opened during a capture; restart the listener. |
| 8. Live comparison | Open: after installation of 2.6.0. |

## 11. Acceptance criteria

The feature is ready when the points below have demonstrably been achieved. The list describes future acceptance; no point is ticked off by this document.

- [ ] **No outgoing BMS traffic:** during startup, normal operation, silence, reconnects and MQTT command attempts, zero BMS application bytes are sent.
- [ ] **Six physical packs:** all expected addresses `0,2,3,4,5,6` are recognised separately and reliably.
- [ ] **Identity per bus address:** address `x` publishes as `BMS x`. After migration the history of the original pack 1 is under `bms_0_*`; packs 2–6 keep their identifiers.
- [ ] **Master and bank separated:** the master's own pack data is not interpreted as bank totals.
- [ ] **Robust parser:** fragmentation, combined frames and errors do not lead to wrong pack values or pack attribution.
- [ ] **Honest field coverage:** missing fields stay unknown and derived values have a recognisable origin.
- [ ] **Freshness per pack:** only valid, attributed data refreshes the correct data group of the correct pack.
- [ ] **Reliable bank display:** incompleteness and alarm status are processed according to the rules described.
- [ ] **Home Assistant continuity:** discovery, dashboards, history and existing automations stay linked to the same physical packs.
- [ ] **Independent native control:** stopping, starting and failure of the listener do not disturb the JK master/CAN/Cerbo operation during the controlled test.

## 12. Documentation to be updated on implementation

| Subject | Required correction or addition |
| --- | --- |
| Address 0 | Limit the existing advice to avoid address 0 to the active topology; explicitly support native master address 0. |
| Ports and wiring | Distinguish the active UART1/Modbus route from listening on the existing native master/slave bus. |
| Firmware support | Substantiate statements about required firmware with tested variants; include the project's own 15.41 observation without claiming universal compatibility. |
| `BMS_master` | Make clear that the master role does not automatically mean aggregation. |
| Missing blocks | Do not fill missing passive fields with zero. |
| Bank templates | Document freshness, completeness, temperature meaning and alarm aggregation. |
| Capture versus logging | Do not present `recording_enabled` as a raw capture/replay function when it only concerns existing transaction logging. |
| Write controls | Describe permanent discovery and unavailable controls; make backend rejection mandatory. |
| Migration | Describe the migration script BMS 1 → BMS 0, the migration from flat to grouped options and switching off orphan cleanup during the migration. |
| Configuration | Grouped options with labels and descriptions (`translations/en.yaml`); state per option which mode it applies to. |

The project's own [README][own-readme], [dashboard plan][own-plan], [specification references][own-specs] and [bank templates][own-aggregates] are the starting points for these changes.

## 13. Decision for the first version

The proposed first version contains `passive_listening`, pack identity per bus address with automatic detection, a receiver validated with captures, freshness per data group, grouped configuration with readable labels, and controls that are always unavailable in passive mode. The existing bank templates are adapted for completeness and reliable alarm status.

The first concrete execution step is a local reception test through the gateway. The results determine the decoder, the field coverage and the time limits. A separate received bank source and a built-in capture function remain follow-up possibilities that first need evidence and a separate design.

## Sources and versions examined

The references below record the basis of the design. Where available they point to the commit used during the research. Links to current documentation or a development branch may change later. The new configuration options in this document are design choices of this project, not an adopted guarantee of support by the sources.

### Own repository

1. [README — architecture and operation][own-readme].
2. [Add-on configuration and schema][own-config].
3. [Configuration code][own-config-code].
4. [Application and polling code][own-app].
5. [MQTT and discovery][own-mqtt].
6. [Dashboard plan][own-plan].
7. [Bank templates][own-aggregates].
8. [Specifications and external references][own-specs].

### External projects and documentation

9. [phinix — README and native master/slave captures][phinix], commit `247d4f21513f42b1fb2d3227913ec43e960314e0`.
10. [ciciban — active Modbus implementation][ciciban], commit `deb93c6beaf24121a113ef815bb882f9cd33b816`.
11. [syssi — PB Modbus example][syssi-pb], commit `f13f7be4726ec07e9bf914c4512a5296f79b984e`.
12. [syssi — pull request 464][syssi-pr] and [txubelaxu sniffer code][sniffer-code], fork commit examined `10ce72518fcd543dd5e5f62a5b36fc895c26af9a`.
13. [Jean-Luc/SmartPhoton — broadcast reception][jeanluc] and [configuration][jeanluc-config], version examined 4.1.14, commit `ccd855e760b50484afc5ffff98cdfd3c666070e8`.
14. [Earlier master/broadcast dashboard design][old-dashboard], commit `003585aedfb5339c05706451f6e5b225dab02bf5`.
15. [dbus-serialbattery — JK-PB protocol analysis][protocol-study], development branch; used as additional reference.
16. [Home Assistant — MQTT sensor and availability][ha-mqtt].
17. [Home Assistant — add-on configuration and translations][ha-app-config], commit `50b518898989b67bb76b69827f227aa6f0acd32a`.

[own-readme]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/README.md
[own-config]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/config.yaml
[own-config-code]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/config.py
[own-app]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/app.py
[own-mqtt]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/mqtt.py
[own-plan]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/dashboards/PLAN.md
[own-aggregates]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/dashboards/packages/jkbms_aggregates.yaml
[own-specs]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/docs/specifications/README.md
[phinix]: https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485/blob/247d4f21513f42b1fb2d3227913ec43e960314e0/README.md
[ciciban]: https://github.com/ciciban/jkbms-PB2A16S20P/blob/deb93c6beaf24121a113ef815bb882f9cd33b816/JK16S-modbus-get-data.c
[syssi-pb]: https://github.com/syssi/esphome-jk-bms/blob/f13f7be4726ec07e9bf914c4512a5296f79b984e/esp32-jk-pb-modbus-example.yaml
[syssi-pr]: https://github.com/syssi/esphome-jk-bms/pull/464
[sniffer-code]: https://github.com/txubelaxu/esphome-jk-bms/blob/10ce72518fcd543dd5e5f62a5b36fc895c26af9a/components/jk_rs485_sniffer/jk_rs485_sniffer.cpp
[jeanluc]: https://github.com/jean-luc1203/jkbms-rs485-addon/blob/ccd855e760b50484afc5ffff98cdfd3c666070e8/README.md
[jeanluc-config]: https://github.com/jean-luc1203/jkbms-rs485-addon/blob/ccd855e760b50484afc5ffff98cdfd3c666070e8/config.yaml
[old-dashboard]: https://github.com/basmeerman/jkbms-rs485-addon-dashboards/blob/003585aedfb5339c05706451f6e5b225dab02bf5/docs/master-broadcast-mode.md
[protocol-study]: https://github.com/mr-manuel/venus-os_dbus-serialbattery/blob/master/bms-docs/JKBMS-PB.md
[ha-mqtt]: https://www.home-assistant.io/integrations/sensor.mqtt/
[own-dashboard]: https://github.com/basmeerman/jkbms2mqtt/blob/ee86265232ecf354a1a5c85664fd24fbc0f858b0/jkbms2mqtt/src/jkbms2mqtt/dashboard.py
[ha-app-config]: https://github.com/home-assistant/developers.home-assistant/blob/50b518898989b67bb76b69827f227aa6f0acd32a/docs/apps/configuration.md
