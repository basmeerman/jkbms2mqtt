"""Offline analysis of a passive RS485 capture — what is actually on the bus?

Phase 3 of ``docs/design/PASSIVE_LISTENING_DESIGN.md``. Reads a
``jkbms2mqtt-passive-capture/1`` file written by ``passive_capture.py`` and
reports, without assuming a protocol layout:

* **Modbus RTU frames** — every offset is tried as a frame start for FC03/04,
  FC06, FC10 and exception replies; a frame is only accepted when its CRC-16
  matches. Requests and responses are told apart by length and CRC alone.
* **JK native frames** — every ``55 AA EB 90`` header, with its type byte
  (offset 4) and counter (offset 5). The frame *length* and *checksum* are not
  assumed: the report tests candidate checksum rules at candidate lengths and
  prints the hit rate of each, plus the distance to the next header. Only a
  rule with a ~100 % hit rate on real data should be trusted.
* **Bursts** — groups of chunks separated by an idle gap. The gateway packs
  serial bytes into TCP chunks by its own idle timer, so a gap between chunks
  approximates bus silence; this is how request/response pairs are found.
* **Attribution** — two competing rules, both reported: (a) the nearest
  preceding Modbus request, (b) the trailing FC10 ACK's address byte (prior
  art; the only rule that can name the master's unrequested frames). For type
  0x01 the address at byte 270 is cross-checked against the ACK. Which rule
  holds is exactly what the capture has to show (spec §6.1).
* **Polling cadence** — per slave address, interval statistics of requests.
* **Unclassified bytes** — anything not covered by an accepted frame.

Nothing here is a decoder. It produces evidence for writing one.

USAGE::

    .venv/bin/python scripts/passive_analyze.py CAPTURE.jsonl [--json report.json]
        [--gap-ms 3] [--timeline 80]
"""

from __future__ import annotations

import argparse
import itertools
import json
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

JK_HEADER = bytes.fromhex("55AAEB90")
FORMAT = "jkbms2mqtt-passive-capture/1"


# --------------------------------------------------------------------------- #
# Capture loading
# --------------------------------------------------------------------------- #


@dataclass
class Chunk:
    t: float  # arrival time on the capturing host, unix seconds
    offset: int  # byte offset of this chunk in the concatenated stream
    data: bytes


@dataclass
class Capture:
    header: dict[str, Any]
    chunks: list[Chunk]
    events: list[dict[str, Any]]
    trailer: dict[str, Any] | None

    @property
    def stream(self) -> bytes:
        return b"".join(c.data for c in self.chunks)


def load_capture(lines: Iterable[str]) -> Capture:
    header: dict[str, Any] = {}
    chunks: list[Chunk] = []
    events: list[dict[str, Any]] = []
    trailer: dict[str, Any] | None = None
    offset = 0
    for raw in lines:
        if not raw.strip():
            continue
        rec = json.loads(raw)
        kind = rec.get("kind")
        if kind == "header":
            header = rec
        elif kind == "rx":
            data = bytes.fromhex(rec["hex"])
            chunks.append(Chunk(t=float(rec["t"]), offset=offset, data=data))
            offset += len(data)
        elif kind == "event":
            events.append(rec)
        elif kind == "trailer":
            trailer = rec
    if header and header.get("format") != FORMAT:
        raise ValueError(f"unsupported capture format {header.get('format')!r}")
    return Capture(header=header, chunks=chunks, events=events, trailer=trailer)


def byte_times(cap: Capture) -> list[float]:
    """Arrival time of every byte (all bytes of a chunk share its time)."""
    times: list[float] = []
    for c in cap.chunks:
        times.extend([c.t] * len(c.data))
    return times


# --------------------------------------------------------------------------- #
# Checksums
# --------------------------------------------------------------------------- #


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def has_valid_crc(frame: bytes) -> bool:
    if len(frame) < 4:
        return False
    return crc16_modbus(frame[:-2]) == int.from_bytes(frame[-2:], "little")


def sum8(data: bytes) -> int:
    return sum(data) & 0xFF


# Candidate checksum rules for a JK native frame of length L starting at the
# header. Each takes the full candidate frame and returns True on a match.
# These are hypotheses to be scored against real data, not facts.
JK_CHECKSUM_RULES: dict[str, Callable[[bytes], bool]] = {
    "sum8(frame[:-1]) == frame[-1]": lambda f: sum8(f[:-1]) == f[-1],
    "modbus_crc16(frame) valid": has_valid_crc,
}
JK_CANDIDATE_LENGTHS = (300, 308, 310)

# Prior art (see docs/PASSIVE_CAPTURE.md §Prior art for citations). Used only to
# *label* what the capture shows; every number is re-checked against the data.
#  * Reply = 300-byte 55AAEB90 payload, sum8 at byte 299, then an 8-byte FC10
#    ACK ``[addr] 10 16 xx 00 01 CRC`` whose first byte is the responder.
#    Some adapters insert 0x00 padding before the ACK.
#  * Type 0x01 (settings) carries the device address as u32 LE at byte 270.
#  * Type 0x02 (status) value offsets, u32/i32 LE: pack mV @150, mA @158,
#    SoC u8 @173. Unverified on this bus — shown only to match packs to the
#    JK app (spec phase 4), never published.
JK_PAYLOAD_LEN = 300
ACK_MAX_PAD = 2
FC_WRITE_MULTIPLE = 0x10
TYPE_SETTINGS = 0x01
TYPE_STATUS = 0x02


# --------------------------------------------------------------------------- #
# Frame scanning
# --------------------------------------------------------------------------- #

MAX_SLAVE = 247


@dataclass
class ModbusFrame:
    offset: int
    length: int
    addr: int
    fc: int
    kind: str  # "request" | "response" | "exception"
    start: int | None = None  # register, requests + FC06/FC10 echoes
    quantity: int | None = None
    byte_count: int | None = None
    t: float = 0.0


@dataclass
class JkFrame:
    offset: int
    frame_type: int
    counter: int
    next_header_distance: int | None = None
    checksum_hits: dict[str, list[int]] = field(default_factory=dict)  # rule -> lengths
    t: float = 0.0
    ack_addr: int | None = None  # first byte of the trailing FC10 ACK
    ack_reg: int | None = None
    ack_pad: int | None = None  # bytes between payload end and ACK
    dev_addr_270: int | None = None  # type 0x01 only
    preview: dict[str, int] | None = None  # type 0x02 only, prior-art offsets

    @property
    def payload_ok(self) -> bool:
        return JK_PAYLOAD_LEN in self.checksum_hits.get("sum8(frame[:-1]) == frame[-1]", [])


def _modbus_candidates(buf: bytes, i: int) -> list[ModbusFrame]:
    """All CRC-valid Modbus RTU frames that could start at ``buf[i]``."""
    if i + 4 > len(buf):
        return []
    addr, fc = buf[i], buf[i + 1]
    if addr > MAX_SLAVE:
        return []
    out: list[ModbusFrame] = []

    def try_len(n: int, **kw: Any) -> None:
        if i + n <= len(buf) and has_valid_crc(buf[i : i + n]):
            out.append(ModbusFrame(offset=i, length=n, addr=addr, fc=fc, **kw))

    if fc in (0x03, 0x04):
        start = int.from_bytes(buf[i + 2 : i + 4], "big")
        qty = int.from_bytes(buf[i + 4 : i + 6], "big") if i + 6 <= len(buf) else None
        try_len(8, kind="request", start=start, quantity=qty)
        try_len(5 + buf[i + 2], kind="response", byte_count=buf[i + 2])
    elif fc == 0x06:
        start = int.from_bytes(buf[i + 2 : i + 4], "big")
        try_len(8, kind="request", start=start, quantity=1)
    elif fc == 0x10:
        start = int.from_bytes(buf[i + 2 : i + 4], "big")
        qty = int.from_bytes(buf[i + 4 : i + 6], "big") if i + 6 <= len(buf) else None
        if i + 7 <= len(buf):
            try_len(9 + buf[i + 6], kind="request", start=start, quantity=qty)
        try_len(8, kind="response", start=start, quantity=qty)
    elif fc & 0x80 and (fc & 0x7F) in (0x03, 0x04, 0x06, 0x10):
        try_len(5, kind="exception")
    return out


def scan_jk(buf: bytes) -> list[JkFrame]:
    frames: list[JkFrame] = []
    positions: list[int] = []
    i = buf.find(JK_HEADER)
    while i != -1:
        positions.append(i)
        i = buf.find(JK_HEADER, i + 1)
    for n, pos in enumerate(positions):
        if pos + 6 > len(buf):
            continue
        nxt = positions[n + 1] - pos if n + 1 < len(positions) else None
        f = JkFrame(offset=pos, frame_type=buf[pos + 4], counter=buf[pos + 5], next_header_distance=nxt)
        for name, rule in JK_CHECKSUM_RULES.items():
            hits = [L for L in JK_CANDIDATE_LENGTHS if pos + L <= len(buf) and rule(buf[pos : pos + L])]
            if hits:
                f.checksum_hits[name] = hits
        frames.append(f)
    return frames


def link_acks(jk: list[JkFrame], mb: list[ModbusFrame], buf: bytes) -> None:
    """Attach the trailing FC10 ACK, the byte-270 address and a value preview."""
    acks = {m.offset: m for m in mb if m.kind == "response" and m.fc == FC_WRITE_MULTIPLE}
    for f in jk:
        if not f.payload_ok:
            continue
        end = f.offset + JK_PAYLOAD_LEN
        for pad in range(ACK_MAX_PAD + 1):
            m = acks.get(end + pad)
            if m is not None and all(b == 0 for b in buf[end : end + pad]):
                f.ack_addr, f.ack_reg, f.ack_pad = m.addr, m.start, pad
                break
        p = buf[f.offset : end]
        if f.frame_type == TYPE_SETTINGS:
            f.dev_addr_270 = int.from_bytes(p[270:274], "little")
        elif f.frame_type == TYPE_STATUS:
            f.preview = {
                "pack_mV@150": int.from_bytes(p[150:154], "little"),
                "current_mA@158": int.from_bytes(p[158:162], "little", signed=True),
                "soc@173": p[173],
            }


def jk_covered_spans(frames: list[JkFrame]) -> list[tuple[int, int]]:
    """Byte spans believed to belong to JK frames.

    Uses the shortest checksum-confirmed length; without a confirmation the
    span runs to the next header (capped at the longest candidate), so Modbus
    scanning does not hunt for false CRC hits inside a native payload.
    """
    spans = []
    for f in frames:
        lengths = sorted({L for hits in f.checksum_hits.values() for L in hits})
        if lengths:
            length = lengths[0]
        elif f.next_header_distance:
            length = min(f.next_header_distance, max(JK_CANDIDATE_LENGTHS))
        else:
            length = max(JK_CANDIDATE_LENGTHS)
        spans.append((f.offset, f.offset + length))
    return spans


def scan_modbus(buf: bytes, skip: list[tuple[int, int]]) -> list[ModbusFrame]:
    """Greedy left-to-right scan; spans in ``skip`` are not searched."""
    skip = sorted(skip)
    frames: list[ModbusFrame] = []
    i, s = 0, 0
    while i < len(buf):
        while s < len(skip) and skip[s][1] <= i:
            s += 1
        if s < len(skip) and skip[s][0] <= i < skip[s][1]:
            i = skip[s][1]
            continue
        cands = _modbus_candidates(buf, i)
        if cands:
            # Prefer the longest valid frame at this offset (a response that
            # happens to contain a valid 8-byte prefix is still one response).
            best = max(cands, key=lambda c: c.length)
            frames.append(best)
            i += best.length
        else:
            i += 1
    return frames


# --------------------------------------------------------------------------- #
# Bursts, attribution, cadence
# --------------------------------------------------------------------------- #


@dataclass
class Burst:
    t: float
    offset: int
    length: int
    gap_before_ms: float | None


def bursts(cap: Capture, gap_ms: float) -> list[Burst]:
    out: list[Burst] = []
    prev_t: float | None = None
    for c in cap.chunks:
        gap = None if prev_t is None else (c.t - prev_t) * 1000
        if out and gap is not None and gap < gap_ms:
            out[-1].length += len(c.data)
        else:
            out.append(Burst(t=c.t, offset=c.offset, length=len(c.data), gap_before_ms=gap))
        prev_t = c.t
    return out


def attribute(
    jk: list[JkFrame], mb: list[ModbusFrame], window_s: float
) -> list[tuple[JkFrame, ModbusFrame | None]]:
    """Pair every JK frame with the latest Modbus *request* before it."""
    reqs = sorted((f for f in mb if f.kind == "request"), key=lambda f: f.offset)
    pairs = []
    k = -1
    for f in sorted(jk, key=lambda x: x.offset):
        while k + 1 < len(reqs) and reqs[k + 1].offset < f.offset:
            k += 1
        cand = reqs[k] if k >= 0 else None
        if cand is not None and f.t - cand.t > window_s:
            cand = None
        pairs.append((f, cand))
    return pairs


def interval_stats(times: list[float]) -> dict[str, float] | None:
    if len(times) < 2:
        return None
    d = [b - a for a, b in itertools.pairwise(times)]
    return {
        "n": len(d),
        "min_s": round(min(d), 3),
        "median_s": round(statistics.median(d), 3),
        "max_s": round(max(d), 3),
    }


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #


def analyse(cap: Capture, *, gap_ms: float = 3.0, attrib_window_s: float = 1.0) -> dict[str, Any]:
    buf = cap.stream
    times = byte_times(cap)

    jk = scan_jk(buf)
    for f in jk:
        f.t = times[f.offset]
    spans = jk_covered_spans(jk)
    mb = scan_modbus(buf, spans)
    for m in mb:
        m.t = times[m.offset]
    link_acks(jk, mb, buf)

    covered = sum(e - s for s, e in spans) + sum(m.length for m in mb)
    duration = (cap.chunks[-1].t - cap.chunks[0].t) if cap.chunks else 0.0

    # Modbus summary keyed by what the master asks for.
    req_keys: Counter[tuple[int, int, int | None, int | None]] = Counter()
    resp_keys: Counter[tuple[int, int, int | None]] = Counter()
    req_times: dict[int, list[float]] = defaultdict(list)
    for m in mb:
        if m.kind == "request":
            req_keys[(m.addr, m.fc, m.start, m.quantity)] += 1
            req_times[m.addr].append(m.t)
        else:
            resp_keys[(m.addr, m.fc, m.byte_count)] += 1

    # JK summary + checksum hypothesis scoring.
    jk_types: Counter[int] = Counter(f.frame_type for f in jk)
    rule_score: dict[str, dict[str, int]] = {}
    for name in JK_CHECKSUM_RULES:
        for L in JK_CANDIDATE_LENGTHS:
            hit = sum(1 for f in jk if L in f.checksum_hits.get(name, []))
            rule_score.setdefault(name, {})[str(L)] = hit
    distances: Counter[int] = Counter(f.next_header_distance for f in jk if f.next_header_distance)

    pairs = attribute(jk, mb, attrib_window_s)
    attrib: Counter[tuple[str, int]] = Counter()
    for f, req in pairs:
        attrib[(f"0x{req.addr:02X}" if req else "none", f.frame_type)] += 1

    by_ack: Counter[tuple[str, int, str]] = Counter()
    pads: Counter[int] = Counter()
    mismatch_270 = 0
    latest_preview: dict[str, dict[str, int]] = {}
    for f in jk:
        addr = "no-ack" if f.ack_addr is None else str(f.ack_addr)
        reg = "-" if f.ack_reg is None else f"0x{f.ack_reg:04X}"
        by_ack[(addr, f.frame_type, reg)] += 1
        if f.ack_pad is not None:
            pads[f.ack_pad] += 1
        if f.dev_addr_270 is not None and f.ack_addr is not None and f.dev_addr_270 != f.ack_addr:
            mismatch_270 += 1
        if f.preview is not None:
            latest_preview[addr] = f.preview

    b = bursts(cap, gap_ms)

    return {
        "source": cap.header.get("source"),
        "note": cap.header.get("note"),
        "duration_s": round(duration, 3),
        "rx_bytes": len(buf),
        "rx_chunks": len(cap.chunks),
        "trailer_tx_bytes": cap.trailer.get("tx_bytes") if cap.trailer else None,
        "events": [e.get("msg") for e in cap.events],
        "covered_bytes": covered,
        "unclassified_bytes": len(buf) - covered,
        "modbus": {
            "frames": len(mb),
            "requests": [
                {"addr": a, "fc": fc, "start": None if s is None else f"0x{s:04X}", "quantity": q, "count": n}
                for (a, fc, s, q), n in sorted(req_keys.items(), key=lambda kv: (kv[0][0], kv[0][2] or 0))
            ],
            "responses": [
                {"addr": a, "fc": fc, "byte_count": bc, "count": n}
                for (a, fc, bc), n in sorted(resp_keys.items())
            ],
            "request_cadence_by_addr": {str(a): interval_stats(ts) for a, ts in sorted(req_times.items())},
        },
        "jk_native": {
            "headers": len(jk),
            "types": {f"0x{t:02X}": n for t, n in sorted(jk_types.items())},
            "checksum_rule_hits": rule_score,
            "next_header_distance_top": distances.most_common(8),
            "attribution_prev_request": [
                {"request_addr": a, "frame_type": f"0x{t:02X}", "count": n}
                for (a, t), n in sorted(attrib.items())
            ],
            "attribution_trailing_ack": [
                {"ack_addr": a, "frame_type": f"0x{t:02X}", "ack_register": r, "count": n}
                for (a, t, r), n in sorted(by_ack.items())
            ],
            "ack_padding_bytes": dict(sorted(pads.items())),
            "settings_byte270_vs_ack_mismatches": mismatch_270,
            "status_preview_by_ack_addr_UNVERIFIED": dict(sorted(latest_preview.items())),
        },
        "bursts": {
            "count": len(b),
            "gap_ms": gap_ms,
            "length_top": Counter(x.length for x in b).most_common(10),
        },
        "_timeline": _timeline(b, mb, jk, buf),
    }


def _timeline(b: list[Burst], mb: list[ModbusFrame], jk: list[JkFrame], buf: bytes) -> list[str]:
    """One line per burst: what was recognised inside it."""
    items: list[tuple[int, str]] = []
    for m in mb:
        if m.kind == "request":
            desc = f"MB req  addr={m.addr:<3} fc={m.fc:02X} start=0x{m.start or 0:04X} qty={m.quantity}"
        elif m.kind == "response":
            desc = f"MB resp addr={m.addr:<3} fc={m.fc:02X} bytes={m.byte_count}"
        else:
            desc = f"MB exc  addr={m.addr:<3} fc={m.fc:02X}"
        items.append((m.offset, desc))
    for f in jk:
        ok = ",".join(f"{L}" for hits in f.checksum_hits.values() for L in hits) or "no-checksum-match"
        ack = "none" if f.ack_addr is None else f"{f.ack_addr}(pad {f.ack_pad})"
        items.append(
            (
                f.offset,
                f"JK type=0x{f.frame_type:02X} cnt={f.counter:<3} len?={ok} "
                f"next={f.next_header_distance} ack={ack}",
            )
        )
    items.sort()
    lines = []
    t0 = b[0].t if b else 0.0
    j = 0
    for burst in b:
        end = burst.offset + burst.length
        inside = []
        while j < len(items) and items[j][0] < end:
            inside.append(items[j][1])
            j += 1
        head = f"{burst.t - t0:9.3f}s  gap={burst.gap_before_ms or 0:7.1f}ms  len={burst.length:<5}"
        if not inside:
            inside = [f"?? {buf[burst.offset : burst.offset + 24].hex(' ')}"]
        lines.append(head + "  " + inside[0])
        lines.extend(" " * len(head) + "  " + x for x in inside[1:])
    return lines


def render(rep: dict[str, Any], timeline: int) -> str:
    out = []
    w = out.append
    w(f"source           {rep['source']}   note: {rep['note'] or '-'}")
    w(f"duration         {rep['duration_s']} s, {rep['rx_bytes']} bytes in {rep['rx_chunks']} chunks")
    w(f"tx (trailer)     {rep['trailer_tx_bytes']}")
    w(f"events           {rep['events']}")
    w(f"classified       {rep['covered_bytes']} B, unclassified {rep['unclassified_bytes']} B")
    w("")
    m = rep["modbus"]
    w(f"MODBUS RTU (CRC-valid) frames: {m['frames']}")
    for r in m["requests"]:
        w(
            f"  req  addr={r['addr']:<3} fc={r['fc']:02X} start={r['start']} "
            f"qty={r['quantity']}  x{r['count']}"
        )
    for r in m["responses"]:
        w(f"  resp addr={r['addr']:<3} fc={r['fc']:02X} byte_count={r['byte_count']}  x{r['count']}")
    for a, s in m["request_cadence_by_addr"].items():
        w(f"  cadence addr={a}: {s}")
    w("")
    j = rep["jk_native"]
    w(f"JK NATIVE 55AAEB90 headers: {j['headers']}   types: {j['types']}")
    for rule, by_len in j["checksum_rule_hits"].items():
        w(
            f"  checksum hypothesis '{rule}': "
            + ", ".join(f"len {L}: {n}/{j['headers']}" for L, n in by_len.items())
        )
    w(f"  distance to next header (top): {j['next_header_distance_top']}")
    for a in j["attribution_prev_request"]:
        w(f"  preceded by request addr={a['request_addr']:<5} type={a['frame_type']}  x{a['count']}")
    for a in j["attribution_trailing_ack"]:
        w(
            f"  followed by ACK addr={a['ack_addr']:<6} type={a['frame_type']} "
            f"reg={a['ack_register']}  x{a['count']}"
        )
    w(f"  padding before ACK (bytes: count): {j['ack_padding_bytes']}")
    w(f"  settings byte-270 address != ACK address: {j['settings_byte270_vs_ack_mismatches']}")
    w("  status preview, prior-art offsets, UNVERIFIED — compare with the JK app:")
    for addr, pv in j["status_preview_by_ack_addr_UNVERIFIED"].items():
        w(f"    ack addr {addr}: {pv}")
    w("")
    bb = rep["bursts"]
    w(f"BURSTS (gap >= {bb['gap_ms']} ms): {bb['count']}   length top: {bb['length_top']}")
    if timeline:
        w("")
        w(f"TIMELINE (first {timeline} bursts)")
        out.extend(rep["_timeline"][:timeline])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("capture", type=Path)
    p.add_argument("--gap-ms", type=float, default=3.0, help="idle gap that separates bursts")
    p.add_argument("--attrib-window", type=float, default=1.0, help="max s between request and JK frame")
    p.add_argument("--timeline", type=int, default=60, help="bursts to print (0 = none)")
    p.add_argument("--json", type=Path, help="write the full report (incl. timeline) as JSON")
    a = p.parse_args(argv)
    with a.capture.open(encoding="utf-8") as fh:
        cap = load_capture(fh)
    if not cap.chunks:
        print("capture contains no received bytes", file=sys.stderr)
        return 1
    rep = analyse(cap, gap_ms=a.gap_ms, attrib_window_s=a.attrib_window)
    print(render(rep, a.timeline))
    if a.json:
        a.json.write_text(json.dumps(rep, indent=2, default=asdict))
    return 0


if __name__ == "__main__":
    sys.exit(main())
