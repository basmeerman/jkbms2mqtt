"""Second review of Battery Bank Compact (wp/review2-fixes).

One group of tests per finding; each docstring names the finding. #1 is the clean-stop
availability (backend half; the frontend age backstop is in tests/frontend), #2 pack-id
reuse through retained counters, #4 the display order, #5 the usage tick without MQTT,
#6 the keep_running back-off.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt import app
from jkbms2mqtt.app import (
    Pipelines,
    adopt_learned_marks,
    keep_running,
    offline_messages,
    offline_on_exit,
    open_catalog,
    publish_offline,
    usage_loop,
)
from jkbms2mqtt.bank_mqtt import LiveTracker
from jkbms2mqtt.catalog import Catalog, CatalogState
from jkbms2mqtt.config import Settings
from jkbms2mqtt.highwater import HighWater, PackMark, pack_number
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, JkRealtime, decode_realtime
from jkbms2mqtt.store import Store
from jkbms2mqtt.usage import UsagePipeline
from jkbms2mqtt.usage_mqtt import UsagePublisher

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
UTCZ = ZoneInfo("UTC")


@dataclass
class Clock:
    t: float = 0.0

    def mono(self) -> float:
        return self.t

    def utc(self) -> datetime:
        return T0 + timedelta(seconds=self.t)


@dataclass
class Recorder:
    messages: list[tuple[str, str, int, bool]] = field(default_factory=list)
    fail: bool = False
    delay_s: float = 0.0

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail:
            raise ConnectionError("the session's client is closed")
        self.messages.append((topic, payload, qos, retain))


def _live(*, soc: int = 50, current: float = -10.0) -> JkRealtime:
    return dataclasses.replace(
        decode_realtime([0] * RT_BLOCK_WORDS), soc_percentage=soc, total_current_a=current,
        total_voltage_v=52.0, nominal_capacity_ah=100.0, cell_count=16,
    )


def _no_store() -> Store:
    raise OSError("no store")


async def _save_nothing(_: HighWater) -> None:
    return None


# -- 1: a clean stop marks the bridge and its packs offline ----------------------------------

OFFLINE = [
    ("BMS_0/availability", "offline", 1, True),
    ("BMS_2/availability", "offline", 1, True),
    ("jkbms2mqtt/availability", "offline", 1, True),
]


def test_1_offline_messages_every_pack_then_the_bridge() -> None:
    assert offline_messages(["BMS_0", "BMS_2", "BMS_0"]) == [(t, p) for t, p, _, _ in OFFLINE]
    assert offline_messages([]) == [("jkbms2mqtt/availability", "offline")]


async def test_1_clean_session_end_publishes_retained_offline() -> None:
    """Finding 1 (HIGH): a clean DISCONNECT discards the will, so the session itself marks
    every pack availability topic and the bridge offline, retained, before the client
    closes — in active polling (runners) and passive listening (listener) alike."""
    rec = Recorder()
    async with offline_on_exit(rec) as notice:
        notice.bms_names = lambda: ["BMS_0", "BMS_2"]
        assert rec.messages == []                       # nothing while the session runs
    assert rec.messages == OFFLINE


async def test_1_error_and_cancellation_still_publish_offline() -> None:
    rec = Recorder()
    with pytest.raises(RuntimeError, match="poll task"):
        async with offline_on_exit(rec) as notice:
            notice.bms_names = lambda: ["BMS_0", "BMS_2"]
            raise RuntimeError("poll task fell over")
    assert rec.messages == OFFLINE

    cancelled = Recorder()
    entered = asyncio.Event()

    async def session() -> None:
        async with offline_on_exit(cancelled) as notice:
            notice.bms_names = lambda: ["BMS_0", "BMS_2"]
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(session())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.messages == OFFLINE

    bridge_only = Recorder()
    async with offline_on_exit(bridge_only):
        pass                                             # ended before its packs were known
    assert bridge_only.messages == [OFFLINE[-1]]


async def test_1_offline_is_bounded_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    """A slow or dead broker can never hold up (or break) the shutdown."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    with caplog.at_level(logging.WARNING):
        assert await publish_offline(Recorder(delay_s=10.0), ["BMS_0"], timeout_s=0.05) is False
        assert await publish_offline(Recorder(fail=True), ["BMS_0"]) is False
    assert loop.time() - start < 1.0
    assert "within 0 s" in caplog.text and "ConnectionError" in caplog.text
    assert app.OFFLINE_PUBLISH_TIMEOUT_S <= 5.0


# -- 2: pack ids are not reused through retained counters ------------------------------------


def _probe() -> tuple[Clock, Catalog, HighWater, Pipelines]:
    """Reviewer probe probe_hw.py: the restored snapshot knew p001 and p002; the broker
    still holds the retained counters of p003, a pack created after the backup."""
    clock = Clock()
    catalog = Catalog(monotonic=clock.mono, utc=clock.utc)
    catalog.confirm(0)
    catalog.confirm(1)
    marks = HighWater(max_pack_number=2)
    usage = UsagePipeline(catalog, tz=UTCZ)
    usage.attach()
    pipelines = Pipelines(usage=usage, tracker=LiveTracker(catalog), high_water=marks)
    return clock, catalog, marks, pipelines


async def test_2_retained_counters_raise_the_pack_number() -> None:
    """Finding 2 (MEDIUM): learn() raises max_pack_number, the catalog allocates above it,
    and the old p003's 850 kWh never floors (nor is published for) a new pack."""
    clock, catalog, marks, pipelines = _probe()
    assert marks.learn("jkbms2mqtt/pack/p003/charged_energy", "850.000")
    assert marks.max_pack_number == 3                      # learn() raised the mark
    adopt_learned_marks(catalog, pipelines)
    assert "p003" not in marks.packs                       # unknown to the catalog: dropped
    new = catalog.confirm(5)                               # a different, new physical pack
    assert new is not None and new.pack_id == "p004"

    rec = Recorder()
    publisher = UsagePublisher(pipelines.usage, catalog, rec, "homeassistant",
                               high_water=marks, save_high_water=_save_nothing)
    for i in range(130):
        clock.t = 30.0 + i
        catalog.on_sample(5, clock.t, clock.utc(), _live())
        await publisher.flush()
    assert not [m for m in rec.messages if m[0].startswith("jkbms2mqtt/pack/p003/")]
    charged = [float(p) for t, p, _, _ in rec.messages if t == "jkbms2mqtt/pack/p004/charged_energy"]
    assert charged and max(charged) < 1.0                  # its own counter, never 850

    # Learned again in a later session (the retained state is still there): ignored for
    # flooring for good, the number stays reserved.
    assert marks.learn("jkbms2mqtt/pack/p003/discharged_energy", "900")
    assert "p003" not in marks.packs and marks.max_pack_number == 3


def test_2_marks_of_a_pack_created_after_they_were_learned_are_ignored() -> None:
    """Marks of a pack id that did not exist in the catalog when they were read never
    floor a pack the catalog creates later under that id."""
    marks = HighWater()
    assert marks.learn("jkbms2mqtt/pack/p001/charged_energy", "850")
    assert marks.forget_unknown(set()) == ["p001"]         # the catalog was empty
    assert marks.dirty and marks.max_pack_number == 1
    assert marks.learn("jkbms2mqtt/pack/p001/charged_energy", "850")
    assert marks.packs == {}
    # Not an allocated id (e.g. a hand-made topic): no number, but still a mark.
    assert marks.learn("jkbms2mqtt/pack/legacy/charged_energy", "5")
    assert marks.max_pack_number == 1 and "legacy" in marks.packs
    assert marks.forget_unknown({"legacy"}) == []
    assert marks.forget_unknown(set()) == ["legacy"] and marks.max_pack_number == 1
    assert [pack_number(p) for p in ("p007", "p1000", "x7", "p", "p07a")] == [7, 1000, None, None, None]


def test_2_catalog_raise_next_number() -> None:
    catalog = Catalog(monotonic=lambda: 0.0, min_next_pack_number=3)
    assert catalog.raise_next_number(2) is False
    assert catalog.raise_next_number(3) is False
    assert catalog.raise_next_number(8) is True
    assert catalog.state().next_pack_number == 8
    pack = catalog.confirm(1)
    assert pack is not None and pack.pack_id == "p008"


def test_2_open_catalog_reserves_numbers_of_unknown_file_marks(tmp_path: Path) -> None:
    """A marks file with counters of p005 (but max_pack_number 0, as written by the old
    learn()) is safe: p005 stays reserved and its marks are dropped before seeding."""
    marks = HighWater(path=tmp_path / "hw.json",
                      packs={"p005": PackMark(values={"charged_kwh": 850.0})})
    catalog, _ = open_catalog(Settings(), known=[1], open_store=_no_store, utc=lambda: T0,
                              high_water=marks)
    assert [p.pack_id for p in catalog.packs()] == ["p006"]
    assert marks.packs == {} and HighWater.load(tmp_path / "hw.json").max_pack_number == 6


def test_2_load_counts_pack_marks_and_survives_empty_or_corrupt_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    path = tmp_path / "hw.json"
    path.write_text('{"max_pack_number": 2, "packs": {"p009": {"values": {"charged_kwh": 1}}}}')
    assert HighWater.load(path).max_pack_number == 9
    for text in ("", '{"max_pack_number": 4, "pa', "null", "[]"):
        path.write_text(text)
        with caplog.at_level(logging.WARNING):
            loaded = HighWater.load(path)
        assert loaded == HighWater(path=path), repr(text)
    assert caplog.text.count("starting without marks") == 4


def test_2_save_fsyncs_the_file_and_the_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash right after the save cannot leave an empty or truncated file behind."""
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    path = tmp_path / "sub" / "hw.json"
    marks = HighWater(path=path)
    marks.observe_pack_number(4)
    assert marks.save() is True
    assert len(synced) == 2                                # the file, then its directory
    assert HighWater.load(path).max_pack_number == 4
    assert not list(path.parent.glob(".*.tmp"))


# -- 4: one ordering rule for seeded and new packs -------------------------------------------


def test_4_seeded_and_later_packs_sort_by_bus_address(tmp_path: Path) -> None:
    """Finding 4: seeded packs and packs added later use the same rule — bus address,
    master first — so a pack added later sorts by its address, not at the end."""
    catalog, _ = open_catalog(Settings(), known=[5, 3], open_store=_no_store, utc=lambda: T0)
    assert [(p.pack_id, p.sort_key) for p in catalog.packs()] == [("p001", 3), ("p002", 5)]
    later = catalog.confirm(2)
    assert later is not None and (later.pack_id, later.sort_key) == ("p003", 2)
    assert [p.bus_address for p in catalog.packs()] == [2, 3, 5]
    # A restored catalog (existing packs) gets the same rule for a new pack.
    restored = Catalog(CatalogState(packs=catalog.state().packs, bindings=catalog.state().bindings,
                                    next_pack_number=4, seeded=True), monotonic=lambda: 0.0)
    master = restored.confirm(0)
    assert master is not None and master.sort_key == 0
    assert [p.bus_address for p in restored.packs()] == [0, 2, 3, 5]


# -- 5: the usage tick runs without MQTT -----------------------------------------------------


async def test_5_usage_loop_settles_a_segment_without_a_session() -> None:
    """Finding 5: no UsagePublisher (the broker is down), yet a coalesced configuration
    change settles: usage_loop drives UsagePipeline.tick process-wide."""
    clock = Clock()
    catalog = Catalog(monotonic=clock.mono, utc=clock.utc)
    catalog.confirm(0)
    usage = UsagePipeline(catalog, tz=UTCZ, segment_coalesce_s=30.0)
    usage.attach()
    clock.t = 100.0
    catalog.confirm(2)                                     # opens a coalesced change
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)
        clock.t += s
        if len(usage.segments()) == 2 or len(sleeps) > 100:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await usage_loop(usage, sleep=sleep)
    assert len(usage.segments()) == 2 and set(sleeps) == {app.USAGE_TICK_S}
    assert 30 <= len(sleeps) <= 32                         # settled once the change is 30 s old


# -- 6: keep_running's back-off resets after a healthy run -----------------------------------


async def test_6_keep_running_resets_the_back_off_after_a_healthy_run() -> None:
    clock = Clock()
    durations = iter([1.0, 1.0, 1.0, 700.0, 1.0])
    sleeps: list[float] = []

    async def body() -> None:
        try:
            clock.t += next(durations)
        except StopIteration:
            raise asyncio.CancelledError from None
        raise RuntimeError("boom")

    async def sleep(s: float) -> None:
        sleeps.append(s)

    with pytest.raises(asyncio.CancelledError):
        await keep_running("demo", body, sleep=sleep, initial_s=5.0, max_s=300.0,
                           monotonic=clock.mono)
    # 5, 10, 20 for quick failures; a 700 s healthy run starts over at 5, then 10.
    assert sleeps == [5.0, 10.0, 20.0, 5.0, 10.0]
    assert app.TASK_HEALTHY_S == 600.0


async def test_6_a_healthy_run_that_returns_also_resets() -> None:
    clock = Clock()
    runs: list[float] = [1.0, 1.0, 900.0]
    sleeps: list[float] = []

    async def body() -> None:
        if not runs:
            raise asyncio.CancelledError
        clock.t += runs.pop(0)

    async def sleep(s: float) -> None:
        sleeps.append(s)

    with pytest.raises(asyncio.CancelledError):
        await keep_running("demo", body, sleep=sleep, initial_s=1.0, max_s=8.0,
                           monotonic=clock.mono)
    assert sleeps == [1.0, 2.0, 1.0]
