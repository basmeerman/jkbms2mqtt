"""Review fixes of the Battery Bank Compact backend (wp/be-review-fixes).

One test (or a few) per finding; each docstring names the finding and the spec / contract
clause it pins. 1–8 are the review findings, A–D the end-to-end findings, "imported" the
history-import estimate rule.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt import app
from jkbms2mqtt.app import (
    keep_running,
    open_catalog,
    session_outputs,
    start_pipelines,
    store_loop,
)
from jkbms2mqtt.capacity import SOC_DC_ESTIMATE_V1, RunResult, current_estimate
from jkbms2mqtt.catalog import (
    Binding,
    Catalog,
    CatalogEvent,
    CatalogState,
    Freshness,
    PackRecord,
)
from jkbms2mqtt.config import Settings, Topology
from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.entities import WRITABLE_ENTITIES
from jkbms2mqtt.ha_statistics import collect, hourly_totals
from jkbms2mqtt.highwater import HighWater
from jkbms2mqtt.import_mqtt import ImportController, ImportState
from jkbms2mqtt.mqtt import discovery_for_control, discovery_for_writable, state_messages_from_settings
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, JkRealtime, decode_realtime
from jkbms2mqtt.store import CounterRow, Store, StorePaths, StoreWriter
from jkbms2mqtt.usage import RestoredUsage, StoredRun, UsagePipeline, run_row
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

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        if self.fail:
            raise ConnectionError("the session's client is closed")
        self.messages.append((topic, payload, qos, retain))

    def values(self, topic: str) -> list[str]:
        return [p for t, p, _, _ in self.messages if t == topic]


def _live(*, soc: int = 60, current: float = -10.0) -> JkRealtime:
    return dataclasses.replace(
        decode_realtime([0] * RT_BLOCK_WORDS), soc_percentage=soc, total_current_a=current,
        total_voltage_v=52.0, nominal_capacity_ah=314.0, cell_count=16,
    )


def _paths(tmp: Path) -> StorePaths:
    return StorePaths(live=tmp / "bbc.sqlite3", data_snapshot=tmp / "s.sqlite3",
                      config_snapshot=tmp / "c.sqlite3")


def _counter(pack_id: str, kwh: float, ah: float = 0.0) -> CounterRow:
    return CounterRow(pack_id, T0 - timedelta(days=30),
                      EnergyTotals(charged_kwh=kwh, discharged_kwh=kwh, charged_ah=ah, discharged_ah=ah),
                      T0 - timedelta(days=1))


async def _save_nothing(_: HighWater) -> None:
    return None


# -- 1: lifetime counters keyed by pack identity ------------------------------------------------


async def test_1_migrate_never_moves_a_meter_between_packs() -> None:
    """Finding 1 (spec §8, C8): migrate keeps a pack's own counter topic and unique id; the
    pack heard meanwhile at the new address keeps its own — no 2 → 1200 kWh jump on one
    entity, no mix of two identities (reviewer script migrate_pub.py)."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(3)
    cat.confirm(7)
    restored = RestoredUsage(counters={"p001": _counter("p001", 1200.0), "p002": _counter("p002", 2.0)})
    usage = UsagePipeline(cat, tz=UTCZ, restored=restored)
    rec = Recorder()
    pub = UsagePublisher(usage, cat, rec, "ha", save_high_water=_save_nothing)
    await pub.flush()
    cat.archive("p002")
    cat.migrate("p001", 7)
    clock.t = 60.0
    await pub.flush()
    assert rec.values("jkbms2mqtt/pack/p001/charged_energy") == ["1200.000"]
    assert rec.values("jkbms2mqtt/pack/p002/charged_energy") == ["2.000"]
    configs = {t: json.loads(p) for t, p, _, _ in rec.messages if t.endswith("/config") and p}
    p001 = configs["ha/sensor/jkbms2mqtt_p001_charged_energy/config"]
    assert p001["unique_id"] == "jkbms2mqtt_p001_charged_energy"
    assert p001["default_entity_id"] == "sensor.jkbms2mqtt_p001_charged_energy"
    assert p001["state_topic"] == "jkbms2mqtt/pack/p001/charged_energy"
    assert p001["device"]["identifiers"] == ["jkbms2mqtt_pack_p001"]
    assert p001["device"]["via_device"] == "jkbms2mqtt_bridge"
    assert not any(t.startswith("BMS_") and p for t, p, _, _ in rec.messages)
    # Closed and open bindings alike: their address-keyed copies are cleared once.
    for name in ("BMS_3", "BMS_7"):
        assert (f"ha/sensor/{name}_device_charged_energy/config", "", 1, True) in rec.messages


async def test_1_rename_reannounces_with_the_same_entity_id() -> None:
    """Finding 1: the device follows the display name; the entity id does not."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(0)
    rec = Recorder()
    pub = UsagePublisher(UsagePipeline(cat, tz=UTCZ), cat, rec, "ha", save_high_water=_save_nothing)
    await pub.flush()
    cat.rename("p001", "Rack top")
    await pub.flush()
    configs = [json.loads(p) for t, p, _, _ in rec.messages
               if t == "ha/sensor/jkbms2mqtt_p001_capacity_estimate/config"]
    assert [c["device"]["name"] for c in configs] == ["BMS 0", "Rack top"]
    assert {c["default_entity_id"] for c in configs} == {"sensor.jkbms2mqtt_p001_capacity_estimate"}


# -- 2: total_increasing never goes backwards -----------------------------------------------


def test_2_high_water_file_round_trip(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Finding 2 (PLAN §8): marks survive in a file outside the database, written atomically."""
    path = tmp_path / "cfg" / "bbc_highwater.json"
    assert HighWater.load(path) == HighWater(path=path)
    assert HighWater.load(None).path is None
    marks = HighWater(path=path)
    assert marks.save() is False                              # nothing to write
    marks.observe_pack("p001", {"charged_kwh": 5.0}, checkpoint_utc=T0, monitoring_start_utc=T0)
    marks.observe_pack("p001", {"charged_kwh": 4.0}, checkpoint_utc=T0 + timedelta(hours=1))
    marks.observe_pack("p001", {}, monitoring_start_utc=T0 + timedelta(days=1))  # first start kept
    marks.observe_bank({"charged_kwh": 30.0})
    marks.observe_bank({"charged_kwh": 29.0})
    marks.observe_pack_number(7)
    marks.observe_pack_number(3)
    assert marks.save() is True and not marks.dirty
    assert not list(path.parent.glob(".*.tmp"))
    loaded = HighWater.load(path)
    assert loaded.packs["p001"].values == {"charged_kwh": 5.0}
    assert loaded.packs["p001"].checkpoint_utc == T0
    assert loaded.packs["p001"].monitoring_start_utc == T0
    assert loaded.packs["p001"].totals() == EnergyTotals(charged_kwh=5.0)
    assert (loaded.bank, loaded.max_pack_number) == ({"charged_kwh": 30.0}, 7)
    path.write_text("{not json")
    with caplog.at_level(logging.WARNING):
        assert HighWater.load(path) == HighWater(path=path)
    assert "cannot read" in caplog.text
    blocked = HighWater(path=tmp_path / "file" / "x.json", dirty=True)
    (tmp_path / "file").write_text("a file, not a directory")
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        assert blocked.save() is False and blocked.dirty
        assert blocked.save() is False
    assert caplog.text.count("cannot write") == 1             # warned once, retried quietly


def test_2_marks_learned_from_retained_states() -> None:
    """Finding 2: the broker's retained counter states are marks too."""
    marks = HighWater()
    assert marks.learn("jkbms2mqtt/pack/p001/charged_energy", "1200.125")
    assert marks.learn("jkbms2mqtt/pack/p001/discharged_capacity", "50.25")
    assert marks.learn("jkbms2mqtt/bank/bank_discharged_energy", "99.5")
    assert not marks.learn("jkbms2mqtt/pack/p001/usage_24h", "1.0")
    assert not marks.learn("jkbms2mqtt/pack//charged_energy", "1.0")
    assert not marks.learn("jkbms2mqtt/bank/bank_usage_24h", "1.0")
    assert not marks.learn("jkbms2mqtt/bank/bank_charged_capacity", "1.0")
    assert not marks.learn("BMS_1/charged_energy", "1.0")
    assert not marks.learn("jkbms2mqtt/pack/p001/charged_energy", "None")
    assert marks.packs["p001"].values == {"charged_kwh": 1200.125, "discharged_ah": 50.25}
    assert marks.bank == {"discharged_kwh": 99.5}


async def test_2_restore_from_an_older_snapshot_never_goes_backwards(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 2: restored 2 kWh, already published 1200 kWh → publish 1200, store the raise
    with a ``restore_shortfall`` gap, and continue counting from there."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    store = Store.open(_paths(tmp_path), now=T0)
    marks = HighWater()
    cat.confirm(2)
    store.save_catalog(cat.state())
    marks.observe_pack("p001", {"charged_kwh": 1200.0, "discharged_kwh": 1100.0,
                                "charged_ah": 0.004, "discharged_ah": 21000.0},
                       checkpoint_utc=T0 - timedelta(hours=1), monitoring_start_utc=T0 - timedelta(days=99))
    cat.confirm(2)
    marks.observe_pack("p002", {"charged_kwh": 3.0})          # no counters in the restored db
    marks.observe_pack("p009", {"charged_kwh": 3.0})          # unknown to the restored catalog
    marks.observe_bank({"charged_kwh": 5000.0, "discharged_kwh": 0.0})
    restored = RestoredUsage(counters={"p001": _counter("p001", 2.0)})
    usage = UsagePipeline(cat, tz=UTCZ, restored=restored, submit=lambda job: job(store))
    with caplog.at_level(logging.WARNING):
        usage.apply_high_water(marks)
    assert "below what was already published" in caplog.text
    totals = usage.counters("p001")
    assert totals is not None
    assert (totals.charged_kwh, totals.discharged_kwh, totals.discharged_ah) == (1200.0, 1100.0, 21000.0)
    assert totals.charged_ah == 0.0                           # within tolerance: no raise
    assert usage.checkpoint_utc("p001") == T0 - timedelta(hours=1)
    assert usage.counters("p009") is None and usage.checkpoint_utc("nope") is None
    p002 = usage.counters("p002")
    assert p002 is not None and p002.charged_kwh == 3.0 and usage.checkpoint_utc("p002") == T0
    assert usage.bank_persisted.charged_kwh == 5000.0
    gaps = [g for g in store.gaps() if g[3] == "restore_shortfall"]
    assert [g[0] for g in gaps] == ["p001", "p002"]
    assert store.load_counters()["p001"].totals.charged_kwh == 1200.0
    assert json.loads(store.get_meta("usage_bank_counters") or "{}")["charged_kwh"] == 5000.0
    # Applying the same marks again changes nothing.
    usage.apply_high_water(marks)
    assert len([g for g in store.gaps() if g[3] == "restore_shortfall"]) == 2
    store.close()


async def test_2_published_counters_never_below_a_mark() -> None:
    """Finding 2: a rounded mark read back from the broker is a floor for the payload."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    usage = UsagePipeline(cat, tz=UTCZ, restored=RestoredUsage(counters={"p001": _counter("p001", 10.0)}))
    marks = HighWater()
    marks.learn("jkbms2mqtt/pack/p001/charged_energy", "10.0004")    # rounding, not a shortfall
    marks.learn("jkbms2mqtt/bank/bank_charged_energy", "7.0")
    usage.apply_high_water(marks)
    saved: list[HighWater] = []

    async def save(m: HighWater) -> None:
        saved.append(m)
        m.dirty = False

    rec = Recorder()
    pub = UsagePublisher(usage, cat, rec, "ha", high_water=marks, save_high_water=save)
    await pub.flush()
    assert rec.values("jkbms2mqtt/pack/p001/charged_energy") == ["10.000"]
    assert marks.packs["p001"].values["charged_kwh"] == 10.0004
    assert marks.packs["p001"].values["discharged_kwh"] == 10.0
    assert rec.values("jkbms2mqtt/bank/bank_charged_energy") == ["7.000"]
    assert saved == [marks]
    clock.t = 60.0
    await pub.flush()                                         # nothing grew: nothing written
    assert saved == [marks]


async def test_2_unreadable_usage_publishes_no_counters(tmp_path: Path) -> None:
    """Finding 2: stored usage that cannot be read → no lifetime counter at all, never 0."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    store = Store.open(_paths(tmp_path), now=T0)
    store.conn.execute("DROP TABLE runs")
    writer = StoreWriter(store)
    marks = HighWater()
    marks.observe_pack("p001", {"charged_kwh": 9.0})
    pipelines = await start_pipelines(Settings(), cat, writer, tz=UTCZ, now=T0, high_water=marks)
    assert pipelines.usage.counters_known is False and pipelines.high_water is marks
    cat.on_sample(1, 5.0, T0, _live())
    clock.t = 70.0
    cat.on_sample(1, 70.0, clock.utc(), _live())
    assert pipelines.usage.counters("p001") is None and pipelines.usage.bank_counters() is None
    rec = Recorder()
    outputs = session_outputs(Settings(), cat, pipelines, rec)
    await outputs.flush()
    counters = [t for t, payload, *_ in rec.messages
                if t.endswith(("charged_energy", "charged_capacity")) and payload]
    assert counters == []
    assert rec.values("jkbms2mqtt/pack/p001/usage_24h")      # the rolling window still goes out
    pipelines.close()
    writer.close()


# -- 3: background tasks survive errors ---------------------------------------------------------


class _FlakyWriter:
    def __init__(self, fail_on: set[int]) -> None:
        self.calls = 0
        self.fail_on = fail_on

    async def run(self, fn: Callable[[Any], object]) -> object:
        self.calls += 1
        if self.calls in self.fail_on:
            raise sqlite3.OperationalError("database or disk is full")
        return None


async def test_3_store_loop_survives_a_failing_store(caplog: pytest.LogCaptureFixture) -> None:
    """Finding 3: one failing save no longer ends every later save (reviewer storeloop.py)."""
    writer = _FlakyWriter({2, 3})
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)
        if len(sleeps) > 8:
            raise asyncio.CancelledError

    with caplog.at_level(logging.ERROR), pytest.raises(asyncio.CancelledError):
        await store_loop(Catalog(monotonic=lambda: 0.0), writer, sleep=sleep)  # type: ignore[arg-type]
    assert "periodic save failed" in caplog.text
    assert writer.calls >= 5                              # it kept saving after the errors
    assert sleeps[:5] == [app.CATALOG_SAVE_S, app.TASK_INITIAL_BACKOFF_S, app.CATALOG_SAVE_S,
                          2 * app.TASK_INITIAL_BACKOFF_S, app.CATALOG_SAVE_S]
    assert sleeps[5:7] == [app.CATALOG_SAVE_S, app.CATALOG_SAVE_S]   # back-off reset


async def test_3_store_loop_takes_the_daily_snapshot(tmp_path: Path) -> None:
    writer = StoreWriter(Store.open(_paths(tmp_path), now=T0))

    async def sleep(_: float) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await store_loop(Catalog(monotonic=lambda: 0.0), writer, sleep=sleep, utc=lambda: T0)
    assert (tmp_path / "c.sqlite3").is_file()
    writer.close()


async def test_3_keep_running_restarts_a_failed_task(caplog: pytest.LogCaptureFixture) -> None:
    """Finding 3: the statistics export and the dashboard task are restarted, backing off."""
    runs: list[int] = []
    sleeps: list[float] = []

    async def body() -> None:
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("boom")
        if len(runs) == 3:
            raise asyncio.CancelledError

    async def sleep(s: float) -> None:
        sleeps.append(s)

    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await keep_running("demo", body, sleep=sleep, initial_s=1.0, max_s=1.5)
    assert len(runs) == 3 and sleeps == [1.0, 1.5]
    assert "demo: unexpected error" in caplog.text and "demo: ended unexpectedly" in caplog.text


async def test_3_import_report_survives_a_closed_session(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 3: publishing through a closed session's client is logged; the report is kept
    and goes out with the next session's announcement."""
    writer = StoreWriter(Store.open(_paths(tmp_path), now=T0))
    dead = Recorder(fail=True)
    imports = ImportController(catalog=Catalog(monotonic=lambda: 0.0), writer=writer, publish=dead, tz=UTCZ)
    with caplog.at_level(logging.WARNING):
        await imports.submit('{"action": "cancel"}')
    assert "report not published" in caplog.text
    assert (imports.state, imports.report) == (ImportState.IDLE, {"message": "cancelled"})
    live = Recorder()
    imports.publish = live
    await imports.publish_report()
    assert json.loads(live.messages[-1][1]) == {"state": "idle", "message": "cancelled"}

    async def broken(_: str) -> None:
        raise RuntimeError("bug")

    imports.handle = broken  # type: ignore[method-assign]
    task = imports.submit("{}")
    with caplog.at_level(logging.ERROR), contextlib.suppress(RuntimeError):
        await task
    await asyncio.sleep(0)
    assert "import: command failed: RuntimeError: bug" in caplog.text and not imports._tasks
    cancelled = imports.submit("{}")
    cancelled.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await cancelled
    await asyncio.sleep(0)
    assert not imports._tasks
    writer.close()


# -- 4: bms_name follows the prefix -------------------------------------------------------------


def test_4_prefix_change_rebinds_with_the_same_pack_id() -> None:
    """Finding 4: a binding made under ``BMS`` becomes ``JK_3`` at start; pack_id kept,
    the old binding closed (history)."""
    record = PackRecord(pack_id="p001", name="BMS 3", created_utc=T0, sort_key=3)
    old = Binding(1, "p001", 3, "BMS_3", T0, None, "seeded")
    state = CatalogState(packs=(record,), bindings=(old,), next_pack_number=2, seeded=True)
    cat = Catalog(state, bms_name_prefix="JK", monotonic=lambda: 0.0,
                  utc=lambda: T0 + timedelta(days=1))
    pack = cat.pack_at(3)
    assert pack is not None and (pack.pack_id, pack.bms_name) == ("p001", "JK_3")
    closed, opened = cat.bindings()
    assert (closed.bms_name, closed.valid_to_utc) == ("BMS_3", T0 + timedelta(days=1))
    assert (opened.bms_name, opened.reason, opened.valid_to_utc) == ("JK_3", "prefix", None)
    same = Catalog(cat.state(), bms_name_prefix="JK", monotonic=lambda: 0.0)
    assert len(same.bindings()) == 2


def test_4_open_catalog_persists_the_new_name(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    store = Store.open(paths, now=T0)
    cat = Catalog(monotonic=lambda: 0.0, utc=lambda: T0)
    cat.seed([2])
    store.save_catalog(cat.state())
    store.close()
    _, writer = open_catalog(Settings(bms_name_prefix="JK"), known=[],
                                   open_store=lambda: Store.open(paths, now=T0), utc=lambda: T0)
    assert writer is not None
    writer.close()
    reloaded = Store.open(paths, now=T0).load_catalog()
    assert [b.bms_name for b in reloaded.bindings if b.valid_to_utc is None] == ["JK_2"]
    assert [p.pack_id for p in reloaded.packs] == ["p001"]


# -- 5: T between consecutive good reads only -------------------------------------------------


def test_5_failed_reads_do_not_inflate_t() -> None:
    """Finding 5 (C1 "Freshness / cycle time T"): with every other read failing the interval
    between good reads is 2·poll, but T stays the poll interval, and so do stale and 3·T."""
    clock = Clock()
    cat = Catalog(source="active", seed_cycle_s=5.0, monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    for _ in range(6):
        cat.on_sample(1, clock.t, clock.utc(), _live())
        clock.t += 5.0
        cat.on_sample(1, clock.t, clock.utc(), _live())
        clock.t += 5.0
        cat.read_failed(1)
        clock.t += 5.0
    assert cat.cycle_s("p001") == 5.0
    assert cat.gap_limit_s("p001") == 15.0
    cat.read_failed(9)                                    # unbound: nothing to do


async def test_5_runner_reports_a_failed_read() -> None:
    from jkbms2mqtt.bms_runner import BmsRunner

    class Failing:
        async def read_holding_registers(self, **_: Any) -> Any:
            raise TimeoutError("no answer")

    calls: list[int] = []
    cat = Catalog(source="active", monotonic=lambda: 0.0)
    cat.read_failed = calls.append  # type: ignore[method-assign]
    runner = BmsRunner(client=Failing(), settings=Settings(), slave_addr=4, bms_name="BMS_4",  # type: ignore[arg-type]
                       publish=Recorder(), catalog=cat)
    await runner._poll_once()
    assert calls == [4]


# -- 6: the open minute of a silent pack reaches the minute rows (and the export) ------------


def test_6_a_pack_going_silent_writes_its_open_minute(tmp_path: Path) -> None:
    """Finding 6 (C8 hourly statistics): the partial minute is written when the pack stops
    being current, so the hourly export of that hour includes it."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    store = Store.open(_paths(tmp_path), now=T0)
    store.save_catalog(cat.state())
    usage = UsagePipeline(cat, tz=UTCZ, submit=lambda job: job(store))
    usage.attach()
    for t in range(5, 50, 5):                               # 12:00:05 … 12:00:45, one minute
        clock.t = float(t)
        cat.on_sample(1, clock.t, clock.utc(), _live())
    cat.tick(clock.t)
    assert store.load_minutes(T0) == []                     # still current: minute open
    clock.t += 20.0                                         # silent > stale_after (15 s)
    cat.tick(clock.t)
    assert cat.freshness("p001", clock.t) is Freshness.STALE
    hourly = hourly_totals(collect(store, T0).minutes)
    counters = store.load_counters()["p001"].totals
    assert hourly["p001"][T0].discharged_ah == pytest.approx(counters.discharged_ah)
    assert counters.discharged_ah == pytest.approx(10.0 * 40 / 3600)
    cat.tick(clock.t + 1)                                    # nothing pending: no second row
    assert len(store.load_minutes(T0)) == 1
    usage.flush_not_current()                               # a pack never sampled is skipped
    store.close()


# -- 7: packs dropped from an explicit bms_ids --------------------------------------------------


async def test_7_explicit_bms_ids_drop_other_packs_from_the_bank(tmp_path: Path) -> None:
    """Finding 7: active polling with bms_ids 1,2: the remembered pack at 3 is not expected
    (not archived, history kept) and its usage sensors are not announced again."""
    settings = Settings(bms_ids=[1, 2])
    catalog, writer = open_catalog(settings, known=[1, 2, 3], open_store=lambda: Store.open(
        _paths(tmp_path), now=T0), utc=lambda: T0)
    assert writer is not None
    by_address = {p.bus_address: p for p in catalog.packs()}
    assert [by_address[a].expected for a in (1, 2, 3)] == [True, True, False]
    assert by_address[3].archived is False
    rec = Recorder()
    pub = UsagePublisher(UsagePipeline(catalog, tz=UTCZ), catalog, rec, "ha", save_high_water=_save_nothing)
    await pub.flush()
    assert not any("p003" in t for t, *_ in rec.messages)
    # Archive / unarchive / migrate follow the configured addresses.
    p3 = by_address[3].pack_id
    catalog.archive(p3)
    catalog.unarchive(p3)
    assert catalog.pack(p3).expected is False
    catalog.archive(by_address[2].pack_id)
    catalog.migrate(p3, 2)
    assert catalog.pack(p3).expected is True
    catalog.restrict_expected([1])
    assert catalog.pack(p3).expected is False
    catalog.restrict_expected([1])                           # no change, no event
    writer.close()


def test_7_auto_keeps_every_pack_expected(tmp_path: Path) -> None:
    for settings in (Settings(), Settings(topology=Topology.PASSIVE_LISTENING)):
        catalog, _ = open_catalog(settings, known=[1, 3], open_store=_no_store, utc=lambda: T0)
        assert all(p.expected for p in catalog.packs())


def test_7_passive_explicit_bms_ids_drop_other_packs(tmp_path: Path) -> None:
    """3.2: passive listening with an explicit bms_ids restricts the expected packs too (it
    ignores the other addresses anyway), so a configured-out pack leaves the bank totals and
    the Battery Bank dashboard; the catalog keeps it, not archived."""
    settings = Settings(topology=Topology.PASSIVE_LISTENING, bms_ids=[0, 1])
    catalog, _ = open_catalog(settings, known=[0, 1, 3], open_store=_no_store, utc=lambda: T0)
    by_address = {p.bus_address: p for p in catalog.packs()}
    assert [(by_address[a].expected, by_address[a].archived) for a in (0, 1, 3)] == [
        (True, False), (True, False), (False, False)]


def _no_store() -> Store:
    raise OSError("no store")


# -- 8: pack ids are never reused after a restore -------------------------------------------


def test_8_pack_numbers_above_the_high_water_mark(tmp_path: Path) -> None:
    """Finding 8: a restored (older) database knew p001 only; p002…p007 were allocated since.
    The next pack is p008, and every allocation is recorded outside the database."""
    path = tmp_path / "bbc_highwater.json"
    marks = HighWater(path=path, max_pack_number=7)
    catalog, _ = open_catalog(Settings(), known=[1], open_store=_no_store, utc=lambda: T0,
                              high_water=marks)
    assert [p.pack_id for p in catalog.packs()] == ["p008"]
    assert HighWater.load(path).max_pack_number == 8
    pack = catalog.confirm(2)
    assert pack is not None and pack.pack_id == "p009"
    assert HighWater.load(path).max_pack_number == 9
    catalog._notify(CatalogEvent.FRESHNESS)                 # not an allocation: no write
    assert Catalog(monotonic=lambda: 0.0, min_next_pack_number=3).confirm(0) is not None


# -- A: installation order on a fresh install ---------------------------------------------------


def test_a_fresh_install_orders_packs_by_address() -> None:
    """E2E finding A (spec §2): frames of 5, 6, 0 arriving in that order still give
    p001 = address 0; the display order is the bus address, master first."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc, discovery_window_s=10.0)
    events: list[CatalogEvent] = []
    cat.subscribe(events.append)
    for address in (5, 6, 0, 5):
        assert cat.confirm(address) is None
        cat.on_sample(address, clock.t, clock.utc(), _live())    # ignored while deferred
        clock.t += 1.0
    assert cat.packs() == () and not cat.tick(clock.t)
    clock.t = 10.0
    cat.seen(5, clock.t, clock.utc())                            # the window closes on traffic
    assert [(p.pack_id, p.bus_address, p.sort_key) for p in cat.packs()] == [
        ("p001", 0, 0), ("p002", 5, 5), ("p003", 6, 6)]
    assert events.count(CatalogEvent.STRUCTURE) == 1
    late = cat.confirm(2)                                        # after the window: at once
    assert late is not None and (late.pack_id, late.sort_key) == ("p004", 2)
    assert [p.bus_address for p in cat.packs()] == [0, 2, 5, 6]


def test_a_window_only_on_a_fresh_install_and_closes_on_tick() -> None:
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, discovery_window_s=10.0)
    assert cat.confirm(3, defer=False) is not None               # known before any traffic
    assert cat.confirm(1) is not None                            # not fresh: no window
    fresh = Catalog(monotonic=clock.mono, discovery_window_s=10.0)
    assert fresh.confirm(4) is None
    clock.t = 10.0
    assert fresh.tick(clock.t) is True
    assert [p.pack_id for p in fresh.packs()] == ["p001"]
    passive = Catalog.for_settings(Settings(topology=Topology.PASSIVE_LISTENING), monotonic=clock.mono)
    assert passive.confirm(0) is None
    assert Catalog.for_settings(Settings(), monotonic=clock.mono).confirm(0) is not None


# -- B: one segment for a burst of configuration changes --------------------------------------


def test_b_configuration_changes_are_coalesced() -> None:
    """E2E finding B (CAP-13): packs found seconds apart open one segment, started at the
    first change; close() settles a pending change."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(0)
    usage = UsagePipeline(cat, tz=UTCZ, segment_coalesce_s=30.0)
    usage.attach()
    assert len(usage.segments()) == 1
    clock.t = 100.0
    cat.on_sample(0, clock.t, clock.utc(), _live())             # nominal learned
    for address in (2, 3, 4):
        clock.t += 5.0
        cat.confirm(address)
    usage.tick()
    assert len(usage.segments()) == 1                            # not settled yet
    clock.t += 30.0
    usage.tick()
    usage.tick()
    _, second = usage.segments()
    assert second.start_utc == T0 + timedelta(seconds=100) and len(second.members) == 4
    clock.t += 5.0
    cat.archive("p002")
    usage.close()
    assert len(usage.segments()) == 3


# -- C: integer settings without decimals -------------------------------------------------------


def test_c_integer_settings_have_no_decimals() -> None:
    """E2E finding C: whole-unit settings (s, µs, cell count) are "3", not "3.000"; the
    BMS's milli / deci scales keep 3 / 1 decimals."""
    by_name = {w.register.name: w for w in WRITABLE_ENTITIES}
    values = {by_name[n].register: v for n, v in (
        ("cell_count", 16.0), ("charge_overcurrent_protection_delay", 3.0),
        ("short_circuit_protection_delay_us", 1500.0), ("cell_voltage_overvoltage_protection", 3.65),
        ("charge_overtemperature_protection", 45.0), ("charging_switch", True))}
    states = dict(state_messages_from_settings(register_values=values, packed_values={}, bms_name="BMS_1"))
    topic = {n: f"BMS_1/{by_name[n].topic_suffix}" for n in by_name}
    assert states[topic["cell_count"]] == "16"
    assert states[topic["charge_overcurrent_protection_delay"]] == "3"
    assert states[topic["short_circuit_protection_delay_us"]] == "1500"
    assert states[topic["cell_voltage_overvoltage_protection"]] == "3.650"
    assert states[topic["charge_overtemperature_protection"]] == "45.0"
    assert states[topic["charging_switch"]] == "ON"
    delay = by_name["charge_overcurrent_protection_delay"]
    sensor = discovery_for_writable(delay, "BMS_1", discovery_prefix="ha")
    control = discovery_for_control(delay, "BMS_1", discovery_prefix="ha")
    assert sensor.payload is not None and sensor.payload["suggested_display_precision"] == 0
    assert control.payload is not None and control.payload["suggested_display_precision"] == 0
    assert control.payload["step"] == 1


# -- D: the 24 h window says when it starts -----------------------------------------------------


def test_d_usage_window_starts_at_monitoring_start() -> None:
    """E2E finding D (spec §5 "Data coverage", §10): coverage is over the monitored part of
    the window, and ``window_start_utc`` says where that part starts."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    usage = UsagePipeline(cat, tz=UTCZ)
    usage.attach()
    clock.t = 600.0
    cat.on_sample(1, clock.t, clock.utc(), _live())
    for _ in range(180):
        clock.t += 5.0
        cat.on_sample(1, clock.t, clock.utc(), _live())
    now = clock.utc()
    pack = usage.usage_24h("p001", now).attributes()
    bank = usage.bank_usage_24h(now).attributes()
    assert pack["window_start_utc"] == bank["window_start_utc"] == "2026-12-01T12:10:00Z"
    assert pack["window_end_utc"] == "2026-12-01T12:25:00Z"
    assert pack["coverage"] == 1.0
    later = now + timedelta(days=2)
    assert usage.usage_24h("p001", later).attributes()["window_start_utc"] == "2026-12-02T12:25:00Z"
    cat.archive("p001")
    assert usage.bank_usage_24h(now).window_start_utc == T0 + timedelta(minutes=25) - timedelta(hours=24)


# -- imported runs ------------------------------------------------------------------------------


def _run(end: datetime, kwh: float, profile: str = SOC_DC_ESTIMATE_V1.profile_id) -> RunResult:
    return RunResult(
        profile_id=profile, accepted=True, reason=None, start_utc=end - timedelta(hours=5),
        end_utc=end, confirmed_utc=end + timedelta(hours=1), soc_start_pct=95, soc_end_pct=15,
        discharged_kwh=12.6, charged_kwh=0.0, net_discharged_kwh=12.6, discharged_ah=250.0,
        charged_ah=0.0, est_full_kwh=kwh, nominal_kwh=16.077, temp_min_c=None, temp_max_c=None,
        current_mean_a=45.0, current_max_a=45.0, coverage=1.0,
    )


def test_imported_runs_count_with_the_current_profile() -> None:
    """Spec §5 / §10 step 7: imported runs (no segment) count in the median of the latest
    three of the current profile while the comparable period reaches back to monitoring
    start; another profile's never; after a nominal change neither do they."""
    clock = Clock()
    cat = Catalog(monotonic=clock.mono, utc=clock.utc)
    cat.confirm(1)
    usage = UsagePipeline(cat, tz=UTCZ)
    usage.attach()
    clock.t = 10.0
    cat.on_sample(1, clock.t, clock.utc(), _live())
    rows = [dataclasses.replace(run_row(_run(T0 - timedelta(days=d), kwh), pack_id="p001",
                                        segment_id=None, import_id=1), run_id=d)
            for d, kwh in ((20, 15.0), (10, 15.5))]
    rows.append(dataclasses.replace(run_row(_run(T0 - timedelta(days=5), 9.0, "other_v9"),
                                            pack_id="p001", segment_id=None, import_id=1), run_id=99))
    usage.add_runs(rows)
    assert all(r.imported for r in usage.runs("p001"))
    estimate = usage.pack_estimate("p001")
    assert (estimate.estimate_kwh, estimate.status_label) == (15.25, "Provisional · 2/3")
    live = _run(T0 + timedelta(days=1), 16.0)
    usage._packs["p001"].runs.append(StoredRun(None, "p001", 1, live))
    assert usage.pack_estimate("p001").estimate_kwh == 15.5
    # A new nominal: the comparable period starts again; imported runs no longer count.
    clock.t = 99_000.0
    cat.on_sample(1, clock.t, clock.utc(), dataclasses.replace(_live(), nominal_capacity_ah=280.0))
    assert usage.pack_estimate("p001").estimate_kwh is None
    assert current_estimate([], nominal_kwh=None, preceding=[_run(T0, 14.0)]).estimate_kwh == 14.0


def test_imported_runs_restored_from_the_store() -> None:
    row = run_row(_run(T0, 15.0), pack_id="p001", segment_id=None, import_id=3)
    live = run_row(_run(T0, 15.0), pack_id="p001", segment_id=1)
    cat = Catalog(monotonic=lambda: 0.0)
    usage = UsagePipeline(cat, tz=UTCZ, restored=RestoredUsage(runs=(row, live)))
    assert [r.imported for r in usage.runs("p001")] == [True, False]
