"""Statistics export and history import against the live writer, end to end.

The recorded bank (``tests/passive_replay.py``, STEADY) is replayed through the real
``PassiveListener`` → catalog → ``UsagePipeline`` → SQLite store, wired as ``app.run`` wires
them (``tests.integration.test_bbc_pipeline.Bridge``). Home Assistant is the scripted Recorder
of ``tests/fake_ha.py``, which enforces core's checks on what the add-on sends.

- The hourly statistics the export writes add up to exactly the store's lifetime counters.
- A history import, run while live monitoring goes on, writes only days before monitoring
  started, never touches live rows or counters, and adds to the same month row as the live
  writer: both orders of writing end in one month total.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.entity_ids import device_ent
from jkbms2mqtt.ha_statistics import export_statistics
from jkbms2mqtt.import_mqtt import IMPORT_REPORT_TOPIC, ImportState
from jkbms2mqtt.store import Store, StorePaths, StoreWriter
from tests.fake_ha import TOKEN, FakeRecorder
from tests.integration.test_bbc_pipeline import Bridge, _passive, _paths
from tests.passive_replay import STEADY, load_chunks

AMS = ZoneInfo("Europe/Amsterdam")
H = timedelta(hours=1)
PACK_SID = re.compile(r"^jkbms2mqtt:p00[1-6]_(charged|discharged)_(energy|capacity)$")
# Import window: two whole local days, weeks before the recording (2026-11-30).
DAY1 = datetime(2026, 11, 10, tzinfo=AMS)
DAY2 = DAY1 + timedelta(days=1)
STAT_KWH, STAT_AH = 0.5, 10.0          # per hour, discharged, from statistics (DAY1)
STATE_AMPS, STATE_VOLTS = 10.0, 52.0   # discharge recorded as states (DAY2), one row a minute


@pytest.fixture(scope="module")
def steady() -> list[tuple[float, bytes]]:
    return load_chunks(STEADY)


def counters(store: Store) -> dict[str, EnergyTotals]:
    return {pid: row.totals for pid, row in store.load_counters().items()}


def live_rows(paths: StorePaths) -> dict[str, list[tuple[Any, ...]]]:
    with sqlite3.connect(paths.live) as conn:
        return {
            "counters": conn.execute("SELECT * FROM counters ORDER BY pack_id").fetchall(),
            "minute_agg": conn.execute("SELECT * FROM minute_agg ORDER BY pack_id, minute_utc").fetchall(),
            "day_agg": conn.execute("SELECT * FROM day_agg WHERE source = 'live' ORDER BY 1, 2").fetchall(),
        }


async def test_exported_hourly_sums_equal_the_store_counters(
    tmp_path: Path, steady: list[tuple[float, bytes]]
) -> None:
    bridge = Bridge(_paths(tmp_path), _passive())
    await bridge.start(steady[0][0])
    await bridge.feed(steady)
    end = bridge.utc()
    await bridge.stop()

    writer = StoreWriter(Store.open(bridge.paths, now=end))
    try:
        stored = await writer.run(counters)
        fake = FakeRecorder()
        result = await export_statistics(writer, now=end + 2 * H, token=TOKEN, ws_factory=fake.factory())
        assert result.error is None
        pack_ids = sorted(stored)
        assert pack_ids == [f"p00{n}" for n in range(1, 7)]
        assert {sid for sid in fake.meta if not sid.startswith("jkbms2mqtt:bank_")} == {
            f"jkbms2mqtt:{pid}_{kind}" for pid in pack_ids
            for kind in ("charged_energy", "discharged_energy", "charged_capacity", "discharged_capacity")
        }
        assert all(PACK_SID.match(sid) for sid in fake.meta if "bank" not in sid)
        for pid, totals in stored.items():
            assert totals.discharged_kwh > 0
            for kind, value in (("charged_energy", totals.charged_kwh),
                                ("discharged_energy", totals.discharged_kwh),
                                ("charged_capacity", totals.charged_ah),
                                ("discharged_capacity", totals.discharged_ah)):
                sums = [s for _, s in fake.sums(f"jkbms2mqtt:{pid}_{kind}")]
                assert sums == sorted(sums)                      # cumulative, never drops
                assert sums[-1] == pytest.approx(value, abs=1e-5), (pid, kind)
        bank = fake.sums("jkbms2mqtt:bank_discharged_energy")[-1][1]
        assert bank == pytest.approx(sum(t.discharged_kwh for t in stored.values()), abs=1e-5)
        # Every hour is top-of-hour UTC and the last one is complete (settle time).
        hours = [h for h, _ in fake.sums("jkbms2mqtt:p001_discharged_energy")]
        assert all(h.minute == 0 and h.tzinfo is not None for h in hours)
        assert hours[-1] + H <= end + 2 * H
    finally:
        writer.close()


def history(fake: FakeRecorder, bms_name: str, pack_id: str) -> None:
    """DAY1 as hourly statistics of the add-on's own counters, DAY2 as recorded states."""
    hour, total = DAY1.astimezone(UTC), 0.0
    while hour < DAY2:
        total += 1
        fake.add_stat(f"jkbms2mqtt:{pack_id}_discharged_energy", hour, total * STAT_KWH)
        fake.add_stat(f"jkbms2mqtt:{pack_id}_discharged_capacity", hour, total * STAT_AH)
        fake.add_stat(f"jkbms2mqtt:{pack_id}_charged_energy", hour, 0.0)
        fake.add_stat(f"jkbms2mqtt:{pack_id}_charged_capacity", hour, 0.0)
        hour += H
    voltage, current, soc = (device_ent("sensor", bms_name, k)
                             for k in ("total_voltage", "total_current", "soc_percentage"))
    t, k = DAY2.astimezone(UTC), 0
    rows: dict[str, list[tuple[datetime, str]]] = {voltage: [], current: [], soc: []}
    while t <= (DAY2 + timedelta(days=1)).astimezone(UTC):
        # Recorder keeps a row per change: alternate the last digit so every minute is a row.
        rows[voltage].append((t, f"{STATE_VOLTS + (k % 2) * 0.001:.3f}"))
        rows[current].append((t, f"{-STATE_AMPS - (k % 2) * 0.001:.3f}"))
        if k % 60 == 0:
            rows[soc].append((t, str(80 - k // 60)))
        t += timedelta(minutes=1)
        k += 1
    for entity_id, entity_rows in rows.items():
        fake.add_history(entity_id, entity_rows)


async def test_import_while_live_never_touches_live_data_and_shares_the_month(
    tmp_path: Path, steady: list[tuple[float, bytes]]
) -> None:
    bridge = Bridge(_paths(tmp_path), _passive())
    await bridge.start(steady[0][0])
    half = len(steady) // 2
    await bridge.feed(steady[:half])
    pack = next(p for p in bridge.catalog.packs() if p.bus_address == 0)
    fake = FakeRecorder()
    history(fake, pack.bms_name, pack.pack_id)

    # The controller app.run wires, with the usage pipeline's time zone.
    imports = bridge.pipelines.imports
    assert imports is not None and imports.tz is AMS
    imports.token, imports.ws_factory, imports.clock = TOKEN, fake.factory(), bridge.utc
    await bridge.writer.run(lambda store: None)        # every live checkpoint so far is written
    before = live_rows(bridge.paths)
    await imports.handle(json.dumps({
        "action": "dry_run", "pack_id": pack.pack_id, "cycle_s": 60,
        "start": DAY1.isoformat(), "end": (DAY2 + timedelta(days=1)).isoformat(),
    }))
    assert imports.state is ImportState.DRY_RUN_READY, imports.report
    report = imports.report
    assert report["window"]["tz"] == "Europe/Amsterdam" and report["window"]["hours"] == 48
    assert report["source_resolution"]["hours_statistics"] == 24
    assert report["source_resolution"]["hours_states"] == 24
    assert report["excluded"]["hours_by_reason"] == {}
    assert report["pack"]["identity"] == ["user_asserted"]    # before the first binding
    assert live_rows(bridge.paths) == before                  # a dry run writes nothing

    await imports.handle('{"action": "confirm"}')
    assert imports.state is ImportState.DONE, imports.report
    assert imports.report["result"]["days_written"] == 2
    assert bridge.rec.json(IMPORT_REPORT_TOPIC)["state"] == "done"
    # Live data untouched, lifetime counters unchanged (the writer has run the import).
    await bridge.writer.run(lambda store: None)
    assert live_rows(bridge.paths) == before

    imported = await bridge.writer.run(lambda s: s.load_aggregates("day", pack.pack_id))
    by_day = {row.key: (row.totals, src) for row, src in imported}
    assert set(by_day) == {"2026-11-10", "2026-11-11", "2026-11-30"}
    day1, src1 = by_day["2026-11-10"]
    assert src1 == "import:1"
    assert day1.discharged_kwh == pytest.approx(24 * STAT_KWH)
    assert day1.discharged_ah == pytest.approx(24 * STAT_AH)
    day2, src2 = by_day["2026-11-11"]
    assert src2 == "import:1"
    assert day2.discharged_ah == pytest.approx(24 * STATE_AMPS, rel=0.01)

    # Live minutes go on into the same month after the import.
    await bridge.feed(steady[half:])
    await bridge.stop()
    writer = StoreWriter(Store.open(bridge.paths, now=bridge.utc()))
    try:
        days = await writer.run(lambda s: s.load_aggregates("day", pack.pack_id))
        months = await writer.run(lambda s: s.load_aggregates("month", pack.pack_id))
        stored = await writer.run(counters)
    finally:
        writer.close()
    totals = {row.key: (row.totals, src) for row, src in days}
    live_day, live_src = totals["2026-11-30"]
    assert live_src == "live"
    # The live day holds exactly the live integral: the import added nothing to it ...
    assert live_day.discharged_ah == pytest.approx(stored[pack.pack_id].discharged_ah)
    # ... and the one month row holds live + imported, written in either order.
    ((month, _),) = months
    assert month.key == "2026-11"
    assert month.totals.discharged_ah == pytest.approx(
        live_day.discharged_ah + day1.discharged_ah + day2.discharged_ah)
    assert month.totals.discharged_kwh == pytest.approx(
        live_day.discharged_kwh + day1.discharged_kwh + day2.discharged_kwh)
    # Lifetime counters stay the live integral (the recording is ~10 min at ~48 A).
    assert stored[pack.pack_id].discharged_ah < 24 * STAT_AH
