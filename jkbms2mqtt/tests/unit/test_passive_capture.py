"""Tests for scripts/passive_capture.py — the zero-transmit bus recorder.

The one property that matters most is that the recorder can never put a byte
on the shared JK bus: the master there talks CAN to the Cerbo, and a stray
frame could disturb a live battery bank. These tests pin that down.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from passive_capture import ReceiveOnly, Stats, capture  # noqa: E402

SCRIPT = REPO_ROOT / "scripts" / "passive_capture.py"


class TransmitTrap:
    """A transport that records what it would have sent and fails loudly."""

    def __init__(self, chunks: list[bytes | type[BaseException]]) -> None:
        self.chunks = list(chunks)
        self.sent: list[bytes] = []

    def recv(self, n: int) -> bytes:
        item = self.chunks.pop(0) if self.chunks else b""
        if isinstance(item, type):
            raise item
        return item

    def _trap(self, data: bytes, *_: object) -> None:
        self.sent.append(data)
        raise AssertionError("transmit attempted")

    send = sendall = sendto = write = _trap


def _run(trap: TransmitTrap, stop_after: int = 100) -> tuple[list[dict], Stats]:
    out = io.StringIO()
    stats = Stats()
    calls = iter(range(stop_after))

    def should_stop() -> bool:
        return next(calls, None) is None

    clock = iter(float(i) for i in range(1000))
    with pytest.raises(ConnectionResetError):
        capture(
            ReceiveOnly(trap.recv),
            out,
            should_stop=should_stop,
            stats=stats,
            clock=lambda: next(clock),
            mono_ns=lambda: 0,
        )
    return [json.loads(x) for x in out.getvalue().splitlines()], stats


def test_wrapper_exposes_no_transmit_method() -> None:
    rx = ReceiveOnly(lambda n: b"")
    for name in ("send", "sendall", "sendto", "write", "writelines"):
        assert not hasattr(rx, name)
    with pytest.raises(AttributeError):
        rx.send = lambda d: None  # type: ignore[attr-defined]


def test_capture_records_chunks_and_never_transmits() -> None:
    trap = TransmitTrap([b"\x01\x02", TimeoutError, b"\x03"])
    lines, stats = _run(trap)
    assert trap.sent == []
    assert [x["hex"] for x in lines] == ["0102", "03"]
    assert all(x["kind"] == "rx" for x in lines)
    assert stats.rx_bytes == 3
    assert stats.rx_chunks == 2
    assert stats.tx_bytes == 0


def test_eof_is_reported_as_disconnect() -> None:
    lines, _ = _run(TransmitTrap([b""]))
    assert lines == []


def test_header_counter_spans_chunk_boundaries() -> None:
    s = Stats()
    for part in (b"\x00\x55\xaa", b"\xeb", b"\x90\x01\x55\xaa\xeb\x90"):
        s.feed(part)
    assert s.jk_headers == 2


def test_source_contains_no_transmit_call() -> None:
    """Belt and braces: no socket/serial write appears anywhere in the script."""
    src = SCRIPT.read_text()
    for needle in (".send(", ".sendall(", ".sendto(", "ser.write(", "sock.write("):
        assert needle not in src, needle
