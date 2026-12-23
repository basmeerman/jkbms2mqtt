"""Several BLE gateways in one bridge: each pack on exactly one gateway, ordering
and freshness per gateway, a gateway's status only for its own packs, and one
gateway kept exactly as before."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from jkbms2mqtt.ble_entities import gateway_discovery_messages
from jkbms2mqtt.config import Settings, parse_gateways
from tests.unit.test_ble_source import CELL_INFO, DEVICE_INFO, Harness
from tests.unit.test_ble_writes import W

A, B = "jk-ble-a", "jk-ble-b"
TWO = f"{A}: 0,2,3; {B}: 4,5,6"
IDS = [0, 2, 3, 4, 5, 6]


def prefix(gateway: str) -> str:
    return f"jkbms2mqtt/ble/v2/{gateway}"


class TestParseGateways:
    def test_one_gateway_serves_every_pack(self) -> None:
        assert parse_gateways("jk-gw", [2, 0]) == {"jk-gw": (0, 2)}

    def test_one_gateway_may_list_its_packs(self) -> None:
        assert parse_gateways("jk-gw: 2,0", [0, 2]) == {"jk-gw": (0, 2)}

    def test_two_gateways(self) -> None:
        assert parse_gateways(TWO, IDS) == {A: (0, 2, 3), B: (4, 5, 6)}

    def test_whitespace_and_a_trailing_separator(self) -> None:
        assert parse_gateways(f" {A}:0 , 2,3 ;{B}:4,5,6; ", IDS) == {A: (0, 2, 3), B: (4, 5, 6)}

    @pytest.mark.parametrize(("text", "reason"), [
        ("", "gateway id"),
        ("gw/+", "gateway id"),
        (";", "gateway id"),
        (f"{A}: 0,2,3; {A}: 4,5,6", "listed twice"),
        (f"{A}; {B}: 4,5,6", "either only gateway ids"),
        (f"{A}: 0,2,3; {B}", "either only gateway ids"),
        (f"{A}: 0,2,x; {B}: 4,5,6", "comma-separated bus addresses"),
        (f"{A}: ; {B}: 4,5,6", "comma-separated bus addresses"),
        (f"{A}: 0,2,3,4; {B}: 4,5,6", "pack 4 is listed on jk-ble-a and jk-ble-b"),
        (f"{A}: 0,2,3,7; {B}: 4,5,6", r"not in bms_ids: \[7\]$"),
        (f"{A}: 0,2; {B}: 4,5,6", r"on no gateway: \[3\]$"),
        (f"{A}: 0,2,7; {B}: 4,5,6", r"not in bms_ids: \[7\]; on no gateway: \[3\]"),
    ])
    def test_refused(self, text: str, reason: str) -> None:
        with pytest.raises(ValueError, match=reason):
            parse_gateways(text, IDS)


class TestSettings:
    def test_gateways_of_bluetooth(self) -> None:
        s = Settings.model_validate({"protocol": "bluetooth", "ble_gateway_id": TWO, "bms_ids": IDS})
        assert s.ble_gateways == {A: (0, 2, 3), B: (4, 5, 6)}

    def test_no_gateways_without_bluetooth(self) -> None:
        assert Settings(ble_gateway_id=TWO).ble_gateways == {}

    @pytest.mark.parametrize(("gateway_id", "reason"), [
        ("  ", "requires bluetooth.gateway_id"),
        (f"{A}: 0,2; {B}: 4,5,6", "on no gateway"),
    ])
    def test_invalid_is_refused_at_startup(self, gateway_id: str, reason: str) -> None:
        with pytest.raises(ValidationError, match=reason):
            Settings.model_validate(
                {"protocol": "bluetooth", "ble_gateway_id": gateway_id, "bms_ids": IDS})


def test_one_gateway_keeps_the_single_gateway_ids() -> None:
    assert gateway_discovery_messages(discovery_prefix="homeassistant") == \
        gateway_discovery_messages(discovery_prefix="homeassistant", gateway_id=None)
    (status, *health) = gateway_discovery_messages(discovery_prefix="homeassistant", gateway_id=A)
    assert status.payload is not None
    assert status.topic == f"homeassistant/binary_sensor/jkbms2mqtt_bridge_ble_gateway_{A}_status/config"
    assert (status.payload["name"], status.payload["state_topic"]) == (
        f"BLE gateway {A}", f"jkbms2mqtt/ble_gateway/{A}/status")
    heap = next(m.payload for m in health if m.payload and m.payload["unique_id"].endswith("_heap_internal_free"))
    assert heap is not None
    assert heap["unique_id"] == f"jkbms2mqtt_bridge_ble_gateway_{A}_heap_internal_free"
    assert heap["name"] == f"BLE gateway {A} heap free"
    assert heap["state_topic"] == f"jkbms2mqtt/ble_gateway/{A}/health"


class Two:
    """A bridge on two gateways: 0,2,3 on A, 4,5,6 on B."""

    def __init__(self, **options: Any) -> None:
        self.h = Harness(**{"ble_gateway_id": TWO, "bms_ids": IDS, **options})
        self.seq = {A: 0, B: 0}

    async def frame(self, gateway: str, address: int, frame: bytes, *, seq: int | None = None,
                    boot: str = "boot1") -> None:
        self.seq[gateway] += 1
        msg = {"v": 2, "boot_id": boot, "seq": self.seq[gateway] if seq is None else seq,
               "t_ms": int(self.h.clock.t * 1000), "type": frame[4], "len": len(frame),
               "hex": frame.hex()}
        await self.h.bridge.handle(f"{prefix(gateway)}/{address}/frame", json.dumps(msg).encode(),
                                   retained=False)

    async def online(self, address: int, gateway: str) -> None:
        await self.frame(gateway, address, DEVICE_INFO)
        await self.frame(gateway, address, CELL_INFO)


async def test_each_gateway_is_announced_with_its_own_ids() -> None:
    t = Two()
    await t.h.bridge.start()
    configs = {topic for topic, _, _, retain in t.h.published if topic.endswith("/config") and retain}
    for gateway in (A, B):
        assert f"homeassistant/binary_sensor/jkbms2mqtt_bridge_ble_gateway_{gateway}_status/config" in configs
    assert "homeassistant/binary_sensor/jkbms2mqtt_bridge_ble_gateway_status/config" not in configs
    assert t.h.bridge.gateways == [A, B]
    assert [t.h.bridge.gateway_of(a) for a in IDS] == [A, A, A, B, B, B]
    n = len(t.h.published)
    await t.h.bridge.resend_all()
    assert {p[0] for p in t.h.published[n:]} >= {
        f"homeassistant/binary_sensor/jkbms2mqtt_bridge_ble_gateway_{g}_status/config" for g in (A, B)}


async def test_a_pack_is_taken_from_its_own_gateway_only() -> None:
    t = Two()
    await t.h.bridge.start()
    await t.online(4, B)
    assert t.h.state("BMS_4/availability") == "online"
    await t.frame(A, 4, CELL_INFO)
    assert t.h.bridge.rejected["address not configured on this gateway"] == 1
    await t.h.bridge.handle(f"{prefix('jk-ble-c')}/4/frame", b"{}", retained=False)
    assert t.h.bridge.rejected["unknown gateway"] == 1
    assert len(t.h.samples) == 1


async def test_ordering_is_per_gateway() -> None:
    """Two ESPs count their own seq: the same seq and boot id on both is no replay."""
    t = Two()
    await t.h.bridge.start()
    await t.frame(A, 2, DEVICE_INFO, seq=1)
    await t.frame(B, 5, DEVICE_INFO, seq=1)
    await t.frame(A, 2, CELL_INFO, seq=2)
    await t.frame(B, 5, CELL_INFO, seq=2)
    assert not t.h.bridge.rejected
    assert len(t.h.samples) == 2
    await t.frame(B, 6, CELL_INFO, seq=2)  # B already had seq 2
    assert t.h.bridge.rejected["seq not increasing (replay or reorder)"] == 1


async def test_a_gateway_going_offline_takes_only_its_own_packs() -> None:
    t = Two()
    await t.h.bridge.start()
    for gateway, address in ((A, 2), (B, 5)):
        await t.h.bridge.handle(f"{prefix(gateway)}/status", b"online", retained=True)
        await t.online(address, gateway)
    assert t.h.bridge.gateway_online(A) is True
    await t.h.bridge.handle(f"{prefix(A)}/status", b"offline", retained=True)
    assert t.h.state("BMS_2/availability") == "offline"
    assert t.h.state("BMS_5/availability") == "online"
    assert t.h.state(f"jkbms2mqtt/ble_gateway/{A}/status") == "offline"
    assert t.h.state(f"jkbms2mqtt/ble_gateway/{B}/status") == "online"
    assert t.h.state("jkbms2mqtt/ble_gateway/status") is None
    assert not t.h.bridge.link_up(2)
    assert t.h.bridge.link_up(5)
    assert t.h.bridge.gateway_online(A) is False


async def test_health_per_gateway() -> None:
    t = Two()
    await t.h.bridge.start()
    await t.h.bridge.handle(f"{prefix(B)}/health", b'{"boot_id":"b","uptime_ms":5000,"links":3}',
                            retained=False)
    assert json.loads(t.h.state(f"jkbms2mqtt/ble_gateway/{B}/health") or "{}") == {
        "links": 3, "uptime_ms": 5000}
    assert t.h.state("jkbms2mqtt/ble_gateway/health") is None


async def test_a_write_goes_to_the_packs_gateway() -> None:
    w = W(ble_gateway_id="jk-gw-a: 0; jk-gw: 2")
    await w.ready()  # Harness frames come from "jk-gw", which serves pack 2
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    topic = next(p[0] for p in w.h.published if p[0].endswith("/command"))
    assert topic == "jkbms2mqtt/ble/v2/jk-gw/2/command"


# -- learnt: gateway ids only; the gateways' own link settings decide -------------------

LEARNT = f"{A}; {B}"
LINK = b'{"state":"%s","rssi":-70,"mac_suffix":"AB:CD","since_ms":1,"reconnects":0}'


def link(state: str) -> bytes:
    return LINK % state.encode()


def test_node_names_only_let_every_gateway_serve_every_pack() -> None:
    assert parse_gateways(LEARNT, IDS) == {A: tuple(IDS), B: tuple(IDS)}


async def test_the_first_gateway_with_frames_serves_the_pack() -> None:
    t = Two(ble_gateway_id=LEARNT)
    await t.h.bridge.start()
    assert t.h.bridge.gateway_of(4) is None
    assert not t.h.bridge.link_up(4)
    assert t.h.state("BMS_4/ble_gateway") == "None"
    await t.online(4, B)
    assert t.h.bridge.gateway_of(4) == B
    assert t.h.state("BMS_4/ble_gateway") == B
    assert t.h.state("BMS_4/availability") == "online"
    await t.frame(A, 4, CELL_INFO)
    assert t.h.bridge.rejected["pack is served by another gateway"] == 1
    assert len(t.h.samples) == 1


async def test_a_retained_link_claims_nothing() -> None:
    """A gateway keeps the retained link of an address it no longer serves."""
    t = Two(ble_gateway_id=LEARNT)
    await t.h.bridge.start()
    await t.h.bridge.handle(f"{prefix(A)}/4/link", link("connected"), retained=True)
    assert t.h.bridge.gateway_of(4) is None
    assert t.h.state("BMS_4/ble_link") is None
    await t.h.bridge.handle(f"{prefix(B)}/4/link", link("connecting"), retained=True)
    await t.online(4, B)  # B's stored link (connecting) is published on the claim ...
    assert t.h.state("BMS_4/ble_link") == "connecting"
    await t.h.bridge.handle(f"{prefix(B)}/4/link", link("connected"), retained=True)
    await t.frame(B, 4, CELL_INFO)  # ... and its later link messages as they come
    assert t.h.state("BMS_4/ble_link") == "connected"
    assert t.h.state("BMS_4/availability") == "online"
    await t.frame(A, 4, CELL_INFO)
    assert t.h.bridge.rejected["pack is served by another gateway"] == 1


@pytest.mark.parametrize("gone", ["link", "status", "stale"])
async def test_another_gateway_takes_over_once_the_owner_is_gone(
    gone: str, caplog: pytest.LogCaptureFixture
) -> None:
    t = Two(ble_gateway_id=LEARNT, ble_frame_stale_s=10)
    await t.h.bridge.start()
    await t.online(4, B)
    if gone == "link":
        await t.h.bridge.handle(f"{prefix(B)}/4/link", link("disconnected"), retained=True)
        assert t.h.state("BMS_4/availability") == "offline"
    elif gone == "status":
        await t.h.bridge.handle(f"{prefix(B)}/status", b"offline", retained=True)
        assert t.h.state("BMS_4/availability") == "offline"
    else:
        t.h.clock.t += 11
    await t.online(4, A)
    assert t.h.bridge.gateway_of(4) == A
    assert t.h.state("BMS_4/ble_gateway") == A
    assert t.h.state("BMS_4/availability") == "online"
    assert "BMS_4 moved from gateway jk-ble-b to jk-ble-a" in caplog.text
    assert len(t.h.samples) == 2


async def test_only_the_owner_answers_for_the_pack() -> None:
    t = Two(ble_gateway_id=LEARNT)
    await t.h.bridge.start()
    await t.online(4, B)
    ack = b'{"command_id":"a","status":"dispatched","reason":""}'
    await t.h.bridge.handle(f"{prefix(A)}/4/ack", ack, retained=False)
    assert t.h.bridge.rejected["ack from a gateway that does not serve this pack"] == 1
    await t.h.bridge.handle(f"{prefix(B)}/4/ack", ack, retained=False)
    assert t.h.acks == [(4, t.h.acks[0][1])]
    await t.h.bridge.handle(f"{prefix(A)}/status", b"offline", retained=True)
    assert t.h.state("BMS_4/availability") == "online"  # A serves nothing


async def test_a_learnt_write_goes_to_the_serving_gateway() -> None:
    w = W(ble_gateway_id="jk-gw-a; jk-gw")
    await w.ready()  # Harness frames come from "jk-gw"
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    topic = next(p[0] for p in w.h.published if p[0].endswith("/command"))
    assert topic == "jkbms2mqtt/ble/v2/jk-gw/2/command"


async def test_one_gateway_shows_itself_from_the_start() -> None:
    h = Harness()
    await h.bridge.start()
    assert h.state("BMS_2/ble_gateway") == "jk-gw"
    assert h.bridge.gateway_of(2) == "jk-gw"
