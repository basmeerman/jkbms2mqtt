"""Tests for passive_source.py — the receive-only byte sources.

The fakes' write methods raise, so any attempt to transmit fails the test:
passive listening must never put a byte on the bus.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from jkbms2mqtt.config import Settings, Topology, Transport
from jkbms2mqtt.passive_source import chunks_for, serial_chunks, tcp_chunks


class _NoWrite:
    def write(self, data: bytes) -> None:
        raise AssertionError(f"passive source tried to transmit {data!r}")

    async def drain(self) -> None:
        raise AssertionError("passive source tried to transmit")


@dataclass
class FakeReader:
    chunks: list[bytes]
    hang: bool = False

    async def read(self, n: int) -> bytes:
        if self.hang:
            await asyncio.sleep(10)
        return self.chunks.pop(0)


@dataclass
class FakeWriter(_NoWrite):
    closed: bool = False
    fail_wait: bool = False

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        if self.fail_wait:
            raise OSError("reset by peer")


class TestTcp:
    async def test_yields_until_the_gateway_closes(self) -> None:
        reader, writer = FakeReader([b"ab", b"cd", b""]), FakeWriter()

        async def opener(host: str, port: int) -> tuple[FakeReader, FakeWriter]:
            assert (host, port) == ("192.168.8.153", 502)
            return reader, writer

        got: list[bytes] = []
        with pytest.raises(ConnectionError, match="closed"):
            async for data in tcp_chunks("192.168.8.153", 502, opener=opener):
                got.append(data)
        assert got == [b"ab", b"cd"]
        assert writer.closed

    async def test_silence_raises_timeout_and_closes(self) -> None:
        writer = FakeWriter(fail_wait=True)

        async def opener(host: str, port: int) -> tuple[FakeReader, FakeWriter]:
            return FakeReader([], hang=True), writer

        with pytest.raises(TimeoutError):
            async for _ in tcp_chunks("h", 1, opener=opener, idle_timeout_s=0.01):
                pass  # pragma: no cover - nothing arrives
        assert writer.closed


@dataclass
class FakePort(_NoWrite):
    reads: list[bytes] = field(default_factory=list)
    closed: bool = False

    def read(self, size: int) -> bytes:
        return self.reads.pop(0) if self.reads else b""

    def close(self) -> None:
        self.closed = True


class TestSerial:
    async def test_yields_data_and_times_out_on_silence(self) -> None:
        port = FakePort(reads=[b"\x55\xaa", b"", b"\xeb"])
        got: list[bytes] = []
        with pytest.raises(TimeoutError, match="no data"):
            async for data in serial_chunks(
                "/dev/ttyUSB0", factory=lambda path: port, idle_timeout_s=0.05
            ):
                got.append(data)
        assert got == [b"\x55\xaa", b"\xeb"]
        assert port.closed


class TestChunksFor:
    def test_tcp_gateway(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[object] = []
        monkeypatch.setattr(
            "jkbms2mqtt.passive_source.tcp_chunks", lambda h, p: seen.append((h, p)) or "tcp"
        )
        s = Settings(topology=Topology.PASSIVE_LISTENING, gateway_host="g", gateway_port=502)
        assert chunks_for(s) == "tcp"  # type: ignore[comparison-overlap]
        assert seen == [("g", 502)]

    def test_usb_serial(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("jkbms2mqtt.passive_source.serial_chunks", lambda p: f"serial:{p}")
        s = Settings(
            topology=Topology.PASSIVE_LISTENING,
            transport=Transport.USB_SERIAL,
            jkbms_path="/dev/ttyACM0",
        )
        assert chunks_for(s) == "serial:/dev/ttyACM0"  # type: ignore[comparison-overlap]
