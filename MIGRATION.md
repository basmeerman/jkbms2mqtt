# Migration guide

This document describes the MQTT topic naming convention used by `jkbms2mqtt`
and the write-tier safety policy. It is also the reference for anyone porting
dashboards or automations from another JK-BMS-to-MQTT solution.

## 3.4.0 → 3.4.1

Bluetooth only. A JK BMS beeps for every command it receives. Gateway firmware
1.2.1 therefore reads the settings once an hour (and on connect and after a
write) and repeats the cached frames in between; add-on 3.4.1 accepts those.
Update the add-on first, then the gateways. Gateway firmware 1.2.2 (unique mDNS
names) needs no add-on change.

## 3.3 → 3.4

Dashboard only. With `protocol: bluetooth` the pack card and the Bank rows show
the charge status and the RCV / RFV timers; the separate Charging section is
gone. Refresh the dashboard once after the update.

## 3.3.0 → 3.3.1

New entities no longer get the device's area in front of their entity id.
Entity ids that Home Assistant already registered do not change; ids that 3.3.0
registered with the area need one run of `scripts/rename_entities.py`
(see [Entity ids](#entity-ids)) or a rename by hand.

## 3.2 → 3.3

- **`connection.transport` is now `connection.protocol`**: `tcp_gateway` → `tcp`,
  `usb_serial` → `serial`. Migrated automatically on the first start; the
  standalone variable `JKBMS2MQTT_TRANSPORT` is still accepted.
- **New protocol `bluetooth`**, through ESP32-S3 gateways — see the
  [manual](jkbms2mqtt/DOCS.md#bluetooth-esp32-gateway). MQTT topics, entity ids
  and pack history stay the same when you switch protocol.

## 3.2.0 → 3.2.1

Bug fix only; nothing to do. In the Home Assistant iPhone app the Battery
Bank tabs no longer jump back up while you read them: a data update now
patches the cards in place instead of rebuilding them. After the update,
refresh the app (pull down) once so it loads the new module.

## 3.1 → 3.2

3.2.0 makes Battery Bank the add-on's only dashboard. The bridge, its
entities, the bank sensors and MQTT topics are unchanged.

- **`install_dashboard` now means the Battery Bank dashboard.** The add-on
  no longer writes the old *JK-BMS* dashboard (`<config>/jkbms2mqtt/dashboard.yaml`)
  or the deprecated bank template package
  (`<config>/jkbms2mqtt/packages/jkbms_aggregates.yaml`). It does **not**
  delete them either: your `configuration.yaml` may still include them, and
  deleting a file Home Assistant includes would break its configuration check.
  While they are there the add-on logs one line at start pointing here.
  Remove them yourself, in this order:

  1. Move any automation or card that still uses the package's template
     sensors (*JKBMS Bank Total Power*, *JKBMS Bank Total Current*, *JKBMS
     Bank Min SoC*, *JKBMS Bank Max Temp*, *JKBMS Any Alarm*) to the add-on's
     own bank sensors (`sensor.jkbms2mqtt_bank_*`).
  2. In `configuration.yaml`, delete the JK-BMS dashboard block under
     `lovelace: dashboards:` (the one with
     `filename: jkbms2mqtt/dashboard.yaml`, usually `jk-bms:`), and the line
     `packages: !include_dir_named jkbms2mqtt/packages` (or any other
     `packages:` include of `jkbms2mqtt/packages`). Keep the
     `battery-bank-compact:` block.
  3. **Developer tools → YAML → Check configuration**, then restart Home
     Assistant.
  4. Delete `<config>/jkbms2mqtt/dashboard.yaml` and the folder
     `<config>/jkbms2mqtt/packages/`. Leave `battery_bank_compact.yaml` (and
     its `.prev`) alone; the add-on writes those.

  The HACS cards the JK-BMS dashboard needed (Mushroom, entity-progress-card,
  stack-in-card) are no longer needed by this add-on; uninstall them only if
  nothing else of yours uses them.
- **Options `dashboard_cells` and `bank_completeness` are gone.** They only
  shaped the old dashboard and its template package. A stored value is
  ignored; the Configuration tab no longer shows them. Battery Bank takes each
  pack's cell count from the pack itself, and the add-on's bank sensors always
  make a figure unknown while a pack is missing, with a `5/6`-style subtotal
  (what `strict` did).
- **A pack taken out of `bms_ids` leaves the dashboard**, now also in passive
  listening: it is *not expected* — out of the bank totals and off the Battery
  Bank dashboard after the next start — while the catalog keeps it and its
  history. Listing the address again brings it back under the same pack id.
  A listed pack that stops reporting stays on the dashboard, shown as not
  reporting; to retire one for good use **Archive** (manual, *Pack catalog*).

## 3.0 → 3.1

3.1.0 changes the look of the add-on's own dashboard only; the bridge, its
entities and MQTT topics are unchanged.

- **The dashboard is now called "Battery Bank"** (was *Battery Bank
  Compact*). The generated file sets the new title itself. The sidebar entry
  comes from your `configuration.yaml`, so change its `title:` once and
  restart Home Assistant:

  ```yaml
  lovelace:
    dashboards:
      battery-bank-compact:          # unchanged
        mode: yaml
        title: Battery Bank          # was: Battery Bank Compact
        icon: mdi:home-battery
        show_in_sidebar: true
        filename: jkbms2mqtt/battery_bank_compact.yaml   # unchanged
  ```

  The url path `/battery-bank-compact/…`, the page addresses
  (`/battery-bank-compact/pack-p001`, …) and the file name stay the same, so
  bookmarks and links keep working. Leaving the old `title:` is harmless.
- **Bank page:** the header shows Bank voltage, Lowest / Highest cell voltage
  and the Largest cell delta as tiles, each naming (and linking to) the pack
  it comes from; the line below keeps only SoC range and Latest data. Each
  pack row gains Lowest cell and Highest cell tiles.
- **Cell colours swapped:** the lowest cell now has a **blue** border, the
  highest a **red** border; the "MIN"/"MAX" text in the cell grid is gone.
- **Pack page:** probes 3–5 are no longer on the pack card (still in the
  history graphs and under *BMS settings and details*); the capacity section is
  titled "Capacity"; *BMS settings and details* is one card with its parts
  (Status, Basic switches, …) as subsections, and says once at the top why
  settings are read-only (e.g. "Passive listening — all settings are
  read-only") instead of under every row.
- **Legends** list only the colours used on that page.
- The bank sensors `sensor.jkbms2mqtt_bank_max_cell_delta` and
  `_bank_max_temperature` are still published, but the dashboard no longer
  reads them (it uses each pack's own cell statistics).

## 2.6 → 3.0

3.0.0 is a major release: availability in active polling changes, and the
add-on asks for new permissions. Nothing needs to be done by hand for the
bridge itself; the new dashboard has a one-time step.

- **Active polling: availability follows freshness.** Before 3.0 every pack
  was always `online` in active polling. Now a pack is available only while its
  data is current: it starts unavailable until its first good read, and goes
  unavailable after `stale_after_s` or three poll cycles without a good read,
  whichever is longer. Its **controls follow it**, so a setting cannot be
  changed on a pack whose data is not current. Automations that expected a
  silent pack's entities to keep their last value must handle `unavailable`.
- **New bank sensors on the bridge device** (`jkbms2mqtt`), computed by the
  add-on from the packs whose data is current:
  `sensor.jkbms2mqtt_bank_state_of_charge`, `_bank_current`, `_bank_voltage`,
  `_bank_soc_spread`, `_bank_max_cell_delta`, `_bank_max_temperature`,
  `_bank_nominal_energy`, `_bank_packs_current`, `_bank_alarm_packs`,
  `_bank_direction`; usage and capacity: `_bank_charged_energy`,
  `_bank_discharged_energy`, `_bank_usage_24h`, `_bank_capacity_estimate`.
  Per pack, on a new device per pack *identity* (named after the pack):
  `sensor.jkbms2mqtt_<pack_id>_charged_energy` / `_discharged_energy` (kWh),
  `_charged_capacity` / `_discharged_capacity` (Ah), `_usage_24h` and
  `_capacity_estimate` — keyed by the pack id (`p001`, …), not the bus
  address, so a migrated pack keeps its lifetime counters. Also `sensor.jkbms2mqtt_catalog` plus Archive /
  Unarchive buttons per pack (the new pack catalog, see the manual).
- **New options group `capacity_profile`** (`start_soc_min` 95,
  `end_soc_max` 15, `min_drop_pp` 80): the criteria a natural discharge must
  meet to count as a capacity run. The defaults need no change; see the
  manual, *Measured usage and capacity estimate*, before lowering them.
- **Permissions prompt.** The add-on now asks for `homeassistant_api` (to
  register the dashboard's Lovelace resource) and maps `addon_config` (a daily
  database snapshot that survives an uninstall). Home Assistant asks you to
  accept the changed permissions when updating.
- **New dashboard, alongside the old one.** *Battery Bank Compact* is written
  to `<config>/jkbms2mqtt/battery_bank_compact.yaml` and its cards are
  installed in `<config>/www/jkbms2mqtt/` — no HACS cards needed. Add its
  `lovelace: dashboards:` block once (manual, *Battery Bank Compact
  dashboard*). The existing JK-BMS dashboard (`dashboard.yaml`) keeps being
  written and keeps working; keep both as long as you like.
- **Legacy template package deprecated.** The template sensors in
  `packages/jkbms_aggregates.yaml` (`JKBMS Bank Total Current`, …) still work
  in 3.x, but are superseded by the bank sensors above and will be removed in
  a later release. Move automations to `sensor.jkbms2mqtt_bank_*`.
- **Data storage and backup.** The catalog, measured energy and capacity runs
  live in `/data/bbc.sqlite3`. Home Assistant backups include one consistent
  snapshot of it (made by `backup_pre`, without stopping the add-on); a daily
  copy also goes to the add-on's config folder. Going back to 2.6 ignores the
  database; see the manual, *Data storage, backup and restore*.

## Upgrading to 2.6.0

- **Options are grouped** (Connection, BMS bus, Active polling, Passive
  listening, MQTT, Home Assistant, Diagnostics) and labelled in the UI. On the
  first start the add-on reads your 2.5.x values from the Supervisor, moves
  them into the groups and saves them; the log says `options migration: moved
  …`. Renamed on the way: `jkbms_path` → `connection.serial_device`,
  `mqtt_host`/`mqtt_port`/`mqtt_user`/`mqtt_password` → `mqtt.host`/`port`/
  `user`/`password`, `topology: master_poll` → `active_polling`.
- **New mode `passive_listening`** for a bank run by a JK master — see the
  manual.
- **`bms_ids: auto`** is the default for new installs. A migrated install keeps
  its list.
- **Per-pack availability.** Every entity now also follows
  `<bms_name>/availability`. Active polling keeps it `online`; passive
  listening turns a silent pack `offline` after `stale_after_s`.
- **Bank sensors** follow `bank_completeness` (default `strict`): unavailable
  while a pack is missing, instead of totalling fewer packs.
- **Address 0** is valid in passive listening (`BMS_0`). Moving a pack to a
  new address keeps its history with `scripts/migrate_bms_address.py`.

## MQTT topic naming convention

Every published topic is anchored at `<bms_name>/<suffix>`. `<bms_name>` is
`<bms_name_prefix>_<address>` — the prefix defaults to `BMS` and the
`address` is the bus address (DIP-switch setting) of the BMS. So with
`bms_ids: 1,2,3,4,5,6` and the default prefix you get topics under
`BMS_1/…`, `BMS_2/…`, … `BMS_6/…`. The HA device id for the same BMS is
`BMS_<address>_device`. A JK master (passive listening, Bluetooth) is address 0:
`BMS_0/…`.

Bridge-level topics (retained): `jkbms2mqtt/availability` (bridge LWT),
`jkbms2mqtt/basic_writes` and `jkbms2mqtt/safety_writes` (write tiers),
`jkbms2mqtt/mode` (`active_polling` / `passive_listening` / `bluetooth`). Per pack,
`<bms_name>/availability` (`online` / `offline`) is an availability topic of
every entity of that pack except `Last_seen` — since 2.6.0.

The full list of entities and topics is in the
[entity reference](jkbms2mqtt/docs/ENTITIES.md); Bluetooth adds its own topics
([BLE field matrix](jkbms2mqtt/esphome/BLE_FIELD_MATRIX.md)).

Topic suffixes follow the convention widely used in other JK-BMS Home
Assistant integrations.

### Live data — read-only sensors

| Topic suffix | Unit | device_class | Notes |
|---|---|---|---|
| `Total_Voltage_V` | V | voltage | Total pack voltage |
| `Total_Current_A` | A | current | Negative = discharge |
| `Total_Power_W` | W | power | Signed (V × I) |
| `SOC_percentage` | % | battery | |
| `SOH_percentage` | % | — | |
| `Remaining_Capacity_Ah` | Ah | — | |
| `Battery_Capacity_Ah` | Ah | — | Nominal pack capacity |
| `Cycle_Count` | — | — | |
| `Balance_current` | A | current | |
| `Mos_temp` | °C | temperature | MOSFET temperature |
| `Probe_1_temp` … `Probe_5_temp` | °C | temperature | Up to five probes |
| `cell_voltage_average` | V | voltage | Over populated cells only |
| `cell_voltage_delta` | V | voltage | `max − min` |
| `cell_voltage_max_value` / `cell_voltage_min_value` | V | voltage | |
| `cell_voltage_max_number` / `cell_voltage_min_number` | — | — | 1-indexed cell |
| `present_cell_count` | — | — | Cells the BMS reports as present |
| `Cell_N_volt` (N=1..16) | V | voltage | Per-cell voltage |
| `Total_runtime` | s | duration | Total runtime since power-on |
| `Switch_Charge` / `Switch_Discharge` / `Switch_Balance` | — | binary_sensor | Reported MOSFET states |

### Static / device info — published once at startup

| Topic suffix | Notes |
|---|---|
| `bms` | BMS model string |
| `fw` | Hardware version |
| `sw` | Software / firmware version |
| `serialnb` | Serial number |

### Writable settings

Each writable parameter publishes:

- State topic:   `<bms_name>/control/<param>`
- Command topic: `<bms_name>/control/<param>/set`

The discovery payload carries the appropriate `min` / `max` / `step` bounds.
The controls are always registered in HA Discovery; they are available only while
their tier (`enable_basic_writes` / `enable_safety_writes`) is on, and a command
for a tier that is off is rejected.

## Entity ids

Entity ids follow Home Assistant's own rule: the slug of the device name plus the
entity's name. Every MQTT entity carries `has_entity_name`. Since 3.3.1 the bridge
also sends that same id as `default_entity_id`, because Home Assistant otherwise
puts the device's area in front of the id of a new entity:

| Device | Entity name | Entity id |
|---|---|---|
| `BMS_1` | Total voltage | `sensor.bms_1_total_voltage` |
| `BMS_1` | State of charge | `sensor.bms_1_state_of_charge` |
| `BMS_1` | Maximum charge current | `sensor.bms_1_maximum_charge_current` |
| `BMS_1` | Maximum charge current control | `number.bms_1_maximum_charge_current_control` (always present; operable while the safety tier is on) |
| `jkbms2mqtt` | Safety writes | `binary_sensor.jkbms2mqtt_safety_writes` |
| `BMS_1` | Cell 1 resistance | `sensor.bms_1_cell_1_resistance` |

This is Home Assistant's [documented convention](https://developers.home-assistant.io/docs/core/entity/#entity-naming).
Builds before 2.2.0 used ids of their own — first with `object_id` (removed by HA in 2026.4)
and then with `default_entity_id` — so older installs carry different ids.

Since 2.4.0 a setting is two entities: the read-only twin above and a
`…_control`. Since 2.5.0 **both are published permanently** — a write tier
gates only whether the control is *available*, so Home Assistant greys it out
instead of deleting it. Nothing is ever created or removed by a tier toggle,
and no id changes.

Before 2.4.0 the setting itself changed component with the tier, so its id
changed too, which silently broke anything referencing it.

> **Upgrading from 2.4.0 with your BMS devices in an area:** the controls that
> 2.4.0 created were brand-new entities, and Home Assistant prefixes a new
> entity's id with its device's area — for example
> `number.<area>_bms_1_cell_count_control`. The generated
> dashboard references the canonical ids, so run `scripts/rename_entities.py`
> (dry run, then `--apply`) once after upgrading. From 2.5.0 the controls are
> never re-created, so this cannot happen again.

**Home Assistant never renames an entity it has already registered.** An
install that ran an earlier build therefore keeps its old ids, and the
generated dashboard will not resolve them. `scripts/rename_entities.py`
migrates such an install:

```sh
pip install websockets
export HA_URL="http://homeassistant.local:8123"
export HA_TOKEN="<long-lived access token>"   # Profile → Security
python scripts/rename_entities.py             # dry run: prints the plan
python scripts/rename_entities.py --apply     # performs the renames
```

It matches every entity by the bridge's `unique_id`
(`<bms_name>_device_<object_id>`), never by its current id, so it works whatever
scheme the install ended up with, and leaves entities that already match alone.
Home Assistant moves recorded history and statistics along with each rename, but
it does **not** update automations, scripts, scenes, template sensors or
hand-written dashboards — those keep referencing the old ids and must be edited
by hand. The add-on's own dashboard follows the new ids on its next restart.

## Write tiers

Writing settings back to the BMS is gated by two add-on options, both **off**
by default. Turning either on is an explicit acknowledgement of responsibility
for the cell pack's electrical and thermal safety:

- **`enable_basic_writes`** — routine, low-risk: charge / discharge / balance
  switches, balance trigger voltage, SoC display mapping, request-charge /
  request-float voltages, smart-sleep tuning.
- **`enable_safety_writes`** — protection thresholds: cell OVP / UVP, max
  charge / discharge current, OCP delays, charge / discharge under-temperature
  / over-temperature thresholds and recoveries, power-tube OTP, cell count.

A rejected write (out-of-range value, BMS Modbus exception, transport failure)
publishes a JSON message on `<bms_name>/error`:

```json
{"param": "max_charge_current", "reason": "value 700.0 outside [0, 600]"}
```

## Behavioural guarantees

For RS485 (`serial` / `tcp`) with active polling:

- **Standard Modbus framing.** Wire-level framing, CRC, and transaction
  serialisation are handled by `pymodbus`. The reply length is mathematically
  determined by the request, so the byte-stream desync failure mode that
  plagued frame-based JK protocols cannot occur here.
- **Cell-count aware.** Statistics (average, min, max, delta) are computed
  over the cells the BMS reports as present via its cell-present bitmap at
  register `0x1220`.
- **Cell delta is `max − min`**, computed from the populated cells.
- **Hardcoded baud rate.** Serial baud is fixed at 115200, not exposed as a
  user-tunable option, to prevent misconfiguration.
- **Graceful degradation.** Real-time data is read in three Modbus blocks
  (`0x1200/120`, `0x1278/50`, `0x12F0/16`). Failures of the second or third
  block are non-fatal — the bridge fills zeros for the missing fields and
  publishes whatever it has.
