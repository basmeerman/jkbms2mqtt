"""Passive RS485 capture — record every byte on the bus, transmit nothing.

Phase 2 of ``docs/design/PASSIVE_LISTENING_DESIGN.md``: before any decoder exists, find out
what the JK master (bus address 0) and its slaves actually put on the wire.

ZERO-TRANSMIT GUARANTEE
-----------------------
This script never writes to the bus. It does not even hold an object that can:
the socket (or serial port) is wrapped in :class:`ReceiveOnly`, which exposes
``recv`` and nothing else, and :func:`capture` only ever sees that wrapper. The
unit tests hand it a fake transport whose ``send``/``sendall``/``write`` raise,
so any future edit that adds a transmit path fails CI.

TCP connect/close and the kernel's TCP ACKs are the only packets this host
sends, and those go to the gateway's network side, never to RS485. Whether the
*gateway itself* stays silent on the bus is a property of its configuration
(see ``docs/PASSIVE_CAPTURE.md``), not of this script.

There is deliberately no "send a wake-up query" option. If the capture stays
empty, the gateway mode or the wiring is wrong; poking the bus would only hide
that (spec §10).

OUTPUT FORMAT (``jkbms2mqtt-passive-capture/1``, JSON Lines)
-------------------------------------------------------------
1. ``{"kind": "header", ...}`` — source, start time, format version.
2. ``{"kind": "rx", "t": <unix s>, "mono_ns": <int>, "hex": "..."}`` — one line
   per ``recv``. ``t`` is the arrival time of the chunk on this host; the
   gateway's own packing interval decides how bytes are grouped into chunks.
3. ``{"kind": "event", "t": ..., "msg": "..."}`` — connect / disconnect.
4. ``{"kind": "trailer", "rx_bytes": N, "tx_bytes": 0, ...}`` — written on a
   clean stop (duration reached or Ctrl-C).

USAGE
-----
TCP gateway (Waveshare in transparent TCP-server mode)::

    .venv/bin/python scripts/passive_capture.py --tcp 192.168.1.100:502 --duration 300

USB RS485 adapter directly on the bus::

    .venv/bin/python scripts/passive_capture.py --serial /dev/tty.usbserial-XXXX \\
        --baud 115200 --duration 300

Then analyse offline::

    .venv/bin/python scripts/passive_analyze.py scripts/captures/passive/<file>.jsonl
"""

from __future__ import annotations

import argparse
import json
import signal
import socket
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Protocol

FORMAT = "jkbms2mqtt-passive-capture/1"
JK_HEADER = bytes.fromhex("55AAEB90")
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "captures" / "passive"


class _Receiver(Protocol):
    def recv(self, n: int) -> bytes: ...


class ReceiveOnly:
    """Expose ``recv`` of an underlying transport and nothing else.

    ``capture`` is typed against this class, so a transmit call cannot be
    added without changing the wrapper — which is what the tests pin down.
    """

    __slots__ = ("_recv",)

    def __init__(self, recv: Callable[[int], bytes]) -> None:
        self._recv = recv

    def recv(self, n: int) -> bytes:
        return self._recv(n)


@dataclass
class Stats:
    rx_bytes: int = 0
    rx_chunks: int = 0
    jk_headers: int = 0
    tx_bytes: int = 0  # structurally zero; reported so the claim is on record
    _tail: bytes = b""

    def feed(self, data: bytes) -> None:
        self.rx_bytes += len(data)
        self.rx_chunks += 1
        # Count headers across chunk boundaries: keep the last 3 bytes.
        window = self._tail + data
        self.jk_headers += window.count(JK_HEADER)
        self._tail = window[-(len(JK_HEADER) - 1) :]


def _now() -> float:
    return time.time()


def capture(
    rx: ReceiveOnly,
    out: IO[str],
    *,
    should_stop: Callable[[], bool],
    stats: Stats,
    clock: Callable[[], float] = _now,
    mono_ns: Callable[[], int] = time.monotonic_ns,
    bufsize: int = 4096,
) -> None:
    """Read from ``rx`` until ``should_stop()`` or EOF, writing ``rx`` lines.

    ``rx.recv`` must return ``b""`` on EOF and may raise ``TimeoutError`` /
    ``socket.timeout`` when idle — that just re-checks ``should_stop``.
    """
    while not should_stop():
        try:
            data = rx.recv(bufsize)
        except TimeoutError:
            continue
        if not data:
            raise ConnectionResetError("peer closed the connection")
        line = {"kind": "rx", "t": clock(), "mono_ns": mono_ns(), "hex": data.hex()}
        out.write(json.dumps(line) + "\n")
        stats.feed(data)


def write_record(out: IO[str], kind: str, **fields: Any) -> None:
    out.write(json.dumps({"kind": kind, "t": _now(), **fields}) + "\n")
    out.flush()


def _open_tcp(host: str, port: int, timeout: float) -> tuple[ReceiveOnly, Callable[[], None]]:
    sock = socket.create_connection((host, port), timeout=10)
    sock.settimeout(timeout)
    # Keepalive probes are TCP-level (network side only) and detect a dead
    # gateway without us ever having to send application bytes.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    return ReceiveOnly(sock.recv), sock.close


def _open_serial(port: str, baud: int, timeout: float) -> tuple[ReceiveOnly, Callable[[], None]]:
    import serial  # pyserial, pulled in by pymodbus[serial]

    # Opened with RTS and DTR already low: pyserial asserts both on open, and
    # an adapter whose driver-enable follows RTS would then drive the bus.
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.bytesize, ser.parity, ser.stopbits = port, baud, 8, "N", 1
    ser.timeout, ser.rts, ser.dtr = timeout, False, False
    ser.open()

    def recv(n: int) -> bytes:
        data: bytes = ser.read(max(1, min(n, ser.in_waiting or 1)))
        if not data:
            raise TimeoutError  # pyserial signals idle with b""; EOF can't happen
        return data

    return ReceiveOnly(recv), ser.close


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--tcp", metavar="HOST:PORT", help="transparent TCP gateway")
    src.add_argument("--serial", metavar="DEVICE", help="USB RS485 adapter")
    p.add_argument("--baud", type=int, default=115200, help="serial only (default 115200)")
    p.add_argument("--duration", type=float, default=300.0, help="seconds; 0 = until Ctrl-C")
    p.add_argument("--out", type=Path, help="output .jsonl (default: captures/passive/<ts>.jsonl)")
    p.add_argument("--note", default="", help="free text stored in the header (setup, wiring)")
    p.add_argument(
        "--reconnect",
        action="store_true",
        help="TCP only: reconnect after a drop instead of stopping",
    )
    p.add_argument("--status-every", type=float, default=10.0, help="progress line interval, s")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    started = datetime.now(UTC)
    out_path: Path = args.out or DEFAULT_OUT_DIR / f"passive_{started:%Y%m%dT%H%M%SZ}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    source = f"tcp://{args.tcp}" if args.tcp else f"serial://{args.serial}@{args.baud}"

    t0 = time.monotonic()
    deadline = t0 + args.duration if args.duration > 0 else float("inf")
    interrupted = False

    def _sigint(*_: object) -> None:
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGINT, _sigint)
    stats = Stats()
    next_status = time.monotonic() + args.status_every

    def should_stop() -> bool:
        nonlocal next_status
        now = time.monotonic()
        if now >= next_status:
            print(
                f"[{now - t0:7.1f}s] "
                f"rx={stats.rx_bytes} B in {stats.rx_chunks} chunks, "
                f"55AAEB90 headers={stats.jk_headers}, tx=0",
                flush=True,
            )
            next_status = now + args.status_every
        return interrupted or now >= deadline

    with out_path.open("w", encoding="utf-8") as out:
        write_record(
            out,
            "header",
            format=FORMAT,
            source=source,
            started_utc=started.isoformat(),
            note=args.note,
        )
        print(f"capturing {source} -> {out_path}  (Ctrl-C to stop, transmits nothing)")
        while not should_stop():
            try:
                if args.tcp:
                    host, _, port = args.tcp.rpartition(":")
                    rx, close = _open_tcp(host, int(port or 502), timeout=0.5)
                else:
                    rx, close = _open_serial(args.serial, args.baud, timeout=0.5)
            except OSError as exc:
                write_record(out, "event", msg=f"open failed: {exc}")
                print(f"open failed: {exc}", file=sys.stderr)
                if not args.reconnect:
                    return 2
                time.sleep(2)
                continue
            write_record(out, "event", msg="connected")
            try:
                capture(rx, out, should_stop=should_stop, stats=stats)
            except OSError as exc:
                write_record(out, "event", msg=f"disconnected: {exc}")
                print(f"disconnected: {exc}", file=sys.stderr)
                if not args.reconnect:
                    break
                time.sleep(1)
            finally:
                close()
                out.flush()
        write_record(
            out,
            "trailer",
            rx_bytes=stats.rx_bytes,
            rx_chunks=stats.rx_chunks,
            jk_headers=stats.jk_headers,
            tx_bytes=stats.tx_bytes,
            ended_utc=datetime.now(UTC).isoformat(),
        )
    print(
        f"done: {stats.rx_bytes} B, {stats.rx_chunks} chunks, "
        f"{stats.jk_headers} 55AAEB90 headers, tx=0 -> {out_path}"
    )
    if stats.rx_bytes == 0:
        print(
            "NO BYTES RECEIVED. Check gateway mode (transparent, not Modbus-TCP), baud, "
            "A/B wiring and that the master is actually polling. Do not add a wake-up query.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
