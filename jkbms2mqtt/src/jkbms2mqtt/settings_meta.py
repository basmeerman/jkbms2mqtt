"""Labels for every BMS setting and diagnostic field (BBC spec v1.3 §6, contract C4).

Pure data, standard library plus the entity table only, so the dashboard
generator can import it without the bridge's runtime dependencies.

Each setting row shows an English main label and, below it, the label the JK
app uses (``bms_label``), joined through the fixed ``source_key`` (the entity
``object_id``), never through list position or a guessed abbreviation.

BMS labels (decision B6, profile ``jk_pb_app_onvolt_2025_06``): taken from the
spec §6 inventory and checked on 2026-12-01 against the primary source the
spec cites, the original JK app screenshots in the OnVOLT "BMS JK Inverter"
English manual (June 2025): page 6 shows the Settings tab (Basic / Advance
Settings), page 7 the Control tab switches. All 37 labels appear there
verbatim. The units shown in the app (e.g. ``(V)``) are not part of the
label: the unit sits with the value. A profile describes one app/model
family; another firmware may word things differently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

SettingGroup = Literal[
    "Basic switches", "Basic settings", "Safety thresholds", "Additional BMS switches",
]
DiagnosticGroup = Literal["Diagnostics", "Nameplate", "Temperatures", "Cell statistics"]

BMS_LABEL_PROFILE: Final = "jk_pb_app_onvolt_2025_06"
_MANUAL: Final = "OnVOLT BMS JK Inverter EN manual (2025-06)"
SOURCE_SETTINGS_TAB: Final = (
    f"{_MANUAL} p.6, JK app Settings tab; via BBC spec v1.3 §6 [12]"
)
SOURCE_CONTROL_TAB: Final = (
    f"{_MANUAL} p.7, JK app Control tab; via BBC spec v1.3 §6 [12]"
)
BMS_LABEL_NOT_VERIFIED: Final = "BMS label not verified"


@dataclass(frozen=True, slots=True)
class SettingMeta:
    source_key: str                 # == entities.WritableEntity / PackedBitEntity object_id
    group: SettingGroup
    label: str                      # English main label
    bms_label: str | None           # None => UI shows BMS_LABEL_NOT_VERIFIED
    bms_label_source: str | None
    bms_label_profile: str | None
    unit: str | None
    # False where the bridge's own decoding is unverified (the packed-bit
    # switches, entities.PACKED_BIT_ENTITIES): the UI shows "Not verified".
    verified: bool = True


def _s(key: str, group: SettingGroup, label: str, bms_label: str, unit: str | None, *,
       control_tab: bool = False, verified: bool = True) -> SettingMeta:
    return SettingMeta(
        source_key=key, group=group, label=label, bms_label=bms_label,
        bms_label_source=SOURCE_CONTROL_TAB if control_tab else SOURCE_SETTINGS_TAB,
        bms_label_profile=BMS_LABEL_PROFILE, unit=unit, verified=verified,
    )


_SW: Final = "Basic switches"
_BS: Final = "Basic settings"
_ST: Final = "Safety thresholds"
_AX: Final = "Additional BMS switches"

# Spec §6 order.
SETTINGS_META: Final[tuple[SettingMeta, ...]] = (
    _s("charging_switch", _SW, "Charging", "Charge", None, control_tab=True),
    _s("discharging_switch", _SW, "Discharging", "Discharge", None, control_tab=True),
    _s("balance_switch", _SW, "Balancing", "Balance", None, control_tab=True),
    _s("smart_sleep_voltage", _BS, "Smart sleep voltage", "Vol. Smart Sleep", "V"),
    _s("balance_trigger_voltage", _BS, "Balance trigger voltage", "Balance Trig. Volt.", "V"),
    _s("balance_starting_voltage", _BS, "Balance starting voltage", "Start Balance Volt.", "V"),
    _s("max_balance_current", _BS, "Maximum balance current", "Max Balance Cur.", "A"),
    _s("cell_soc100_voltage", _BS, "Cell voltage at 100% SoC", "SOC-100% Volt.", "V"),
    _s("cell_soc0_voltage", _BS, "Cell voltage at 0% SoC", "SOC-0% Volt.", "V"),
    _s("cell_request_charge_voltage", _BS, "Charge voltage request", "Vol. Cell RCV", "V"),
    _s("cell_request_float_voltage", _BS, "Float voltage request", "Vol. Cell RFV", "V"),
    _s("cell_voltage_undervoltage_protection", _ST, "Cell undervoltage protection", "Cell UVP", "V"),
    _s("cell_voltage_undervoltage_recovery", _ST, "Cell undervoltage recovery", "Cell UVPR", "V"),
    _s("cell_voltage_overvoltage_protection", _ST, "Cell overvoltage protection", "Cell OVP", "V"),
    _s("cell_voltage_overvoltage_recovery", _ST, "Cell overvoltage recovery", "Cell OVPR", "V"),
    _s("power_off_voltage", _ST, "Power-off voltage", "Power Off Vol.", "V"),
    _s("max_charge_current", _ST, "Maximum charge current", "Continued Charge Curr.", "A"),
    _s("charge_overcurrent_protection_delay", _ST, "Charge overcurrent delay",
       "Charge OCP Delay", "s"),
    _s("charge_overcurrent_protection_recovery_time", _ST, "Charge overcurrent recovery time",
       "Charge OCPR Time", "s"),
    _s("max_discharge_current", _ST, "Maximum discharge current", "Continued Discharge Curr.", "A"),
    _s("discharge_overcurrent_protection_delay", _ST, "Discharge overcurrent delay",
       "Discharge OCP Delay", "s"),
    _s("discharge_overcurrent_protection_recovery_time", _ST, "Discharge overcurrent recovery time",
       "Discharge OCPR Time", "s"),
    _s("short_circuit_protection_delay_us", _ST, "Short-circuit protection delay", "SCP Delay", "µs"),
    _s("short_circuit_protection_recovery_time", _ST, "Short-circuit recovery time", "SCPR Time", "s"),
    _s("discharge_overtemperature_protection", _ST, "Discharge overtemperature protection",
       "Discharge OTP", "°C"),
    _s("discharge_overtemperature_protection_recovery", _ST, "Discharge overtemperature recovery",
       "Discharge OTPR", "°C"),
    _s("charge_overtemperature_protection", _ST, "Charge overtemperature protection",
       "Charge OTP", "°C"),
    _s("charge_overtemperature_protection_recovery", _ST, "Charge overtemperature recovery",
       "Charge OTPR", "°C"),
    _s("charge_undertemperature_protection", _ST, "Charge undertemperature protection",
       "Charge UTP", "°C"),
    _s("charge_undertemperature_protection_recovery", _ST, "Charge undertemperature recovery",
       "Charge UTPR", "°C"),
    _s("power_tube_overtemperature_protection", _ST, "MOSFET overtemperature protection",
       "MOS OTP", "°C"),
    _s("power_tube_overtemperature_protection_recovery", _ST, "MOSFET overtemperature recovery",
       "MOS OTPR", "°C"),
    _s("cell_count", _ST, "Cell count", "Cell Count", None),
    _s("pack_capacity_setting", _ST, "Pack capacity", "Battery Capacity", "Ah"),
    # Bit positions in 0x1114 not confirmed on hardware (entities.py, PLAN §2 A1).
    _s("smart_sleep_switch", _AX, "Smart sleep", "Smart Sleep On", None,
       control_tab=True, verified=False),
    _s("disable_pcl_module_switch", _AX, "Disable PCL module", "Disable PCL Module", None,
       control_tab=True, verified=False),
    _s("timed_stored_data_switch", _AX, "Timed stored data", "Timed Stored Data", None,
       control_tab=True, verified=False),
)


@dataclass(frozen=True, slots=True)
class DiagnosticMeta:
    """A read-only field shown under the settings on a pack page.

    ``source_key`` is the read-only entity ``object_id``; a per-cell field
    uses the template ``cell_{n}_…`` with ``per_cell`` True.
    ``in_spec_table`` marks the 12 fields of the spec §6 diagnostics table;
    the others are the extra fields the code has (PLAN §2 A6).
    """

    source_key: str
    group: DiagnosticGroup
    label: str
    unit: str | None
    verified: bool = True
    per_cell: bool = False
    in_spec_table: bool = False


def _d(key: str, group: DiagnosticGroup, label: str, unit: str | None, *,
       spec: bool = False, verified: bool = True, per_cell: bool = False) -> DiagnosticMeta:
    return DiagnosticMeta(source_key=key, group=group, label=label, unit=unit,
                          verified=verified, per_cell=per_cell, in_spec_table=spec)


DIAGNOSTICS_META: Final[tuple[DiagnosticMeta, ...]] = (
    # Spec §6 table, in its order.
    _d("soh_percentage", "Diagnostics", "State of health", "%", spec=True),
    _d("cycle_count", "Diagnostics", "Cycle count", None, spec=True),
    _d("total_cycle_capacity_ah", "Diagnostics", "Cycle capacity", "Ah", spec=True),
    _d("remaining_capacity_ah", "Diagnostics", "Remaining capacity", "Ah", spec=True),
    _d("nominal_capacity_ah", "Diagnostics", "Nominal capacity", "Ah", spec=True),
    _d("total_runtime", "Diagnostics", "Runtime", "s", spec=True),
    _d("present_cell_count", "Diagnostics", "Cells present", None, spec=True),
    _d("alarm_bits", "Diagnostics", "Alarm bits", None, spec=True),
    _d("bms_model", "Nameplate", "Model", None, spec=True),
    _d("hw_version", "Nameplate", "Hardware version", None, spec=True),
    _d("sw_version", "Nameplate", "Software version", None, spec=True),
    _d("serial_number", "Nameplate", "Serial number", None, spec=True),
    # Extra fields in the code (PLAN §2 A6).
    _d("alarms", "Diagnostics", "Alarms", None),
    _d("switch_balance", "Diagnostics", "Balancing state", None),
    _d("last_seen", "Diagnostics", "Last seen", None),
    _d("heating", "Diagnostics", "Heating", None, verified=False),
    _d("heating_current", "Diagnostics", "Heating current", "A", verified=False),
    _d("mos_temp", "Temperatures", "MOSFET temperature", "°C"),
    _d("probe_1_temp", "Temperatures", "Probe 1 temperature", "°C"),
    _d("probe_2_temp", "Temperatures", "Probe 2 temperature", "°C"),
    _d("probe_3_temp", "Temperatures", "Probe 3 temperature", "°C"),
    _d("probe_4_temp", "Temperatures", "Probe 4 temperature", "°C"),
    _d("probe_5_temp", "Temperatures", "Probe 5 temperature", "°C"),
    _d("cell_voltage_average", "Cell statistics", "Average cell voltage", "V"),
    _d("cell_voltage_delta", "Cell statistics", "Cell voltage delta", "V"),
    _d("cell_voltage_max_value", "Cell statistics", "Maximum cell voltage", "V"),
    _d("cell_voltage_min_value", "Cell statistics", "Minimum cell voltage", "V"),
    _d("cell_voltage_max_number", "Cell statistics", "Highest cell number", None),
    _d("cell_voltage_min_number", "Cell statistics", "Lowest cell number", None),
    # cell_{n}_ohm is the balance-lead (wire) resistance the app shows under
    # "Con. Wire Res.", not the cell's internal resistance (spec §4, PLAN A5).
    _d("cell_{n}_ohm", "Cell statistics", "Wire resistance", "Ω", per_cell=True),
)

# Read-only fields shown on the pack card rather than in the diagnostics list.
PACK_CARD_KEYS: Final[tuple[str, ...]] = (
    "total_voltage", "total_current", "soc_percentage", "balance_current",
    "switch_charge", "switch_discharge", "cell_{n}_volt",
)

# Never shown in any UI: DC power (spec §1, UI-01).
UI_EXCLUDED_KEYS: Final[tuple[str, ...]] = ("total_power",)


@dataclass(frozen=True, slots=True)
class BleSettingMeta:
    """A BMS setting only the bluetooth protocol reads (``jk_ble`` field ``key``).

    Shown on the pack page only when the bridge runs on bluetooth, in an
    existing settings group. No JK app label has been verified against a
    primary source for these, so the UI shows "BMS label not verified".
    ``read_only`` is the row's reason when the bridge never writes the setting
    (owner decision 2026-12-17: communication, port mode, emergency, GPS locks).
    """

    key: str
    group: SettingGroup
    label: str
    unit: str | None
    read_only: str | None = None


def _b(key: str, group: SettingGroup, label: str, unit: str | None = None, *,
       read_only: str | None = None) -> BleSettingMeta:
    return BleSettingMeta(key=key, group=group, label=label, unit=unit, read_only=read_only)


_COMMS_RO: Final = "Read-only: communication setting"
_EMERGENCY_RO: Final = "Read-only: emergency function"
_GPS_RO: Final = "Read-only: locks a MOSFET"

# Tiers come from the catalog (owner-approved 2026-12-17); order within a group
# follows the JK app's grouping as far as the catalog shows it.
BLE_SETTINGS_META: Final[tuple[BleSettingMeta, ...]] = (
    _b("cell_request_charge_voltage_time", _BS, "Charge voltage request time (absorption)", "h"),
    _b("cell_request_float_voltage_time", _BS, "Float voltage request time", "h"),
    _b("re_bulk_soc", _BS, "Re-bulk state of charge", "%"),
    _b("smart_sleep_delay", _BS, "Smart sleep delay", "h"),
    _b("discharge_precharge_time", _ST, "Discharge precharge time", "s"),
    _b("discharge_undertemperature_protection", _ST, "Discharge undertemperature protection", "°C"),
    _b("discharge_undertemperature_protection_recovery", _ST,
       "Discharge undertemperature recovery", "°C"),
    _b("heating_start_temperature", _ST, "Heating start temperature", "°C"),
    _b("heating_stop_temperature", _ST, "Heating stop temperature", "°C"),
    _b("charging_float_mode_switch", _AX, "Charging float mode"),
    _b("display_always_on_switch", _AX, "Display always on"),
    _b("heating_switch", _AX, "Heating"),
    _b("disable_temperature_sensors_switch", _AX, "Disable temperature sensors"),
    _b("discharge_overcurrent_protection_2_switch", _AX, "Discharge overcurrent protection II"),
    _b("discharge_overcurrent_protection_3_switch", _AX, "Discharge overcurrent protection III"),
    _b("dry_contact_alarm_intermittent_switch", _AX, "Dry contact alarm intermittent"),
    _b("multiplexed_port_rs485", _AX, "Multiplexed port: RS485 (off: CAN)", read_only=_COMMS_RO),
    _b("emergency_button_trigger_switch", _AX, "Emergency button trigger", read_only=_EMERGENCY_RO),
    _b("gps_locked_charging_switch", _AX, "GPS locked charging", read_only=_GPS_RO),
    _b("gps_locked_discharging_switch", _AX, "GPS locked discharging", read_only=_GPS_RO),
)

# OWNER_DECISIONS_V3 D3: the charge setpoints shown first class (as read back),
# RS485-shared voltages first, then the BLE-only durations.
PRIORITY_SETPOINTS: Final[tuple[str, ...]] = (
    "cell_request_charge_voltage", "cell_request_float_voltage", "cell_soc100_voltage",
    "cell_request_charge_voltage_time", "cell_request_float_voltage_time",
)


def ble_setting_meta(key: str) -> BleSettingMeta:
    """The metadata of one BLE-only setting; ``KeyError`` for an unknown key."""
    for meta in BLE_SETTINGS_META:
        if meta.key == key:
            return meta
    raise KeyError(key)


def setting_meta(source_key: str) -> SettingMeta:
    """The metadata for one setting; ``KeyError`` for an unknown key."""
    for meta in SETTINGS_META:
        if meta.source_key == source_key:
            return meta
    raise KeyError(source_key)
