"""CONTRACT_V2 parsing, ordering / freshness and command signing (``ble_ingest``)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt import ble_ingest as bi
from jkbms2mqtt.ble_ingest import BleIngestError, GatewayStream
from jkbms2mqtt.protocol import jk_ble

ADDON = Path(__file__).resolve().parents[2]
GW = "jk-gw"
ADDRS = frozenset({0, 2, 3})


def cell_frame(byte6: int = 0) -> bytes:
    data = bytearray(300)
    data[:4] = jk_ble.FRAME_HEADER
    data[4] = 2
    data[6] = byte6
    data[299] = jk_ble.sum8(bytes(data[:299]))
    return bytes(data)


def frame_msg(**changes: Any) -> bytes:
    frame = changes.pop("frame", cell_frame())
    msg = {"v": 2, "boot_id": "8f3a00aa11bb22cc", "seq": 1, "t_ms": 5000, "type": frame[4],
           "len": len(frame), "hex": frame.hex()}
    msg.update(changes)
    return json.dumps(msg).encode()


class TestTopics:
    def test_filters(self) -> None:
        assert bi.topic_filters(GW) == [
            "jkbms2mqtt/ble/v2/jk-gw/+/frame", "jkbms2mqtt/ble/v2/jk-gw/+/link",
            "jkbms2mqtt/ble/v2/jk-gw/+/ack", "jkbms2mqtt/ble/v2/jk-gw/health",
            "jkbms2mqtt/ble/v2/jk-gw/status",
        ]
        assert bi.command_topic(GW, 3) == "jkbms2mqtt/ble/v2/jk-gw/3/command"

    @pytest.mark.parametrize(("topic", "address", "kind"), [
        ("jkbms2mqtt/ble/v2/jk-gw/3/frame", 3, "frame"),
        ("jkbms2mqtt/ble/v2/jk-gw/0/link", 0, "link"),
        ("jkbms2mqtt/ble/v2/jk-gw/2/ack", 2, "ack"),
        ("jkbms2mqtt/ble/v2/jk-gw/health", None, "health"),
        ("jkbms2mqtt/ble/v2/jk-gw/status", None, "status"),
    ])
    def test_valid(self, topic: str, address: int | None, kind: str) -> None:
        parsed = bi.parse_topic(topic, gateways={GW: ADDRS})
        assert (parsed.address, parsed.kind) == (address, kind)

    @pytest.mark.parametrize(("topic", "reason"), [
        ("jkbms2mqtt/ble/v1/jk-gw/3/frame", "not a v2"),
        ("jkbms2mqtt/ble/v2/other/3/frame", "unknown gateway"),
        ("jkbms2mqtt/ble/v2", "unknown gateway"),
        ("jkbms2mqtt/ble/v2/jk-gw/5/frame", "not configured"),
        ("jkbms2mqtt/ble/v2/jk-gw/03/frame", "invalid address"),
        ("jkbms2mqtt/ble/v2/jk-gw/16/frame", "invalid address"),
        ("jkbms2mqtt/ble/v2/jk-gw/3/command", "unknown gateway topic"),
        ("jkbms2mqtt/ble/v2/jk-gw/3/frame/x", "unknown gateway topic"),
    ])
    def test_refused(self, topic: str, reason: str) -> None:
        with pytest.raises(BleIngestError, match=reason):
            bi.parse_topic(topic, gateways={GW: ADDRS})


class TestFrame:
    def test_valid(self) -> None:
        msg = bi.parse_frame(frame_msg(), retained=False)
        assert (msg.seq, msg.t_ms, msg.frame_type, len(msg.frame)) == (1, 5000, 2, 300)

    @pytest.mark.parametrize(("raw", "reason"), [
        (frame_msg(v=1), "version"),
        (frame_msg(v=True), "version"),
        (frame_msg(boot_id="bad id"), "boot_id"),
        (frame_msg(seq=-1), "seq"),
        (frame_msg(seq=1.5), "seq"),
        (frame_msg(t_ms="5"), "t_ms"),
        (frame_msg(hex="ABCD"), "hex"),
        (frame_msg(hex=7), "hex"),
        (frame_msg(len=299), "len"),
        (frame_msg(type=1), "type does not match"),
        (frame_msg(extra=1), "keys"),
        (b"[1]", "object"),
        (b"{", "JSON"),
        (b"\xff\xfe", "JSON"),
        (b'{"v":2,"v":2}', "JSON"),
        (b"x" * 8193, "too large"),
    ])
    def test_refused(self, raw: bytes, reason: str) -> None:
        with pytest.raises(BleIngestError, match=reason):
            bi.parse_frame(raw, retained=False)

    def test_retained_refused(self) -> None:
        with pytest.raises(BleIngestError, match="retained"):
            bi.parse_frame(frame_msg(), retained=True)

    def test_bad_checksum_refused(self) -> None:
        frame = bytearray(cell_frame())
        frame[299] ^= 1
        with pytest.raises(BleIngestError, match="checksum"):
            bi.parse_frame(frame_msg(frame=bytes(frame)), retained=False)


class TestOtherMessages:
    def test_link(self) -> None:
        raw = b'{"state":"connected","rssi":-61,"mac_suffix":"ab:cd","since_ms":1,"reconnects":2}'
        link = bi.parse_link(raw)
        assert (link.state, link.rssi, link.mac_suffix, link.reconnects) == ("connected", -61, "AB:CD", 2)
        none = bi.parse_link(raw.replace(b"-61", b"null"))
        assert none.rssi is None

    @pytest.mark.parametrize("change", [
        (b"connected", b"up"), (b"-61", b"-200"), (b"-61", b'"x"'), (b"ab:cd", b"aabbcc"),
        (b'"since_ms":1', b'"since_ms":-1'),
    ])
    def test_link_refused(self, change: tuple[bytes, bytes]) -> None:
        raw = b'{"state":"connected","rssi":-61,"mac_suffix":"ab:cd","since_ms":1,"reconnects":2}'
        with pytest.raises(BleIngestError):
            bi.parse_link(raw.replace(*change))

    def test_health(self) -> None:
        raw = json.dumps({"boot_id": "b1", "uptime_ms": 10, "links": 6, "time_valid": True,
                          "fw": "1.0 esphome/2025.11", "new_field": [1]}).encode()
        health = bi.parse_health(raw, retained=False)
        assert health.values == {"uptime_ms": 10, "links": 6, "time_valid": True,
                                 "fw": "1.0 esphome/2025.11"}
        minimal = bi.parse_health(b'{"boot_id":"b1","uptime_ms":3}', retained=False)
        assert minimal.values == {"uptime_ms": 3}

    @pytest.mark.parametrize("msg", [
        {"uptime_ms": 1}, {"boot_id": "b1"}, {"boot_id": "b1", "uptime_ms": -1},
        {"boot_id": "b1", "uptime_ms": 1, "time_valid": 1},
        {"boot_id": "b1", "uptime_ms": 1, "fw": 3},
    ])
    def test_health_refused(self, msg: dict[str, Any]) -> None:
        with pytest.raises(BleIngestError):
            bi.parse_health(json.dumps(msg).encode(), retained=False)
        with pytest.raises(BleIngestError, match="retained"):
            bi.parse_health(b"{}", retained=True)

    def test_status(self) -> None:
        assert bi.parse_status(b"online") is True
        assert bi.parse_status(b" offline\n") is False
        with pytest.raises(BleIngestError):
            bi.parse_status(b"maybe")

    def test_ack(self) -> None:
        ack = bi.parse_ack(b'{"command_id":"op-1","status":"rejected","reason":"bad_hmac"}',
                           retained=False)
        assert (ack.command_id, ack.dispatched, ack.reason) == ("op-1", False, "bad_hmac")
        assert bi.parse_ack(b'{"command_id":"a","status":"dispatched","reason":""}',
                            retained=False).dispatched

    @pytest.mark.parametrize("raw", [
        b'{"command_id":"a b","status":"dispatched","reason":""}',
        b'{"command_id":"a","status":"done","reason":""}',
        b'{"command_id":"a","status":"dispatched","reason":3}',
        b'{"command_id":"a","status":"dispatched"}',
    ])
    def test_ack_refused(self, raw: bytes) -> None:
        with pytest.raises(BleIngestError):
            bi.parse_ack(raw, retained=False)
        with pytest.raises(BleIngestError, match="retained"):
            bi.parse_ack(raw, retained=True)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class TestStream:
    def _msg(self, seq: int, t_ms: int, boot: str = "b1") -> bi.FrameMessage:
        return bi.FrameMessage(boot_id=boot, seq=seq, t_ms=t_ms, frame_type=2, frame=b"")

    def test_seq_must_rise_within_a_boot(self) -> None:
        stream = GatewayStream(frame_stale_s=30, monotonic=Clock())
        stream.accept_frame(self._msg(5, 1000))
        with pytest.raises(BleIngestError, match="seq"):
            stream.accept_frame(self._msg(5, 1000))
        stream.accept_frame(self._msg(6, 1000))

    def test_new_boot_resets_and_old_boot_is_a_replay(self) -> None:
        stream = GatewayStream(frame_stale_s=30, monotonic=Clock())
        stream.accept_frame(self._msg(50, 1000, "b1"))
        stream.accept_frame(self._msg(1, 10, "b2"))
        with pytest.raises(BleIngestError, match="earlier boot"):
            stream.accept_frame(self._msg(51, 1000, "b1"))

    def test_retired_boots_are_bounded(self) -> None:
        stream = GatewayStream(frame_stale_s=30, monotonic=Clock())
        for i in range(40):
            stream.accept_frame(self._msg(1, 1, f"b{i}"))
        assert len(stream.retired) == 32

    def test_stale_frame_by_gateway_clock(self) -> None:
        clock = Clock()
        stream = GatewayStream(frame_stale_s=30, monotonic=clock)
        assert stream.age_s(0) is None
        health = bi.HealthMessage(boot_id="b1", values={"uptime_ms": 100_000})
        stream.accept_health(health)
        clock.t += 5
        assert stream.age_s(100_000) == pytest.approx(5)
        stream.accept_frame(self._msg(1, 80_000))  # 25 s old: fresh enough
        with pytest.raises(BleIngestError, match="stale"):
            stream.accept_frame(self._msg(2, 70_000))  # 35 s old

    def test_old_settings_and_device_info_are_accepted_with_their_age(self) -> None:
        clock = Clock()
        stream = GatewayStream(frame_stale_s=30, monotonic=clock)
        first = bi.FrameMessage(boot_id="b1", seq=1, t_ms=1000, frame_type=1, frame=b"")
        assert stream.accept_frame(first) is None  # no clock reference yet
        stream.accept_health(bi.HealthMessage(boot_id="b1", values={"uptime_ms": 100_000}))
        for seq, frame_type in ((2, 1), (3, 3)):
            old = bi.FrameMessage(boot_id="b1", seq=seq, t_ms=1000, frame_type=frame_type,
                                  frame=b"")
            assert stream.accept_frame(old) == pytest.approx(99)
        with pytest.raises(BleIngestError, match="stale"):
            stream.accept_frame(self._msg(4, 1000))  # cell info: refused

    def test_offset_keeps_the_latest_reference(self) -> None:
        clock = Clock()
        stream = GatewayStream(frame_stale_s=30, monotonic=clock)
        stream.accept_health(bi.HealthMessage(boot_id="b1", values={"uptime_ms": 100_000}))
        clock.t += 10  # a late (queued) health message does not move the clock back
        stream.accept_health(bi.HealthMessage(boot_id="b1", values={"uptime_ms": 100_000}))
        assert stream.age_s(110_000) == pytest.approx(0)


def _vectors() -> list[dict[str, str]]:
    text = (ADDON.parent / "jk-ble-gateway" / "CONTRACT_V2_TEST_VECTORS.md").read_text()
    key = re.search(r"key_hex = ([0-9a-f]{64})", text)
    assert key
    found = re.findall(r"canonical = (\S+)\nhmac      = (\S+)\nmessage   = (\S+)", text)
    assert len(found) == 3
    return [{"key": key[1], "canonical": c, "hmac": h, "message": m} for c, h, m in found]


@pytest.mark.parametrize("vector", _vectors())
def test_contract_test_vectors(vector: dict[str, str]) -> None:
    key = bytes.fromhex(vector["key"])
    assert bi.sign(key, vector["canonical"]) == vector["hmac"]
    message = json.loads(vector["message"])
    assert list(message) == ["v", "command_id", "address", "counter", "expires", "frame", "hmac"]
    assert bi.canonical_string(
        v=message["v"], command_id=message["command_id"], address=message["address"],
        counter=message["counter"], expires=message["expires"], frame_hex=message["frame"],
    ) == vector["canonical"]
    rebuilt = bi.command_message(
        key=key, command_id=message["command_id"], address=message["address"],
        counter=message["counter"], expires=message["expires"],
        frame=bytes.fromhex(message["frame"]),
    )
    assert rebuilt == vector["message"]


class TestCommandMessage:
    KEY = bytes(range(32))
    FRAME = jk_ble.build_command_frame(0x09, 3455, 4)

    def _msg(self, **kw: Any) -> str:
        args: dict[str, Any] = {"key": self.KEY, "command_id": "op", "address": 3, "counter": 1,
                                "expires": 2, "frame": self.FRAME}
        args.update(kw)
        return bi.command_message(**args)

    def test_hmac_depends_on_every_field(self) -> None:
        base = json.loads(self._msg())["hmac"]
        for change in ({"command_id": "op2"}, {"address": 2}, {"counter": 2}, {"expires": 3},
                       {"key": bytes(32)}):
            assert json.loads(self._msg(**change))["hmac"] != base

    @pytest.mark.parametrize("change", [
        {"key": b"short"}, {"command_id": "a b"}, {"address": 16}, {"counter": 0},
        {"frame": b"\x00" * 20},
    ])
    def test_refused(self, change: dict[str, Any]) -> None:
        with pytest.raises(ValueError):
            self._msg(**change)

    @pytest.mark.parametrize("command", sorted(jk_ble.DENIED_COMMANDS))
    def test_denied_commands_are_never_signed(self, command: int) -> None:
        with pytest.raises(ValueError, match="never signed"):
            self._msg(frame=jk_ble.build_command_frame(command, 0, 0))
