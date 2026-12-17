"""JK BMS BLE frames (JK02_24S / JK02_32S): the canonical field catalog and decoder.

A Python port of ``syssi/esphome-jk-bms`` @ ``aeb83c249c54bd10434fc01a78d9753d385c9d04``,
``components/jk_bms_ble/jk_bms_ble.cpp`` (cited ``cpp:<line>``), with the write
commands of ``number/__init__.py`` / ``switch/__init__.py`` (``number:<line>``,
``switch:<line>``), the option lists of ``select/__init__.py`` (``select:<line>``),
the error labels of ``__init__.py`` (``init:<line>``) and the command frame of
``command_queue.h`` (``queue:<line>``), all at that commit.

**Nothing here is verified on hardware.** Every offset, type and scale is
taken from the pinned source and cited per field; where the source only logs a
field (no entity upstream) the row says so in ``note`` and gets no Home
Assistant entity. A ``FIELDS`` row is the single definition of a field: the
decoder below, the bridge's entities (``ble_entities``), the ESP web page's
``field_table.js`` and ``BLE_FIELD_MATRIX.md`` are all derived from it.

Frames (cpp:969-1045): ``55 AA EB 90 <type> <counter> <payload> … <sum8>``, at
least 300 bytes; the checksum is byte 299, the sum of bytes 0..298 (cpp:448-456,
1001-1005). Type 0x01 settings, 0x02 cell info, 0x03 device info
(cpp:1019-1037). Multi-byte values are little endian (cpp:1048-1051).

The cell-info layout depends on the variant (cpp:1059-1064, 1104, 1167): JK02_32S
shifts the resistances and the cell-count bitmask by 16 bytes and everything
from byte 112 on by 32. Upstream configures the variant; it also derives it from
the device info's software version (major >= 11 -> JK02_32S, cpp:1999-2004),
which is what the bridge uses (``variant_for_software``).

Passwords: the device-info frame carries the device password (bytes 62-77),
a passcode (97-101) and the settings password (118-133) in plaintext
(cpp:2139-2142, 2157, 2166-2168). They are not fields of this catalog: the
decoder never reads them and ``redact`` zeroes them.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, unique
from typing import Final, Literal

from jkbms2mqtt.protocol.jk_settings import WriteTier, find_packed_bit, find_register

SYSSI_COMMIT: Final = "aeb83c249c54bd10434fc01a78d9753d385c9d04"
SYSSI_PATH: Final = "components/jk_bms_ble/"

FRAME_HEADER: Final = b"\x55\xaa\xeb\x90"  # cpp:970
FRAME_MIN_LEN: Final = 300  # cpp:58 MIN_RESPONSE_SIZE
FRAME_CHECKSUM_INDEX: Final = 299  # cpp:1001-1005: "the CRC is at position 300"
# Frames up to 384 bytes are seen in syssi's own test frames
# (tests/esp32-ble-v19-example-faker.yaml:31); anything longer is not a JK frame.
FRAME_MAX_LEN: Final = 512

FRAME_SETTINGS: Final = 0x01  # cpp:1019
FRAME_CELL_INFO: Final = 0x02  # cpp:1027
FRAME_DEVICE_INFO: Final = 0x03  # cpp:1036
FRAME_TYPES: Final = (FRAME_SETTINGS, FRAME_CELL_INFO, FRAME_DEVICE_INFO)

COMMAND_PREAMBLE: Final = b"\xaa\x55\x90\xeb"  # cpp:54
COMMAND_FRAME_SIZE: Final = 20  # cpp:55
COMMAND_PAYLOAD_SIZE: Final = 13  # queue:42, bytes 6-18
COMMAND_CELL_INFO: Final = 0x96  # cpp:43 (answered with the settings frame first, button:46-47)
COMMAND_DEVICE_INFO: Final = 0x97  # cpp:44

# Unconnected temperature probes report -2000 (cpp:34, 2431-2436): no value.
TEMPERATURE_NOT_CONNECTED: Final = -2000

# The BMS clock counts seconds from 2019-12-31 16:00:00 UTC (cpp:48-50).
JK_TIME_EPOCH: Final = 1577808000

# Byte ranges of the device-info frame that hold secrets (offset, length, what,
# citation). Never decoded, never published, zeroed by ``redact``.
REDACTED_RANGES: Final = (
    (62, 16, "device password", "cpp:2139-2142"),
    (97, 5, "passcode", "cpp:2156-2157"),
    (118, 16, "settings password", "cpp:2164-2170"),
)

# Commands the bridge never sends: actions that are not settings, the read
# requests reserved for the ESP, identity / password texts, calibrations,
# communication protocols and the emergency function (OWNER_DECISIONS_V3 D4,
# ESP_GATEWAY_DESIGN §4). Citations: button:47-59, text:43-54, number:236-243,
# switch:63/71/75/76, select:139-200, cpp:43-46 and the names at cpp:348-438.
DENIED_COMMANDS: Final[dict[int, str]] = {
    0x2A: "Multiplexed port mode (CAN/RS485)",
    0x31: "Emergency button trigger",
    0x35: "GPS locked charging",
    0x36: "GPS locked discharging",
    0x64: "Voltage calibration",
    0x65: "Shutdown",
    0x66: "Restart",
    0x67: "Current calibration",
    0x68: "Load Li-Ion preset",
    0x69: "Load LiFePO4 preset",
    0x6A: "Load LTO preset",
    0x6B: "Emergency",
    0x6C: "Time sync",
    0x6D: "Heating test",
    0x6E: "SOC calibration",
    0x6F: "SOH calibration",
    0x96: "Retrieve settings (read request, ESP only)",
    0x97: "Retrieve device info (read request, ESP only)",
    0x9B: "Bluetooth name",
    0x9C: "Device password",
    0x9D: "Factory reset",
    0x9E: "Manufacturing date",
    0x9F: "User data",
    0xA0: "Settings password",
    0xA1: "Retrieve logbook (read request)",
    0xA2: "User data 2",
    0xA3: "Erase all data",
    0xA4: "Dealer ID",
    0xA5: "UART1 protocol",
    0xA6: "CAN protocol",
    0xA7: "Retrieve fault records (read request)",
    0xA8: "UART2 protocol",
    0xA9: "LCD buzzer trigger",
    0xAA: "DRY1 trigger",
    0xAB: "DRY2 trigger",
    0xB5: "Emergency duration",
    0xB6: "UART3 protocol",
    0xC8: "Acknowledgement register (reserved, cpp:56)",
}


@unique
class Variant(str, Enum):
    """The JK02 frame layout (upstream ``protocol_version``)."""

    JK02_24S = "24s"
    JK02_32S = "32s"


FieldType = Literal["u8", "i8", "u16", "i16", "u32", "i32", "str", "hex"]
# number: raw x scale. bool: raw != 0. flag: bit ``bit`` (index, 0 = LSB) of the
# value read with ``type`` is set (cpp:783 check_bit_ with a one-bit flag).
# enum: raw, with a text from ``enum``. text: NUL-terminated ASCII. hex: raw bytes.
Kind = Literal["number", "bool", "flag", "enum", "text", "hex"]
VariantScope = Literal["all", "24s", "32s"]
Verify = Literal["settings", "device_info"]


@dataclass(frozen=True, slots=True)
class Write:
    """How a setting is written over BLE (JK02_32S register of the upstream table).

    The value goes little endian into payload bytes 6-9 as ``int32(value x
    factor)`` with the length byte ``length`` (number:224-268 and jk_number.cpp:44-47;
    switch:60-76 and jk_switch.cpp:30-33 write 0/1 with length 4; queue:53-58).
    ``verify`` names the frame that shows the stored value (VERIFY_SETTINGS /
    VERIFY_DEVICE_INFO in the same tables). ``minimum`` / ``maximum`` / ``step``
    are the bridge's own limits for a setting the RS485 stack also writes
    (``jk_settings``), else upstream's entity defaults. ``tier_source`` says
    where the tier comes from: ``bridge`` (``jk_settings``, unchanged) or
    ``owner`` (a BLE-only setting; tier approved by the owner on 2026-12-17,
    OWNER_DECISIONS_V3 "Owner decisions 2026-12-17").
    """

    command: int
    factor: float
    length: int
    verify: Verify
    tier: WriteTier
    minimum: float
    maximum: float
    step: float
    cite: str
    tier_source: Literal["bridge", "owner"] = "bridge"


@dataclass(frozen=True, slots=True)
class BleField:
    """One field of one BLE frame type and variant.

    ``offset`` is in bytes from the frame start (header included). A field whose
    position depends on the variant has one row per variant (same ``key``).
    ``existing`` names what the bridge already has for it — ``live:<JkRealtime
    attribute>``, ``static:<JkStaticInfo attribute>``, ``setting:<RegisterDef
    name>`` or ``bit:<PackedBitDef name>`` — so serial/tcp and bluetooth publish
    the same entity. ``ha`` is the Home Assistant component of a new
    (BLE-only) entity; ``None`` keeps a field on the ESP web page only (fields
    upstream only logs, whose meaning is unverified). ``text_key`` publishes an
    enum's text as a second entity; ``setting`` marks a BMS setting (read-only
    twin, plus a control when ``write`` is set).
    """

    key: str
    label: str
    frame: int
    offset: int
    type: FieldType
    group: str
    cite: str
    kind: Kind = "number"
    scale: float = 1.0
    unit: str = ""
    variant: VariantScope = "all"
    length: int | None = None
    bit: int | None = None  # bit index, 0 = LSB of the value read with ``type``
    enum: tuple[str, ...] | None = None
    enum_default: str | None = None
    text_key: str | None = None
    existing: str | None = None
    ha: Literal["sensor", "binary_sensor"] | None = None
    device_class: str | None = None
    state_class: str | None = None
    category: Literal["diagnostic"] | None = None
    setting: bool = False
    write: Write | None = None
    absent_raw: int | None = None
    prefix: str = ""
    note: str = ""

    @property
    def size(self) -> int:
        """Bytes the field occupies in the frame."""
        if self.length is not None:
            return self.length
        return {"u8": 1, "i8": 1, "u16": 2, "i16": 2, "u32": 4, "i32": 4}[self.type]

    @property
    def decimals(self) -> int:
        """Display precision matching ``scale`` (0.001 -> 3, 0.1 -> 1, 1 -> 0)."""
        if self.scale >= 1:
            return 0
        return len(f"{self.scale:.6f}".rstrip("0").split(".")[1])

    def applies_to(self, variant: Variant) -> bool:
        return self.variant in ("all", variant.value)


# -- option lists ---------------------------------------------------------------------

BALANCER_STATUS: Final = ("Idle", "Charge balancing", "Discharge balancing")  # cpp:2517-2528
CHARGE_STATUS: Final = ("Bulk", "Absorption", "Float")  # cpp:2530-2541
BATTERY_TYPE: Final = ("LFP", "Li-ion", "LTO")  # cpp:2504-2515
UART_PROTOCOLS: Final = (  # select:36-58
    "4G-GPS Remote module Common protocol V4.2",
    "JK BMS RS485 Modbus V1.0",
    "NIU U SERIES",
    "China tower shared battery cabinet V1.1",
    "PACE_RS485_Modbus_V1.3",
    "PYLON_low_voltage_Protocol_RS485_V3.5",
    "Growatt_BMS_RS485_Protocol_1xSxxP_ESS_Rev2.01",
    "Voltronic_Inverter_and_BMS_485_communication_protocol_20200325",
    "China tower shared battery cabinet V2.0",
    "WOW_RS485_Modbus_V1.3",
    "JK BMS LCD Protocol V2.0",
    "UART1 User customization",
    "UART2 User customization",
    "(9600) JK BMS RS485 Modbus V1.0",
    "(9600) PYLON_low_voltage_Protocol_RS485_V3.5",
    "JK BMS PBxx SERIES LCD Protocol V1.0",
    "JK BMS LIN BUS V1.0",
    "JK Active Balancer LCD Protocol V1.0",
    "RS485 Protocol 18",
    "RS485 Protocol 19",
    "RS485 Protocol 20",
)
CAN_PROTOCOLS: Final = (  # select:60-82
    "JK BMS CAN Protocol (250K) V2.0",
    "Deye Low-voltage hybrid inverter CAN communication protocol V1.0",
    "PYLON-Low-voltage-V1.2",
    "Growatt BMS CAN-Bus-protocol-low-voltage_Rev_05",
    "Victron_CANbus_BMS_protocol_20170717",
    "MEGAREVO_Hybird_BMSCAN_Protocol_V1.0",
    "JK BMS CAN Protocol (500K) V2.0",
    "INVT BMS CAN Bus protocol V1.02",
    "GoodWe LV BMS Protocol (EX/EM/S-BP/BP)",
    "FSS-ConnectingBat-TI-en-10 Version 1.0",
    "MUST PV1800F-CAN communication Protocol1.04.04",
    "LuxpowerTek Battery CAN protocol V01",
    "CAN BUS User customization 1",
    "CAN BUS User customization 2",
    "JINLONG Low-voltage inverter CAN Bus Protocol V1.0",
    "NMEA 2000 V1.300",
    "CAN BUS Protocol 16",
    "CAN BUS Protocol 17",
    "CAN BUS Protocol 18",
    "CAN BUS Protocol 19",
    "CAN BUS Protocol 20",
)
TRIGGERS: Final = (  # select:84-100
    "Off",
    "Low SoC",
    "Battery Over Voltage",
    "Battery Under Voltage",
    "Battery Cell Over Voltage",
    "Battery Cell Under Voltage",
    "Charge Over Current",
    "Discharge Over Current",
    "Battery Over Temperature",
    "MOSFET Over Temperature",
    "System Alarm",
    "Battery Low Temperature",
    "Remote Control",
    "Above SoC",
    "MOSFET Abnormal",
)
PORT_MODES: Final = ("CAN", "RS485")  # select:103-106, cpp:1822-1824

# -- the catalog ----------------------------------------------------------------------

_C = FRAME_CELL_INFO
_S = FRAME_SETTINGS
_D = FRAME_DEVICE_INFO
# JK02_32S shift of the cell-info fields from byte 112 on (cpp:1063, 1167).
_SHIFT_32S: Final = 32

_LIVE = "Live"
_CELLS = "Cells"
_TEMPS = "Temperatures"
_STATUS = "Status"
_COUNTDOWN = "Protection countdowns"
_RAW = "Raw diagnostics"
_ID = "Identity"
_COMMS = "Communication"
_BASIC = "Basic settings"
_SAFETY = "Safety settings"
_SWITCH = "Switches"
_WIRE = "Wire resistances"
_CHARGING = "Charging"


def _both(key: str, base: int, cpp: str, **kw: object) -> list[BleField]:
    """A cell-info field of both variants: ``base`` (JK02_24S) and ``base + 32`` (JK02_32S)."""
    return [
        BleField(key=key, frame=_C, offset=base, variant="24s", cite=cpp, **kw),  # type: ignore[arg-type]
        BleField(key=key, frame=_C, offset=base + _SHIFT_32S, variant="32s", cite=cpp, **kw),  # type: ignore[arg-type]
    ]


def _32s(key: str, base: int, cpp: str, **kw: object) -> BleField:
    """A cell-info field only JK02_32S publishes, at ``base + 32``."""
    return BleField(key=key, frame=_C, offset=base + _SHIFT_32S, variant="32s", cite=cpp, **kw)  # type: ignore[arg-type]


def _cell_info() -> list[BleField]:
    rows: list[BleField] = []
    # cpp:1104-1113 — 24 (JK02_24S) or 32 (JK02_32S) cell voltages and resistances.
    for n in range(1, 33):
        scope: VariantScope = "all" if n <= 24 else "32s"
        rows.append(BleField(
            key=f"cell_{n}_voltage", label=f"Cell {n} voltage", frame=_C, offset=6 + 2 * (n - 1),
            type="u16", scale=0.001, unit="V", variant=scope, group=_CELLS, cite="cpp:1112",
            existing=f"live:cell_voltages_v[{n - 1}]",
        ))
    for n in range(1, 33):
        if n <= 24:
            rows.append(BleField(
                key=f"cell_{n}_resistance", label=f"Cell {n} resistance", frame=_C,
                offset=64 + 2 * (n - 1), type="u16", scale=0.001, unit="Ω", variant="24s",
                group=_CELLS, cite="cpp:1113", existing=f"live:cell_resistances_ohm[{n - 1}]",
            ))
        rows.append(BleField(
            key=f"cell_{n}_resistance", label=f"Cell {n} resistance", frame=_C,
            offset=80 + 2 * (n - 1), type="u16", scale=0.001, unit="Ω", variant="32s",
            group=_CELLS, cite="cpp:1113", existing=f"live:cell_resistances_ohm[{n - 1}]",
        ))
    rows += [
        BleField(key="enabled_cells_bitmask", label="Enabled cells bitmask", frame=_C, offset=54,
                 type="u32", variant="24s", group=_CELLS, cite="cpp:1137-1147",
                 note="upstream logs it only"),
        BleField(key="enabled_cells_bitmask", label="Enabled cells bitmask", frame=_C, offset=70,
                 type="u32", variant="32s", group=_CELLS, cite="cpp:1137-1147",
                 note="upstream logs it only"),
        BleField(key="mos_temp", label="MOSFET temperature", frame=_C, offset=134, type="i16",
                 scale=0.1, unit="°C", variant="24s", group=_TEMPS, cite="cpp:1203-1212",
                 existing="live:mos_temp_c", absent_raw=TEMPERATURE_NOT_CONNECTED),
        _32s("mos_temp", 112, "cpp:1169-1171", label="MOSFET temperature", type="i16", scale=0.1,
             unit="°C", group=_TEMPS, existing="live:mos_temp_c",
             absent_raw=TEMPERATURE_NOT_CONNECTED),
        *_both("wire_resistance_warning_bitmask", 114, "cpp:1176-1179",
               label="Wire resistance warning bitmask", type="hex", length=4, kind="hex",
               group=_STATUS, ha="sensor", category="diagnostic"),
        *_both("total_voltage", 118, "cpp:1181-1183", label="Total voltage", type="u32",
               scale=0.001, unit="V", group=_LIVE, existing="live:total_voltage_v"),
        *_both("total_power_raw", 122, "cpp:1184-1192", label="Power (unsigned, unused)",
               type="u32", scale=0.001, unit="W", group=_RAW,
               note="upstream ignores it ('unsigned') and derives power as V x I"),
        *_both("total_current", 126, "cpp:1185-1188", label="Total current", type="i32",
               scale=0.001, unit="A", group=_LIVE, existing="live:total_current_a"),
        *_both("probe_1_temp", 130, "cpp:1197-1198", label="Temperature sensor 1", type="i16",
               scale=0.1, unit="°C", group=_TEMPS, existing="live:probe_1_temp_c",
               absent_raw=TEMPERATURE_NOT_CONNECTED),
        *_both("probe_2_temp", 132, "cpp:1200-1201", label="Temperature sensor 2", type="i16",
               scale=0.1, unit="°C", group=_TEMPS, existing="live:probe_2_temp_c",
               absent_raw=TEMPERATURE_NOT_CONNECTED),
        BleField(key="alarm_bits", label="Errors bitmask", frame=_C, offset=136, type="u16",
                 variant="24s", group=_STATUS, cite="cpp:1215-1223", existing="live:alarm_bits",
                 note="JK02_24S carries the lower 16 bits only"),
        _32s("alarm_bits", 134, "cpp:1203-1211", label="Errors bitmask", type="u32", group=_STATUS,
             existing="live:alarm_bits",
             note="same struct position as RS485 alarm word 0x1250 (frame byte = RT byte + 6); "
                  "bit labels: init:53-86"),
        *_both("balance_current", 138, "cpp:1225-1226", label="Balancing current", type="i16",
               scale=0.001, unit="A", group=_LIVE, existing="live:balance_current_a"),
        *_both("balancer_status_id", 140, "cpp:1228-1233", label="Balancer status", type="u8",
               kind="enum", enum=BALANCER_STATUS, enum_default="Balancing",
               text_key="balancer_status", group=_STATUS, ha="sensor",
               note="0 off, 1 charge balancing, 2 discharge balancing; any other value "
                    "'Balancing'; existing switch_balance is raw != 0"),
        *_both("soc_percentage", 141, "cpp:1235-1236", label="State of charge", type="u8",
               unit="%", group=_LIVE, existing="live:soc_percentage"),
        *_both("remaining_capacity_ah", 142, "cpp:1238-1239", label="Remaining capacity",
               type="u32", scale=0.001, unit="Ah", group=_LIVE,
               existing="live:remaining_capacity_ah"),
        *_both("nominal_capacity_ah", 146, "cpp:1241-1242", label="Nominal capacity", type="u32",
               scale=0.001, unit="Ah", group=_LIVE, existing="live:nominal_capacity_ah",
               note="upstream entity 'full charge capacity', layout comment 'Nominal_Capacity'"),
        *_both("cycle_count", 150, "cpp:1244-1245", label="Cycle count", type="u32",
               group=_LIVE, existing="live:cycle_count"),
        *_both("total_cycle_capacity_ah", 154, "cpp:1247-1248", label="Cycle capacity",
               type="u32", scale=0.001, unit="Ah", group=_LIVE,
               existing="live:total_cycle_capacity_ah"),
        *_both("soh_percentage", 158, "cpp:1250-1251", label="State of health", type="u8",
               unit="%", group=_LIVE, existing="live:soh_percentage"),
        *_both("precharging", 159, "cpp:1253-1254", label="Precharging", type="u8", kind="bool",
               group=_STATUS, ha="binary_sensor", category="diagnostic"),
        *_both("user_alarm", 160, "cpp:1256-1257", label="User alarm", type="hex", length=2,
               kind="hex", group=_RAW, note="upstream logs it only"),
        *_both("total_runtime", 162, "cpp:1259-1261", label="Total runtime", type="u32",
               unit="s", group=_LIVE, existing="live:runtime_s"),
        *_both("switch_charge", 166, "cpp:1263-1264", label="Charging MOSFET", type="u8",
               kind="bool", group=_STATUS, existing="live:charge_enabled"),
        *_both("switch_discharge", 167, "cpp:1266-1267", label="Discharging MOSFET", type="u8",
               kind="bool", group=_STATUS, existing="live:discharge_enabled"),
        *_both("user_alarm_2", 168, "cpp:1269-1270", label="User alarm 2", type="hex", length=2,
               kind="hex", group=_RAW, note="upstream logs it only"),
    ]
    countdowns = (
        ("discharge_overcurrent_protection_recovery_countdown", 170, "Discharge OCP recovery countdown"),
        ("discharge_short_circuit_protection_recovery_countdown", 172, "Discharge SCP recovery countdown"),
        ("charge_overcurrent_protection_recovery_countdown", 174, "Charge OCP recovery countdown"),
        ("charge_short_circuit_protection_recovery_countdown", 176, "Charge SCP recovery countdown"),
        ("cell_undervoltage_protection_recovery_countdown", 178, "Cell UVP recovery countdown"),
        ("cell_overvoltage_protection_recovery_countdown", 180, "Cell OVP recovery countdown"),
    )
    for key, base, label in countdowns:
        rows += _both(key, base, "cpp:1272-1280, 1326-1344", label=label, type="u16", unit="s",
                      group=_COUNTDOWN, ha="sensor", device_class="duration",
                      state_class="measurement", category="diagnostic",
                      note="JK02_24S: upstream logs it only (never seen non-zero)")
    rows += [
        *_both("temperature_sensor_presence", 182, "cpp:1284-1292",
               label="Temperature sensor presence bitmask", type="hex", length=1, kind="hex",
               group=_RAW, note="upstream logs it only; bit set = present (cpp:1285)"),
        *_both("heating", 183, "cpp:1294", label="Heating", type="u8", kind="bool",
               group=_STATUS, existing="live:heating_active"),
        _32s("emergency_time_countdown", 186, "cpp:1323-1325", label="Emergency time countdown",
             type="u16", unit="s", group=_COUNTDOWN, ha="sensor", device_class="duration",
             state_class="measurement", category="diagnostic"),
        *_both("discharge_current_correction_factor", 188, "cpp:1296",
               label="Discharge current correction factor", type="u16", group=_RAW,
               note="upstream logs it only"),
        *_both("charging_current_sensor_voltage", 190, "cpp:1297",
               label="Charging current sensor voltage", type="u16", scale=0.001, unit="V",
               group=_RAW, note="upstream logs it only"),
        *_both("discharging_current_sensor_voltage", 192, "cpp:1298",
               label="Discharging current sensor voltage", type="u16", scale=0.001, unit="V",
               group=_RAW, note="upstream logs it only"),
        *_both("battery_voltage_coarse", 202, "cpp:1302-1303", label="Battery voltage (0.01 V)",
               type="u16", scale=0.01, unit="V", group=_RAW, note="upstream logs it only"),
        *_both("heating_current", 204, "cpp:1304", label="Heating current", type="i16",
               scale=0.001, unit="A", group=_LIVE, existing="live:heating_current_a"),
        *_both("charger_plugged", 213, "cpp:1281, 1317-1318", label="Charger plugged", type="u8",
               kind="bool", group=_STATUS, ha="binary_sensor", device_class="plug",
               note="JK02_24S: upstream logs it only"),
        _32s("probe_5_temp", 222, "cpp:1346", label="Temperature sensor 5", type="i16",
             scale=0.1, unit="°C", group=_TEMPS, existing="live:probe_5_temp_c",
             absent_raw=TEMPERATURE_NOT_CONNECTED,
             note="RS485 spec V1.1 places probe 3 at this struct position; order unverified"),
        _32s("probe_4_temp", 224, "cpp:1347", label="Temperature sensor 4", type="i16",
             scale=0.1, unit="°C", group=_TEMPS, existing="live:probe_4_temp_c",
             absent_raw=TEMPERATURE_NOT_CONNECTED),
        _32s("probe_3_temp", 226, "cpp:1348", label="Temperature sensor 3", type="i16",
             scale=0.1, unit="°C", group=_TEMPS, existing="live:probe_3_temp_c",
             absent_raw=TEMPERATURE_NOT_CONNECTED,
             note="RS485 spec V1.1 places probe 5 at this struct position; order unverified"),
        _32s("bms_clock", 230, "cpp:1350-1355", label="BMS clock", type="u32", group=_STATUS,
             ha="sensor", device_class="timestamp", category="diagnostic",
             note="seconds since 2019-12-31 16:00 UTC (cpp:48-50); 0 = not set"),
        _32s("detail_log_entry_count", 234, "cpp:1357-1358", label="Detail log entries",
             type="u32", group=_STATUS, ha="sensor", category="diagnostic"),
        *_both("smart_sleep_countdown", 238, "cpp:1306", label="Smart sleep countdown",
               type="u32", unit="s", group=_COUNTDOWN, ha="sensor", device_class="duration",
               state_class="measurement", category="diagnostic"),
        _32s("pcl_module_active", 242, "cpp:1320-1321", label="PCL module active", type="u8",
             kind="bool", group=_STATUS, ha="binary_sensor", category="diagnostic"),
        _32s("battery_type_id", 243, "cpp:1360-1362", label="Battery type", type="u8",
             kind="enum", enum=BATTERY_TYPE, text_key="battery_type", group=_STATUS,
             ha="sensor", category="diagnostic"),
        _32s("charge_status_elapsed_s", 246, "cpp:1364-1365", label="Charge status time elapsed",
             type="u16", unit="s", group=_CHARGING, ha="sensor", device_class="duration",
             state_class="measurement",
             note="unit 's' per sensor.py:360-361; unverified against the JK app"),
        _32s("charge_status_id", 248, "cpp:1367-1371", label="Charge status", type="u8",
             kind="enum", enum=CHARGE_STATUS, text_key="charge_status", group=_CHARGING,
             ha="sensor"),
        _32s("lcd_buzzer_alarm", 249, "cpp:1308-1313", label="LCD buzzer alarm", type="u8",
             kind="flag", bit=0, group=_STATUS, ha="binary_sensor", category="diagnostic"),
        _32s("dry_contact_1", 249, "cpp:1308-1314", label="Dry contact 1", type="u8", kind="flag",
             bit=1, group=_STATUS, ha="binary_sensor"),
        _32s("dry_contact_2", 249, "cpp:1308-1315", label="Dry contact 2", type="u8", kind="flag",
             bit=2, group=_STATUS, ha="binary_sensor"),
    ]
    return rows


def _wb(command: int, factor: float, length: int, cite: str, register: str) -> Write:
    """A setting the RS485 stack writes too: tier and limits from ``jk_settings``."""
    reg = find_register(register)
    assert reg is not None, register  # guarded by the catalog tests
    return Write(command=command, factor=factor, length=length, verify="settings", tier=reg.tier,
                 minimum=reg.min_value, maximum=reg.max_value, step=reg.step, cite=cite)


def _wbit(command: int, name: str) -> Write:
    bit = find_packed_bit(name)
    assert bit is not None, name
    return Write(command=command, factor=1.0, length=4, verify="settings", tier=bit.tier,
                 minimum=0, maximum=1, step=1, cite=f"switch:60-76 (0x{command:02X})")


def _wnew(  # noqa: PLR0917 - one call per row reads as a table
    command: int, factor: float, length: int, tier: WriteTier, lo: float, hi: float,
    step: float, cite: str, verify: Verify = "settings",
) -> Write:
    """A BLE-only setting: upstream limits, the owner-approved tier (2026-12-17)."""
    return Write(command=command, factor=factor, length=length, verify=verify, tier=tier,
                 minimum=lo, maximum=hi, step=step, cite=cite, tier_source="owner")


def _setting(key: str, offset: int, label: str, cpp: str, *, type: FieldType = "u32",
             scale: float = 0.001, unit: str = "V", group: str = _BASIC,
             command: int, factor: float = 1000.0, length: int = 4, ncite: str,
             kind: Kind = "number") -> BleField:
    """A settings-frame field the bridge already has as a ``RegisterDef``."""
    return BleField(
        key=key, label=label, frame=_S, offset=offset, type=type, scale=scale, unit=unit,
        group=group, cite=cpp, kind=kind, existing=f"setting:{key}", setting=True,
        write=_wb(command, factor, length, ncite, register=key),
    )


def _settings() -> list[BleField]:
    b, s = _BASIC, _SAFETY
    rows = [
        _setting("smart_sleep_voltage", 6, "Smart sleep voltage", "cpp:1599-1601",
                 command=0x01, ncite="number:224"),
        _setting("cell_voltage_undervoltage_protection", 10, "Cell UVP", "cpp:1603-1605",
                 group=s, command=0x02, ncite="number:225"),
        _setting("cell_voltage_undervoltage_recovery", 14, "Cell UVP recovery", "cpp:1607-1609",
                 group=s, command=0x03, ncite="number:226"),
        _setting("cell_voltage_overvoltage_protection", 18, "Cell OVP", "cpp:1611-1613",
                 group=s, command=0x04, ncite="number:227"),
        _setting("cell_voltage_overvoltage_recovery", 22, "Cell OVP recovery", "cpp:1615-1617",
                 group=s, command=0x05, ncite="number:228"),
        _setting("balance_trigger_voltage", 26, "Balance trigger voltage", "cpp:1619-1621",
                 command=0x06, ncite="number:229"),
        _setting("cell_soc100_voltage", 30, "SOC 100% voltage", "cpp:1623-1625",
                 command=0x07, ncite="number:230"),
        _setting("cell_soc0_voltage", 34, "SOC 0% voltage", "cpp:1627-1629",
                 command=0x08, ncite="number:231"),
        _setting("cell_request_charge_voltage", 38, "Cell request charge voltage (RCV)",
                 "cpp:1631-1633", command=0x09, ncite="number:232"),
        _setting("cell_request_float_voltage", 42, "Cell request float voltage (RFV)",
                 "cpp:1635-1637", command=0x0A, ncite="number:233"),
        _setting("power_off_voltage", 46, "Power off voltage", "cpp:1639-1641", group=s,
                 command=0x0B, ncite="number:244"),
        _setting("max_charge_current", 50, "Max. charge current", "cpp:1643-1645", group=s,
                 unit="A", command=0x0C, ncite="number:246"),
        _setting("charge_overcurrent_protection_delay", 54, "Charge OCP delay", "cpp:1647-1649",
                 group=s, scale=1.0, unit="s", command=0x0D, factor=1.0, ncite="number:248"),
        _setting("charge_overcurrent_protection_recovery_time", 58, "Charge OCP recovery time",
                 "cpp:1651-1653", group=s, scale=1.0, unit="s", command=0x0E, factor=1.0,
                 ncite="number:249"),
        _setting("max_discharge_current", 62, "Max. discharge current", "cpp:1655-1657", group=s,
                 unit="A", command=0x0F, ncite="number:247"),
        _setting("discharge_overcurrent_protection_delay", 66, "Discharge OCP delay",
                 "cpp:1659-1661", group=s, scale=1.0, unit="s", command=0x10, factor=1.0,
                 ncite="number:250"),
        _setting("discharge_overcurrent_protection_recovery_time", 70,
                 "Discharge OCP recovery time", "cpp:1663-1665", group=s, scale=1.0, unit="s",
                 command=0x11, factor=1.0, ncite="number:251"),
        _setting("short_circuit_protection_recovery_time", 74, "SCP recovery time",
                 "cpp:1667-1669", group=s, scale=1.0, unit="s", command=0x12, factor=1.0,
                 ncite="number:253"),
        _setting("max_balance_current", 78, "Max. balance current", "cpp:1671-1673", unit="A",
                 command=0x13, ncite="number:245"),
        _setting("charge_overtemperature_protection", 82, "Charge OTP", "cpp:1675-1677", group=s,
                 scale=0.1, unit="°C", command=0x14, factor=10.0, ncite="number:254"),
        _setting("charge_overtemperature_protection_recovery", 86, "Charge OTP recovery",
                 "cpp:1679-1681", group=s, scale=0.1, unit="°C", command=0x15, factor=10.0,
                 ncite="number:255"),
        _setting("discharge_overtemperature_protection", 90, "Discharge OTP", "cpp:1683-1685",
                 group=s, scale=0.1, unit="°C", command=0x16, factor=10.0, ncite="number:256"),
        _setting("discharge_overtemperature_protection_recovery", 94, "Discharge OTP recovery",
                 "cpp:1687-1689", group=s, scale=0.1, unit="°C", command=0x17, factor=10.0,
                 ncite="number:257"),
        _setting("charge_undertemperature_protection", 98, "Charge UTP", "cpp:1691-1693",
                 group=s, type="i32", scale=0.1, unit="°C", command=0x18, factor=10.0,
                 ncite="number:258"),
        _setting("charge_undertemperature_protection_recovery", 102, "Charge UTP recovery",
                 "cpp:1695-1698", group=s, type="i32", scale=0.1, unit="°C", command=0x19,
                 factor=10.0, ncite="number:259"),
        _setting("power_tube_overtemperature_protection", 106, "MOSFET OTP", "cpp:1700-1702",
                 group=s, type="i32", scale=0.1, unit="°C", command=0x1A, factor=10.0,
                 ncite="number:262"),
        _setting("power_tube_overtemperature_protection_recovery", 110, "MOSFET OTP recovery",
                 "cpp:1704-1707", group=s, type="i32", scale=0.1, unit="°C", command=0x1B,
                 factor=10.0, ncite="number:263"),
        _setting("cell_count", 114, "Cell count", "cpp:1709-1711", group=s, type="u8",
                 scale=1.0, unit="", command=0x1C, factor=1.0, ncite="number:239"),
        _setting("charging_switch", 118, "Charging switch", "cpp:1713-1715", group=_SWITCH,
                 type="u8", scale=1.0, unit="", command=0x1D, factor=1.0, ncite="switch:60",
                 kind="bool"),
        _setting("discharging_switch", 122, "Discharging switch", "cpp:1717-1719",
                 group=_SWITCH, type="u8", scale=1.0, unit="", command=0x1E, factor=1.0,
                 ncite="switch:61", kind="bool"),
        _setting("balance_switch", 126, "Balancer switch", "cpp:1721-1723", group=_SWITCH,
                 type="u8", scale=1.0, unit="", command=0x1F, factor=1.0, ncite="switch:62",
                 kind="bool"),
        _setting("pack_capacity_setting", 130, "Nominal battery capacity", "cpp:1725-1727",
                 group=s, unit="Ah", command=0x20, ncite="number:240"),
        _setting("short_circuit_protection_delay_us", 134, "SCP delay", "cpp:1729-1731",
                 group=s, scale=1.0, unit="µs", command=0x21, factor=1.0, ncite="number:252"),
        _setting("balance_starting_voltage", 138, "Balancing start voltage", "cpp:1733-1735",
                 command=0x22, ncite="number:241"),
    ]
    # Connection wire resistances: logged only, as "x 0.001 ... mOhm" (cpp:1771, 1785).
    for n in range(1, 25):
        rows.append(BleField(
            key=f"wire_resistance_{n}", label=f"Con. wire resistance {n}", frame=_S,
            offset=158 + 4 * (n - 1), type="u32", scale=0.001, variant="24s", group=_WIRE,
            cite="cpp:1743-1772", note="upstream logs value x 0.001 as 'mOhm'; unit unverified",
        ))
    for n in range(1, 33):
        rows.append(BleField(
            key=f"wire_resistance_{n}", label=f"Con. wire resistance {n}", frame=_S,
            offset=142 + 4 * (n - 1), type="u32", scale=0.001, variant="32s", group=_WIRE,
            cite="cpp:1774-1786", note="upstream logs value x 0.001 as 'mOhm'; unit unverified",
        ))
    for n, base in enumerate((142, 146, 150, 154), start=1):
        rows.append(BleField(
            key=f"settings_unknown_{base}", label=f"Unknown {base}", frame=_S, offset=base,
            type="u32", scale=0.001, variant="24s", group=_RAW, cite=f"cpp:{1737 + n}",
            note="upstream logs it as 'Unknown'",
        ))

    def bit(key: str, offset: int, mask: int, label: str, cpp: str, **kw: object) -> BleField:
        return BleField(key=key, label=label, frame=_S, offset=offset, type="u8", kind="flag",
                        bit=mask.bit_length() - 1, variant="32s", group=_SWITCH, cite=cpp, **kw)  # type: ignore[arg-type]

    rows += [
        BleField(key="device_address", label="Device address", frame=_S, offset=270, type="u32",
                 variant="32s", group=_ID, cite="cpp:1789-1793", ha="sensor",
                 category="diagnostic"),
        BleField(key="discharge_precharge_time", label="Discharge precharge time", frame=_S,
                 offset=274, type="u32", unit="s", variant="32s", group=s, cite="cpp:1795-1796",
                 ha="sensor", setting=True,
                 write=_wnew(0x25, 1.0, 4, WriteTier.SAFETY, 0, 255, 1, "number:264, 685-694")),
        bit("heating_switch", 282, 0x01, "Heating", "cpp:1798-1818", ha="binary_sensor",
            setting=True, write=_wnew(0x27, 1.0, 4, WriteTier.SAFETY, 0, 1, 1, "switch:64")),
        bit("disable_temperature_sensors_switch", 282, 0x02, "Disable temperature sensors",
            "cpp:1819", ha="binary_sensor", setting=True,
            write=_wnew(0x28, 1.0, 4, WriteTier.SAFETY, 0, 1, 1, "switch:65")),
        bit("gps_heartbeat_switch", 282, 0x04, "GPS heartbeat", "cpp:1820",
            note="upstream logs it only"),
        bit("multiplexed_port_rs485", 282, 0x08, "Multiplexed port: RS485 (else CAN)",
            "cpp:1821-1824", ha="binary_sensor", category="diagnostic",
            note="read-only here: communication setting (command 0x2A denied)"),
        bit("display_always_on_switch", 282, 0x10, "Display always on", "cpp:1825",
            ha="binary_sensor", setting=True,
            write=_wnew(0x2B, 1.0, 4, WriteTier.BASIC, 0, 1, 1, "switch:66")),
        bit("special_charger_switch", 282, 0x20, "Special charger", "cpp:1826",
            note="upstream logs it only"),
        bit("smart_sleep_switch", 282, 0x40, "Smart sleep", "cpp:1827", existing="bit:smart_sleep_switch",
            setting=True, write=_wbit(0x2D, "smart_sleep_switch")),
        bit("disable_pcl_module_switch", 282, 0x80, "Disable PCL module", "cpp:1828",
            existing="bit:disable_pcl_module_switch", setting=True,
            write=_wbit(0x2E, "disable_pcl_module_switch")),
        bit("timed_stored_data_switch", 283, 0x01, "Timed stored data", "cpp:1829",
            existing="bit:timed_stored_data_switch", setting=True,
            write=_wbit(0x2F, "timed_stored_data_switch")),
        bit("charging_float_mode_switch", 283, 0x02, "Charging float mode", "cpp:1830",
            ha="binary_sensor", setting=True,
            write=_wnew(0x30, 1.0, 4, WriteTier.BASIC, 0, 1, 1, "switch:70")),
        bit("emergency_button_trigger_switch", 283, 0x04, "Emergency button trigger", "cpp:1831",
            ha="binary_sensor", category="diagnostic",
            note="read-only here: emergency function (command 0x31 denied)"),
        bit("dry_contact_alarm_intermittent_switch", 283, 0x08, "DRY contact alarm intermittent",
            "cpp:1832", ha="binary_sensor", setting=True,
            write=_wnew(0x32, 1.0, 4, WriteTier.SAFETY, 0, 1, 1, "switch:72")),
        bit("discharge_overcurrent_protection_2_switch", 283, 0x10, "Discharge OCP II",
            "cpp:1833", ha="binary_sensor", setting=True,
            write=_wnew(0x33, 1.0, 4, WriteTier.SAFETY, 0, 1, 1, "switch:73")),
        bit("discharge_overcurrent_protection_3_switch", 283, 0x20, "Discharge OCP III",
            "cpp:1834", ha="binary_sensor", setting=True,
            write=_wnew(0x34, 1.0, 4, WriteTier.SAFETY, 0, 1, 1, "switch:74")),
        bit("gps_locked_charging_switch", 283, 0x40, "GPS locked charging", "cpp:1835",
            ha="binary_sensor", category="diagnostic",
            note="read-only here: locks a MOSFET (command 0x35 denied)"),
        bit("gps_locked_discharging_switch", 283, 0x80, "GPS locked discharging", "cpp:1836",
            ha="binary_sensor", category="diagnostic",
            note="read-only here: locks a MOSFET (command 0x36 denied)"),
        BleField(key="heating_start_temperature", label="Heating start temperature", frame=_S,
                 offset=284, type="i8", unit="°C", variant="32s", group=s, cite="cpp:1838-1839",
                 ha="sensor", setting=True,
                 write=_wnew(0x37, 1.0, 1, WriteTier.SAFETY, -40, 100, 1, "number:265, 695-704")),
        BleField(key="heating_stop_temperature", label="Heating stop temperature", frame=_S,
                 offset=285, type="i8", unit="°C", variant="32s", group=s, cite="cpp:1841-1842",
                 ha="sensor", setting=True,
                 write=_wnew(0x38, 1.0, 1, WriteTier.SAFETY, -40, 100, 1, "number:266, 705-714")),
        BleField(key="smart_sleep_delay", label="Smart sleep delay", frame=_S, offset=286,
                 type="u8", unit="h", variant="32s", group=b, cite="cpp:1844-1845", ha="sensor",
                 setting=True,
                 write=_wnew(0x39, 1.0, 1, WriteTier.BASIC, 1, 100, 1, "number:267, 715-724")),
        BleField(key="data_field_enable_control_0", label="Data field enable control 0",
                 frame=_S, offset=287, type="u8", variant="32s", group=_RAW, cite="cpp:1846-1847",
                 note="upstream logs it only"),
        BleField(key="discharge_undertemperature_protection", label="Discharge UTP", frame=_S,
                 offset=296, type="i8", unit="°C", variant="32s", group=s, cite="cpp:1855-1857",
                 ha="sensor", setting=True,
                 write=_wnew(0x3A, 1.0, 1, WriteTier.SAFETY, -40, 100, 1, "number:260, 639-650")),
        BleField(key="discharge_undertemperature_protection_recovery",
                 label="Discharge UTP recovery", frame=_S, offset=297, type="i8", unit="°C",
                 variant="32s", group=s, cite="cpp:1859-1861", ha="sensor", setting=True,
                 write=_wnew(0x3B, 1.0, 1, WriteTier.SAFETY, -40, 100, 1, "number:261, 651-662")),
    ]
    return rows


def _device_info() -> list[BleField]:
    def text(key: str, offset: int, length: int, label: str, cpp: str, **kw: object) -> BleField:
        return BleField(key=key, label=label, frame=_D, offset=offset, type="str", length=length,
                        kind="text", group=_ID, cite=cpp, **kw)  # type: ignore[arg-type]

    def u8enum(key: str, offset: int, label: str, cpp: str, options: tuple[str, ...]) -> BleField:
        return BleField(key=f"{key}_id", label=label, frame=_D, offset=offset, type="u8",
                        kind="enum", enum=options, text_key=key, variant="32s", group=_COMMS,
                        cite=cpp, ha="sensor", category="diagnostic",
                        note="read-only here: communication setting")

    def bitmask(key: str, offset: int, label: str, cpp: str) -> BleField:
        return BleField(key=key, label=label, frame=_D, offset=offset, type="u32", variant="32s",
                        group=_COMMS, cite=cpp, ha="sensor", category="diagnostic")

    return [
        text("bms_model", 6, 16, "Vendor ID / model", "cpp:2101-2105", existing="static:model"),
        text("hw_version", 22, 8, "Hardware version", "cpp:2107-2111", existing="static:hw_version"),
        text("sw_version", 30, 8, "Software version", "cpp:2113-2117", existing="static:sw_version"),
        BleField(key="device_uptime", label="Uptime", frame=_D, offset=38, type="u32", unit="s",
                 group=_ID, cite="cpp:2127-2128", note="upstream logs it only"),
        BleField(key="power_on_count", label="Power on count", frame=_D, offset=42, type="u32",
                 group=_ID, cite="cpp:2130-2131", ha="sensor", state_class="total_increasing",
                 category="diagnostic"),
        text("device_name", 46, 16, "Device name", "cpp:2133-2137", ha="sensor",
             category="diagnostic"),
        text("manufacturing_date", 78, 6, "Manufacturing date", "cpp:2144-2148", prefix="20",
             ha="sensor", category="diagnostic"),
        text("serial_number", 86, 11, "Serial number", "cpp:2150-2154",
             existing="static:serial_number"),
        text("user_data", 102, 16, "User data", "cpp:2159-2163", note="free text; ESP page only"),
        BleField(key="has_clock", label="Real-time clock", frame=_D, offset=163, type="u8",
                 kind="flag", bit=4, group=_ID, cite="cpp:2027-2031",
                 note="upstream reads it from frames longer than 163 bytes"),
        text("user_data_2", 134, 16, "User data 2", "cpp:2175-2179", variant="32s",
             note="free text; ESP page only"),
        BleField(key="supported_commands", label="Supported commands bitmask", frame=_D,
                 offset=150, type="hex", length=32, kind="hex", variant="32s", group=_ID,
                 cite="cpp:2181-2187",
                 note="bit N set = command N supported (byte N/8, bit N%8); the bridge refuses "
                      "a write the BMS does not list"),
        u8enum("uart1_protocol", 184, "UART1 protocol", "cpp:2215-2217", UART_PROTOCOLS),
        u8enum("can_protocol", 185, "CAN protocol", "cpp:2218-2220", CAN_PROTOCOLS),
        bitmask("uart1_protocols_enabled", 186, "UART1 protocols enabled", "cpp:2221-2222"),
        BleField(key="hardware_option", label="Hardware option", frame=_D, offset=190,
                 type="str", length=12, kind="text", variant="32s", group=_ID,
                 cite="cpp:2223-2224", note="upstream logs it only"),
        bitmask("can_protocols_enabled", 202, "CAN protocols enabled", "cpp:2225-2226"),
        u8enum("uart2_protocol", 218, "UART2 protocol", "cpp:2239-2241", UART_PROTOCOLS),
        bitmask("uart2_protocols_enabled", 219, "UART2 protocols enabled", "cpp:2242-2243"),
        u8enum("lcd_buzzer_trigger", 234, "LCD buzzer trigger", "cpp:2255-2257", TRIGGERS),
        u8enum("dry1_trigger", 235, "DRY1 trigger", "cpp:2258-2260", TRIGGERS),
        u8enum("dry2_trigger", 236, "DRY2 trigger", "cpp:2261-2263", TRIGGERS),
        BleField(key="cell_request_charge_voltage_time", label="RCV time", frame=_D, offset=266,
                 type="u8", scale=0.1, unit="h", variant="32s", group=_CHARGING,
                 cite="cpp:2273-2275", ha="sensor", setting=True,
                 write=_wnew(0xB3, 10.0, 1, WriteTier.BASIC, 0, 18.2, 0.1, "number:234, 374-383",
                             verify="device_info"),
                 note="configured absorption duration, not the elapsed timer"),
        BleField(key="cell_request_float_voltage_time", label="RFV time", frame=_D, offset=267,
                 type="u8", scale=0.1, unit="h", variant="32s", group=_CHARGING,
                 cite="cpp:2277-2279", ha="sensor", setting=True,
                 write=_wnew(0xB4, 10.0, 1, WriteTier.BASIC, 0, 18.2, 0.1, "number:235, 384-393",
                             verify="device_info")),
        BleField(key="emergency_duration", label="Emergency duration", frame=_D, offset=269,
                 type="u8", unit="min", variant="32s", group=_STATUS, cite="cpp:2268-2290",
                 ha="sensor", category="diagnostic",
                 note="read-only here: emergency function (command 0xB5 denied)"),
        u8enum("uart3_protocol", 270, "UART3 protocol", "cpp:2283-2285", UART_PROTOCOLS),
        bitmask("uart3_protocols_enabled", 271, "UART3 protocols enabled", "cpp:2286-2287"),
        BleField(key="re_bulk_soc", label="Re-Bulk SOC", frame=_D, offset=278, type="u8",
                 unit="%", variant="32s", group=_CHARGING, cite="cpp:2292-2294", ha="sensor",
                 setting=True,
                 write=_wnew(0xB7, 1.0, 1, WriteTier.BASIC, 0, 50, 1, "number:236, 394-403",
                             verify="device_info")),
        BleField(key="protocol_version", label="Protocol version", frame=_D, offset=298,
                 type="u8", variant="32s", group=_ID, cite="cpp:2314-2315",
                 note="upstream logs it only"),
    ]


FIELDS: Final[tuple[BleField, ...]] = (*_cell_info(), *_settings(), *_device_info())


def fields_for(frame_type: int, variant: Variant) -> Iterator[BleField]:
    """The catalog rows a frame of ``frame_type`` carries in ``variant``."""
    for f in FIELDS:
        if f.frame == frame_type and f.applies_to(variant):
            yield f


def field_by_key(key: str) -> BleField:
    """The first row for ``key`` (rows of one key differ only in offset / variant)."""
    for f in FIELDS:
        if f.key == key:
            return f
    raise KeyError(key)


def writable_fields() -> tuple[BleField, ...]:
    """One row per writable key, in catalog order."""
    seen: dict[str, BleField] = {}
    for f in FIELDS:
        if f.write is not None and f.key not in seen:
            seen[f.key] = f
    return tuple(seen.values())


# -- frames ---------------------------------------------------------------------------


class FrameError(ValueError):
    """Not a usable JK BLE frame."""


def sum8(data: bytes) -> int:
    """Low byte of the byte sum (cpp:448-454)."""
    return sum(data) & 0xFF


def check_frame(frame: bytes) -> int:
    """Validate header, length and checksum; the frame type (cpp:996-1012)."""
    if not FRAME_MIN_LEN <= len(frame) <= FRAME_MAX_LEN:
        raise FrameError(f"frame length {len(frame)} outside {FRAME_MIN_LEN}..{FRAME_MAX_LEN}")
    if frame[:4] != FRAME_HEADER:
        raise FrameError("frame does not start with 55 AA EB 90")
    if sum8(frame[:FRAME_CHECKSUM_INDEX]) != frame[FRAME_CHECKSUM_INDEX]:
        raise FrameError("frame checksum mismatch")
    frame_type = frame[4]
    if frame_type not in FRAME_TYPES:
        raise FrameError(f"unsupported frame type 0x{frame_type:02X}")
    return frame_type


def variant_for_software(software_version: str) -> Variant | None:
    """JK02_32S from software major 11 on, else JK02_24S; None when unparseable
    (cpp:1999-2004, ``strtoul`` of the leading digits)."""
    digits = ""
    for ch in software_version.lstrip():
        if not ch.isdigit():
            break
        digits += ch
    major = int(digits) if digits else 0
    if major == 0:
        return None
    return Variant.JK02_32S if major >= 11 else Variant.JK02_24S


Value = int | float | bool | str


def _raw(frame: bytes, f: BleField) -> int:
    fmt = {"u8": "<B", "i8": "<b", "u16": "<H", "i16": "<h", "u32": "<I", "i32": "<i"}[f.type]
    return int(struct.unpack_from(fmt, frame, f.offset)[0])


def _text(frame: bytes, f: BleField) -> str:
    """Bytes up to the first NUL within ``length`` (cpp ``std::find(..., '\\0')``)."""
    assert f.length is not None
    chunk = frame[f.offset : f.offset + f.length].split(b"\x00", 1)[0]
    text = chunk.decode("ascii", errors="replace")
    return f"{f.prefix}{text}" if text and f.prefix else text


def decode_field(frame: bytes, f: BleField) -> Value | None:
    """One field's value; None when the frame says "no value" (e.g. an
    unconnected probe, an enum index upstream has no option for)."""
    if f.offset + f.size > len(frame):
        return None
    if f.kind == "text":
        return _text(frame, f)
    if f.kind == "hex":
        return frame[f.offset : f.offset + f.size].hex()
    raw = _raw(frame, f)
    if f.kind == "bool":
        return raw != 0
    if f.kind == "flag":
        assert f.bit is not None
        return bool((raw >> f.bit) & 1)
    if f.absent_raw is not None and raw == f.absent_raw:
        return None
    if f.kind == "enum":
        return raw
    if f.scale == 1.0:
        return raw
    return round(raw * f.scale, f.decimals)


def enum_text(f: BleField, raw: int) -> str | None:
    """The text of an enum value: upstream's option, its default, or
    ``Unknown (0xNN)`` (cpp:2498-2502); None where upstream publishes nothing
    (select lookup tables, cpp:2216 etc.)."""
    assert f.enum is not None
    if 0 <= raw < len(f.enum):
        return f.enum[raw]
    if f.enum_default is not None:
        return f.enum_default
    if f.key in ("charge_status_id", "battery_type_id"):
        return f"Unknown (0x{raw:02X})"
    return None


def decode(frame: bytes, variant: Variant) -> dict[str, Value]:
    """Every catalog field of a checksum-valid frame; fields without a value are absent.

    Raises ``FrameError`` for a frame ``check_frame`` rejects.
    """
    frame_type = check_frame(frame)
    out: dict[str, Value] = {}
    for f in fields_for(frame_type, variant):
        value = decode_field(frame, f)
        if value is None:
            continue
        out[f.key] = value
        if f.text_key is not None and isinstance(value, int):
            text = enum_text(f, value)
            if text is not None:
                out[f.text_key] = text
    return out


def bms_clock_utc(raw: int) -> datetime | None:
    """The BMS clock as UTC; None when not set (cpp:1351-1355)."""
    if raw == 0:
        return None
    return datetime.fromtimestamp(raw + JK_TIME_EPOCH, tz=UTC)


@dataclass(frozen=True, slots=True)
class CellStats:
    """Cell statistics as upstream derives them (cpp:1104-1141): cells with a
    voltage above 0 count; min ignores 0 V; numbers are 1-based."""

    voltages: tuple[float, ...]
    count: int
    minimum: float
    maximum: float
    min_cell: int
    max_cell: int
    average: float
    delta: float


def cell_stats(values: dict[str, Value], variant: Variant) -> CellStats | None:
    """None when no cell reports a voltage (upstream would divide by zero)."""
    cells = 32 if variant is Variant.JK02_32S else 24
    voltages = [float(values.get(f"cell_{n}_voltage", 0.0)) for n in range(1, cells + 1)]
    present = [(i + 1, v) for i, v in enumerate(voltages) if v > 0]
    if not present:
        return None
    min_cell, minimum = min(present, key=lambda p: p[1])
    max_cell, maximum = max(present, key=lambda p: p[1])
    total = sum(v for _, v in present)
    return CellStats(
        voltages=tuple(voltages), count=len(present), minimum=minimum, maximum=maximum,
        min_cell=min_cell, max_cell=max_cell, average=round(total / len(present), 4),
        delta=round(maximum - minimum, 4),
    )


def redact(frame: bytes) -> bytes:
    """A device-info frame with the password bytes zeroed (other frames unchanged).

    The checksum is recomputed, so the result is still a valid frame (for
    storage or display; the decoder never reads those bytes anyway).
    """
    if len(frame) < FRAME_MIN_LEN or frame[4] != FRAME_DEVICE_INFO:
        return frame
    data = bytearray(frame)
    for offset, length, _, _ in REDACTED_RANGES:
        data[offset : offset + length] = bytes(length)
    data[FRAME_CHECKSUM_INDEX] = sum8(bytes(data[:FRAME_CHECKSUM_INDEX]))
    return bytes(data)


# -- write commands -----------------------------------------------------------------------


class CommandError(ValueError):
    """A write that must not be built (denied command, out of range, bad value)."""


def build_command_frame(command: int, value: int, length: int) -> bytes:
    """The 20-byte command frame (cpp:911-918, queue:53-58).

    ``AA 55 90 EB <command> <length> <value: 4 bytes little endian> <9 zero
    bytes> <sum8 of bytes 0..18>``.
    """
    if not 0 <= command <= 0xFF or not 0 <= length <= COMMAND_PAYLOAD_SIZE:
        raise CommandError("command or length out of range")
    payload = (value & 0xFFFFFFFF).to_bytes(4, "little") + bytes(COMMAND_PAYLOAD_SIZE - 4)
    head = COMMAND_PREAMBLE + bytes((command, length)) + payload
    return head + bytes((sum8(head),))


def check_command_frame(frame: bytes) -> int:
    """The command id of a well-formed 20-byte command frame."""
    if len(frame) != COMMAND_FRAME_SIZE or frame[:4] != COMMAND_PREAMBLE:
        raise CommandError("not a 20-byte AA 55 90 EB command frame")
    if sum8(frame[:-1]) != frame[-1]:
        raise CommandError("command frame checksum mismatch")
    return frame[4]


def encode_write(f: BleField, value: float | bool) -> bytes:
    """Validate ``value`` against the field's limits and build its command frame.

    The raw value is ``round(value x factor)`` — upstream truncates
    (``(int32_t)(value * factor)``, jk_number.cpp:45), which turns e.g. 3.455 V
    into 3454 mV through float error; rounding sends what was asked for.
    """
    w = f.write
    if w is None:
        raise CommandError(f"{f.key} is not writable")
    if w.command in DENIED_COMMANDS:
        raise CommandError(f"command 0x{w.command:02X} is never sent")
    numeric = float(value)
    if not w.minimum <= numeric <= w.maximum:
        raise CommandError(f"{f.key}: value {numeric:g} outside [{w.minimum:g}, {w.maximum:g}]")
    raw = round(numeric * w.factor)
    return build_command_frame(w.command, raw, w.length)


def command_supported(supported_hex: str | None, command: int) -> bool:
    """Whether the device-info bitmask lists ``command`` (cpp:2181-2187, 2006-2016).

    An absent or all-zero bitmask means "not reported": upstream then writes
    anyway, and so does the bridge.
    """
    if not supported_hex:
        return True
    mask = bytes.fromhex(supported_hex)
    if not any(mask) or command // 8 >= len(mask):
        return True
    return bool(mask[command // 8] & (1 << (command % 8)))
