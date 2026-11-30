"""Register-offset decoder for the JK BMS RS485 Modbus V1.0 / V1.1 protocol.

Pure-functional: every function takes a ``list[int]`` of register words (as
returned by ``pymodbus.ReadHoldingRegistersResponse.registers``) and returns a
frozen dataclass. No I/O, no logging, no side effects — exhaustive unit
+ property + mutation testing targets this module.

Register base addresses (from the BMS RS485 Modbus V1.0 / V1.1 spec, mirrored
in ``docs/protocol/``):

- ``0x1000`` writable settings (function 0x03 reads, function 0x10 writes).
- ``0x1200`` real-time block (read-only): cells, V/I/P, SoC, temperatures,
  alarms.
- ``0x1400`` static device info (read-only): model, FW, SW, serial.

All offsets in this module are **word offsets from the block base** (1 word =
2 bytes). The reply data on the wire is big-endian; multi-register integers
compose as ``(hi << 16) | lo`` where ``hi`` is the lower-addressed word — i.e.
register-big-endian (the JK convention, matching SEH / ciciban / the official
spec).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

# -- Block bases ----------------------------------------------------------------------

BASE_CFG: Final = 0x1000
BASE_RT: Final = 0x1200
BASE_INFO: Final = 0x1400


# -- Real-time block (offsets in words from ``BASE_RT``) -----------------------------

_OFF_CELL_VOLT_0: Final = 0x00       # uint16 ×16, mV
_OFF_CELL_PRESENT: Final = 0x20      # uint32 — bitmap, bit N = cell N+1 present
_OFF_CELL_AVG_V: Final = 0x22        # uint16, mV
_OFF_CELL_DELTA: Final = 0x23        # uint16, mV
# Per-cell wire resistance (verified against BMS_1 capture against the app's
# "Cells Wire Resistance" panel). The previous offset 0x80 in block B turned
# out to be a mirror region in this firmware.
_OFF_CELL_RES_0: Final = 0x25        # uint16 ×16, mΩ — per-cell wire resistance
_OFF_MOS_TEMP: Final = 0x45          # int16  × 0.1 °C
_OFF_TOTAL_V: Final = 0x48           # uint32, mV
_OFF_TOTAL_POWER: Final = 0x4A       # uint32, mW (magnitude)
_OFF_TOTAL_CURRENT: Final = 0x4C     # int32,  mA  (+ = charge, − = discharge)
_OFF_PROBE_1_TEMP: Final = 0x4E      # int16  × 0.1 °C
_OFF_PROBE_2_TEMP: Final = 0x4F      # int16  × 0.1 °C
_OFF_ALARM_BITS: Final = 0x50        # uint32 — alarm bitmap
_OFF_BALANCE_CURRENT: Final = 0x52   # int16,  mA
_OFF_BALANCE_STATE_SOC: Final = 0x53 # u8 balance_state | u8 SOC %
_OFF_REMAINING_CAP: Final = 0x54     # int32,  mAh
_OFF_NOMINAL_CAP: Final = 0x56       # uint32, mAh
_OFF_CYCLE_COUNT: Final = 0x58       # uint32
_OFF_TOTAL_CYCLE_CAP: Final = 0x5A   # uint32, mAh (lifetime accumulated)
_OFF_SOH_PRECHARGE: Final = 0x5C     # u8 SoH | u8 precharge
_OFF_RUNTIME: Final = 0x5E           # uint32, seconds
_OFF_CHARGE_DISCHARGE: Final = 0x60  # u8 charge_enabled | u8 discharge_enabled
# Heating fields, per spec V1.1:
#   byte 0xD0..0xD1 = UINT16 — low byte is temp-sensor-absent bitmap,
#                              high byte is Heating status (1=on, 0=off)
#   byte 0xE6      = INT16  — HeatCurrent (mA)
_OFF_TEMP_SENSOR_HEATING: Final = 0x68   # low: TempSensorAbsent bits; high: Heating
_OFF_HEATING_CURRENT: Final = 0x73       # int16, mA
# Probes 3/4/5: spec V1.1 places these at byte 0xF8/0xFA/0xFC → regs
# 0x127C/0x127D/0x127E (offsets 0x7C/0x7D/0x7E in the buffer). On PB2A16S20P
# firmware (the user's hardware), those locations read zero and the actual
# values appear at regs 0x12F4..0x12F6 in the block-C window — a documented
# firmware deviation, see specifications/README.md.
_OFF_PROBE_3_TEMP: Final = 0xF4      # SPEC-DEVIATION — spec says 0x7C
_OFF_PROBE_4_TEMP: Final = 0xF5      # SPEC-DEVIATION — spec says 0x7D
_OFF_PROBE_5_TEMP: Final = 0xF6      # SPEC-DEVIATION — spec says 0x7E
# charge_status / charge_status_time were removed: V1.0 and V1.1 RS485 Modbus
# do not document a "charge FSM state" field. The "Bulk"/"Float" status shown
# by the BMS app is sourced from the proprietary BLE/UART-TTL protocol, not
# from any Modbus register.

# Field widths of the real-time block, by word offset. The Modbus reply is
# big-endian per field, so this decoder needs no such table; the native
# master/slave frame (``jk_native``) carries the same block as little-endian
# memory and must know each field's width to rebuild these register words.
# Every word not listed here is a single 16-bit value.
RT_U32_OFFSETS: Final = frozenset({
    _OFF_CELL_PRESENT, _OFF_TOTAL_V, _OFF_TOTAL_POWER, _OFF_TOTAL_CURRENT,
    _OFF_ALARM_BITS, _OFF_REMAINING_CAP, _OFF_NOMINAL_CAP, _OFF_CYCLE_COUNT,
    _OFF_TOTAL_CYCLE_CAP, _OFF_RUNTIME,
})
# Words holding two independent bytes (``u8 hi | u8 lo``), not one integer.
RT_BYTE_PAIR_OFFSETS: Final = frozenset({
    _OFF_BALANCE_STATE_SOC, _OFF_SOH_PRECHARGE, _OFF_CHARGE_DISCHARGE,
    _OFF_TEMP_SENSOR_HEATING,
})
# Source fields stored beyond word 0x91 — outside a native status frame, whose
# 300 bytes hold a 6-byte header, words 0x00..0x91, one spare byte and a
# checksum.
RT_FIELDS_BEYOND_NATIVE_FRAME: Final = frozenset({
    "probe_3_temp_c", "probe_4_temp_c", "probe_5_temp_c",
})

MAX_CELLS: Final = 16
RT_BLOCK_WORDS: Final = 0x110        # total real-time block size we expect
INFO_BLOCK_WORDS: Final = 0x50       # static info block size


# -- Static-info block (offsets in words from ``BASE_INFO``) -------------------------

_OFF_MODEL: Final = 0x00            # ASCII 16 bytes (8 words)
_OFF_HW_VERSION: Final = 0x08       # ASCII  8 bytes (4 words)
_OFF_SW_VERSION: Final = 0x0C       # ASCII  8 bytes (4 words)
_OFF_SERIAL: Final = 0x28           # ASCII 16 bytes (8 words)


# -- Alarm bit names (from the V1.0 spec) --------------------------------------------

ALARM_NAMES: Final = (
    "wire_resistance_too_high",        # bit 0
    "mos_overtemperature",             # bit 1
    "cell_count_mismatch",             # bit 2
    "current_sensor_fault",            # bit 3
    "cell_overvoltage",                # bit 4
    "battery_overvoltage",             # bit 5
    "charge_overcurrent",              # bit 6
    "charge_short_circuit",            # bit 7
    "charge_overtemperature",          # bit 8
    "charge_undertemperature",         # bit 9
    "internal_communication_error",    # bit 10
    "cell_undervoltage",               # bit 11
    "battery_undervoltage",            # bit 12
    "discharge_overcurrent",           # bit 13
    "discharge_short_circuit",         # bit 14
    "discharge_overtemperature",       # bit 15
    "charge_mosfet_fault",             # bit 16
    "discharge_mosfet_fault",          # bit 17
    "gps_disconnected",                # bit 18
    "modify_password",                 # bit 19
    "discharge_startup_failure",       # bit 20
    "battery_overheat_alarm",          # bit 21
)




# -- Decoded dataclasses --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JkRealtime:
    """Decoded contents of the real-time block at ``0x1200``.

    ``cell_voltages_v`` and the matching min/max statistics only count cells the
    BMS reports as present via the cell-present bitmap at offset ``0x20``.
    """

    cell_voltages_v: tuple[float, ...]
    cell_resistances_ohm: tuple[float, ...]   # per-cell internal resistance, populated cells only
    cell_voltage_avg_v: float
    cell_voltage_delta_v: float
    cell_voltage_max_v: float
    cell_voltage_min_v: float
    cell_voltage_max_number: int       # 1-indexed
    cell_voltage_min_number: int
    cell_count: int

    total_voltage_v: float
    total_current_a: float             # signed: + = charge, − = discharge
    total_power_w: float               # signed (V × I)

    mos_temp_c: float
    probe_1_temp_c: float
    probe_2_temp_c: float
    probe_3_temp_c: float
    probe_4_temp_c: float
    probe_5_temp_c: float

    balance_current_a: float
    balance_active: bool

    soc_percentage: int
    soh_percentage: int
    remaining_capacity_ah: float
    nominal_capacity_ah: float
    cycle_count: int
    total_cycle_capacity_ah: float
    runtime_s: int

    charge_enabled: bool
    discharge_enabled: bool

    heating_active: bool
    heating_current_a: float

    alarm_bits: int
    alarms: tuple[str, ...]
    alarms_csv: str                    # alarms joined with ',' — friendlier for HA dashboards


@dataclass(frozen=True, slots=True)
class JkStaticInfo:
    """Decoded contents of the static-info block at ``0x1400``."""

    model: str
    hw_version: str
    sw_version: str
    serial_number: str


# -- Primitive helpers ----------------------------------------------------------------


def _u16(regs: list[int], off: int) -> int:
    """Unsigned 16-bit register word."""
    return regs[off] & 0xFFFF


def _i16(regs: list[int], off: int) -> int:
    """Signed 16-bit register word (two's complement)."""
    v = regs[off] & 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _u32(regs: list[int], off: int) -> int:
    """Unsigned 32-bit composed from two consecutive registers (hi first)."""
    return ((regs[off] & 0xFFFF) << 16) | (regs[off + 1] & 0xFFFF)


def _i32(regs: list[int], off: int) -> int:
    """Signed 32-bit composed from two consecutive registers (hi first)."""
    v = _u32(regs, off)
    return v - 0x1_0000_0000 if v >= 0x8000_0000 else v


def _ascii(regs: list[int], off: int, length_bytes: int) -> str:
    """Decode an ASCII string spanning ``length_bytes // 2`` registers.

    Each register word carries two ASCII bytes (hi then lo). NULs and trailing
    whitespace are stripped — the BMS pads with NULs.
    """
    out: list[str] = []
    for i in range(length_bytes // 2):
        w = regs[off + i] & 0xFFFF
        hi = (w >> 8) & 0xFF
        lo = w & 0xFF
        if hi:
            out.append(chr(hi))
        if lo:
            out.append(chr(lo))
    return "".join(out).rstrip("\x00").strip()


# -- Top-level decoders ---------------------------------------------------------------


def decode_realtime(regs: list[int]) -> JkRealtime:
    """Decode the real-time block starting at register ``0x1200``.

    ``regs`` should be a list of at least ``RT_BLOCK_WORDS`` register words
    (zero-fill is fine for words the BMS didn't return; the runner stitches
    blocks A/B/C and zeros the gaps). Raises ``ValueError`` if the list is
    too short for the minimum data we always need (cells through SoC).
    """
    if len(regs) < RT_BLOCK_WORDS:
        raise ValueError(
            f"regs list too short: got {len(regs)} words, need {RT_BLOCK_WORDS}"
        )

    # Cell voltages — gated by the present-bitmap so non-16S packs don't report
    # phantom 0 V cells. Bit N of the bitmap = cell (N+1) is enabled.
    present = _u32(regs, _OFF_CELL_PRESENT)
    cells: list[float] = []
    resistances: list[float] = []
    for i in range(MAX_CELLS):
        if present & (1 << i):
            mv = _u16(regs, _OFF_CELL_VOLT_0 + i)
            cells.append(mv / 1000.0)
            mohm = _u16(regs, _OFF_CELL_RES_0 + i)
            resistances.append(mohm / 1000.0)

    cell_count = len(cells)
    if cells:
        cell_max_v = max(cells)
        cell_min_v = min(cells)
        cell_max_number = cells.index(cell_max_v) + 1
        cell_min_number = cells.index(cell_min_v) + 1
        cell_avg_v = sum(cells) / cell_count
        cell_delta_v = cell_max_v - cell_min_v
    else:
        # No cells reported as present — fall back to the BMS's own averages.
        cell_max_v = cell_min_v = 0.0
        cell_max_number = cell_min_number = 0
        cell_avg_v = _u16(regs, _OFF_CELL_AVG_V) / 1000.0
        cell_delta_v = _u16(regs, _OFF_CELL_DELTA) / 1000.0

    total_v = _u32(regs, _OFF_TOTAL_V) / 1000.0
    total_current_a = _i32(regs, _OFF_TOTAL_CURRENT) / 1000.0
    total_power_w = total_v * total_current_a  # signed by current

    bal_state_soc = _u16(regs, _OFF_BALANCE_STATE_SOC)
    balance_state = (bal_state_soc >> 8) & 0xFF
    soc = bal_state_soc & 0xFF

    soh_precharge = _u16(regs, _OFF_SOH_PRECHARGE)
    soh = (soh_precharge >> 8) & 0xFF

    chg_dis = _u16(regs, _OFF_CHARGE_DISCHARGE)
    charge_enabled = bool((chg_dis >> 8) & 0xFF)
    discharge_enabled = bool(chg_dis & 0xFF)

    alarm_bits = _u32(regs, _OFF_ALARM_BITS)
    alarms = tuple(
        ALARM_NAMES[i]
        for i in range(len(ALARM_NAMES))
        if alarm_bits & (1 << i)
    )

    # Spec V1.1 reg 0x1268 (byte 0xD0..0xD1): byte 0 = TempSensorAbsent
    # bitmap (bits 0..5 for MOS/BAT1..5), byte 1 = Heating status (1=on,
    # 0=off). In Modbus big-endian-word order, byte 0 is the HIGH byte and
    # byte 1 is the LOW byte. Verified against BLE app on BMS_1: capture has
    # 0xFF00 here (TempSensors all normal, Heating OFF), and the app
    # consistently shows "Heating Status: OFF".
    temp_heat_word = _u16(regs, _OFF_TEMP_SENSOR_HEATING)
    heating_active = (temp_heat_word & 0xFF) != 0

    return JkRealtime(
        cell_voltages_v=tuple(cells),
        cell_resistances_ohm=tuple(resistances),
        cell_voltage_avg_v=cell_avg_v,
        cell_voltage_delta_v=cell_delta_v,
        cell_voltage_max_v=cell_max_v,
        cell_voltage_min_v=cell_min_v,
        cell_voltage_max_number=cell_max_number,
        cell_voltage_min_number=cell_min_number,
        cell_count=cell_count,
        total_voltage_v=total_v,
        total_current_a=total_current_a,
        total_power_w=total_power_w,
        mos_temp_c=_i16(regs, _OFF_MOS_TEMP) / 10.0,
        probe_1_temp_c=_i16(regs, _OFF_PROBE_1_TEMP) / 10.0,
        probe_2_temp_c=_i16(regs, _OFF_PROBE_2_TEMP) / 10.0,
        probe_3_temp_c=_i16(regs, _OFF_PROBE_3_TEMP) / 10.0,
        probe_4_temp_c=_i16(regs, _OFF_PROBE_4_TEMP) / 10.0,
        probe_5_temp_c=_i16(regs, _OFF_PROBE_5_TEMP) / 10.0,
        balance_current_a=_i16(regs, _OFF_BALANCE_CURRENT) / 1000.0,
        balance_active=balance_state != 0,
        soc_percentage=soc,
        soh_percentage=soh,
        remaining_capacity_ah=_i32(regs, _OFF_REMAINING_CAP) / 1000.0,
        nominal_capacity_ah=_u32(regs, _OFF_NOMINAL_CAP) / 1000.0,
        cycle_count=_u32(regs, _OFF_CYCLE_COUNT),
        total_cycle_capacity_ah=_u32(regs, _OFF_TOTAL_CYCLE_CAP) / 1000.0,
        runtime_s=_u32(regs, _OFF_RUNTIME),
        charge_enabled=charge_enabled,
        discharge_enabled=discharge_enabled,
        heating_active=heating_active,
        heating_current_a=_i16(regs, _OFF_HEATING_CURRENT) / 1000.0,
        alarm_bits=alarm_bits,
        alarms=alarms,
        alarms_csv=",".join(alarms),
    )


def decode_static_info(regs: list[int]) -> JkStaticInfo:
    """Decode the static-info block starting at register ``0x1400``."""
    if len(regs) < INFO_BLOCK_WORDS:
        raise ValueError(
            f"regs list too short: got {len(regs)} words, need {INFO_BLOCK_WORDS}"
        )
    return JkStaticInfo(
        model=_ascii(regs, _OFF_MODEL, 16),
        hw_version=_ascii(regs, _OFF_HW_VERSION, 8),
        sw_version=_ascii(regs, _OFF_SW_VERSION, 8),
        serial_number=_ascii(regs, _OFF_SERIAL, 16),
    )


def format_runtime(total_seconds: int) -> str:
    """Format runtime seconds as ``DDDdHHhMMm`` for HA display."""
    if total_seconds < 0:
        raise ValueError("total_seconds must be non-negative")
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    return f"{days}d{hours:02d}h{minutes:02d}m"
