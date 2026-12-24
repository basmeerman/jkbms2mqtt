"""The ESP <-> bridge MQTT contract v2 (``jk-ble-gateway/CONTRACT_V2.md``): pure parsing,
validation and signing. No broker, no BMS, no Home Assistant here.

Inbound (``jkbms2mqtt/ble/v2/<gateway_id>/…``): raw JK frames, link state,
gateway health and status, command acknowledgements. Everything is checked
strictly; a message that fails any check raises ``BleIngestError`` with a short
reason and is never used. What is checked:

- size (at most 8 KiB), JSON shape (exact key set, types), retained flag
  (a retained frame / health / ack is refused: it may be arbitrarily old);
- the topic's gateway is a configured one and its address a pack configured on it;
- a frame's hex, length, header, checksum and type (``protocol.jk_ble``);
- ordering: per gateway, ``seq`` rises strictly within one ``boot_id``; a boot
  id seen before but no longer current is refused (replay of an old boot);
- freshness: a cell-info frame older than ``frame_stale_s`` by the gateway's own
  clock (``t_ms``, estimated against the latest gateway uptime seen) is refused.
  Settings and device info are re-published from the gateway's cache with the
  time they were read (CONTRACT_V2 §3), so their age is returned, not refused.

Outbound: the signed command message of CONTRACT_V2 §4, byte-exact with the
gateway's verifier (canonical string ``v|command_id|address|counter|expires|frame``,
decimal integers, lowercase hex, HMAC-SHA256 lowercase hex). Test vectors:
``jk-ble-gateway/CONTRACT_V2_TEST_VECTORS.md``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from jkbms2mqtt.protocol.jk_ble import (
    DENIED_COMMANDS,
    FRAME_CELL_INFO,
    FrameError,
    check_command_frame,
    check_frame,
)

TOPIC_PREFIX: Final = "jkbms2mqtt/ble/v2"
MAX_PAYLOAD: Final = 8192
CONTRACT_VERSION: Final = 2
# The gateway accepts expires in (now, now + 60] (CONTRACT_V2 §4).
MAX_EXPIRY_AHEAD_S: Final = 60
# Retired boot ids remembered per gateway, to refuse a replayed old boot.
_RETIRED_BOOTS: Final = 32

_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEX_RE: Final = re.compile(r"^(?:[0-9a-f]{2})+$")
_FRAME_KEYS: Final = frozenset({"v", "boot_id", "seq", "t_ms", "type", "len", "hex"})
_LINK_KEYS: Final = frozenset({"state", "rssi", "mac_suffix", "since_ms", "reconnects"})
_ACK_KEYS: Final = frozenset({"command_id", "status", "reason"})
_HEALTH_INT_KEYS: Final = (
    "uptime_ms", "heap_internal_free", "heap_internal_min", "heap_internal_block", "psram_free",
    "links", "links_connected", "crc_errors", "frames_published", "frames_unpublished",
    "commands_dispatched", "commands_rejected",
)
LINK_STATES: Final = ("connected", "connecting", "disconnected")

Kind = Literal["frame", "link", "ack", "health", "status"]


class BleIngestError(ValueError):
    """Invalid or untrusted gateway input; the message is not used."""


@dataclass(frozen=True, slots=True)
class Topic:
    gateway_id: str
    address: int | None
    kind: Kind


def topic_filters(gateway_id: str) -> list[str]:
    """The subscriptions of a bridge on ``gateway_id``."""
    base = f"{TOPIC_PREFIX}/{gateway_id}"
    return [f"{base}/+/frame", f"{base}/+/link", f"{base}/+/ack", f"{base}/health",
            f"{base}/status"]


def command_topic(gateway_id: str, address: int) -> str:
    return f"{TOPIC_PREFIX}/{gateway_id}/{address}/command"


def parse_topic(topic: str, *, gateways: Mapping[str, Collection[int]]) -> Topic:
    """The gateway topic, checked against the configured gateways and the packs
    each one serves: a pack's messages are taken from its own gateway only."""
    parts = topic.split("/")
    if parts[:3] != TOPIC_PREFIX.split("/"):
        raise BleIngestError("not a v2 gateway topic")
    rest = parts[3:]
    if not rest or rest[0] not in gateways:
        raise BleIngestError("unknown gateway")
    gateway_id = rest[0]
    addresses = gateways[gateway_id]
    if len(rest) == 2 and rest[1] in ("health", "status"):
        return Topic(gateway_id, None, rest[1])  # type: ignore[arg-type]
    if len(rest) == 3 and rest[2] in ("frame", "link", "ack"):
        if not re.fullmatch(r"0|[1-9]|1[0-5]", rest[1]):
            raise BleIngestError("invalid address in topic")
        address = int(rest[1])
        if address not in addresses:
            raise BleIngestError("address not configured on this gateway")
        return Topic(gateway_id, address, rest[2])  # type: ignore[arg-type]
    raise BleIngestError("unknown gateway topic")


def _object(raw: bytes, keys: frozenset[str] | None = None) -> dict[str, Any]:
    if len(raw) > MAX_PAYLOAD:
        raise BleIngestError("message too large")
    try:
        value = json.loads(raw, object_pairs_hook=_no_duplicates)
    except (ValueError, UnicodeDecodeError) as exc:
        raise BleIngestError("invalid JSON") from exc
    if not isinstance(value, dict):
        raise BleIngestError("JSON root must be an object")
    if keys is not None and set(value) != keys:
        raise BleIngestError("unexpected or missing keys")
    return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key}")
        out[key] = value
    return out


def _int(value: object, name: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise BleIngestError(f"invalid {name}")
    return value


@dataclass(frozen=True, slots=True)
class FrameMessage:
    boot_id: str
    seq: int
    t_ms: int
    frame_type: int
    frame: bytes


def parse_frame(raw: bytes, *, retained: bool) -> FrameMessage:
    """A frame message (CONTRACT_V2 §3), with the frame itself validated."""
    if retained:
        raise BleIngestError("retained frame refused")
    msg = _object(raw, _FRAME_KEYS)
    if msg["v"] != CONTRACT_VERSION or type(msg["v"]) is not int:
        raise BleIngestError("unsupported contract version")
    boot_id = msg["boot_id"]
    if not isinstance(boot_id, str) or not _ID_RE.fullmatch(boot_id):
        raise BleIngestError("invalid boot_id")
    seq = _int(msg["seq"], "seq")
    t_ms = _int(msg["t_ms"], "t_ms")
    frame_type = _int(msg["type"], "type")
    length = _int(msg["len"], "len")
    hex_ = msg["hex"]
    if not isinstance(hex_, str) or not _HEX_RE.fullmatch(hex_):
        raise BleIngestError("invalid hex")
    frame = bytes.fromhex(hex_)
    if len(frame) != length:
        raise BleIngestError("len does not match hex")
    try:
        actual = check_frame(frame)
    except FrameError as exc:
        raise BleIngestError(str(exc)) from exc
    if actual != frame_type:
        raise BleIngestError("type does not match frame byte 4")
    return FrameMessage(boot_id=boot_id, seq=seq, t_ms=t_ms, frame_type=frame_type, frame=frame)


@dataclass(frozen=True, slots=True)
class LinkMessage:
    state: str
    rssi: int | None
    mac_suffix: str
    since_ms: int
    reconnects: int


def parse_link(raw: bytes) -> LinkMessage:
    """Link state (retained by design: the last known state of the link)."""
    msg = _object(raw, _LINK_KEYS)
    if msg["state"] not in LINK_STATES:
        raise BleIngestError("invalid link state")
    rssi = msg["rssi"]
    if rssi is not None and (type(rssi) is not int or not -127 <= rssi <= 20):
        raise BleIngestError("invalid rssi")
    mac = msg["mac_suffix"]
    if not isinstance(mac, str) or not re.fullmatch(r"[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}", mac):
        raise BleIngestError("invalid mac_suffix")
    return LinkMessage(state=msg["state"], rssi=rssi, mac_suffix=mac.upper(),
                       since_ms=_int(msg["since_ms"], "since_ms"),
                       reconnects=_int(msg["reconnects"], "reconnects"))


@dataclass(frozen=True, slots=True)
class HealthMessage:
    boot_id: str
    values: dict[str, int | bool | str]


def parse_health(raw: bytes, *, retained: bool) -> HealthMessage:
    """Gateway health; unknown extra keys are ignored, known ones type-checked."""
    if retained:
        raise BleIngestError("retained health refused")
    msg = _object(raw)
    boot_id = msg.get("boot_id")
    if not isinstance(boot_id, str) or not _ID_RE.fullmatch(boot_id):
        raise BleIngestError("invalid boot_id")
    values: dict[str, int | bool | str] = {}
    if "uptime_ms" not in msg:
        raise BleIngestError("missing uptime_ms")
    for key in _HEALTH_INT_KEYS:
        if key in msg:
            values[key] = _int(msg[key], key)
    if "time_valid" in msg:
        if type(msg["time_valid"]) is not bool:
            raise BleIngestError("invalid time_valid")
        values["time_valid"] = msg["time_valid"]
    if "fw" in msg:
        fw = msg["fw"]
        if not isinstance(fw, str) or len(fw) > 64:
            raise BleIngestError("invalid fw")
        values["fw"] = fw
    return HealthMessage(boot_id=boot_id, values=values)


def parse_status(raw: bytes) -> bool:
    """``online`` / ``offline`` (LWT, retained by design)."""
    text = raw.decode(errors="replace").strip()
    if text not in ("online", "offline"):
        raise BleIngestError("invalid status")
    return text == "online"


@dataclass(frozen=True, slots=True)
class AckMessage:
    command_id: str
    dispatched: bool
    reason: str


def parse_ack(raw: bytes, *, retained: bool) -> AckMessage:
    if retained:
        raise BleIngestError("retained ack refused")
    msg = _object(raw, _ACK_KEYS)
    command_id = msg["command_id"]
    if not isinstance(command_id, str) or not _ID_RE.fullmatch(command_id):
        raise BleIngestError("invalid command_id")
    if msg["status"] not in ("dispatched", "rejected"):
        raise BleIngestError("invalid ack status")
    reason = msg["reason"]
    if not isinstance(reason, str) or len(reason) > 64:
        raise BleIngestError("invalid reason")
    return AckMessage(command_id=command_id, dispatched=msg["status"] == "dispatched",
                      reason=reason)


# -- ordering and freshness ------------------------------------------------------------


@dataclass
class GatewayStream:
    """Per-gateway ordering (``boot_id`` / ``seq``) and the gateway clock.

    The gateway's uptime is learnt from every frame's ``t_ms`` and every
    health ``uptime_ms``: ``offset_s`` is the largest ``esp_s - bridge_s`` seen,
    so ``bridge_now + offset_s`` is a lower bound of the gateway's current
    uptime and a frame's age (``that - t_ms``) is never overstated.
    """

    frame_stale_s: float
    monotonic: Callable[[], float]
    boot_id: str | None = None
    last_seq: int | None = None
    offset_s: float | None = None
    retired: list[str] = field(default_factory=list)

    def _boot(self, boot_id: str) -> None:
        if boot_id == self.boot_id:
            return
        if boot_id in self.retired:
            raise BleIngestError("boot_id of an earlier boot (replay)")
        if self.boot_id is not None:
            self.retired.append(self.boot_id)
            del self.retired[:-_RETIRED_BOOTS]
        self.boot_id = boot_id
        self.last_seq = None
        self.offset_s = None

    def _observe(self, esp_ms: int) -> None:
        offset = esp_ms / 1000.0 - self.monotonic()
        if self.offset_s is None or offset > self.offset_s:
            self.offset_s = offset

    def age_s(self, t_ms: int) -> float | None:
        """Age of an event at gateway uptime ``t_ms``; None before any reference."""
        if self.offset_s is None:
            return None
        return self.monotonic() + self.offset_s - t_ms / 1000.0

    def accept_frame(self, msg: FrameMessage) -> float | None:
        """Raise unless ``msg`` is in order (and, for cell info, fresh); then
        remember it. Returns the frame's age in seconds, None before any clock
        reference."""
        self._boot(msg.boot_id)
        if self.last_seq is not None and msg.seq <= self.last_seq:
            raise BleIngestError("seq not increasing (replay or reorder)")
        age = self.age_s(msg.t_ms)
        if age is not None and age > self.frame_stale_s and msg.frame_type == FRAME_CELL_INFO:
            raise BleIngestError(f"stale frame ({age:.0f} s old)")
        self.last_seq = msg.seq
        self._observe(msg.t_ms)
        return None if age is None else max(age, 0.0)

    def accept_health(self, msg: HealthMessage) -> None:
        self._boot(msg.boot_id)
        uptime = msg.values["uptime_ms"]
        assert isinstance(uptime, int)
        self._observe(uptime)


# -- signed commands -------------------------------------------------------------------


def canonical_string(*, v: int, command_id: str, address: int, counter: int, expires: int,
                     frame_hex: str) -> str:
    """``v|command_id|address|counter|expires|frame`` (CONTRACT_V2 §4)."""
    return f"{v}|{command_id}|{address}|{counter}|{expires}|{frame_hex}"


def sign(key: bytes, canonical: str) -> str:
    return hmac.new(key, canonical.encode("ascii"), hashlib.sha256).hexdigest()


def command_message(*, key: bytes, command_id: str, address: int, counter: int, expires: int,
                    frame: bytes) -> str:
    """The signed command JSON. Refuses a malformed frame or a denied command:
    nothing that is not a setting write is ever signed."""
    if len(key) != 32:
        raise ValueError("command key must be 32 bytes")
    if not _ID_RE.fullmatch(command_id) or not 0 <= address <= 15 or counter < 1:
        raise ValueError("invalid command_id, address or counter")
    command = check_command_frame(frame)
    if command in DENIED_COMMANDS:
        raise ValueError(f"command 0x{command:02X} is never signed")
    frame_hex = frame.hex()
    canonical = canonical_string(v=CONTRACT_VERSION, command_id=command_id, address=address,
                                 counter=counter, expires=expires, frame_hex=frame_hex)
    return json.dumps({
        "v": CONTRACT_VERSION, "command_id": command_id, "address": address, "counter": counter,
        "expires": expires, "frame": frame_hex, "hmac": sign(key, canonical),
    }, separators=(",", ":"))
