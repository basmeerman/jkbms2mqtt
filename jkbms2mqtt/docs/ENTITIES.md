# Entity reference

Every MQTT entity the add-on publishes for each BMS, with its topic, unit,
display precision, access state, and the **HA device-page section** it lands
in. These entities exist with every protocol; the extra Bluetooth entities are
listed in [`jk-ble-gateway/BLE_FIELD_MATRIX.md`](../../jk-ble-gateway/BLE_FIELD_MATRIX.md).
Every register offset and encoding is calibrated against
[`specifications/BMS.RS485.Modbus.V1.1.pdf`](specifications/BMS.RS485.Modbus.V1.1.pdf)
(see [`specifications/README.md`](specifications/README.md)); deviations are
documented in [`FIELD_AUDIT.md`](FIELD_AUDIT.md).

## HA device-page sections

Each entity is published with an `entity_category` so the Home Assistant
device page sorts it into one of four sections:

| Section | `entity_category` | Used for |
|---|---|---|
| **Sensors** | (none) | Primary read-only telemetry — the values you check on the device page every day |
| **Controls** | (none) | A writable entity with no category. Currently empty: the charging / discharging / balance switches are spec-defined configuration parameters (they tune device behaviour rather than being the pack's main power switch), so they land under **Configuration** instead. |
| **Configuration** | `config` | The `…_control` entity of every setting and packed-bit toggle; settable thresholds, current limits, OTP / UTP thresholds, etc. Always present, and operable while its write tier is on. |
| **Diagnostics** | `diagnostic` | Read-only debug / lifetime / static info: model, hw, sw, serial number, cycle count, cycle capacity, runtime, SoH, raw alarm bitmap, present cell count, per-cell internal resistances. Also the read-only twin of every setting: Home Assistant does not allow `config` on sensors. |

A write tier never adds or removes an entity. On every start the bridge clears
the retained discovery configs of cells above the present cell count and of
unverified entities while `debug_unverified_fields` is off.

See HA's own definition at
[developers.home-assistant.io/docs/core/entity/#categorizing-entities](https://developers.home-assistant.io/docs/core/entity/#categorizing-entities).

## MQTT topic naming

Every pack topic is `<bms_name>/<suffix>`. `<bms_name>` is
`<bms_name_prefix>_<address>`: the prefix defaults to `BMS`, the address is the
bus address (DIP switches). `bms_ids: 1,2,3` gives `BMS_1/…`, `BMS_2/…`,
`BMS_3/…`; a JK master is `BMS_0/…`. The Home Assistant device id is
`BMS_<address>_device`. The suffixes follow the convention widely used in other
JK BMS integrations for Home Assistant.

Each writable setting has two topics:

- state: `<bms_name>/control/<param>`
- command: `<bms_name>/control/<param>/set`

The discovery payload carries the `min` / `max` / `step` bounds. A command for a
write tier that is off is rejected; see [Writes](../DOCS.md#writes). Topics that
do not belong to one entity are under [Service topics](#service-topics).

## Entity ids

Home Assistant derives every id from the device name plus the entity name
(`has_entity_name`), so `BMS_1` + "Total voltage" becomes
`sensor.bms_1_total_voltage`. The bridge sends the same id as
`default_entity_id`, which keeps the device's area out of new ids.

Renaming an entity changes its id for *new* installs only: HA never renames an
entity it has already registered.

The **Description** columns in the tables further down are documentation, not
the HA name. The names and the ids they produce are listed here, for `BMS_1`:

| Object id | Entity name | Entity id |
|---|---|---|
| **Live telemetry** | | |
| `total_voltage` | Total voltage | `sensor.bms_1_total_voltage` |
| `total_current` | Total current | `sensor.bms_1_total_current` |
| `total_power` | Total power | `sensor.bms_1_total_power` |
| `soc_percentage` | State of charge | `sensor.bms_1_state_of_charge` |
| `soh_percentage` | State of health | `sensor.bms_1_state_of_health` |
| `remaining_capacity_ah` | Remaining capacity | `sensor.bms_1_remaining_capacity` |
| `nominal_capacity_ah` | Nominal capacity | `sensor.bms_1_nominal_capacity` |
| `cycle_count` | Cycle count | `sensor.bms_1_cycle_count` |
| `balance_current` | Balance current | `sensor.bms_1_balance_current` |
| `mos_temp` | MOSFET temperature | `sensor.bms_1_mosfet_temperature` |
| `probe_1_temp` … `probe_5_temp` | Probe 1 … 5 temperature | `sensor.bms_1_probe_1_temperature` … |
| `total_runtime` | Runtime | `sensor.bms_1_runtime` |
| `total_cycle_capacity_ah` | Cycle capacity | `sensor.bms_1_cycle_capacity` |
| `alarm_bits` | Alarm bits | `sensor.bms_1_alarm_bits` |
| `alarms` | Alarms | `sensor.bms_1_alarms` |
| **Live binary** | | |
| `switch_charge` | Charge MOSFET state | `binary_sensor.bms_1_charge_mosfet_state` |
| `switch_discharge` | Discharge MOSFET state | `binary_sensor.bms_1_discharge_mosfet_state` |
| `switch_balance` | Balancing state | `binary_sensor.bms_1_balancing_state` |
| **Cell statistics** | | |
| `cell_voltage_average` | Average cell voltage | `sensor.bms_1_average_cell_voltage` |
| `cell_voltage_delta` | Cell voltage delta | `sensor.bms_1_cell_voltage_delta` |
| `cell_voltage_max_value` | Maximum cell voltage | `sensor.bms_1_maximum_cell_voltage` |
| `cell_voltage_min_value` | Minimum cell voltage | `sensor.bms_1_minimum_cell_voltage` |
| `cell_voltage_max_number` | Highest cell number | `sensor.bms_1_highest_cell_number` |
| `cell_voltage_min_number` | Lowest cell number | `sensor.bms_1_lowest_cell_number` |
| `present_cell_count` | Cells present | `sensor.bms_1_cells_present` |
| **Per cell (n = 1..16)** | | |
| `cell_<n>_volt` | Cell `<n>` voltage | `sensor.bms_1_cell_<n>_voltage` |
| `cell_<n>_ohm` | Cell `<n>` resistance | `sensor.bms_1_cell_<n>_resistance` |
| **Static / nameplate** | | |
| `bms_model` | Model | `sensor.bms_1_model` |
| `hw_version` | Hardware version | `sensor.bms_1_hardware_version` |
| `sw_version` | Software version | `sensor.bms_1_software_version` |
| `serial_number` | Serial number | `sensor.bms_1_serial_number` |
| **Bridge** | | |
| `last_seen` | Last seen | `sensor.bms_1_last_seen` |

Each setting is published twice: a read-only twin that always exists, and a
control. Both exist permanently; the write tier only decides whether the
control is available (Home Assistant greys out and refuses to operate an
unavailable control). The control's object id
and name carry a `control` suffix, so it gets its own entity id — e.g.
`number.bms_1_maximum_charge_current_control` next to
`sensor.bms_1_maximum_charge_current`. The read-only ids below never change:

| Object id | Entity name | Entity id (read-only twin) |
|---|---|---|
| `smart_sleep_voltage` | Smart sleep voltage | `sensor.bms_1_smart_sleep_voltage` |
| `balance_trigger_voltage` | Balance trigger voltage | `sensor.bms_1_balance_trigger_voltage` |
| `balance_starting_voltage` | Balance starting voltage | `sensor.bms_1_balance_starting_voltage` |
| `max_balance_current` | Maximum balance current | `sensor.bms_1_maximum_balance_current` |
| `cell_soc100_voltage` | Cell voltage at 100% SoC | `sensor.bms_1_cell_voltage_at_100_soc` |
| `cell_soc0_voltage` | Cell voltage at 0% SoC | `sensor.bms_1_cell_voltage_at_0_soc` |
| `cell_request_charge_voltage` | Charge voltage request | `sensor.bms_1_charge_voltage_request` |
| `cell_request_float_voltage` | Float voltage request | `sensor.bms_1_float_voltage_request` |
| `charging_switch` | Charging | `binary_sensor.bms_1_charging` |
| `discharging_switch` | Discharging | `binary_sensor.bms_1_discharging` |
| `balance_switch` | Balancing | `binary_sensor.bms_1_balancing` |
| `cell_voltage_undervoltage_protection` | Cell undervoltage protection | `sensor.bms_1_cell_undervoltage_protection` |
| `cell_voltage_undervoltage_recovery` | Cell undervoltage recovery | `sensor.bms_1_cell_undervoltage_recovery` |
| `cell_voltage_overvoltage_protection` | Cell overvoltage protection | `sensor.bms_1_cell_overvoltage_protection` |
| `cell_voltage_overvoltage_recovery` | Cell overvoltage recovery | `sensor.bms_1_cell_overvoltage_recovery` |
| `power_off_voltage` | Power-off voltage | `sensor.bms_1_power_off_voltage` |
| `max_charge_current` | Maximum charge current | `sensor.bms_1_maximum_charge_current` |
| `charge_overcurrent_protection_delay` | Charge overcurrent delay | `sensor.bms_1_charge_overcurrent_delay` |
| `charge_overcurrent_protection_recovery_time` | Charge overcurrent recovery time | `sensor.bms_1_charge_overcurrent_recovery_time` |
| `max_discharge_current` | Maximum discharge current | `sensor.bms_1_maximum_discharge_current` |
| `discharge_overcurrent_protection_delay` | Discharge overcurrent delay | `sensor.bms_1_discharge_overcurrent_delay` |
| `discharge_overcurrent_protection_recovery_time` | Discharge overcurrent recovery time | `sensor.bms_1_discharge_overcurrent_recovery_time` |
| `short_circuit_protection_delay_us` | Short-circuit protection delay | `sensor.bms_1_short_circuit_protection_delay` |
| `short_circuit_protection_recovery_time` | Short-circuit recovery time | `sensor.bms_1_short_circuit_recovery_time` |
| `charge_overtemperature_protection` | Charge overtemperature protection | `sensor.bms_1_charge_overtemperature_protection` |
| `charge_overtemperature_protection_recovery` | Charge overtemperature recovery | `sensor.bms_1_charge_overtemperature_recovery` |
| `discharge_overtemperature_protection` | Discharge overtemperature protection | `sensor.bms_1_discharge_overtemperature_protection` |
| `discharge_overtemperature_protection_recovery` | Discharge overtemperature recovery | `sensor.bms_1_discharge_overtemperature_recovery` |
| `charge_undertemperature_protection` | Charge undertemperature protection | `sensor.bms_1_charge_undertemperature_protection` |
| `charge_undertemperature_protection_recovery` | Charge undertemperature recovery | `sensor.bms_1_charge_undertemperature_recovery` |
| `power_tube_overtemperature_protection` | MOSFET overtemperature protection | `sensor.bms_1_mosfet_overtemperature_protection` |
| `power_tube_overtemperature_protection_recovery` | MOSFET overtemperature recovery | `sensor.bms_1_mosfet_overtemperature_recovery` |
| `cell_count` | Cell count | `sensor.bms_1_cell_count` |
| `pack_capacity_setting` | Pack capacity | `sensor.bms_1_pack_capacity` |

## Access states

| State | Meaning |
|---|---|
| **Read-only** | Published as an HA sensor / binary sensor. Cannot be changed from HA. |
| **Read / write (basic)** | Status sensor plus a `…_control` `number` / `switch` entity, both always present. The control is available when `enable_basic_writes: true`. |
| **Read / write (safety)** | Status sensor plus a `…_control` `number` entity, both always present. The control is available when `enable_safety_writes: true`. |
| **Unverified** | Modbus register offset has not been confirmed against real hardware. Hidden by default; set `debug_unverified_fields: true` to surface them for experimentation. Marked ⚠ below. |

A write to a parameter whose tier is disabled is rejected with a structured
error message on `<bms_name>/error`, e.g.:

```json
{"param": "max_charge_current", "reason": "write rejected: enable_safety_writes is off; enable it in the add-on configuration to modify this parameter"}
```

This way the BMS settings are always observable from HA, but mutation is gated
behind an explicit configuration choice — protecting the pack from accidental
or unauthorised changes.

All topics below are relative to `<bms_name>/` (e.g. `BMS_1/Total_Voltage_V`).
For writable entities the same topic carries the current setting value;
commanding a new value posts to `<topic>/set`.

## Read-only telemetry

### Pack-level (live)

| Topic suffix | Object id | Unit | Decimals | HA section | Description |
|---|---|---|---|---|---|
| `Total_Voltage_V` | `total_voltage` | V | 3 | Sensors | Total pack voltage |
| `Total_Current_A` | `total_current` | A | 3 | Sensors | Pack current (signed; − = discharge) |
| `Total_Power_W` | `total_power` | W | 1 | Sensors | Pack power (signed) |
| `SOC_percentage` | `soc_percentage` | % | 0 | Sensors | State of charge |
| `SOH_percentage` | `soh_percentage` | % | 0 | **Diagnostics** | State of health |
| `Remaining_Capacity_Ah` | `remaining_capacity_ah` | Ah | 2 | Sensors | Remaining capacity |
| `Battery_Capacity_Ah` | `nominal_capacity_ah` | Ah | 2 | Sensors | Nominal capacity |
| `Cycle_Count` | `cycle_count` | — | 0 | **Diagnostics** | Charge-cycle count |
| `Cycle_Capacity_Ah` | `total_cycle_capacity_ah` | Ah | 2 | **Diagnostics** | Lifetime accumulated charge throughput |
| `Total_runtime` | `total_runtime` | s | 0 | **Diagnostics** | Time since BMS power-on |
| `Balance_current` | `balance_current` | A | 3 | Sensors | Cell-balance current |
| `Mos_temp` | `mos_temp` | °C | 1 | Sensors | MOSFET temperature |
| `Probe_1_temp` … `Probe_5_temp` | `probe_1_temp` … `probe_5_temp` | °C | 1 | Sensors | External probe temperatures |
| `Heating_Current` ⚠ | `heating_current` | A | 3 | **Diagnostics** | Heating-element current — unverified |
| `alarm_bits` | `alarm_bits` | — | 0 | **Diagnostics** | Raw 32-bit alarm bitmap |
| `alarms` | `alarms` | — | — | Sensors | Active alarms, comma-separated |

### Pack-level (binary)

| Topic suffix | Object id | HA section | Description |
|---|---|---|---|
| `Switch_Charge` | `switch_charge` | Sensors | Charge MOSFET reported state |
| `Switch_Discharge` | `switch_discharge` | Sensors | Discharge MOSFET reported state |
| `Switch_Balance` | `switch_balance` | Sensors | Balance reported state |
| `Heating` ⚠ | `heating` | Sensors | Heating-element on/off (PB-series only) — unverified |

### Cell statistics

| Topic suffix | Object id | Unit | Decimals | HA section | Description |
|---|---|---|---|---|---|
| `cell_voltage_average` | `cell_voltage_average` | V | 3 | Sensors | Average cell voltage (populated cells) |
| `cell_voltage_delta` | `cell_voltage_delta` | V | 3 | Sensors | Max − min cell voltage |
| `cell_voltage_max_value` | `cell_voltage_max_value` | V | 3 | Sensors | Highest cell voltage |
| `cell_voltage_min_value` | `cell_voltage_min_value` | V | 3 | Sensors | Lowest cell voltage |
| `cell_voltage_max_number` | `cell_voltage_max_number` | — | 0 | Sensors | 1-indexed cell with highest voltage |
| `cell_voltage_min_number` | `cell_voltage_min_number` | — | 0 | Sensors | 1-indexed cell with lowest voltage |
| `present_cell_count` | `present_cell_count` | — | 0 | **Diagnostics** | Number of cells the BMS reports as present |

### Per cell (1..N, where N = `present_cell_count`)

| Topic suffix | Object id | Unit | Decimals | HA section | Description |
|---|---|---|---|---|---|
| `Cell_<n>_volt` | `cell_<n>_volt` | V | 3 | Sensors | Cell `n` voltage |
| `Cell_<n>_ohm` | `cell_<n>_ohm` | Ω | 3 | **Diagnostics** | Cell `n` internal resistance |

### Static / nameplate

| Topic suffix | Object id | HA section | Description |
|---|---|---|---|
| `bms` | `bms_model` | **Diagnostics** | BMS model identifier |
| `fw` | `hw_version` | **Diagnostics** | Hardware version |
| `sw` | `sw_version` | **Diagnostics** | Software / firmware version |
| `serialnb` | `serial_number` | **Diagnostics** | Serial number |

### Freshness (bridge-generated)

| Topic suffix | Object id | Device class | HA section | Description |
|---|---|---|---|---|
| `Last_seen` | `last_seen` | `timestamp` | Sensors | Bridge time (UTC, ISO 8601) of the last successful realtime poll of this BMS. Retained. |

`Last_seen` only moves when the realtime block read succeeds, so its age is the
age of every telemetry value above. It is published retained, so the age stays
correct across bridge and Home Assistant restarts.

## Availability

Every entity except `last_seen` follows two retained topics and is available only
while both say `online`:

- `jkbms2mqtt/availability` — the bridge's MQTT last-will;
- `<bms_name>/availability` — the pack's data is current. A pack that stops
  answering becomes **unavailable**.

A `…_control` entity also needs its write tier to be on. `last_seen` ignores all
of them and keeps showing when data was last received. HA's own `last_updated`
only changes when the value changes, so it cannot tell a steady reading from a
stale one.

## Read / write — basic tier

The read-only twins land in HA's **Diagnostics** section; their `…_control`
entities land in **Configuration**, available while the tier is on.
All addresses calibrated against spec V1.1 and verified against
`scripts/captures/BMS_1.txt`. The addresses below are the ones used on the wire
(block base + spec byte). The three primary on/off controls
(`charging_switch` / `discharging_switch` / `balance_switch`) are also
configuration-tier per the spec — they tune device behaviour rather than
being the device's main on/off switch.

| Topic suffix | Object id | Unit | Description |
|---|---|---|---|
| `control/smart_sleep_voltage` | `smart_sleep_voltage` | V | Cell voltage below which the BMS enters smart sleep |
| `control/balance_trigger_voltage` | `balance_trigger_voltage` | V | Cell-delta voltage that triggers balancing |
| `control/cell_soc100_voltage` | `cell_soc100_voltage` | V | Cell voltage representing 100 % SoC |
| `control/cell_soc0_voltage` | `cell_soc0_voltage` | V | Cell voltage representing 0 % SoC |
| `control/cell_request_charge_voltage` | `cell_request_charge_voltage` | V | Cell voltage requested from charger |
| `control/cell_request_float_voltage` | `cell_request_float_voltage` | V | Cell float voltage requested |
| `control/max_balance_current` | `max_balance_current` | A | Maximum balance current (hardware-capped at 10 A) |
| `control/charging_switch` | `charging_switch` | — | Enable / disable the charge MOSFET (spec byte 0x70 → 0x1070) |
| `control/discharging_switch` | `discharging_switch` | — | Enable / disable the discharge MOSFET (spec byte 0x74 → 0x1074) |
| `control/balance_switch` | `balance_switch` | — | Enable / disable active cell balancing (spec byte 0x78 → 0x1078) |
| `control/balance_starting_voltage` | `balance_starting_voltage` | V | Minimum cell voltage before balancing engages |

### Unverified packed-bit toggles (basic, hidden by default)

Read-only twins in **Diagnostics**; their `…_control` entities in
**Configuration** (`entity_category: config`), available while the tier is on. The
packed-bit register at `0x1114` holds several boolean flags. The bit positions
come from spec V1.1; writing them was tested on one pack
([HW_TESTBENCH.md](HW_TESTBENCH.md)), their effect was not. Marked `verified=False`; visible only when
`debug_unverified_fields: true`.

| Topic suffix | Object id | Description |
|---|---|---|
| `control/disable_pcl_module_switch` ⚠ | `disable_pcl_module_switch` | Disable pre-charge limit module — unverified |
| `control/smart_sleep_switch` ⚠ | `smart_sleep_switch` | Enable smart-sleep behaviour — unverified |
| `control/timed_stored_data_switch` ⚠ | `timed_stored_data_switch` | Enable periodic data storage in BMS RAM — unverified |

## Read / write — safety tier

The read-only twins land in HA's **Diagnostics** section; their `…_control`
entities land in **Configuration**, available while the tier is on.
All addresses and encodings verified against `scripts/captures/BMS_1.txt` and
the BMS app screenshots.

> **Warning** — wrong values here can damage cells, cause overcurrent, or pose
> a fire risk. Do not enable this tier unless you understand the consequences.

| Topic suffix | Object id | Unit | Description |
|---|---|---|---|
| `control/cell_voltage_undervoltage_protection` | `cell_voltage_undervoltage_protection` | V | Under-voltage protection threshold |
| `control/cell_voltage_undervoltage_recovery` | `cell_voltage_undervoltage_recovery` | V | UVP recovery threshold |
| `control/cell_voltage_overvoltage_protection` | `cell_voltage_overvoltage_protection` | V | Over-voltage protection threshold |
| `control/cell_voltage_overvoltage_recovery` | `cell_voltage_overvoltage_recovery` | V | OVP recovery threshold |
| `control/power_off_voltage` | `power_off_voltage` | V | Cell voltage at which the BMS powers off |
| `control/max_charge_current` | `max_charge_current` | A | Maximum charge current |
| `control/charge_overcurrent_protection_delay` | `charge_overcurrent_protection_delay` | s | Charge OCP trip delay |
| `control/charge_overcurrent_protection_recovery_time` | `charge_overcurrent_protection_recovery_time` | s | Charge OCP recovery time |
| `control/max_discharge_current` | `max_discharge_current` | A | Maximum discharge current |
| `control/discharge_overcurrent_protection_delay` | `discharge_overcurrent_protection_delay` | s | Discharge OCP trip delay |
| `control/discharge_overcurrent_protection_recovery_time` | `discharge_overcurrent_protection_recovery_time` | s | Discharge OCP recovery time |
| `control/short_circuit_protection_recovery_time` | `short_circuit_protection_recovery_time` | s | SCP recovery time |
| `control/discharge_overtemperature_protection` | `discharge_overtemperature_protection` | °C | Discharge OTP threshold |
| `control/discharge_overtemperature_protection_recovery` | `discharge_overtemperature_protection_recovery` | °C | Discharge OTP recovery |
| `control/charge_overtemperature_protection` | `charge_overtemperature_protection` | °C | Charge OTP threshold |
| `control/charge_overtemperature_protection_recovery` | `charge_overtemperature_protection_recovery` | °C | Charge OTP recovery |
| `control/charge_undertemperature_protection` | `charge_undertemperature_protection` | °C | Charge UTP threshold (lithium-plating risk) |
| `control/charge_undertemperature_protection_recovery` | `charge_undertemperature_protection_recovery` | °C | Charge UTP recovery |
| `control/power_tube_overtemperature_protection` | `power_tube_overtemperature_protection` | °C | MOSFET OTP threshold |
| `control/power_tube_overtemperature_protection_recovery` | `power_tube_overtemperature_protection_recovery` | °C | MOSFET OTP recovery |
| `control/cell_count` | `cell_count` | — | Number of cells in the pack |
| `control/pack_capacity_setting` | `pack_capacity_setting` | Ah | Configured pack capacity (drives SoC scaling) |
| `control/short_circuit_protection_delay_us` | `short_circuit_protection_delay_us` | µs | Short-circuit protection trip delay |

## Reading behaviour (RS485, active polling)

- Framing, CRC and transaction order are handled by `pymodbus`; the length of a
  reply follows from its request.
- Average, minimum, maximum and delta cover only the cells the BMS reports as
  present (bitmap at register `0x1220`). Delta is `max − min`.
- The baud rate is fixed at 115200 and is not an option.
- Real-time data is read in three blocks (`0x1200/120`, `0x1278/50`,
  `0x12F0/16`). If the second or third fails, its fields are filled with zeros
  and the rest is still published.

## Service topics

| Topic | Direction | Description |
|---|---|---|
| `<bms_name>/error` | Bridge → MQTT | Structured JSON error for rejected writes |
| `jkbms2mqtt/availability` | Bridge → MQTT | LWT `online` / `offline` for the bridge process; an availability topic of every entity except `last_seen` |
| `<bms_name>/availability` | Bridge → MQTT | `online` / `offline`: the pack's data is current |
| `jkbms2mqtt/basic_writes`, `jkbms2mqtt/safety_writes` | Bridge → MQTT | State of the write tiers |
| `jkbms2mqtt/mode` | Bridge → MQTT | `active_polling`, `passive_listening` or `bluetooth` |

## Fields not available over RS485

These fields appear in some other JK-BMS bridges but cannot be read through
the standard JK RS485 Modbus V1.0 / V1.1 register map (verified against
[`specifications/`](specifications/)). With `protocol: bluetooth` the bridge
publishes the ones the BLE frames carry
([BLE field matrix](../../jk-ble-gateway/BLE_FIELD_MATRIX.md)):

- `charge_status` / `charge_status_time` — the "Bulk / Float" FSM state the
  BMS app shows; not in V1.1 Modbus register map at any address.
- `emergency_time_countdown` — BLE-only state machine
- `smart_sleep_countdown` — BLE-only
- `balancer_status_bitmask` — fine-grained bitmask only on BLE (a single
  `Switch_Balance` boolean + `Balance_current` are provided)
- `can_protocols_enabled_bitmask` — BLE-only readback of an inverter-protocol
  configuration

`cell_type` (cell chemistry — LFP / NMC / LTO) is reported via the BLE
protocol but does not appear to have a stable Modbus register address across
firmware variants. Pending a verified register location it is not exposed.

`online_status` is not a register: whether a pack answers is exposed as its
availability and the `last_seen` timestamp (see
[Availability](#availability)).
