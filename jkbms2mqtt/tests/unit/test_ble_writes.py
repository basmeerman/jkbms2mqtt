"""BLE setting writes: gates, signing, ack, read-after-write, outcomes, drift."""

from __future__ import annotations

import hashlib
import hmac
import json
import struct
from typing import Any

import pytest

from jkbms2mqtt.ble_ingest import canonical_string
from jkbms2mqtt.ble_writes import (
    ACK_TIMEOUT_S,
    READBACK_MAX_AGE_S,
    READBACK_TIMEOUT_S,
    BleWriteManager,
)
from jkbms2mqtt.protocol import jk_ble
from tests.unit.test_ble_source import CELL_INFO, DEVICE_INFO, PREFIX, SETTINGS, Harness

KEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


def with_value(frame: bytes, offset: int, fmt: str, value: int) -> bytes:
    data = bytearray(frame)
    struct.pack_into(fmt, data, offset, value)
    data[299] = jk_ble.sum8(bytes(data[:299]))
    return bytes(data)


class W:
    """A bluetooth harness with a write manager, ready to write to BMS_2."""

    def __init__(self, **options: Any) -> None:
        opts: dict[str, Any] = {"ble_command_key": KEY, "enable_basic_writes": True,
                                "enable_safety_writes": True}
        opts.update(options)
        self.h = Harness(**opts)
        self.ids = iter(f"op{i}" for i in range(100))
        self.wall = 1_765_900_000.0
        self.m = BleWriteManager(settings=self.h.settings, bridge=self.h.bridge,
                                 catalog=self.h.catalog, publish=self.h.publish,
                                 monotonic=self.h.clock, wall=lambda: self.wall,
                                 new_id=lambda: next(self.ids))
        self.h.bridge.on_readback = self.m.on_readback
        self.h.bridge.on_ack = self.m.on_ack

    async def ready(self) -> None:
        await self.h.ready()
        await self.h.frame(SETTINGS)
        await self.h.frame(CELL_INFO)

    def commands(self) -> list[dict[str, Any]]:
        return [json.loads(p) for t, p, _, _ in self.h.published if t.endswith("/command")]

    def last(self, suffix: str) -> dict[str, Any]:
        for t, p, _, _ in reversed(self.h.published):
            if t.endswith(suffix):
                return dict(json.loads(p))
        raise AssertionError(suffix)

    async def ack(self, command_id: str, status: str = "dispatched", reason: str = "") -> None:
        raw = json.dumps({"command_id": command_id, "status": status, "reason": reason}).encode()
        await self.h.bridge.handle(f"{PREFIX}/2/ack", raw, retained=False)


async def test_signed_command_is_published_non_retained() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    (cmd,) = w.commands()
    topic, _, qos, retain = next(p for p in w.h.published if p[0].endswith("/command"))
    assert (topic, qos, retain) == (f"{PREFIX}/2/command", 1, False)
    assert cmd["frame"] == "aa5590eb09047f0d000000000000000000000013"
    assert cmd["expires"] == int(w.wall) + 30
    canonical = canonical_string(v=2, command_id=cmd["command_id"], address=2,
                                 counter=cmd["counter"], expires=cmd["expires"],
                                 frame_hex=cmd["frame"])
    assert cmd["hmac"] == hmac.new(bytes.fromhex(KEY), canonical.encode(), hashlib.sha256).hexdigest()
    assert w.m.pending(2) == cmd["command_id"]
    assert KEY not in json.dumps(w.h.published)


async def test_verified_by_the_next_settings_frame() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3455))
    result = w.last("/write_result")
    assert (result["outcome"], result["before"], result["after"]) == ("VERIFIED", 3.448, 3.455)
    assert w.m.pending(2) is None and w.m.blocked(2) is None
    events = [json.loads(p)["event"] for t, p, _, _ in w.h.published if t == "BMS_2/write_audit"]
    assert events == ["SENT", "ACK", "VERIFIED"]


async def test_failed_when_the_bms_stores_another_value() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.h.frame(SETTINGS)  # unchanged 3.448
    assert w.last("/write_result")["outcome"] == "FAILED"
    assert w.m.blocked(2) is None  # the readback itself is fresh


async def test_frame_before_the_ack_does_not_verify() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.h.frame(SETTINGS)
    assert w.m.pending(2) == "op0"


async def test_cached_settings_frame_does_not_verify() -> None:
    """A settings frame the gateway re-publishes from its cache carries the time it
    was read: read before the dispatch, it never verifies the write."""
    w = W()
    await w.ready()
    read_ms = int(w.h.clock.t * 1000)
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 60
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3455), t_ms=read_ms)
    assert w.m.pending(2) == "op0"
    w.h.clock.t += 1
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3455))
    assert w.last("/write_result")["outcome"] == "VERIFIED"


async def test_device_info_setting_verifies_by_device_info() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage_time", "2.0")
    assert w.commands()[0]["frame"].startswith("aa5590ebb30114")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.h.frame(SETTINGS)  # not the readback type
    assert w.m.pending(2) == "op0"
    await w.h.frame(with_value(DEVICE_INFO, 266, "<B", 20))
    assert w.last("/write_result")["outcome"] == "VERIFIED"


async def test_ack_lost_is_unknown_outcome_and_blocks() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    w.h.clock.t += ACK_TIMEOUT_S + 1
    await w.m.tick()
    assert w.last("/write_result")["outcome"] == "UNKNOWN_OUTCOME"
    assert "UNKNOWN_OUTCOME" in (w.m.blocked(2) or "")
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.46")
    assert "UNKNOWN_OUTCOME" in w.last("/error")["reason"]
    assert len(w.commands()) == 1  # no blind retry
    w.h.clock.t += 1
    await w.h.frame(SETTINGS)  # a fresh read lifts the block
    assert w.m.blocked(2) is None


async def test_no_readback_is_unknown_outcome() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    await w.ack("op0", "rejected", "link_lost")  # after dispatch: the readback decides
    assert w.m.pending(2) == "op0"
    w.h.clock.t += READBACK_TIMEOUT_S + 1
    await w.m.tick()
    result = w.last("/write_result")
    assert result["outcome"] == "UNKNOWN_OUTCOME" and "link_lost" in result["reason"]


async def test_no_readback_without_gateway_reason() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.m.tick()
    assert w.m.pending(2) == "op0"
    w.h.clock.t += READBACK_TIMEOUT_S
    await w.m.tick()
    assert w.last("/write_result")["reason"] == "no readback after the write"


async def test_gateway_rejection_fails_and_needs_a_fresh_read() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0", "rejected", "issued_before_boot")
    result = w.last("/write_result")
    assert result["outcome"] == "FAILED" and "issued_before_boot" in result["reason"]
    assert w.m.blocked(2) is not None
    await w.h.frame(CELL_INFO)  # another frame type does not lift it
    assert w.m.blocked(2) is not None


async def test_unknown_ack_is_ignored() -> None:
    w = W()
    await w.ready()
    await w.ack("nobody")
    assert not w.commands()


async def test_already_set_sends_nothing() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.448")
    assert not w.commands()
    assert w.last("/write_result")["outcome"] == "VERIFIED"


async def test_switch_write() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert w.commands()[0]["frame"].startswith("aa5590eb1d0400000000")


@pytest.mark.parametrize(("options", "object_id", "payload", "reason"), [
    ({"enable_basic_writes": False}, "cell_request_charge_voltage", "3.4", "enable_basic_writes"),
    ({"enable_safety_writes": False}, "max_charge_current", "100", "enable_safety_writes"),
    ({"ble_command_key": ""}, "cell_request_charge_voltage", "3.4", "command_key"),
    ({}, "total_voltage", "1", "unknown parameter"),
    ({}, "factory_reset", "1", "unknown parameter"),
    ({}, "cell_request_charge_voltage", "9.9", "outside"),
    ({}, "cell_request_charge_voltage", "nan", "finite"),
    ({}, "charging_switch", "maybe", "boolean"),
])
async def test_rejections(options: dict[str, Any], object_id: str, payload: str,
                          reason: str) -> None:
    w = W(**options)
    await w.ready()
    await w.m.submit("BMS_2", object_id, payload)
    assert reason in w.last("/error")["reason"]
    assert not w.commands()


async def test_unknown_pack_is_ignored() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_9", "charging_switch", "OFF")
    assert not w.commands()


async def test_one_pending_write_per_pack() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.m.submit("BMS_2", "cell_request_float_voltage", "3.4")
    assert "pending" in w.last("/error")["reason"]
    assert len(w.commands()) == 1


async def test_pack_not_current_or_link_down() -> None:
    w = W()
    await w.ready()
    w.h.clock.t += 31  # past frame_stale_s: the catalog no longer calls it current
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "not current" in w.last("/error")["reason"]
    await w.h.frame(CELL_INFO)
    await w.m.submit("BMS_9", "charging_switch", "OFF")
    await w.h.bridge.handle(f"{PREFIX}/status", b"offline", retained=True)
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "link" in w.last("/error")["reason"]


async def test_24s_layout_is_not_written() -> None:
    w = W()
    await w.h.bridge.start()
    frame = bytearray(DEVICE_INFO)
    frame[30:38] = b"10.07\x00\x00\x00"
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await w.h.frame(bytes(frame))
    await w.h.frame(CELL_INFO)
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "JK02_32S" in w.last("/error")["reason"]


async def test_no_fresh_readback() -> None:
    w = W()
    await w.h.ready()
    await w.h.frame(CELL_INFO)
    await w.m.submit("BMS_2", "charging_switch", "OFF")  # no settings frame yet
    assert "readback" in w.last("/error")["reason"]
    await w.h.frame(SETTINGS)
    w.h.clock.t += READBACK_MAX_AGE_S + 1
    await w.h.frame(CELL_INFO)
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "readback" in w.last("/error")["reason"]


async def test_unsupported_command_is_not_sent() -> None:
    w = W()
    await w.h.bridge.start()
    await w.h.frame(with_value(DEVICE_INFO, 150, "<Q", 0x2))  # only command 0x01 listed
    await w.h.frame(SETTINGS)
    await w.h.frame(CELL_INFO)
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "0x1D" in w.last("/error")["reason"]


async def test_external_change_blocks_until_the_next_read() -> None:
    w = W()
    await w.ready()
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3500))  # changed in the JK app
    assert "outside the bridge" in (w.m.blocked(2) or "")
    audit = [json.loads(p) for t, p, _, _ in w.h.published if t == "BMS_2/write_audit"]
    assert audit[-1] == {"event": "EXTERNAL_CHANGE", "params": ["cell_request_charge_voltage"]}
    await w.m.submit("BMS_2", "charging_switch", "OFF")
    assert "outside the bridge" in w.last("/error")["reason"]
    w.h.clock.t += 1
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3500))
    assert w.m.blocked(2) is None


def test_matches_tolerance() -> None:
    from jkbms2mqtt.ble_writes import _matches

    rcv = jk_ble.field_by_key("cell_request_charge_voltage")
    assert not _matches(rcv, None, 3.4)
    assert _matches(rcv, 3.4004, 3.4)
    assert not _matches(rcv, 3.41, 3.4)  # step 0.01: tolerance 0.005
    assert _matches(jk_ble.field_by_key("charging_switch"), 1, True)


async def test_own_write_is_not_drift() -> None:
    w = W()
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3455))
    assert w.m.blocked(2) is None
