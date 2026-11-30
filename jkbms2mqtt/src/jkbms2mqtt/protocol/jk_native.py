"""Decoder for the JK-PB native master/slave bus (RS485-2), receive only.

A JK master (bus address 0) polls its slaves on RS485-2. Each exchange, as
seen on the wire by ``scripts/passive_capture.py`` on this bank (firmware
15.41, captures of 2026-11-30, see ``docs/PASSIVE_CAPTURE.md``):

1. The master sends an 11-byte Modbus FC10 request ``[addr] 10 16 20 00 01 02
   00 00 CRC`` (status) or ``... 16 1E ...`` (settings).
2. The slave answers with a 300-byte native frame ``55 AA EB 90 <type>
   <counter> <payload> <sum8>``: type 0x02 status, 0x01 settings, 0x03 device
   info.
3. The slave then sends an 8-byte FC10 acknowledgement ``[addr] 10 16 <reg>
   00 01 CRC``.

The master also sends its own pack's status and settings unrequested, followed
by an acknowledgement with address 0.

This module only *reads* bytes. Pack attribution uses the acknowledgement's
address, never the last request: the master's own frames follow its probe of
address 15 directly, so "who was asked last" would misattribute them.

The payload is the BMS's little-endian memory image of the same blocks the
Modbus registers expose (status = ``0x1200``, settings = ``0x1000``), starting
at frame byte 6. Verified on all six packs of this bank:

- status: cell voltages sum to the pack voltage, the stored power word equals
  V x I, nominal capacity is the configured 314 Ah, and pack voltage, current
  and SoC per address matched the JK app (user comparison, 2026-11-30);
- settings: every one of the 34 decoded settings equals the Modbus-read
  baseline in ``scripts/captures/hw_evidence/BMS_<n>_baseline.json`` (five
  packs exactly; pack 6 differs only in pack capacity, which its own status
  frame confirms is now 314 Ah).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Final

from jkbms2mqtt.protocol.jk_modbus import (
    RT_BLOCK_WORDS,
    RT_BYTE_PAIR_OFFSETS,
    RT_U32_OFFSETS,
)
from jkbms2mqtt.protocol.jk_settings import (
    BASIC_REGISTERS,
    SAFETY_REGISTERS,
    SETTINGS_BLOCK_BASE,
    SETTINGS_BLOCK_WORDS,
    RegisterDef,
    decode_register_value,
)

HEADER: Final = b"\x55\xaa\xeb\x90"
FRAME_LEN: Final = 300
ACK_LEN: Final = 8
PAYLOAD_START: Final = 6

TYPE_SETTINGS: Final = 0x01
TYPE_STATUS: Final = 0x02
TYPE_DEVICE_INFO: Final = 0x03

# The register a frame type answers, as echoed in the acknowledgement.
_ACK_REGISTER: Final = {TYPE_SETTINGS: 0x161E, TYPE_STATUS: 0x1620, TYPE_DEVICE_INFO: 0x161C}

# Settings frames carry the sender's bus address as u32 at byte 270.
_SETTINGS_ADDRESS_OFFSET: Final = 270

# Words of the status block present in one frame (bytes 6..297).
STATUS_WORDS: Final = (FRAME_LEN - PAYLOAD_START - 2) // 2

# Bytes of unrecognisable data kept while waiting for a header. A header split
# across two reads needs at most len(HEADER) - 1 bytes of carry-over.
_CARRY: Final = len(HEADER) - 1


def sum8(data: bytes) -> int:
    """Low byte of the sum of all bytes."""
    return sum(data) & 0xFF


def crc16_modbus(data: bytes) -> int:
    """Modbus RTU CRC-16 (polynomial 0xA001, initial 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _ack_address(ack: bytes, frame_type: int) -> int | None:
    """Address in a valid acknowledgement for ``frame_type``, else None."""
    if ack[1] != 0x10 or ack[4:6] != b"\x00\x01":
        return None
    if int.from_bytes(ack[2:4], "big") != _ACK_REGISTER.get(frame_type):
        return None
    if crc16_modbus(ack[:6]) != int.from_bytes(ack[6:8], "little"):
        return None
    return ack[0]


@dataclass(frozen=True, slots=True)
class NativeFrame:
    """One checksummed native frame, attributed by its acknowledgement."""

    address: int
    frame_type: int
    data: bytes  # all 300 bytes, header and checksum included


@dataclass
class FramerStats:
    """Counters for diagnostics; every rejected frame is counted once."""

    frames: int = 0
    bad_checksum: int = 0
    unattributed: int = 0
    address_mismatch: int = 0


@dataclass
class NativeFramer:
    """Turns an arbitrarily chunked byte stream into attributed frames.

    Feeding the same bytes in any split yields the same frames. Bytes that are
    not part of a frame (the master's requests, noise) are discarded. A frame
    is emitted only when its checksum holds *and* a valid acknowledgement for
    its type follows, because without that acknowledgement it cannot be
    attributed to a pack.
    """

    stats: FramerStats = field(default_factory=FramerStats)
    _buf: bytearray = field(default_factory=bytearray, init=False)

    def reset(self) -> None:
        """Forget partial data, e.g. after a reconnect: the stream restarts."""
        self._buf.clear()

    def feed(self, chunk: bytes) -> list[NativeFrame]:
        self._buf.extend(chunk)
        out: list[NativeFrame] = []
        while True:
            start = self._buf.find(HEADER)
            if start < 0:
                # Keep only what could be the start of a split header.
                del self._buf[: max(0, len(self._buf) - _CARRY)]
                return out
            del self._buf[:start]
            if len(self._buf) < FRAME_LEN + ACK_LEN:
                return out
            frame = bytes(self._buf[:FRAME_LEN])
            if sum8(frame[:-1]) != frame[-1]:
                self.stats.bad_checksum += 1
                del self._buf[:1]  # resync on the next header
                continue
            frame_type = frame[4]
            address = _ack_address(bytes(self._buf[FRAME_LEN : FRAME_LEN + ACK_LEN]), frame_type)
            if address is None:
                self.stats.unattributed += 1
                del self._buf[:FRAME_LEN]
                continue
            del self._buf[: FRAME_LEN + ACK_LEN]
            if frame_type == TYPE_SETTINGS and settings_address(frame) != address:
                self.stats.address_mismatch += 1
                continue
            self.stats.frames += 1
            out.append(NativeFrame(address=address, frame_type=frame_type, data=frame))


def settings_address(frame: bytes) -> int:
    """The bus address a settings frame states about its sender."""
    return int(struct.unpack_from("<I", frame, _SETTINGS_ADDRESS_OFFSET)[0])


def status_registers(frame: bytes) -> list[int]:
    """Rebuild the ``0x1200`` register words from a status frame.

    The result is what a Modbus read of that block would return, so
    ``jk_modbus.decode_realtime`` decodes it unchanged. Words beyond the frame
    are zero; ``RT_FIELDS_BEYOND_NATIVE_FRAME`` names the fields they feed,
    which a caller must not publish.
    """
    regs = [0] * RT_BLOCK_WORDS
    for word in range(STATUS_WORDS):
        pos = PAYLOAD_START + 2 * word
        if word in RT_BYTE_PAIR_OFFSETS:
            regs[word] = (frame[pos] << 8) | frame[pos + 1]
        else:
            regs[word] = frame[pos] | (frame[pos + 1] << 8)
    for word in RT_U32_OFFSETS:
        value = int(struct.unpack_from("<I", frame, PAYLOAD_START + 2 * word)[0])
        regs[word] = value >> 16
        regs[word + 1] = value & 0xFFFF
    return regs


def settings_values(frame: bytes) -> dict[RegisterDef, float | bool]:
    """Decode every writable setting from a settings frame."""
    registers = (*BASIC_REGISTERS, *SAFETY_REGISTERS)
    regs = [0] * SETTINGS_BLOCK_WORDS
    for reg in registers:
        word = reg.address - SETTINGS_BLOCK_BASE
        value = int(struct.unpack_from("<I", frame, PAYLOAD_START + 2 * word)[0])
        regs[word] = value >> 16
        regs[word + 1] = value & 0xFFFF
    return {reg: decode_register_value(reg, regs) for reg in registers}
