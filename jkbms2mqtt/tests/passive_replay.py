"""Helpers for tests that replay recorded native-bus traffic.

The fixtures are captures of this bank's RS485-2 master bus made with
``scripts/passive_capture.py`` on 2026-11-30 (bridge in transparent mode,
nothing transmitted): a 2-minute smoke run and a 10-minute steady-state run.
Each ``rx`` record is one TCP chunk exactly as the gateway delivered it.
"""

from __future__ import annotations

import gzip
import json
import struct
from pathlib import Path

from jkbms2mqtt.protocol.jk_native import (
    _ACK_REGISTER,
    FRAME_LEN,
    HEADER,
    PAYLOAD_START,
    crc16_modbus,
    sum8,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "passive"
SMOKE = FIXTURES / "passive_20261130T211552Z.jsonl.gz"
STEADY = FIXTURES / "passive_20261130T212233Z.jsonl.gz"

# Bus addresses on this bank: master 0, slaves 2-6.
BANK_ADDRESSES = (0, 2, 3, 4, 5, 6)


def load_chunks(path: Path) -> list[tuple[float, bytes]]:
    """``(wall-clock time, bytes)`` per received TCP chunk, in order."""
    out: list[tuple[float, bytes]] = []
    with gzip.open(path, "rt") as fh:
        for line in fh:
            record = json.loads(line)
            if record.get("kind") == "rx":
                out.append((float(record["t"]), bytes.fromhex(record["hex"])))
    return out


def stream(path: Path) -> bytes:
    return b"".join(data for _, data in load_chunks(path))


def make_ack(address: int, frame_type: int) -> bytes:
    body = bytes([address, 0x10]) + _ACK_REGISTER[frame_type].to_bytes(2, "big") + b"\x00\x01"
    return body + crc16_modbus(body).to_bytes(2, "little")


def make_frame(frame_type: int, words: dict[int, int] | None = None, *,
               u32: dict[int, int] | None = None, settings_address: int | None = None,
               raw: dict[int, int] | None = None) -> bytes:
    """A checksummed 300-byte native frame.

    ``words`` / ``u32`` set little-endian 16- / 32-bit values at a word offset
    of the payload; ``raw`` sets single bytes at absolute frame positions.
    """
    frame = bytearray(FRAME_LEN)
    frame[:4] = HEADER
    frame[4] = frame_type
    for word, value in (words or {}).items():
        struct.pack_into("<H", frame, PAYLOAD_START + 2 * word, value)
    for word, value in (u32 or {}).items():
        struct.pack_into("<I", frame, PAYLOAD_START + 2 * word, value)
    if settings_address is not None:
        struct.pack_into("<I", frame, 270, settings_address)
    for pos, value in (raw or {}).items():
        frame[pos] = value
    frame[-1] = sum8(bytes(frame[:-1]))
    return bytes(frame)
