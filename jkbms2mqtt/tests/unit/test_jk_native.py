"""Tests for protocol/jk_native.py — the receive-only native bus decoder.

Two layers: synthetic frames pin every framing rule, and the recorded traffic
of this bank proves the rules hold on the real bus — independent of how the
gateway happened to split the stream into TCP chunks.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from pathlib import Path

import pytest

from jkbms2mqtt.protocol.jk_modbus import (
    RT_BLOCK_WORDS,
    RT_BYTE_PAIR_OFFSETS,
    RT_FIELDS_BEYOND_NATIVE_FRAME,
    RT_U32_OFFSETS,
    decode_realtime,
)
from jkbms2mqtt.protocol.jk_native import (
    ACK_LEN,
    FRAME_LEN,
    STATUS_WORDS,
    TYPE_DEVICE_INFO,
    TYPE_SETTINGS,
    TYPE_STATUS,
    NativeFramer,
    crc16_modbus,
    settings_address,
    settings_values,
    status_registers,
    sum8,
)
from jkbms2mqtt.protocol.jk_settings import BASIC_REGISTERS, SAFETY_REGISTERS
from tests.passive_replay import (
    BANK_ADDRESSES,
    SMOKE,
    STEADY,
    load_chunks,
    make_ack,
    make_frame,
    stream,
)

EVIDENCE = Path(__file__).resolve().parents[2] / "scripts" / "captures" / "hw_evidence"


def _frames(framer: NativeFramer, data: bytes) -> list:
    return framer.feed(data)


class TestChecksums:
    def test_sum8_wraps(self) -> None:
        assert sum8(b"\xff\x02") == 0x01
        assert sum8(b"") == 0

    def test_crc16_modbus_reference_vector(self) -> None:
        # The standard Modbus example: read 2 registers at 0 from slave 1 -> CRC C40B.
        assert crc16_modbus(bytes.fromhex("010300000002")) == 0x0BC4

    def test_crc16_matches_recorded_request(self) -> None:
        # First bytes of the smoke capture: the master asking pack 4 for settings.
        request = bytes.fromhex("0410161e0001020000ed7f")
        assert crc16_modbus(request[:-2]) == int.from_bytes(request[-2:], "little")


class TestFramer:
    def test_status_frame_with_ack_is_attributed_to_ack_address(self) -> None:
        frame = make_frame(TYPE_STATUS)
        out = NativeFramer().feed(frame + make_ack(5, TYPE_STATUS))
        assert [(f.address, f.frame_type, f.data) for f in out] == [(5, TYPE_STATUS, frame)]

    def test_noise_and_requests_between_frames_are_skipped(self) -> None:
        request = bytes.fromhex("0410161e0001020000ed7f")
        data = request + make_frame(TYPE_STATUS) + make_ack(2, TYPE_STATUS) + b"\x00\x13\x37"
        framer = NativeFramer()
        assert [f.address for f in framer.feed(data)] == [2]
        assert framer.stats.frames == 1

    def test_waits_for_the_acknowledgement(self) -> None:
        framer = NativeFramer()
        frame, ack = make_frame(TYPE_STATUS), make_ack(3, TYPE_STATUS)
        assert framer.feed(frame + ack[:-1]) == []
        assert [f.address for f in framer.feed(ack[-1:])] == [3]

    def test_header_split_across_chunks(self) -> None:
        framer = NativeFramer()
        data = b"\x01\x02" + make_frame(TYPE_STATUS) + make_ack(6, TYPE_STATUS)
        assert framer.feed(data[:4]) == []  # "01 02 55 AA" — header incomplete
        assert [f.address for f in framer.feed(data[4:])] == [6]

    def test_garbage_without_header_is_not_kept(self) -> None:
        framer = NativeFramer()
        framer.feed(b"\x00" * 10_000)
        assert len(framer._buf) <= 3

    def test_bad_checksum_is_rejected_and_resyncs(self) -> None:
        broken = bytearray(make_frame(TYPE_STATUS))
        broken[100] ^= 0xFF
        good = make_frame(TYPE_STATUS)
        framer = NativeFramer()
        out = framer.feed(bytes(broken) + make_ack(2, TYPE_STATUS) + good + make_ack(3, TYPE_STATUS))
        assert [f.address for f in out] == [3]
        assert framer.stats.bad_checksum == 1

    @pytest.mark.parametrize(
        "ack",
        [
            make_ack(2, TYPE_SETTINGS),  # acknowledges a different register
            bytes([2, 0x03]) + make_ack(2, TYPE_STATUS)[2:],  # not FC10
            make_ack(2, TYPE_STATUS)[:4] + b"\x00\x02" + make_ack(2, TYPE_STATUS)[6:],  # qty 2
            make_ack(2, TYPE_STATUS)[:-1] + b"\x00",  # CRC wrong
        ],
    )
    def test_frame_without_valid_ack_is_never_attributed(self, ack: bytes) -> None:
        framer = NativeFramer()
        assert framer.feed(make_frame(TYPE_STATUS) + ack) == []
        assert framer.stats.unattributed == 1

    def test_settings_frame_must_state_the_acknowledged_address(self) -> None:
        framer = NativeFramer()
        good = make_frame(TYPE_SETTINGS, settings_address=4) + make_ack(4, TYPE_SETTINGS)
        bad = make_frame(TYPE_SETTINGS, settings_address=5) + make_ack(4, TYPE_SETTINGS)
        assert [f.address for f in framer.feed(bad + good)] == [4]
        assert framer.stats.address_mismatch == 1

    def test_device_info_frame_is_passed_through(self) -> None:
        out = NativeFramer().feed(make_frame(TYPE_DEVICE_INFO) + make_ack(2, TYPE_DEVICE_INFO))
        assert [f.frame_type for f in out] == [TYPE_DEVICE_INFO]

    def test_reset_discards_a_partial_frame(self) -> None:
        framer = NativeFramer()
        frame, ack = make_frame(TYPE_STATUS), make_ack(2, TYPE_STATUS)
        framer.feed(frame[:150])
        framer.reset()
        # The tail of the old frame alone has no header: nothing emerges.
        assert framer.feed(frame[150:] + ack) == []
        assert [f.address for f in framer.feed(frame + ack)] == [2]


class TestStatusRegisters:
    def test_u16_fields_are_little_endian(self) -> None:
        regs = status_registers(make_frame(TYPE_STATUS, {0: 0x0CE4}))
        assert regs[0] == 0x0CE4

    def test_u32_fields_become_high_word_first(self) -> None:
        regs = status_registers(make_frame(TYPE_STATUS, u32={0x48: 51_812}))
        assert (regs[0x48] << 16) | regs[0x49] == 51_812

    def test_byte_pairs_keep_their_byte_order(self) -> None:
        # Word 0x53: byte 0 balance state, byte 1 SoC (SoC sits at frame byte 173).
        frame = make_frame(TYPE_STATUS, raw={172: 1, 173: 78})
        regs = status_registers(frame)
        assert regs[0x53] == (1 << 8) | 78

    def test_result_has_the_modbus_block_size_and_zeroes_beyond_the_frame(self) -> None:
        regs = status_registers(make_frame(TYPE_STATUS, {w: 0xFFFF for w in range(STATUS_WORDS)}))
        assert len(regs) == RT_BLOCK_WORDS
        assert all(v == 0 for v in regs[STATUS_WORDS:])

    def test_field_tables_fit_inside_one_frame(self) -> None:
        assert max(RT_U32_OFFSETS) + 1 < STATUS_WORDS
        assert max(RT_BYTE_PAIR_OFFSETS) < STATUS_WORDS
        assert RT_U32_OFFSETS.isdisjoint(RT_BYTE_PAIR_OFFSETS)

    def test_fields_beyond_the_frame_are_named(self) -> None:
        assert {"probe_3_temp_c", "probe_4_temp_c", "probe_5_temp_c"} == set(
            RT_FIELDS_BEYOND_NATIVE_FRAME
        )


class TestSettings:
    def test_settings_address_reads_u32_at_270(self) -> None:
        assert settings_address(make_frame(TYPE_SETTINGS, settings_address=6)) == 6

    def test_decodes_every_setting(self) -> None:
        values = settings_values(make_frame(TYPE_SETTINGS, u32={0x06: 3650}))
        by_name = {r.name: v for r, v in values.items()}
        assert by_name["cell_voltage_overvoltage_protection"] == 3.65
        assert len(values) == len(BASIC_REGISTERS) + len(SAFETY_REGISTERS) == 34


# -- Replay of the recorded bus -------------------------------------------------------


def _replay(path: Path, chunks: list[bytes] | None = None) -> tuple[NativeFramer, list]:
    framer = NativeFramer()
    frames = []
    for chunk in chunks if chunks is not None else [c for _, c in load_chunks(path)]:
        frames.extend(framer.feed(chunk))
    return framer, frames


class TestRecordedBus:
    @pytest.mark.parametrize("path", [SMOKE, STEADY])
    def test_every_frame_is_valid_and_attributed(self, path: Path) -> None:
        framer, frames = _replay(path)
        assert framer.stats.bad_checksum == 0
        assert framer.stats.unattributed == 0
        assert framer.stats.address_mismatch == 0
        assert {f.address for f in frames} == set(BANK_ADDRESSES)
        assert {f.frame_type for f in frames} == {TYPE_STATUS, TYPE_SETTINGS}

    def test_steady_run_holds_every_pack_every_cycle(self) -> None:
        _, frames = _replay(STEADY)
        counts = Counter((f.address, f.frame_type) for f in frames)
        # 600 s at a ~4.84 s master cycle: 123-124 of each per pack.
        assert all(123 <= n <= 124 for n in counts.values())
        assert len(counts) == 12

    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_result_does_not_depend_on_chunking(self, seed: int) -> None:
        data = stream(SMOKE)
        rng = random.Random(seed)
        chunks, pos = [], 0
        while pos < len(data):
            size = rng.randint(1, 700)
            chunks.append(data[pos : pos + size])
            pos += size
        _, reference = _replay(SMOKE)
        _, rechunked = _replay(SMOKE, chunks)
        assert [(f.address, f.frame_type, f.data) for f in rechunked] == [
            (f.address, f.frame_type, f.data) for f in reference
        ]

    def test_one_byte_at_a_time(self) -> None:
        data = stream(SMOKE)[:20_000]
        _, whole = _replay(SMOKE, [data])
        _, bytewise = _replay(SMOKE, [data[i : i + 1] for i in range(len(data))])
        assert [f.data for f in bytewise] == [f.data for f in whole]
        assert whole

    def test_status_frames_are_internally_consistent(self) -> None:
        _, frames = _replay(STEADY)
        power_ratios = []
        for f in (f for f in frames if f.frame_type == TYPE_STATUS):
            regs = status_registers(f.data)
            live = decode_realtime(regs)
            assert live.cell_count == 16
            assert live.nominal_capacity_ah == 314.0
            # Cells and pack are sampled a moment apart under load; a wrong
            # layout would be off by volts, not millivolts.
            assert abs(sum(live.cell_voltages_v) - live.total_voltage_v) < 0.1
            stored_power_w = ((regs[0x4A] << 16) | regs[0x4B]) / 1000
            if abs(live.total_power_w) > 100:
                power_ratios.append(stored_power_w / abs(live.total_power_w))
            assert 0 <= live.soc_percentage <= 100
            assert abs(live.remaining_capacity_ah / 314 * 100 - live.soc_percentage) < 1.5
            assert live.alarms == ()
            assert live.charge_enabled and live.discharge_enabled
        # The BMS's own power word agrees with V x I. Per frame only roughly —
        # it samples them a moment apart while the load changes — but the
        # median is exact, and a misplaced field would be nowhere near it.
        power_ratios.sort()
        assert power_ratios[len(power_ratios) // 2] == pytest.approx(1.0, abs=0.002)

    def test_status_values_the_user_checked_against_the_jk_app(self) -> None:
        """Last status frame per pack of the steady run (app comparison, 2026-11-30)."""
        _, frames = _replay(STEADY)
        last = {f.address: f for f in frames if f.frame_type == TYPE_STATUS}
        expected = {  # address: (mV, mA, SoC)
            0: (51812, -49608, 78), 2: (51312, -47880, 77), 3: (51823, -45553, 80),
            4: (52107, -48435, 80), 5: (51850, -48232, 78), 6: (51462, -50540, 76),
        }
        for address, (mv, ma, soc) in expected.items():
            live = decode_realtime(status_registers(last[address].data))
            assert round(live.total_voltage_v * 1000) == mv
            assert round(live.total_current_a * 1000) == ma
            assert live.soc_percentage == soc

    @pytest.mark.parametrize(("address", "pack"), [(0, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6)])
    def test_settings_equal_the_modbus_read_baselines(self, address: int, pack: int) -> None:
        """Native settings vs the same pack's settings read over Modbus in September.

        Address 0 is the former slave 1. Pack 6's capacity has been changed
        since: its status frames report a nominal 314 Ah, matching the frame.
        """
        _, frames = _replay(SMOKE)
        frame = next(f for f in frames if f.frame_type == TYPE_SETTINGS and f.address == address)
        baseline = json.loads((EVIDENCE / f"BMS_{pack}_baseline.json").read_text())["decoded"]
        decoded = {r.name: v for r, v in settings_values(frame.data).items()}
        if pack == 6:
            assert decoded.pop("pack_capacity_setting") == 314.0
            baseline.pop("pack_capacity_setting")
        for name, value in decoded.items():
            assert float(value) == pytest.approx(float(baseline[name])), name


def test_frame_and_ack_sizes() -> None:
    assert FRAME_LEN == 300
    assert ACK_LEN == 8
