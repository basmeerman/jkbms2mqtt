"""Receive-only byte sources for passive listening.

Nothing in this module can transmit to the BMS bus: there is no write call on
either path, and ``tests/unit/test_passive_source.py`` drives both with fakes
whose write methods raise. For the TCP gateway, opening and closing the
connection is TCP's own handshake — it puts no byte on RS485.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any, Protocol

from jkbms2mqtt.transport import JK_BAUD_RATE

if TYPE_CHECKING:
    from jkbms2mqtt.config import Settings

logger = logging.getLogger(__name__)

READ_SIZE = 4096
# A healthy JK master bus carries traffic several times a second. This long
# without a byte means a dead connection or a stopped master; reconnecting
# costs nothing and never transmits.
IDLE_TIMEOUT_S = 30.0
# pyserial read timeout: how often a blocking read returns to check for
# cancellation. Bytes that arrive meanwhile are kept by the driver.
SERIAL_POLL_S = 0.2


class _Reader(Protocol):
    async def read(self, n: int) -> bytes: ...  # pragma: no cover - protocol


class _Closer(Protocol):
    def close(self) -> None: ...  # pragma: no cover - protocol

    async def wait_closed(self) -> None: ...  # pragma: no cover - protocol


Opener = Callable[[str, int], Any]


async def tcp_chunks(
    host: str,
    port: int,
    *,
    opener: Opener = asyncio.open_connection,
    idle_timeout_s: float = IDLE_TIMEOUT_S,
) -> AsyncIterator[bytes]:
    """Yield what the gateway sends, as it arrives. Raises when the link ends."""
    reader: _Reader
    writer: _Closer
    reader, writer = await opener(host, port)
    logger.info("passive: connected to %s:%d (receive only)", host, port)
    try:
        while True:
            data = await asyncio.wait_for(reader.read(READ_SIZE), idle_timeout_s)
            if not data:
                raise ConnectionError("gateway closed the connection")
            yield data
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


class _SerialPort(Protocol):
    def read(self, size: int) -> bytes: ...  # pragma: no cover - protocol

    def close(self) -> None: ...  # pragma: no cover - protocol


SerialFactory = Callable[[str], _SerialPort]


def _open_serial(path: str) -> _SerialPort:  # pragma: no cover - hardware
    """Open ``path`` for receiving with RTS and DTR held low.

    pyserial asserts RTS and DTR when it opens a port. On a USB-RS485 adapter
    whose driver-enable follows RTS, that would drive the bus for as long as
    the port is open. Configuring the port unopened and opening it with both
    lines already low avoids that edge entirely.
    """
    import serial  # type: ignore[import-untyped]

    port = serial.Serial()
    port.port = path
    port.baudrate = JK_BAUD_RATE
    port.bytesize = 8
    port.parity = "N"
    port.stopbits = 1
    port.timeout = SERIAL_POLL_S
    port.rts = False
    port.dtr = False
    port.open()
    opened: _SerialPort = port
    return opened


async def serial_chunks(
    path: str,
    *,
    factory: SerialFactory = _open_serial,
    idle_timeout_s: float = IDLE_TIMEOUT_S,
) -> AsyncIterator[bytes]:
    """Yield bytes from a USB RS485 adapter. Raises after ``idle_timeout_s`` of silence."""
    port = await asyncio.to_thread(factory, path)
    logger.info("passive: opened %s (receive only)", path)
    loop = asyncio.get_running_loop()
    last = loop.time()
    try:
        while True:
            data = await asyncio.to_thread(port.read, READ_SIZE)
            now = loop.time()
            if data:
                last = now
                yield data
            elif now - last > idle_timeout_s:
                raise TimeoutError(f"no data from {path} for {idle_timeout_s:.0f} s")
    finally:
        await asyncio.to_thread(port.close)


def chunks_for(settings: Settings) -> AsyncIterator[bytes]:
    """The byte source for the configured transport."""
    if settings.transport.value == "tcp_gateway":
        return tcp_chunks(settings.gateway_host, settings.gateway_port)
    return serial_chunks(settings.jkbms_path)
