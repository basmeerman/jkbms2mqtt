"""The canonical BLE decoder (``protocol.jk_ble``) against upstream example frames,
synthetic frames built from the catalog layout, and the bridge's own
hardware-verified native-frame decoder."""

from __future__ import annotations

import json
import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt.ble_field_docs import (
    app_label,
    counts,
    entity_of,
    render_field_table_js,
    render_matrix_md,
)
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_ble import (
    DENIED_COMMANDS,
    FIELDS,
    FRAME_CELL_INFO,
    FRAME_DEVICE_INFO,
    FRAME_SETTINGS,
    REDACTED_RANGES,
    BleField,
    CommandError,
    FrameError,
    Variant,
)
from jkbms2mqtt.protocol.jk_modbus import RT_FIELDS_BEYOND_NATIVE_FRAME, decode_realtime
from jkbms2mqtt.protocol.jk_native import settings_values, status_registers
from jkbms2mqtt.protocol.jk_settings import all_registers

ADDON = Path(__file__).resolve().parents[2]
FIXTURES = json.loads((ADDON / "tests" / "fixtures" / "ble" / "syssi_frames.json").read_text())
FRAMES: list[dict[str, Any]] = FIXTURES["frames"]


def frame_bytes(entry: dict[str, Any]) -> bytes:
    return bytes.fromhex(entry["hex"])


def make_frame(frame_type: int, body: dict[int, bytes] | None = None, length: int = 300) -> bytes:
    """A checksum-valid frame with ``body`` bytes placed at their offsets."""
    data = bytearray(length)
    data[:4] = jk_ble.FRAME_HEADER
    data[4] = frame_type
    for offset, chunk in (body or {}).items():
        data[offset : offset + len(chunk)] = chunk
    data[299] = jk_ble.sum8(bytes(data[:299]))
    return bytes(data)


def _pack(f: BleField, raw: int) -> bytes:
    fmt = {"u8": "<B", "i8": "<b", "u16": "<H", "i16": "<h", "u32": "<I", "i32": "<i"}[f.type]
    return struct.pack(fmt, raw)


# -- upstream frames -----------------------------------------------------------------------


@pytest.mark.parametrize("entry", FRAMES, ids=[e["source"] for e in FRAMES])
def test_upstream_frames_decode_as_their_comments_say(entry: dict[str, Any]) -> None:
    frame = frame_bytes(entry)
    assert jk_ble.check_frame(frame) == entry["type"]
    values = jk_ble.decode(frame, Variant.JK02_32S)
    for key, expected in entry.get("expect", {}).items():
        assert values[key] == expected, key


def test_upstream_device_info_gives_the_variant() -> None:
    infos = [e for e in FRAMES if e["type"] == FRAME_DEVICE_INFO]
    assert len(infos) == 2
    for entry in infos:
        values = jk_ble.decode(frame_bytes(entry), Variant.JK02_32S)
        assert jk_ble.variant_for_software(str(values["sw_version"])) is Variant.JK02_32S


def test_fixture_device_info_frames_carry_no_password() -> None:
    for entry in FRAMES:
        frame = frame_bytes(entry)
        if frame[4] == FRAME_DEVICE_INFO:
            for offset, length, _, _ in REDACTED_RANGES:
                assert frame[offset : offset + length] == bytes(length)


def test_cell_info_example_statistics() -> None:
    entry = next(e for e in FRAMES if e["source"].endswith("charge-status.yaml:9-27"))
    values = jk_ble.decode(frame_bytes(entry), Variant.JK02_32S)
    stats = jk_ble.cell_stats(values, Variant.JK02_32S)
    assert stats is not None
    assert (stats.count, stats.minimum, stats.maximum, stats.min_cell, stats.max_cell) == (
        16, 3.32, 3.337, 13, 16)
    assert values["total_voltage"] == 53.224
    assert values["balancer_status"] == "Idle"


@pytest.mark.parametrize(
    "entry", [e for e in FRAMES if e["type"] == FRAME_CELL_INFO],
    ids=lambda e: e["source"],
)
def test_cell_info_agrees_with_the_native_decoder(entry: dict[str, Any]) -> None:
    """The JK02_32S cell-info frame is the RS485 0x1200 block + 6 header bytes,
    exactly the native RS485-2 frame the bridge already decodes (hardware-verified
    on the owner's bank in passive listening). Every mapped field must agree."""
    frame = frame_bytes(entry)[:300]
    values = jk_ble.decode(frame, Variant.JK02_32S)
    live = decode_realtime(status_registers(frame))
    checked = 0
    for f in jk_ble.fields_for(FRAME_CELL_INFO, Variant.JK02_32S):
        if f.existing is None or not f.existing.startswith("live:") or f.key not in values:
            continue
        attr = f.existing.split(":", 1)[1]
        if "[" in attr or attr in RT_FIELDS_BEYOND_NATIVE_FRAME:
            continue
        expected = getattr(live, attr)
        got = values[f.key]
        if isinstance(expected, bool):
            assert bool(got) is expected, f.key
        else:
            assert got == pytest.approx(expected, abs=1e-6), f.key
        checked += 1
    assert checked >= 15
    assert values["balancer_status_id"] != 0 or not live.balance_active


def test_settings_agree_with_the_native_decoder() -> None:
    entry = next(e for e in FRAMES if e["type"] == FRAME_SETTINGS)
    frame = frame_bytes(entry)[:300]
    values = jk_ble.decode(frame, Variant.JK02_32S)
    native = {reg.name: v for reg, v in settings_values(frame).items()}
    mapped = [f for f in jk_ble.fields_for(FRAME_SETTINGS, Variant.JK02_32S)
              if f.existing and f.existing.startswith("setting:")]
    assert len(mapped) == len(all_registers())
    for f in mapped:
        expected = native[f.key]
        if isinstance(expected, bool):
            assert bool(values[f.key]) is expected, f.key
        else:
            assert values[f.key] == pytest.approx(expected), f.key


# -- synthetic frames from the catalog layout -----------------------------------------------


def _synthetic(frame_type: int, variant: Variant) -> tuple[bytes, dict[str, Any]]:
    """Every numeric field of the frame type gets a distinct raw value."""
    body: dict[int, bytes] = {}
    expected: dict[str, Any] = {}
    flags: dict[int, int] = {}
    for i, f in enumerate(jk_ble.fields_for(frame_type, variant)):
        if any(o <= f.offset < o + n for o, n, _, _ in REDACTED_RANGES) and frame_type == 3:
            pytest.fail(f"{f.key} overlaps a password range")
        if f.kind == "flag":
            assert f.bit is not None
            flags[f.offset] = flags.get(f.offset, 0) | (1 << f.bit)
            expected[f.key] = True
            continue
        if f.kind == "text":
            assert f.length is not None
            text = f"T{i}"[: f.length]
            body[f.offset] = text.encode()
            expected[f.key] = f"{f.prefix}{text}"
            continue
        if f.kind == "hex":
            chunk = bytes((i + k) & 0xFF for k in range(f.size))
            body[f.offset] = chunk
            expected[f.key] = chunk.hex()
            continue
        raw = (i % 3) + 1 if f.kind in ("bool", "enum") else 7 + i
        if f.type in ("i8", "i16", "i32") and i % 2:
            raw = -raw
        body[f.offset] = _pack(f, raw)
        if f.kind == "bool":
            expected[f.key] = True
        elif f.kind == "enum":
            expected[f.key] = raw
        else:
            expected[f.key] = raw if f.scale == 1.0 else round(raw * f.scale, f.decimals)
    frame = bytearray(make_frame(frame_type, body))
    for offset, value in flags.items():
        frame[offset] |= value
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    for f in jk_ble.fields_for(frame_type, variant):
        if f.kind == "hex":  # a flag may sit inside a bitmask (has_clock in supported_commands)
            expected[f.key] = frame[f.offset : f.offset + f.size].hex()
    return bytes(frame), expected


def test_decimals_and_unknown_key() -> None:
    assert jk_ble.field_by_key("total_voltage").decimals == 3
    assert jk_ble.field_by_key("cycle_count").decimals == 0
    with pytest.raises(KeyError):
        jk_ble.field_by_key("nope")


@pytest.mark.parametrize("variant", list(Variant))
@pytest.mark.parametrize("frame_type", [FRAME_SETTINGS, FRAME_CELL_INFO, FRAME_DEVICE_INFO])
def test_synthetic_frames_round_trip(frame_type: int, variant: Variant) -> None:
    frame, expected = _synthetic(frame_type, variant)
    values = jk_ble.decode(frame, variant)
    for key, value in expected.items():
        assert values[key] == value, key


def test_variants_place_fields_differently() -> None:
    total24 = next(f for f in FIELDS if f.key == "total_voltage" and f.variant == "24s")
    total32 = next(f for f in FIELDS if f.key == "total_voltage" and f.variant == "32s")
    assert (total24.offset, total32.offset) == (118, 150)
    frame = make_frame(FRAME_CELL_INFO, {118: struct.pack("<I", 52000), 150: struct.pack("<I", 53000)})
    assert jk_ble.decode(frame, Variant.JK02_24S)["total_voltage"] == 52.0
    assert jk_ble.decode(frame, Variant.JK02_32S)["total_voltage"] == 53.0
    # 32 cells only in JK02_32S; the 24S frame has its resistances there.
    assert "cell_25_voltage" in jk_ble.decode(frame, Variant.JK02_32S)
    assert "cell_25_voltage" not in jk_ble.decode(frame, Variant.JK02_24S)
    assert "charge_status_id" not in jk_ble.decode(frame, Variant.JK02_24S)


def test_unconnected_probe_has_no_value() -> None:
    frame = make_frame(FRAME_CELL_INFO, {130 + 32: struct.pack("<h", -2000),
                                         132 + 32: struct.pack("<h", 215)})
    values = jk_ble.decode(frame, Variant.JK02_32S)
    assert "probe_1_temp" not in values
    assert values["probe_2_temp"] == 21.5


def test_enum_texts() -> None:
    bal = jk_ble.field_by_key("balancer_status_id")
    charge = jk_ble.field_by_key("charge_status_id")
    uart = jk_ble.field_by_key("uart1_protocol_id")
    assert jk_ble.enum_text(bal, 2) == "Discharge balancing"
    assert jk_ble.enum_text(bal, 9) == "Balancing"
    assert jk_ble.enum_text(charge, 7) == "Unknown (0x07)"
    assert jk_ble.enum_text(uart, 200) is None
    frame = make_frame(FRAME_DEVICE_INFO, {30: b"15.41", 184: b"\xc8"})
    values = jk_ble.decode(frame, Variant.JK02_32S)
    assert values["uart1_protocol_id"] == 200
    assert "uart1_protocol" not in values


def test_manufacturing_date_prefix_only_when_set() -> None:
    assert jk_ble.decode(make_frame(FRAME_DEVICE_INFO), Variant.JK02_32S)["manufacturing_date"] == ""


def test_field_beyond_the_frame_has_no_value() -> None:
    f = jk_ble.field_by_key("protocol_version")
    assert jk_ble.decode_field(b"\x00" * 10, f) is None


def test_cell_stats_without_cells() -> None:
    assert jk_ble.cell_stats({}, Variant.JK02_24S) is None


def test_bms_clock() -> None:
    assert jk_ble.bms_clock_utc(0) is None
    assert jk_ble.bms_clock_utc(1) == datetime(2019, 12, 31, 16, 0, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("software", "variant"),
    [("15.41", Variant.JK02_32S), ("11.0", Variant.JK02_32S), ("10.07", Variant.JK02_24S),
     (" 19", Variant.JK02_32S), ("", None), ("V15", None), ("0.1", None)],
)
def test_variant_for_software(software: str, variant: Variant | None) -> None:
    assert jk_ble.variant_for_software(software) is variant


# -- frame validation ------------------------------------------------------------------------


def test_bad_checksum() -> None:
    frame = bytearray(make_frame(FRAME_CELL_INFO))
    frame[299] ^= 1
    with pytest.raises(FrameError, match="checksum"):
        jk_ble.check_frame(bytes(frame))


def test_bad_header() -> None:
    frame = bytearray(make_frame(FRAME_CELL_INFO))
    frame[0] = 0
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    with pytest.raises(FrameError, match="55 AA EB 90"):
        jk_ble.check_frame(bytes(frame))


def test_unknown_type() -> None:
    with pytest.raises(FrameError, match="0x05"):
        jk_ble.decode(make_frame(0x05), Variant.JK02_32S)


@pytest.mark.parametrize("length", [0, 299, 513])
def test_truncated_or_oversized(length: int) -> None:
    frame = (make_frame(FRAME_CELL_INFO) + bytes(300))[:length]
    with pytest.raises(FrameError, match="length"):
        jk_ble.check_frame(frame)


def test_longer_frames_use_the_checksum_at_299() -> None:
    frame = make_frame(FRAME_CELL_INFO, length=320)
    assert jk_ble.check_frame(frame) == FRAME_CELL_INFO


def test_redact() -> None:
    body = {62: b"1234", 97: b"0000", 118: b"654321", 6: b"JK_PB"}
    frame = make_frame(FRAME_DEVICE_INFO, body)
    clean = jk_ble.redact(frame)
    assert b"1234" not in clean and b"654321" not in clean
    assert clean[6:11] == b"JK_PB"
    assert jk_ble.check_frame(clean) == FRAME_DEVICE_INFO
    cell = make_frame(FRAME_CELL_INFO, {62: b"1234"})
    assert jk_ble.redact(cell) == cell
    assert jk_ble.redact(b"\x00") == b"\x00"


def test_decoder_never_returns_password_text() -> None:
    frame = make_frame(FRAME_DEVICE_INFO, {62: b"devpass1", 97: b"code1", 118: b"setpass1"})
    values = jk_ble.decode(frame, Variant.JK02_32S)
    joined = json.dumps(values)
    for secret in ("devpass1", "code1", "setpass1"):
        assert secret not in joined


# -- commands ----------------------------------------------------------------------------------


def test_command_frame_layout() -> None:
    frame = jk_ble.build_command_frame(0x09, 3455, 4)
    assert frame.hex() == "aa5590eb09047f0d0000000000000000000000" + f"{jk_ble.sum8(frame[:19]):02x}"
    assert len(frame) == 20
    assert jk_ble.check_command_frame(frame) == 0x09


def test_upstream_documented_command_bytes() -> None:
    """number:102 '09 04 7f0d0000 Requested charge voltage 3.455 V'; number:145-146
    'b3 01 14 ... 2.0 h', 'b4 01 5a ... 9.0 h'."""
    rcv = jk_ble.encode_write(jk_ble.field_by_key("cell_request_charge_voltage"), 3.455)
    assert rcv[4:10].hex() == "09047f0d0000"
    rcvt = jk_ble.encode_write(jk_ble.field_by_key("cell_request_charge_voltage_time"), 2.0)
    assert rcvt[4:7].hex() == "b30114"
    rfvt = jk_ble.encode_write(jk_ble.field_by_key("cell_request_float_voltage_time"), 9.0)
    assert rfvt[4:7].hex() == "b4015a"


def test_negative_values_are_twos_complement() -> None:
    frame = jk_ble.encode_write(jk_ble.field_by_key("discharge_undertemperature_protection"), -10)
    assert frame[4:10].hex() == "3a01f6ffffff"
    utp = jk_ble.encode_write(jk_ble.field_by_key("charge_undertemperature_protection"), -22.0)
    assert utp[4:10].hex() == "180424ffffff"  # number:117 '18 04 24ffffff Charge UTP -22.0'


def test_switch_writes_one_with_length_4() -> None:
    frame = jk_ble.encode_write(jk_ble.field_by_key("charging_switch"), True)
    assert frame[4:10].hex() == "1d0401000000"  # number:122 '1d 04 01000000'


def test_encode_write_refusals() -> None:
    with pytest.raises(CommandError, match="not writable"):
        jk_ble.encode_write(jk_ble.field_by_key("total_voltage"), 1)
    with pytest.raises(CommandError, match="outside"):
        jk_ble.encode_write(jk_ble.field_by_key("cell_request_charge_voltage"), 9.9)
    denied = BleField(key="x", label="x", frame=1, offset=6, type="u8", group="g", cite="",
                      write=jk_ble.Write(command=0x9D, factor=1, length=1, verify="settings",
                                         tier=jk_ble.WriteTier.BASIC, minimum=0, maximum=1,
                                         step=1, cite=""))
    with pytest.raises(CommandError, match="never sent"):
        jk_ble.encode_write(denied, 1)


def test_command_frame_refusals() -> None:
    with pytest.raises(CommandError):
        jk_ble.build_command_frame(0x100, 0, 4)
    with pytest.raises(CommandError):
        jk_ble.build_command_frame(0x01, 0, 14)
    with pytest.raises(CommandError, match="20-byte"):
        jk_ble.check_command_frame(b"\xaa\x55\x90\xeb")
    bad = bytearray(jk_ble.build_command_frame(0x01, 1, 4))
    bad[19] ^= 0xFF
    with pytest.raises(CommandError, match="checksum"):
        jk_ble.check_command_frame(bytes(bad))


def test_command_supported() -> None:
    assert jk_ble.command_supported(None, 0x09)
    assert jk_ble.command_supported("00" * 32, 0x09)
    mask = bytearray(32)
    mask[1] = 0x02  # command 0x09
    assert jk_ble.command_supported(mask.hex(), 0x09)
    assert not jk_ble.command_supported(mask.hex(), 0x0A)
    assert jk_ble.command_supported("02", 0x90)


# -- catalog invariants ---------------------------------------------------------------------


def test_no_writable_command_is_denied_or_a_duplicate() -> None:
    commands = [f.write.command for f in jk_ble.writable_fields() if f.write]
    assert len(commands) == len(set(commands))
    assert not set(commands) & set(DENIED_COMMANDS)


def test_non_setting_actions_are_denied() -> None:
    # The ESP gateway's deny list and reserved commands (esphome gateway_core.h).
    for command in (0x65, 0x66, 0x9D, 0xA3, 0x9C, 0xA0, 0x68, 0x69, 0x6A, 0x6B, 0x6D, 0x9B,
                    0x96, 0x97, 0xA1, 0xA7, 0xC8):
        assert command in DENIED_COMMANDS


def test_rows_are_unique_and_inside_a_300_byte_frame() -> None:
    seen = set()
    for f in FIELDS:
        ident = (f.frame, f.key, f.variant)
        assert ident not in seen, ident
        seen.add(ident)
        assert f.offset >= 6 and f.offset + f.size <= 299, f.key
        if f.frame == FRAME_DEVICE_INFO:
            for o, n, _, _ in REDACTED_RANGES:
                assert f.offset + f.size <= o or f.offset >= o + n, f.key
        assert f.cite


def test_every_existing_mapping_resolves() -> None:
    for f in FIELDS:
        if f.existing:
            assert entity_of(f), f.key
        if f.existing and f.existing.startswith(("setting:", "bit:")):
            assert app_label(f), f.key
            assert f.write is not None and f.write.tier_source == "bridge"
    bogus = BleField(key="x", label="x", frame=2, offset=6, type="u8", group="g", cite="",
                     existing="live:nope")
    with pytest.raises(KeyError):
        entity_of(bogus)
    with pytest.raises(KeyError):
        entity_of(BleField(key="x", label="x", frame=3, offset=6, type="u8", group="g", cite="",
                           existing="static:nope"))


def test_new_writable_settings_have_the_owner_approved_tier() -> None:
    new = [f for f in jk_ble.writable_fields() if not f.existing]
    assert new and all(f.write and f.write.tier_source == "owner" for f in new)


# Owner decisions 2026-12-17: the tiers of the 16 BLE-only settings.
OWNER_BASIC = {
    "cell_request_charge_voltage_time", "cell_request_float_voltage_time", "re_bulk_soc",
    "charging_float_mode_switch", "display_always_on_switch", "smart_sleep_delay",
}
OWNER_SAFETY = {
    "heating_switch", "heating_start_temperature", "heating_stop_temperature",
    "disable_temperature_sensors_switch", "discharge_precharge_time",
    "discharge_undertemperature_protection", "discharge_undertemperature_protection_recovery",
    "discharge_overcurrent_protection_2_switch", "discharge_overcurrent_protection_3_switch",
    "dry_contact_alarm_intermittent_switch",
}
# Read-only (never written, command denied): communication protocols, port mode,
# emergency, GPS locks.
OWNER_READ_ONLY = {
    "uart1_protocol_id", "can_protocol_id", "uart2_protocol_id", "uart3_protocol_id",
    "multiplexed_port_rs485", "emergency_button_trigger_switch", "emergency_duration",
    "gps_locked_charging_switch", "gps_locked_discharging_switch",
}


def test_ble_only_setting_tiers_match_the_owner_decision() -> None:
    new = {f.key: f.write for f in jk_ble.writable_fields() if not f.existing}
    assert {k for k, w in new.items() if w and w.tier is jk_ble.WriteTier.BASIC} == OWNER_BASIC
    assert {k for k, w in new.items() if w and w.tier is jk_ble.WriteTier.SAFETY} == OWNER_SAFETY
    for key in OWNER_READ_ONLY:
        assert jk_ble.field_by_key(key).write is None, key
    for command in (0x2A, 0x31, 0x35, 0x36, 0xA5, 0xA6, 0xA8, 0xB5, 0xB6):
        assert command in DENIED_COMMANDS


def test_counts() -> None:
    c = counts()
    assert set(c) == {FRAME_SETTINGS, FRAME_CELL_INFO, FRAME_DEVICE_INFO}
    for frame, n in c.items():
        assert n["existing"] + n["new"] + n["page_only"] == n["keys"], frame


def test_committed_artefacts_match_the_catalog() -> None:
    """Regenerate with ``PYTHONPATH=src python scripts/build_ble_field_table.py``."""
    table = (ADDON.parent / "jk-ble-gateway" / "web" / "field_table.js").read_text(encoding="utf-8")
    matrix = (ADDON.parent / "jk-ble-gateway" / "BLE_FIELD_MATRIX.md").read_text(encoding="utf-8")
    assert table == render_field_table_js()
    assert matrix == render_matrix_md()


def test_field_table_shape() -> None:
    body = render_field_table_js().split("window.JK_FIELD_TABLE = ", 1)[1].rstrip().rstrip(";")
    table = json.loads(body)
    assert table["version"] == 1
    allowed = {"key", "label", "app_label", "frame", "offset", "type", "scale", "unit",
               "variant", "len", "bit"}
    for group in table["groups"]:
        for row in group["rows"]:
            assert set(row) <= allowed
            assert row["type"] in ("u8", "i8", "u16", "i16", "u32", "i32", "str", "hex")
            if "bit" in row:
                assert 0 <= row["bit"] < 8 * {"u8": 1, "u16": 2, "u32": 4}[row["type"]]
