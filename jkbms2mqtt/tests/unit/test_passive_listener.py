"""Tests for passive_listener.py — recorded bus traffic in, MQTT state out.

The listener is driven with the real recordings of this bank, so these tests
check the message processing end to end: framing, attribution, decoding and
publishing, exactly as the add-on would do it live.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from jkbms2mqtt.catalog import Catalog, Freshness, PackSample
from jkbms2mqtt.config import Settings, Topology
from jkbms2mqtt.passive_listener import (
    CONFIRM_FRAMES,
    FORGET_AFTER_S,
    INITIAL_BACKOFF_S,
    MAX_BACKOFF_S,
    REJECTION,
    PassiveListener,
    pump,
)
from jkbms2mqtt.protocol.jk_native import TYPE_DEVICE_INFO, TYPE_SETTINGS, TYPE_STATUS
from tests.passive_replay import BANK_ADDRESSES, SMOKE, STEADY, load_chunks, make_ack, make_frame


@dataclass
class Clock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Recorder:
    messages: list[tuple[str, str, int, bool]] = field(default_factory=list)

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.messages.append((topic, payload, qos, retain))

    def topics(self) -> list[str]:
        return [m[0] for m in self.messages]

    def last(self, topic: str) -> str:
        return next(p for t, p, _, _ in reversed(self.messages) if t == topic)

    def count(self, topic: str) -> int:
        return sum(1 for t in self.topics() if t == topic)


def _settings(**kw: object) -> Settings:
    return Settings(topology=Topology.PASSIVE_LISTENING, **kw)  # type: ignore[arg-type]


def _listener(clock: Clock | None = None, **kw: object) -> tuple[PassiveListener, Recorder]:
    rec = Recorder()
    settings = kw.pop("settings", None) or _settings()
    listener = PassiveListener(
        settings=settings,  # type: ignore[arg-type]
        publish=rec,
        monotonic=clock or Clock(),
        clock=lambda: datetime(2026, 11, 30, 21, 30, tzinfo=UTC),
        **kw,  # type: ignore[arg-type]
    )
    return listener, rec


def _status(address: int, **kw: object) -> bytes:
    return make_frame(TYPE_STATUS, **kw) + make_ack(address, TYPE_STATUS)  # type: ignore[arg-type]


def _settings_frame(address: int) -> bytes:
    return make_frame(TYPE_SETTINGS, settings_address=address) + make_ack(address, TYPE_SETTINGS)


async def _replay(listener: PassiveListener) -> None:
    await listener.start()
    for _, chunk in load_chunks(SMOKE):
        await listener.feed(chunk)


class TestReplayOfRecordedBus:
    async def test_finds_all_six_packs_and_reports_each_once(self) -> None:
        found: list[list[int]] = []
        listener, _ = _listener(on_packs_changed=found.append)
        await _replay(listener)
        assert listener.packs == list(BANK_ADDRESSES)
        assert found[-1] == list(BANK_ADDRESSES)
        assert len(found) == len(BANK_ADDRESSES)

    async def test_publishes_the_values_of_each_pack(self) -> None:
        listener, rec = _listener()
        await _replay(listener)
        # Last status frame of the smoke run, pack by pack (bus address = BMS x).
        assert rec.last("BMS_0/Total_Voltage_V").startswith("52.")
        assert rec.last("BMS_0/SOC_percentage") == "81"
        for address in BANK_ADDRESSES:
            assert rec.last(f"BMS_{address}/Cell_16_volt").startswith("3.")
            assert rec.last(f"BMS_{address}/availability") == "online"
        assert rec.last("BMS_0/Last_seen") == "2026-11-30T21:30:00+00:00"

    async def test_settings_are_retained_and_published_once_while_unchanged(self) -> None:
        listener, rec = _listener()
        await _replay(listener)
        topic = "BMS_0/control/cell_voltage_overvoltage_protection"
        assert rec.last(topic) == "3.650"
        assert rec.count(topic) == 1  # 25 settings frames, one publication
        assert all(r for t, _, _, r in rec.messages if t == topic)

    async def test_fields_the_bus_does_not_carry_stay_unknown(self) -> None:
        listener, rec = _listener()
        await _replay(listener)
        # Published once, retained, as HA's "None" (= unknown): it replaces
        # whatever active polling may have left on the broker for BMS_<n>.
        for missing in ("Probe_3_temp", "Probe_4_temp", "Probe_5_temp", "bms", "sw",
                        "serialnb", "control/smart_sleep_switch"):
            topic = f"BMS_0/{missing}"
            assert rec.count(topic) == 1, topic
            assert rec.last(topic) == "None"
            assert all(r for t, _, _, r in rec.messages if t == topic)
        assert rec.last("BMS_0/Probe_1_temp") != "None"

    async def test_never_publishes_a_command(self) -> None:
        listener, rec = _listener()
        await _replay(listener)
        assert not [t for t in rec.topics() if t.endswith("/set")]

    async def test_discovery_uses_the_bus_address_as_identity(self) -> None:
        listener, rec = _listener()
        await _replay(listener)
        config = next(
            json.loads(p) for t, p, _, _ in rec.messages
            if t == "homeassistant/sensor/BMS_0_device_total_voltage/config"
        )
        assert config["device"]["name"] == "BMS_0"
        assert config["unique_id"] == "BMS_0_device_total_voltage"
        assert {"topic": "BMS_0/availability"} in config["availability"]


class TestConfirmation:
    async def test_needs_two_status_frames(self) -> None:
        listener, rec = _listener()
        await listener.start()
        await listener.feed(_status(7))
        assert listener.packs == []
        assert rec.messages == []
        await listener.feed(_settings_frame(7))
        assert listener.packs == []  # settings frames do not count
        await listener.feed(_status(7))
        assert CONFIRM_FRAMES == 2
        assert listener.packs == [7]

    async def test_listed_packs_are_confirmed_from_the_start(self) -> None:
        listener, rec = _listener(settings=_settings(bms_ids=[0, 2]))
        await listener.start()
        assert listener.packs == [0, 2]
        assert "homeassistant/sensor/BMS_2_device_total_voltage/config" in rec.topics()
        await listener.feed(_status(2))
        assert rec.last("BMS_2/availability") == "online"

    async def test_known_packs_are_announced_at_start(self) -> None:
        listener, _ = _listener(known=[3])
        await listener.start()
        assert listener.packs == [3]

    async def test_unlisted_address_is_ignored_and_logged_once(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        listener, rec = _listener(settings=_settings(bms_ids=[2]))
        await listener.start()
        rec.messages.clear()
        for _ in range(3):
            await listener.feed(_status(5))
        assert rec.messages == []
        assert caplog.text.count("ignoring address 5") == 1

    async def test_device_info_frames_publish_nothing(self) -> None:
        listener, rec = _listener(settings=_settings(bms_ids=[2]))
        await listener.start()
        rec.messages.clear()
        await listener.feed(make_frame(TYPE_DEVICE_INFO) + make_ack(2, TYPE_DEVICE_INFO))
        assert rec.messages == []

    async def test_cell_count_change_reannounces_discovery(self) -> None:
        listener, rec = _listener(settings=_settings(bms_ids=[2]))
        await listener.start()
        rec.messages.clear()
        # Present-cell bitmap (u32 at word 0x20): 8 cells.
        await listener.feed(_status(2, u32={0x20: 0xFF}))
        assert "homeassistant/sensor/BMS_2_device_cell_8_volt/config" in rec.topics()
        assert rec.last("homeassistant/sensor/BMS_2_device_cell_9_volt/config") == ""


class TestFreshness:
    async def test_stale_pack_goes_offline_once_and_comes_back(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        clock = Clock()
        listener, rec = _listener(clock, settings=_settings(bms_ids=[2, 3]))
        await listener.start()
        await listener.feed(_status(2) + _status(3))
        clock.now += 10
        await listener.feed(_status(3))
        clock.now += 6  # pack 2 silent for 16 s > 15 s; pack 3 for 6 s
        await listener.check_stale()
        await listener.check_stale()
        assert rec.last("BMS_2/availability") == "offline"
        # offline at start, online on its first frame, offline once when stale
        assert rec.count("BMS_2/availability") == 3
        assert rec.last("BMS_3/availability") == "online"
        assert "BMS_2 sent nothing" in caplog.text
        await listener.feed(_status(2))
        assert rec.last("BMS_2/availability") == "online"
        assert "BMS_2 is reporting" in caplog.text

    async def test_expected_pack_never_heard_goes_offline(self) -> None:
        clock = Clock()
        listener, rec = _listener(clock, settings=_settings(bms_ids=[4]))
        await listener.start()
        clock.now += 16
        await listener.check_stale()
        assert rec.last("BMS_4/availability") == "offline"

    async def test_unconfirmed_address_is_not_judged(self) -> None:
        clock = Clock()
        listener, rec = _listener(clock)
        await listener.start()
        await listener.feed(_status(9))
        clock.now += 100
        await listener.check_stale()
        assert rec.messages == []


    async def test_expected_packs_start_offline(self) -> None:
        listener, rec = _listener(known=[5, 3])
        assert listener.expected == [3, 5]
        await listener.start()
        assert rec.last("BMS_3/availability") == "offline"
        await listener.feed(_status(3))
        assert rec.last("BMS_3/availability") == "online"

    async def test_silent_found_pack_is_forgotten_and_can_return(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        clock = Clock()
        changes: list[list[int]] = []
        listener, _ = _listener(clock, known=[1, 2], on_packs_changed=changes.append)
        await listener.start()
        clock.now += FORGET_AFTER_S + 1  # pack 1 silent > 1 h ...
        await listener.feed(_status(2))  # ... while pack 2 shows the bus works
        await listener.check_stale()
        assert listener.packs == [2]
        assert changes == [[2]]
        assert "BMS_1 silent for 60 min; forgotten" in caplog.text
        await listener.check_stale()
        assert changes == [[2]]  # reported once
        await listener.feed(_status(1) + _status(1))
        assert listener.packs == [1, 2]

    async def test_outage_of_the_whole_bus_forgets_nothing(self) -> None:
        clock = Clock()
        changes: list[list[int]] = []
        listener, _ = _listener(clock, known=[1, 2], on_packs_changed=changes.append)
        await listener.start()
        await listener.feed(_status(1) + _status(2))
        clock.now += FORGET_AFTER_S * 3  # gateway down: every pack silent
        await listener.check_stale()
        assert listener.packs == [1, 2]
        assert changes == []

    async def test_later_session_does_not_blink_packs_offline(self) -> None:
        listener, rec = _listener(known=[3], start_offline=False)
        await listener.start()
        await listener.resend_all()
        # Left as the broker holds it until the pack's first frame.
        assert "BMS_3/availability" not in rec.topics()

    async def test_never_heard_pack_is_offline_after_ha_restart(self) -> None:
        listener, rec = _listener(known=[3])
        await listener.start()
        rec.messages.clear()
        await listener.resend_all()
        assert rec.last("BMS_3/availability") == "offline"

    async def test_listed_pack_is_never_forgotten(self) -> None:
        clock = Clock()
        listener, _ = _listener(clock, settings=_settings(bms_ids=[1]))
        await listener.start()
        clock.now += FORGET_AFTER_S * 2
        await listener.check_stale()
        assert listener.packs == [1]


class TestHomeAssistant:
    async def test_resend_all_repeats_discovery_settings_and_availability(self) -> None:
        listener, rec = _listener(known=[2, 3])
        await listener.start()
        await listener.feed(_settings_frame(2) + _status(2))
        await listener.feed(_status(9))  # unconfirmed: never resent
        rec.messages.clear()
        await listener.resend_all()
        assert "homeassistant/sensor/BMS_2_device_total_voltage/config" in rec.topics()
        assert rec.last("BMS_2/availability") == "online"
        assert rec.last("BMS_3/availability") == "offline"  # never heard yet
        assert not any(t.startswith("BMS_9") or "BMS_9" in t for t in rec.topics())
        rec.messages.clear()
        await listener.feed(_settings_frame(2))
        assert "BMS_2/control/cell_count" in rec.topics()  # retained cache was cleared

    async def test_reject_write(self, caplog: pytest.LogCaptureFixture) -> None:
        listener, rec = _listener()
        await listener.reject_write("BMS_0", "control/max_charge_current/set")
        topic, payload, _, retain = rec.messages[-1]
        assert topic == "BMS_0/error"
        assert json.loads(payload) == {"param": "max_charge_current", "reason": REJECTION}
        assert not retain
        assert "never transmits" in caplog.text

    async def test_address_of(self) -> None:
        listener, _ = _listener(settings=_settings(bms_ids=[0]))
        await listener.start()
        await listener.feed(_status(7))  # seen once, not a pack
        assert listener.address_of("BMS_0") == 0
        assert listener.address_of("BMS_7") is None
        assert listener.address_of("BMS_5") is None

    async def test_reset_stream_drops_partial_frame(self) -> None:
        listener, _ = _listener(settings=_settings(bms_ids=[2]))
        frame = _status(2)
        await listener.feed(frame[:100])
        listener.reset_stream()
        assert listener.framer._buf == bytearray()


class TestCatalog:
    """The listener feeds the lasting pack catalog (contract C1)."""

    @staticmethod
    def _timed(
        clock: Clock, seed_cycle_s: float = 99.0, **kw: object
    ) -> tuple[PassiveListener, Catalog, Recorder]:
        def utc() -> datetime:
            return datetime.fromtimestamp(clock.now, UTC)

        settings = kw.pop("settings", None) or _settings()
        catalog = Catalog.for_settings(settings, monotonic=clock, utc=utc)  # type: ignore[arg-type]
        catalog.seed_cycle_s = seed_cycle_s  # a seed the recording cannot produce
        rec = Recorder()
        listener = PassiveListener(
            settings=settings, publish=rec, monotonic=clock, clock=utc,  # type: ignore[arg-type]
            catalog=catalog, **kw,  # type: ignore[arg-type]
        )
        return listener, catalog, rec

    async def test_replay_fills_the_catalog_with_the_six_packs(self) -> None:
        """DISC-01 / DISC-02 / DATA-01: the recorded bank becomes exactly the packs at
        0, 2, 3, 4, 5 and 6; BMS_0 keeps address 0 and its name; T is measured from
        the frames as ≈ 4.84 s; nominal from the BMS; every pack current."""
        clock = Clock()
        listener, catalog, _ = self._timed(clock)
        await listener.start()
        for t, chunk in load_chunks(STEADY):
            clock.now = t
            await listener.feed(chunk)
        packs = catalog.packs()
        assert sorted(p.bus_address for p in packs) == list(BANK_ADDRESSES)
        assert len({p.pack_id for p in packs}) == len(BANK_ADDRESSES)
        assert all(p.bms_name == f"BMS_{p.bus_address}" for p in packs)
        master = catalog.pack_at(0)
        assert master is not None
        assert (master.bms_name, master.name, master.role) == ("BMS_0", "BMS 0", "master")
        assert {p.role for p in packs if p.bus_address != 0} == {"slave"}
        for p in packs:
            assert catalog.cycle_s(p.pack_id) == pytest.approx(4.84, abs=0.05)
            assert catalog.freshness(p.pack_id, clock.now) is Freshness.CURRENT
            nominal = catalog.nominal(p.pack_id)
            assert nominal is not None and nominal.energy_kwh == 16.077

    async def test_replay_samples_reach_the_energy_hook(self) -> None:
        clock = Clock()
        listener, catalog, _ = self._timed(clock)
        samples: list[PackSample] = []
        catalog.add_sample_sink(samples.append)
        await listener.start()
        for t, chunk in load_chunks(SMOKE):
            clock.now = t
            await listener.feed(chunk)
        assert {s.address for s in samples} == set(BANK_ADDRESSES)
        assert all(s.source == "passive" for s in samples)
        # Two status frames confirm a pack; samples start with the second.
        per_pack = [s for s in samples if s.address == 0]
        assert all(b.t_mono > a.t_mono for a, b in itertools.pairwise(per_pack))

    async def test_listed_and_known_packs_are_in_the_catalog_before_traffic(self) -> None:
        listener, catalog, _ = self._timed(Clock(), known=[5, 3])
        await listener.start()
        assert [p.bus_address for p in catalog.packs()] == [3, 5]
        assert {catalog.freshness(p.pack_id, 0.0) for p in catalog.packs()} == {Freshness.NEVER}

    async def test_settings_frames_refresh_last_seen(self) -> None:
        clock = Clock()
        listener, catalog, _ = self._timed(clock, known=[2])
        await listener.start()
        await listener.feed(_settings_frame(2))
        assert catalog.freshness("p001", clock.now) is Freshness.CURRENT
        assert catalog.cycle_s("p001") == 99.0  # no status frame: no interval

    async def test_a_forgotten_pack_stays_in_the_catalog(self) -> None:
        """DISC-03 / PLAN A9: FORGET_AFTER_S shrinks the transport set only."""
        clock = Clock()
        listener, catalog, _ = self._timed(clock, known=[1, 2])
        await listener.start()
        await listener.feed(_status(1) + _status(2))
        clock.now += FORGET_AFTER_S + 1
        await listener.feed(_status(2))
        await listener.check_stale()
        assert listener.packs == [2]  # forgotten by the transport set ...
        pack = catalog.pack_at(1)  # ... never by the catalog
        assert pack is not None
        assert (pack.pack_id, pack.expected, pack.archived) == ("p001", True, False)
        assert catalog.freshness(pack.pack_id, clock.now) is Freshness.NOT_SEEN
        await listener.feed(_status(1) + _status(1))
        assert catalog.pack_at(1) == pack  # heard again: the same identity

    async def test_availability_and_catalog_freshness_agree(self) -> None:
        """One freshness policy: offline exactly when the catalog says not current."""
        clock = Clock()
        listener, catalog, rec = self._timed(clock, known=[4])
        await listener.start()
        await listener.feed(_status(4))
        for step in (14.0, 1.0, 0.5):
            clock.now += step
            await listener.check_stale()
            current = catalog.freshness("p001", clock.now) is Freshness.CURRENT
            assert rec.last("BMS_4/availability") == ("online" if current else "offline")


class TestPump:
    async def test_reconnects_with_backoff_and_resets_the_framer(self) -> None:
        listener, rec = _listener(settings=_settings(bms_ids=[2]))
        await listener.start()
        rec.messages.clear()
        sleeps: list[float] = []
        attempts = 0

        def source() -> AsyncIterator[bytes]:
            nonlocal attempts
            attempts += 1
            return _source(attempts)

        async def _source(n: int) -> AsyncIterator[bytes]:
            if n == 1:
                raise ConnectionError("refused")
            if n == 2:
                raise TimeoutError("idle")
            if n == 3:
                yield _status(2)[:200]  # cut off mid-frame by the drop
                raise OSError("reset")
            if n == 4:
                yield _status(2)
                return  # source ends cleanly
            raise asyncio.CancelledError

        async def sleeper(s: float) -> None:
            sleeps.append(s)

        with pytest.raises(asyncio.CancelledError):
            await pump(listener, source, sleeper=sleeper)
        # 1 s, 2 s, then data arrived (reset to 1 s) and dropped, then again.
        assert sleeps == [INITIAL_BACKOFF_S, 2.0, INITIAL_BACKOFF_S, INITIAL_BACKOFF_S]
        # The half frame from attempt 3 never merged with attempt 4's frame.
        assert rec.count("BMS_2/Total_Voltage_V") == 1

    async def test_backoff_is_capped(self) -> None:
        listener, _ = _listener()
        sleeps: list[float] = []

        async def failing() -> AsyncIterator[bytes]:
            raise ConnectionError("down")
            yield b""  # pragma: no cover - makes this an async generator

        async def sleeper(s: float) -> None:
            sleeps.append(s)
            if len(sleeps) == 8:
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await pump(listener, failing, sleeper=sleeper)
        assert max(sleeps) == MAX_BACKOFF_S
