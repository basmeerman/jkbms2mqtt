"""Tests for scripts/passive_analyze.py — offline bus-capture analysis."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from passive_analyze import (  # noqa: E402
    analyse,
    crc16_modbus,
    load_capture,
    scan_jk,
    scan_modbus,
)


def rtu(body: bytes) -> bytes:
    return body + crc16_modbus(body).to_bytes(2, "little")


def jk_frame(ftype: int, counter: int, length: int = 300) -> bytes:
    body = bytes.fromhex("55AAEB90") + bytes([ftype, counter]) + bytes(i & 0xFF for i in range(6, length - 1))
    return body + bytes([sum(body) & 0xFF])


REQ_2 = rtu(bytes.fromhex("02031200007C"))
REQ_3 = rtu(bytes.fromhex("03031200007C"))
RESP_2 = rtu(bytes([0x02, 0x03, 0x04, 0xDE, 0xAD, 0xBE, 0xEF]))
EXC_4 = rtu(bytes([0x04, 0x83, 0x02]))


def capture_lines(parts: list[tuple[float, bytes]]) -> list[str]:
    lines = [json.dumps({"kind": "header", "format": "jkbms2mqtt-passive-capture/1", "source": "test"})]
    lines += [json.dumps({"kind": "rx", "t": t, "mono_ns": 0, "hex": d.hex()}) for t, d in parts]
    lines.append(json.dumps({"kind": "trailer", "rx_bytes": 0, "tx_bytes": 0}))
    return lines


def test_crc_known_vector() -> None:
    # Canonical Modbus example: 01 03 00 00 00 0A -> CRC C5 CD (low byte first).
    assert rtu(bytes.fromhex("01030000000A"))[-2:] == bytes.fromhex("C5CD")


def test_modbus_request_response_and_exception_found_in_noise() -> None:
    buf = b"\xff\x00" + REQ_2 + b"\x13" + RESP_2 + EXC_4
    frames = scan_modbus(buf, [])
    kinds = [(f.addr, f.kind) for f in frames]
    assert kinds == [(2, "request"), (2, "response"), (4, "exception")]
    assert frames[0].start == 0x1200
    assert frames[0].quantity == 0x7C
    assert frames[1].byte_count == 4


def test_jk_frame_checksum_hypothesis_scored() -> None:
    buf = jk_frame(0x02, 7) + jk_frame(0x01, 8)
    frames = scan_jk(buf)
    assert [(f.frame_type, f.counter) for f in frames] == [(2, 7), (1, 8)]
    assert frames[0].checksum_hits["sum8(frame[:-1]) == frame[-1]"] == [300]
    assert frames[0].next_header_distance == 300


def test_modbus_scan_skips_inside_jk_frames() -> None:
    frame = jk_frame(0x02, 1)
    # Plant a CRC-valid request inside the payload — must not be reported.
    frame = frame[:50] + REQ_3 + frame[50 + len(REQ_3) :]
    jk = scan_jk(frame)
    assert scan_modbus(frame, [(0, len(frame))]) == []
    assert len(jk) == 1


@pytest.mark.parametrize("split", [1, 7, 64, 299, 4096])
def test_report_independent_of_tcp_chunking(split: int) -> None:
    """Spec §10.1: same bytes, any chunking -> same frames and attribution."""
    stream = REQ_2 + jk_frame(0x02, 1) + REQ_3 + jk_frame(0x02, 2)
    parts = [(1.0 + i * 1e-4, stream[i : i + split]) for i in range(0, len(stream), split)]
    rep = analyse(load_capture(capture_lines(parts)))
    assert rep["jk_native"]["headers"] == 2
    assert rep["modbus"]["frames"] == 2
    assert rep["unclassified_bytes"] == 0
    assert rep["jk_native"]["attribution_prev_request"] == [
        {"request_addr": "0x02", "frame_type": "0x02", "count": 1},
        {"request_addr": "0x03", "frame_type": "0x02", "count": 1},
    ]


def test_attribution_window_and_cadence() -> None:
    parts = [
        (0.0, REQ_2),
        (5.0, jk_frame(0x02, 1)),  # 5 s after the request: outside 1 s window
        (10.0, REQ_2),
    ]
    rep = analyse(load_capture(capture_lines(parts)))
    assert rep["jk_native"]["attribution_prev_request"][0]["request_addr"] == "none"
    assert rep["modbus"]["request_cadence_by_addr"]["2"]["median_s"] == 10.0


def test_bursts_split_on_idle_gap() -> None:
    parts = [(0.000, b"\x01"), (0.001, b"\x02"), (0.100, b"\x03")]
    rep = analyse(load_capture(capture_lines(parts)), gap_ms=3.0)
    assert rep["bursts"]["count"] == 2


def test_rejects_unknown_format() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        load_capture([json.dumps({"kind": "header", "format": "other/9"})])


def ack(addr: int, reg: int = 0x1620) -> bytes:
    return rtu(bytes([addr, 0x10]) + reg.to_bytes(2, "big") + b"\x00\x01")


def poll(addr: int, reg: int = 0x1620) -> bytes:
    return rtu(bytes([addr, 0x10]) + reg.to_bytes(2, "big") + bytes.fromhex("0001020000"))


def settings_frame(dev_addr: int) -> bytes:
    f = bytearray(jk_frame(0x01, 0))
    f[270:274] = dev_addr.to_bytes(4, "little")
    f[299] = sum(f[:299]) & 0xFF
    return bytes(f)


def test_trailing_ack_attributes_unrequested_master_frame() -> None:
    """Master 0 frames arrive with no request; the ACK, not the last poll, names the pack."""
    stream = (
        poll(2)
        + jk_frame(0x02, 1)
        + ack(2)
        + jk_frame(0x02, 0)
        + b"\x00"
        + ack(0)  # master's own, padded
        + poll(3, 0x161E)
        + settings_frame(3)
        + ack(3, 0x161E)
    )
    rep = analyse(load_capture(capture_lines([(1.0, stream)])))
    j = rep["jk_native"]
    assert j["attribution_trailing_ack"] == [
        {"ack_addr": "0", "frame_type": "0x02", "ack_register": "0x1620", "count": 1},
        {"ack_addr": "2", "frame_type": "0x02", "ack_register": "0x1620", "count": 1},
        {"ack_addr": "3", "frame_type": "0x01", "ack_register": "0x161E", "count": 1},
    ]
    assert j["ack_padding_bytes"] == {0: 2, 1: 1}
    assert j["settings_byte270_vs_ack_mismatches"] == 0
    # The poll-based rule would have blamed pack 2 for the master's frame:
    assert {"request_addr": "0x02", "frame_type": "0x02", "count": 2} in j["attribution_prev_request"]
    assert rep["unclassified_bytes"] == 1  # the padding byte
    assert set(j["status_preview_by_ack_addr_UNVERIFIED"]) == {"0", "2"}


def test_byte270_mismatch_counted() -> None:
    stream = settings_frame(5) + ack(4, 0x161E)
    rep = analyse(load_capture(capture_lines([(1.0, stream)])))
    assert rep["jk_native"]["settings_byte270_vs_ack_mismatches"] == 1
