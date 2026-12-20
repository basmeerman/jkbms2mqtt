"""Bluetooth ingest: gateway messages -> catalog sample, settings readback,
identity and the same MQTT topics / unique ids as serial and tcp."""

from __future__ import annotations

import json
import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt.app import handle_ble_message
from jkbms2mqtt.ble_entities import _control, ble_discovery_messages
from jkbms2mqtt.ble_ingest import AckMessage
from jkbms2mqtt.ble_source import BleBridge, live_from_values, settings_from_values
from jkbms2mqtt.ble_writes import BleWriteManager
from jkbms2mqtt.catalog import Catalog, PackSample
from jkbms2mqtt.config import Settings
from jkbms2mqtt.mqtt import build_discovery_messages, render
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_ble import Variant

ADDON = Path(__file__).resolve().parents[2]
FRAMES = json.loads((ADDON / "tests" / "fixtures" / "ble" / "syssi_frames.json").read_text())["frames"]
GW = "jk-gw"
PREFIX = f"jkbms2mqtt/ble/v2/{GW}"


def fixture(source_suffix: str) -> bytes:
    entry = next(e for e in FRAMES if e["source"].endswith(source_suffix))
    return bytes.fromhex(entry["hex"])


DEVICE_INFO = fixture("dry-contacts-on-off.yaml:27-45")  # V15.37, 8 cells
CELL_INFO = fixture("dry-contacts-on-off.yaml:52-70")
SETTINGS = fixture("v19-example-faker.yaml:31-54")[:300]
SETTINGS = SETTINGS[:299] + bytes((jk_ble.sum8(SETTINGS[:299]),))


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class Harness:
    def __init__(self, **options: Any) -> None:
        opts: dict[str, Any] = {"protocol": "bluetooth", "ble_gateway_id": GW, "bms_ids": [0, 2]}
        opts.update(options)
        self.settings = Settings.model_validate(opts)
        self.clock = Clock()
        self.published: list[tuple[str, str, int, bool]] = []
        self.catalog = Catalog.for_settings(self.settings, monotonic=self.clock,
                                            utc=lambda: datetime(2026, 12, 16, tzinfo=UTC))
        self.catalog.seed(self.settings.bms_ids)
        self.samples: list[PackSample] = []
        self.catalog.add_sample_sink(self.samples.append)
        self.settings_seen: list[tuple[int, Any]] = []
        self.acks: list[tuple[int, AckMessage]] = []
        self.bridge = BleBridge(
            settings=self.settings, publish=self.publish, monotonic=self.clock,
            catalog=self.catalog, on_settings=lambda a, v: self.settings_seen.append((a, v)),
            on_ack=self.ack, clock=lambda: datetime(2026, 12, 16, tzinfo=UTC),
        )
        self.seq = 0

    async def publish(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.published.append((topic, payload, qos, retain))

    async def ack(self, address: int, ack: AckMessage) -> None:
        self.acks.append((address, ack))

    def state(self, topic: str) -> str | None:
        for t, payload, _, _ in reversed(self.published):
            if t == topic:
                return payload
        return None

    async def frame(self, frame: bytes, address: int = 2, *, retained: bool = False,
                    t_ms: int | None = None, seq: int | None = None) -> None:
        self.seq += 1
        msg = {"v": 2, "boot_id": "boot1", "seq": self.seq if seq is None else seq,
               "t_ms": int(self.clock.t * 1000) if t_ms is None else t_ms,
               "type": frame[4], "len": len(frame), "hex": frame.hex()}
        await self.bridge.handle(f"{PREFIX}/{address}/frame", json.dumps(msg).encode(),
                                 retained=retained)

    async def health(self) -> None:
        """A health message: the bridge learns the gateway clock from its uptime."""
        uptime = int(self.clock.t * 1000)
        await self.bridge.handle(f"{PREFIX}/health",
                                 f'{{"boot_id":"boot1","uptime_ms":{uptime},"links":1}}'.encode(),
                                 retained=False)

    async def ready(self, address: int = 2) -> None:
        await self.bridge.start()
        await self.health()
        await self.frame(DEVICE_INFO, address)


async def test_start_announces_the_same_ids_as_serial_and_tcp() -> None:
    h = Harness()
    await h.bridge.start()
    configs = {t: p for t, p, _, r in h.published if t.endswith("/config") and r}
    legacy = build_discovery_messages(settings=Settings(), bms_name="BMS_2", cell_count=16)
    for message in legacy:
        topic, _ = render(message)
        assert topic in configs
        if message.payload is not None:
            assert json.loads(configs[topic])["unique_id"] == message.payload["unique_id"]
    for message in ble_discovery_messages("BMS_2", discovery_prefix="homeassistant"):
        assert render(message)[0] in configs
    assert h.state("BMS_2/availability") == "offline"
    assert h.state("BMS_2/serialnb") == "None"
    assert h.state("BMS_2/charge_status") == "None"


async def test_device_info_gives_identity_and_variant() -> None:
    h = Harness()
    await h.ready()
    assert h.bridge.variant(2) is Variant.JK02_32S
    assert h.state("BMS_2/bms") == "JK_PB2A16S20P"
    assert h.state("BMS_2/sw") == "15.37"
    assert h.state("BMS_2/serialnb") == "40904490016"
    assert h.state("BMS_2/control/cell_request_charge_voltage_time") == "5.0"
    pack = h.catalog.pack_at(2)
    assert pack is not None and pack.serial == "40904490016"
    assert h.bridge.supported_commands(2) is not None
    joined = json.dumps(h.published)
    assert "654321" not in joined


async def test_cell_info_before_device_info_is_not_decoded() -> None:
    h = Harness()
    await h.bridge.start()
    await h.frame(CELL_INFO)
    assert not h.samples
    assert h.bridge.rejected["frame before device info (variant unknown)"] == 1


async def test_one_fresh_frame_is_one_sample() -> None:
    h = Harness()
    await h.ready()
    for _ in range(3):
        h.clock.t += 5
        await h.frame(CELL_INFO)
    assert len(h.samples) == 3
    sample = h.samples[-1]
    assert sample.live.cell_count == 8
    assert sample.live.total_voltage_v == pytest.approx(28.473)
    assert sample.source == "bluetooth"
    assert h.state("BMS_2/Total_Voltage_V") == "28.473"
    assert h.state("BMS_2/charge_status") == "Bulk"
    assert h.state("BMS_2/dry_contact_1") == "ON"
    assert h.state("BMS_2/availability") == "online"
    assert h.state("BMS_2/Last_seen") == "2026-12-16T00:00:00+00:00"


async def test_settings_readback_feeds_the_existing_twins() -> None:
    h = Harness()
    await h.ready()
    await h.frame(SETTINGS)
    assert h.state("BMS_2/control/cell_request_charge_voltage") == "3.448"
    assert h.state("BMS_2/control/charging_float_mode_switch") == "ON"
    assert h.settings_seen and h.settings_seen[0][0] == 2
    registers = {r.name: v for r, v in h.settings_seen[0][1].items()}
    assert registers["cell_request_charge_voltage"] == pytest.approx(3.448)
    retained = [p for p in h.published if p[0] == "BMS_2/control/cell_request_charge_voltage"]
    await h.frame(SETTINGS)  # unchanged: not published again
    assert [p for p in h.published if p[0] == "BMS_2/control/cell_request_charge_voltage"] == retained
    assert h.bridge.last_values(2, jk_ble.FRAME_SETTINGS)
    assert h.bridge.frame_time(2, jk_ble.FRAME_SETTINGS) == h.clock.t


async def test_unconnected_probe_is_unknown_not_zero() -> None:
    h = Harness()
    await h.ready()
    frame = bytearray(CELL_INFO)
    struct.pack_into("<h", frame, 130 + 32, -2000)
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await h.frame(bytes(frame))
    assert h.state("BMS_2/Probe_1_temp") == "None"
    assert h.samples[-1].live.probe_1_temp_c == 0.0  # internal only: max_probe_temp skips 0
    await h.frame(CELL_INFO)
    assert h.state("BMS_2/Probe_1_temp") != "None"


@pytest.mark.parametrize("case", ["unconfigured", "retained", "replay", "stale", "checksum",
                                  "gateway", "variant_unknown"])
async def test_negative_inputs_never_reach_the_catalog(case: str) -> None:
    h = Harness()
    await h.ready()
    h.clock.t += 1
    await h.frame(CELL_INFO)  # one good sample as the baseline
    before = len(h.samples)
    if case == "unconfigured":
        await h.frame(CELL_INFO, address=3)
    elif case == "retained":
        await h.frame(CELL_INFO, retained=True)
    elif case == "replay":
        await h.frame(CELL_INFO, seq=h.seq)
    elif case == "stale":
        await h.frame(CELL_INFO, t_ms=int((h.clock.t - 60) * 1000))
    elif case == "checksum":
        bad = bytearray(CELL_INFO)
        bad[299] ^= 1
        await h.frame(bytes(bad))
    elif case == "gateway":
        await h.bridge.handle("jkbms2mqtt/ble/v2/evil/2/frame", b"{}", retained=False)
    else:
        await h.frame(CELL_INFO, address=0)
    assert len(h.samples) == before
    assert sum(h.bridge.rejected.values()) == 1


async def test_rejections_are_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness()
    await h.bridge.start()
    for _ in range(3):
        await h.bridge.handle(f"{PREFIX}/5/frame", b"{}", retained=False)
    assert caplog.text.count("refused") == 1
    assert h.bridge.rejected["address not configured on this gateway"] == 3


async def test_link_status_health_and_ack() -> None:
    h = Harness()
    await h.ready()
    await h.frame(CELL_INFO)
    assert h.state("BMS_2/availability") == "online"
    link = b'{"state":"disconnected","rssi":null,"mac_suffix":"AB:CD","since_ms":1,"reconnects":4}'
    await h.bridge.handle(f"{PREFIX}/2/link", link, retained=True)
    assert h.state("BMS_2/availability") == "offline"
    assert h.state("BMS_2/ble_link") == "disconnected"
    assert h.state("BMS_2/ble_rssi") == "None"
    assert not h.bridge.link_up(2)
    up = link.replace(b"disconnected", b"connected").replace(b"null", b"-70")
    await h.bridge.handle(f"{PREFIX}/2/link", up, retained=True)
    await h.frame(CELL_INFO)
    assert h.state("BMS_2/availability") == "online"
    await h.bridge.handle(f"{PREFIX}/status", b"offline", retained=True)
    assert h.state("BMS_2/availability") == "offline"
    assert h.state("jkbms2mqtt/ble_gateway/status") == "offline"
    assert not h.bridge.link_up(2)
    await h.bridge.handle(f"{PREFIX}/status", b"online", retained=True)
    await h.bridge.handle(f"{PREFIX}/health", b'{"boot_id":"boot1","uptime_ms":100000,"links":2}',
                          retained=False)
    assert json.loads(h.state("jkbms2mqtt/ble_gateway/health") or "{}") == {
        "links": 2, "uptime_ms": 100000}
    await h.bridge.handle(f"{PREFIX}/2/ack", b'{"command_id":"a","status":"dispatched","reason":""}',
                          retained=False)
    assert h.acks[0][0] == 2


async def test_ack_without_a_listener_is_dropped() -> None:
    h = Harness()
    h.bridge.on_ack = None
    await h.bridge.handle(f"{PREFIX}/2/ack", b'{"command_id":"a","status":"dispatched","reason":""}',
                          retained=False)
    assert not h.bridge.rejected


async def test_stale_pack_goes_unavailable() -> None:
    h = Harness(ble_frame_stale_s=10)
    await h.ready()
    await h.frame(CELL_INFO)
    await h.bridge.check_stale()
    assert h.state("BMS_2/availability") == "online"
    h.clock.t += 11
    await h.bridge.check_stale()
    assert h.state("BMS_2/availability") == "offline"
    assert h.state("BMS_0/availability") == "offline"


async def test_resend_all_repeats_retained_state() -> None:
    h = Harness()
    await h.ready()
    await h.frame(CELL_INFO)
    h.published.clear()
    await h.bridge.resend_all()
    assert h.state("BMS_2/serialnb") == "40904490016"
    assert h.state("BMS_2/availability") == "online"
    assert h.state("BMS_0/availability") == "offline"


async def test_no_start_offline_on_reconnect() -> None:
    h = Harness()
    h.bridge.start_offline = False
    await h.bridge.start()
    assert h.state("BMS_2/availability") is None
    h.published.clear()
    await h.bridge.resend_all()
    assert h.state("BMS_2/availability") is None


async def test_device_info_without_software_version() -> None:
    h = Harness()
    await h.bridge.start()
    frame = bytearray(DEVICE_INFO)
    frame[30:38] = bytes(8)
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await h.frame(bytes(frame))
    assert h.bridge.rejected["device info without a usable software version"] == 1


async def test_variant_change_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness()
    with caplog.at_level("INFO"):
        await h.ready()
        await h.frame(DEVICE_INFO)
    assert caplog.text.count("frame layout") == 1


async def test_device_info_without_supported_commands_on_24s() -> None:
    h = Harness()
    await h.bridge.start()
    frame = bytearray(DEVICE_INFO)
    frame[30:38] = b"10.07\x00\x00\x00"
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await h.frame(bytes(frame))
    assert h.bridge.variant(2) is Variant.JK02_24S
    assert h.bridge.supported_commands(2) is None


async def test_more_cells_re_announce() -> None:
    h = Harness()
    await h.ready()
    frame = bytearray(CELL_INFO)
    struct.pack_into("<I", frame, 70, 0xFFFFF)  # 20 cells enabled
    for n in range(20):
        struct.pack_into("<H", frame, 6 + 2 * n, 3300)
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await h.frame(bytes(frame))
    assert h.samples[-1].live.cell_count == 20
    assert any(t.endswith("BMS_2_device_cell_20_volt/config") for t, *_ in h.published)


def test_live_from_values_fallbacks() -> None:
    live, missing = live_from_values({"cell_1_voltage": 3.3, "cell_2_voltage": 0.0}, Variant.JK02_24S)
    assert live.cell_count == 1 and live.cell_voltage_max_number == 1
    assert "mos_temp_c" in missing and "probe_1_temp_c" in missing
    empty, _ = live_from_values({}, Variant.JK02_32S)
    assert empty.cell_count == 0 and empty.cell_voltage_avg_v == 0.0
    alarms, _ = live_from_values({"alarm_bits": 0b101}, Variant.JK02_32S)
    assert alarms.alarms == ("wire_resistance_too_high", "cell_count_mismatch")


async def test_handle_ble_message_routes() -> None:
    h = Harness()
    await h.bridge.start()
    calls: list[tuple[str, str, str]] = []

    class Writes:
        async def submit(self, bms_name: str, object_id: str, payload: str) -> None:
            calls.append((bms_name, object_id, payload))

    writes: Any = Writes()
    assert await handle_ble_message(h.bridge, writes, f"{PREFIX}/status", b"online", retained=True)
    assert await handle_ble_message(h.bridge, writes, "BMS_2/control/charging_switch/set", b"OFF",
                                    retained=False)
    assert calls == [("BMS_2", "charging_switch", "OFF")]
    assert await handle_ble_message(h.bridge, writes, "BMS_2/control/charging_switch/set", b"OFF",
                                    retained=True)
    assert len(calls) == 1
    assert not await handle_ble_message(h.bridge, writes, "BMS_9/control/x/set", b"1", retained=False)
    assert not await handle_ble_message(h.bridge, writes, "BMS_2/Total_Voltage_V", b"1",
                                        retained=False)
    assert not await handle_ble_message(h.bridge, writes, "BMS_2/control/x", b"1", retained=False)
    assert isinstance(BleWriteManager, type)


async def test_readback_hook_and_pack_names() -> None:
    h = Harness()
    seen: list[tuple[int, int]] = []

    async def readback(address: int, frame_type: int, values: Any, now: float) -> None:
        seen.append((address, frame_type))

    h.bridge.on_readback = readback
    h.bridge.on_settings = None
    await h.ready()
    await h.frame(SETTINGS)
    assert seen == [(2, jk_ble.FRAME_DEVICE_INFO), (2, jk_ble.FRAME_SETTINGS)]
    assert h.bridge.addresses == [0, 2]
    assert h.bridge.bms_name(0) == "BMS_0"
    assert h.bridge.address_of("BMS_7") is None


def test_settings_from_values_ignores_non_settings() -> None:
    registers, bits = settings_from_values({"total_voltage": 53.0, "smart_sleep_switch": True})
    assert registers == {}
    assert [b.name for b in bits] == ["smart_sleep_switch"]


def test_control_without_unit() -> None:
    f = jk_ble.BleField(key="x", label="X", frame=1, offset=6, type="u8", group="g", cite="",
                        setting=True, write=jk_ble.field_by_key("smart_sleep_delay").write)
    message = _control(f, "BMS_2", "homeassistant")
    assert message.payload is not None and "unit_of_measurement" not in message.payload


async def test_cached_settings_keep_their_read_time() -> None:
    """Settings re-published from the gateway cache (old ``t_ms``) are accepted and
    decoded, but the read time stays when the BMS was read; a frame of unknown age
    (before the gateway clock is known) does not count as a read."""
    h = Harness()
    seen: list[float] = []

    async def readback(address: int, frame_type: int, values: Any, now: float) -> None:
        seen.append(now)

    h.bridge.on_readback = readback
    await h.bridge.start()
    await h.frame(DEVICE_INFO)  # first frame: no clock reference yet
    assert seen == [] and h.bridge.frame_time(2, jk_ble.FRAME_DEVICE_INFO) is None
    await h.frame(SETTINGS)
    read_at = h.clock.t
    assert seen == [read_at]
    h.clock.t += 600  # ten minutes later the cached frame comes again
    await h.frame(SETTINGS, t_ms=int(read_at * 1000))
    assert h.bridge.frame_time(2, jk_ble.FRAME_SETTINGS) == pytest.approx(read_at)
    assert seen == [read_at, pytest.approx(read_at)]
