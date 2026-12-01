"""Optional Recorder history import: dry run, confirm, provenance, idempotency (CAP-15, CAP-14)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt import history_import as hi
from jkbms2mqtt.catalog import Binding, Catalog, CatalogState, PackRecord
from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.ha_statistics import pack_statistic_id
from jkbms2mqtt.ha_ws import session
from jkbms2mqtt.history_import import (
    EntityMap,
    ImportRequestError,
    StoreContext,
    analyse,
    apply_plan,
    build_samples,
    identity_of,
    load_context,
    local_window,
    parse_request,
    statistics_hour,
)
from jkbms2mqtt.store import AggRow, CounterRow, Store, StorePaths, UsageBatch
from jkbms2mqtt.usage import _minute_key, run_result_from_json, run_row
from tests.fake_ha import TOKEN, FakeRecorder

TZ = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DAY = date(2026, 11, 10)
DAY_START = datetime(2026, 11, 10, tzinfo=TZ).astimezone(UTC)
H = timedelta(hours=1)
SEEDED = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
NOMINAL_AH = 314.0
ENT = EntityMap("sensor.bms_0_total_voltage", "sensor.bms_0_total_current", "sensor.bms_0_state_of_charge")


def make_catalog(bindings: tuple[Binding, ...] | None = None, *, nominal: bool = True) -> Catalog:
    record = PackRecord("p001", "BMS 0", SEEDED, 1, cell_count=16 if nominal else None,
                        nominal_capacity_ah=NOMINAL_AH if nominal else None)
    default = (Binding(1, "p001", 0, "BMS_0", SEEDED, None, "seeded"),)
    state = CatalogState((record,), bindings or default, 2, True)
    return Catalog(state, monotonic=lambda: 0.0, utc=lambda: NOW)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store.open(StorePaths(tmp_path / "bbc.sqlite3", tmp_path / "s1", tmp_path / "s2"), now=NOW)
    s.save_catalog(make_catalog().state())
    yield s
    s.close()


def request(catalog: Catalog | None = None, **kw: Any) -> hi.ImportRequest:
    command = {"pack_id": "p001", "start": DAY_START.isoformat(), "end": (DAY_START + 24 * H).isoformat()}
    return parse_request(command | kw, catalog or make_catalog())


def discharge_states(start: datetime, *, step_s: float = 5.0, amps: float = 100.0,
                     soc_end: int = 10, recharge_to: int = 14) -> hi.StateRows:
    """A natural deep discharge as Recorder stores it: one row per state change."""
    v: list[tuple[datetime, str]] = []
    i: list[tuple[datetime, str]] = [(start, f"{-amps:.3f}")]
    soc: list[tuple[datetime, str]] = [(start, "100")]
    ah, k, level = 0.0, 0, 100
    t = start
    current = -amps
    while True:
        v.append((t, f"{50.0 + level * 0.03 + (k % 2) * 0.001:.3f}"))
        k += 1
        t += timedelta(seconds=step_s)
        ah += current * step_s / 3600
        new = round(100 + ah / NOMINAL_AH * 100)
        if new != level:
            level = new
            soc.append((t, str(level)))
        if current < 0 and level <= soc_end:
            current = amps
            i.append((t, f"{amps:.3f}"))
        if current > 0 and level >= recharge_to:
            break
    return {ENT.voltage: v, ENT.current: i, ENT.soc: soc}


def run_analyse(states: hi.StateRows, stats: hi.StatChanges | None = None, *,
                context: StoreContext | None = None, catalog: Catalog | None = None,
                req: hi.ImportRequest | None = None) -> hi.ImportPlan:
    cat = catalog or make_catalog()
    nominal = cat.nominal("p001")
    return analyse(
        req or request(cat), states=states, statistics=stats or {},
        context=context or StoreContext(None, {}, ()), bindings=cat.bindings(),
        nominal_ah=None if nominal is None else nominal.capacity_ah,
        nominal_kwh=None if nominal is None else nominal.energy_kwh,
        tz=TZ, now=NOW, pack_name="BMS 0",
    )


def stat_changes(hours: list[datetime], kwh: float = 1.0, ah: float = 20.0) -> hi.StatChanges:
    ids = hi.default_statistics("p001")
    return {
        ids.charged_kwh: dict.fromkeys(hours, kwh),
        ids.discharged_kwh: dict.fromkeys(hours, kwh / 2),
        ids.charged_ah: dict.fromkeys(hours, ah),
        ids.discharged_ah: dict.fromkeys(hours, ah / 2),
    }


def rows(store: Store, table: str) -> list[tuple[Any, ...]]:
    return list(store.conn.execute(f"SELECT * FROM {table}"))

# -- request ----------------------------------------------------------------------------------


def test_request_defaults_from_current_binding() -> None:
    req = request()
    assert req.entities == ENT
    assert req.statistics.charged_kwh == "jkbms2mqtt:p001_charged_energy"
    assert req.statistics.discharged_ah == pack_statistic_id("p001", "discharged_capacity")
    assert req.bus_address == 0
    assert req.cycle_s == pytest.approx(4.84)
    assert req.to_json()["entities"]["soc"] == ENT.soc


def test_request_overrides() -> None:
    req = request(entities={"soc": "sensor.other_soc"}, statistics={"charged_kwh": "sensor.x"}, cycle_s=10)
    assert req.entities.soc == "sensor.other_soc"
    assert req.entities.voltage == ENT.voltage
    assert req.statistics.charged_kwh == "sensor.x"
    assert req.cycle_s == 10.0


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ({"pack_id": None}, "'pack_id' is required"),
        ({"pack_id": "p404"}, "unknown pack_id"),
        ({"start": 5}, "ISO 8601 timestamp"),
        ({"start": "yesterday"}, "is not an ISO 8601"),
        ({"start": "2026-11-10T00:00:00"}, "needs a UTC offset"),
        ({"end": "2026-11-01T00:00:00+00:00"}, "before 'end'"),
        ({"start": "2000-01-01T00:00:00+00:00"}, "at most 10 years"),
        ({"cycle_s": 0}, "cycle_s"),
        ({"cycle_s": True}, "cycle_s"),
        ({"cycle_s": "5"}, "cycle_s"),
        ({"entities": ["x"]}, "object of strings"),
        ({"entities": {"voltage": 1}}, "object of strings"),
        ({"entities": {"power": "sensor.p"}}, "unknown 'entities' keys"),
    ],
)
def test_request_errors(command: dict[str, Any], message: str) -> None:
    with pytest.raises(ImportRequestError, match=message):
        request(**command)


def test_local_window_whole_local_days() -> None:
    start = DAY_START + timedelta(minutes=1)
    w0, w1 = local_window(start, DAY_START + 50 * H, TZ, NOW)
    assert w0 == DAY_START + 24 * H
    assert w1 == DAY_START + 48 * H
    # Never past the start of today; an empty window stays empty.
    w0, w1 = local_window(NOW - timedelta(hours=3), NOW + 48 * H, TZ, NOW)
    assert w0 == w1


def test_identity_rules() -> None:
    """DISC-04: history behind an address belongs to a pack only while it was bound there."""
    b = (
        Binding(1, "p009", 0, "BMS_0", DAY_START, DAY_START + 2 * H, "seeded"),
        Binding(2, "p001", 0, "BMS_0", DAY_START + 2 * H, DAY_START + 4 * H, "replacement"),
        Binding(3, "p002", 0, "BMS_0", DAY_START + 6 * H, None, "migrate"),
        Binding(4, "p001", 3, "BMS_3", DAY_START + 4 * H, None, "migrate"),
    )
    assert identity_of(DAY_START - H, "p001", 0, b) == ("user_asserted", None)
    assert identity_of(DAY_START + H, "p001", 0, b) == (None, hi.OTHER_PACK_BOUND)
    assert identity_of(DAY_START + 2 * H, "p001", 0, b) == ("binding", None)
    assert identity_of(DAY_START + 4 * H, "p001", 0, b) == (None, hi.NOT_BOUND_TO_PACK)
    assert identity_of(DAY_START + 7 * H, "p001", 0, b) == (None, hi.OTHER_PACK_BOUND)
    assert identity_of(DAY_START, "p001", 7, b) == ("user_asserted", None)


def test_build_samples_forward_fill_and_breaks() -> None:
    t = DAY_START
    states = {
        ENT.voltage: [(t - H, "52.0"), (t + timedelta(seconds=5), "52.1"), (t + timedelta(seconds=10), "nan"),
                      (t + timedelta(seconds=15), "52.2"), (t + 24 * H, "53")],
        ENT.current: [(t - H, "-10"), (t + timedelta(seconds=15), "unavailable"),
                      (t + timedelta(seconds=20), "-11")],
        ENT.soc: [(t + timedelta(seconds=20), "55.4")],
    }
    out = build_samples(states, ENT, t, t + 24 * H)
    kinds = [(s is not None, when - t) for s, when in out]
    assert kinds == [(True, timedelta(seconds=5)), (False, timedelta(seconds=10)),
                     (False, timedelta(seconds=15)), (True, timedelta(seconds=20))]
    first, last = out[0][0], out[-1][0]
    assert first is not None and first.current_a == -10.0 and first.soc_pct is None
    assert last is not None and last.soc_pct == 55 and last.source_seq == 2


def test_statistics_hour_rules() -> None:
    ids = hi.default_statistics("p001")
    stats = stat_changes([DAY_START])
    assert statistics_hour(stats, ids, DAY_START) == EnergyTotals(20.0, 10.0, 1.0, 0.5)
    assert statistics_hour(stats, ids, DAY_START + H) is None
    stats[ids.charged_ah][DAY_START] = -5.0
    assert statistics_hour(stats, ids, DAY_START) == "counter_decrease"
    stats[ids.charged_ah][DAY_START] = -1e-9
    result = statistics_hour(stats, ids, DAY_START)
    assert isinstance(result, EnergyTotals) and result.charged_ah == 0.0


def test_parsers_ignore_malformed() -> None:
    assert hi.parse_history(None) == {}
    assert hi.parse_history({"a": "x", "b": [1, {"s": "1"}, {"lu": "x", "s": "1"}]}) == {}
    assert hi.parse_statistics([]) == {}
    parsed = hi.parse_statistics({"a:b": "x", "c:d": [1, {"start": "x"}, {"start": 0, "change": None}]})
    assert parsed == {"c:d": {datetime(1970, 1, 1, tzinfo=UTC): None}}


# -- dry run ----------------------------------------------------------------------------------


def test_dry_run_fine_grained_states_yield_usage_and_a_run() -> None:
    """CAP-15 / CAP-03: dense states pass the live rules and yield one accepted run."""
    start = DAY_START + 8 * H
    plan = run_analyse(discharge_states(start))
    report = plan.report
    assert report["runs"]["accepted"] == 1
    assert report["runs"]["rejected"] == 0
    run = plan.runs[0]
    assert run.soc_start_pct == 100 and run.soc_end_pct <= 11
    assert run.est_full_kwh is not None and 14 < run.est_full_kwh < 18
    assert report["coverage"]["fine_grained"] is True
    assert report["coverage"]["median_sample_spacing_s"] == pytest.approx(5.0)
    assert report["source_resolution"]["hours_states"] >= 3
    assert report["usage"]["discharged_ah"] == pytest.approx(0.9 * NOMINAL_AH, rel=0.01)
    assert report["pack"]["identity"] == ["user_asserted"]
    assert report["days_to_write"] == 1
    assert report["excluded"]["hours_by_reason"][hi.NO_SOURCE_DATA] == 24 - report["source_resolution"]["hours_states"]
    assert {i["source"] for i in report["intervals"]} == {None, "states"}
    json.dumps(report)  # JSON-serialisable
    assert report["fingerprint"] == plan.fingerprint


def test_hourly_statistics_feed_usage_only() -> None:
    """CAP-15: hourly counters give usage, never capacity runs."""
    hours = [DAY_START + k * H for k in range(24)]
    plan = run_analyse({}, stat_changes(hours))
    assert plan.report["runs"] == {
        "basis": "states only (hourly statistics never yield capacity runs)",
        "accepted": 0, "rejected": 0, "items": [], "truncated": False}
    assert plan.report["usage"]["charged_kwh"] == pytest.approx(24.0)
    assert plan.report["usage"]["covered_s"] == 0.0    # coverage not claimed
    assert plan.report["source_resolution"]["hours_statistics"] == 24
    assert plan.days[0].sources == ("statistics",)


def test_statistics_preferred_and_unusable_reported() -> None:
    start = DAY_START + 8 * H
    hours = [start, start + H]
    stats = stat_changes(hours)
    stats[hi.default_statistics("p001").charged_ah][start + H] = -3.0
    plan = run_analyse(discharge_states(start), stats)
    by_hour = {hp.start: hp.source for hp in plan.hours}
    assert by_hour[start] == "statistics"
    assert by_hour[start + H] == "states"
    assert plan.report["source_resolution"]["statistics_unusable_hours"] == {"counter_decrease": 1}


def test_coarse_states_never_produce_capacity() -> None:
    """Samples a minute apart (> 3·T) are gaps: no usage, no run, no extrapolation."""
    plan = run_analyse(discharge_states(DAY_START + 8 * H, step_s=60.0))
    assert plan.report["coverage"]["fine_grained"] is False
    assert plan.runs == []
    assert plan.report["runs"]["basis"] == "none: states too coarse for capacity (usage only)"
    assert plan.report["usage"]["discharged_kwh"] == 0.0
    assert plan.days == []
    # A larger declared cycle makes the same data fine-grained enough.
    req = request(cycle_s=30)
    assert run_analyse(discharge_states(DAY_START + 8 * H, step_s=60.0), req=req).report["runs"]["accepted"] == 1


def test_unknown_nominal_rejects_runs() -> None:
    plan = run_analyse(discharge_states(DAY_START + 8 * H), catalog=make_catalog(nominal=False))
    assert plan.report["runs"]["accepted"] == 0
    assert plan.report["runs"]["rejected"] == 1
    assert plan.report["runs"]["items"][0]["reason"] == "nominal_unknown"


def test_live_overlap_and_existing_rows_are_excluded() -> None:
    """Live wins: the live start day and later, and days with live rows, are reported, not imported."""
    hours = [DAY_START + k * H for k in range(72)]
    ctx = StoreContext(
        live_start_utc=DAY_START + 50 * H,
        days={"2026-11-10": "import:3"},
        runs=(),
    )
    req = request(end=(DAY_START + 72 * H).isoformat())
    plan = run_analyse({}, stat_changes(hours), context=ctx, req=req)
    reasons = plan.report["excluded"]["hours_by_reason"]
    assert reasons == {hi.ALREADY_IMPORTED: 24, hi.LIVE_DATA: 24}
    assert [d.day for d in plan.days] == [date(2026, 11, 11)]
    assert plan.report["overlap"]["live_start_utc"] == "2026-11-12T01:00:00Z"
    ctx = StoreContext(None, {"2026-11-11": "live"}, ())
    plan = run_analyse({}, stat_changes(hours), context=ctx, req=req)
    assert plan.report["excluded"]["hours_by_reason"] == {hi.LIVE_DATA: 24}


def test_other_pack_binding_is_excluded() -> None:
    cat = make_catalog((
        Binding(1, "p009", 0, "BMS_0", DAY_START - 48 * H, DAY_START + 12 * H, "seeded"),
        Binding(2, "p001", 0, "BMS_0", DAY_START + 12 * H, None, "replacement"),
    ))
    plan = run_analyse({}, stat_changes([DAY_START + k * H for k in range(24)]), catalog=cat)
    assert plan.report["excluded"]["hours_by_reason"] == {hi.OTHER_PACK_BOUND: 12}
    assert plan.report["pack"]["identity"] == ["binding"]


def test_excluded_hour_inside_states_is_a_break() -> None:
    """Samples in an hour of another pack never bridge: the run is cut, energy there not counted."""
    start = DAY_START + 8 * H
    cat = make_catalog((
        Binding(1, "p009", 0, "BMS_0", DAY_START + 9 * H, DAY_START + 10 * H, "seeded"),
        Binding(2, "p001", 0, "BMS_0", DAY_START + 10 * H, None, "replacement"),
    ))
    plan = run_analyse(discharge_states(start), catalog=cat)
    by_hour = {hp.start: hp for hp in plan.hours}
    assert by_hour[DAY_START + 9 * H].excluded == hi.OTHER_PACK_BOUND
    assert by_hour[DAY_START + 9 * H].totals == EnergyTotals()
    assert plan.report["runs"]["accepted"] == 0
    assert plan.report["runs"]["items"][0]["reason"] == "source_switch"


def test_existing_run_over_the_same_span_wins() -> None:
    start = DAY_START + 8 * H
    ctx = StoreContext(None, {}, ((start, start + H),))
    plan = run_analyse(discharge_states(start), context=ctx)
    assert plan.runs == []
    assert plan.report["overlap"]["existing_runs_skipped"] == 1


def test_report_truncation() -> None:
    hours = [DAY_START + k * H for k in range(0, 24 * 30, 2)]   # alternating hours: many intervals
    req = request(end=(DAY_START + 24 * 30 * H).isoformat())
    plan = run_analyse({}, stat_changes(hours), req=req)
    assert plan.report["intervals_truncated"] is True
    assert len(plan.report["intervals"]) == hi.MAX_REPORT_INTERVALS


# -- confirm ----------------------------------------------------------------------------------


def test_confirm_writes_provenance_and_is_idempotent(store: Store) -> None:
    """CAP-15 / CAP-14: one transaction, provenance in imports, a re-run adds nothing."""
    plan = run_analyse(discharge_states(DAY_START + 8 * H))
    result = apply_plan(store, plan, now=NOW)
    assert result.import_id == 1 and result.days_written == 1 and result.runs_written == 1
    (imp,) = rows(store, "imports")
    assert imp[1:7] == (hi.SOURCE, "2026-12-01T12:00:00+00:00", "p001", "2026-11-09T23:00:00+00:00",
                        "2026-11-10T23:00:00+00:00", "completed")
    details = json.loads(imp[7])
    assert details["fingerprint"] == plan.fingerprint
    assert details["profile"] == "soc_dc_estimate_v1"
    assert details["request"]["entities"]["voltage"] == ENT.voltage
    assert "2026-11-10" in details["days"]
    (day,) = rows(store, "day_agg")
    assert day[0:3] == ("p001", "2026-11-10", "Europe/Amsterdam")
    assert day[8] == "import:1"
    (month,) = rows(store, "month_agg")
    assert month[1] == "2026-11"                     # store.month_key, as the live writer keys it
    # The run is stored exactly as a live one (usage.run_row) and loads back into the pipeline.
    (stored,) = store.load_runs()
    assert stored.accepted and stored.import_id == 1 and stored.run_id == 1
    (planned,) = plan.runs
    assert stored.charge_ah == planned.charged_ah and stored.energy_kwh == planned.net_discharged_kwh
    assert run_result_from_json(json.loads(stored.details)) == planned
    assert result.runs == (stored,)

    # Re-running the same import: the dry run excludes the day, confirm writes nothing.
    again = run_analyse(discharge_states(DAY_START + 8 * H), context=load_context(store, "p001", TZ))
    assert again.report["excluded"]["hours_by_reason"] == {hi.ALREADY_IMPORTED: 24}
    assert again.runs == []
    assert apply_plan(store, again, now=NOW) == hi.ApplyResult(None, 0, (), 0)
    # Confirming the stale first plan again adds nothing either.
    assert apply_plan(store, plan, now=NOW) == hi.ApplyResult(None, 0, ("2026-11-10",), 0)
    assert len(rows(store, "imports")) == 1
    assert len(rows(store, "runs")) == 1


def test_confirm_month_rows_are_additive(store: Store) -> None:
    store.add_aggregates("month", TZ.key, [AggRow("p001", "2026-11", EnergyTotals(charged_kwh=5.0))])
    plan = run_analyse({}, stat_changes([DAY_START + k * H for k in range(24)]))
    apply_plan(store, plan, now=NOW)
    (month,) = rows(store, "month_agg")
    assert month[5] == pytest.approx(29.0)
    assert month[8] == "live"


def test_confirm_skips_days_that_gained_live_data(store: Store) -> None:
    req = request(end=(DAY_START + 48 * H).isoformat())
    plan = run_analyse({}, stat_changes([DAY_START + k * H for k in range(48)]), req=req)
    store.add_aggregates("day", TZ.key, [AggRow("p001", "2026-11-11", EnergyTotals())])
    result = apply_plan(store, plan, now=NOW)
    assert result.days_written == 1
    assert result.days_skipped == ("2026-11-11",)
    assert {r[1]: r[8] for r in rows(store, "day_agg")} == {"2026-11-10": "import:1", "2026-11-11": "live"}


def test_confirm_failure_midway_leaves_nothing(store: Store) -> None:
    """Transactional: a failure after the day rows rolls everything back."""
    plan = run_analyse(discharge_states(DAY_START + 8 * H))
    plan.runs = [replace(plan.runs[0], profile_id=None)]  # type: ignore[arg-type]  # NOT NULL violation
    with pytest.raises(Exception, match="NOT NULL"):
        apply_plan(store, plan, now=NOW)
    for table in ("imports", "day_agg", "month_agg", "runs"):
        assert rows(store, table) == []
    store.conn.execute("SELECT 1")  # the connection is usable again (no open transaction)
    assert apply_plan(store, replace(plan, runs=[]), now=NOW).days_written == 1


def test_load_context(store: Store) -> None:
    # Everything through the writers' own store accessors, in their formats.
    store.save_usage(UsageBatch(
        tz=TZ.key,
        counters=(CounterRow("p001", SEEDED, EnergyTotals(), SEEDED),),
        minutes=(AggRow("p001", _minute_key(SEEDED - H), EnergyTotals()),),
        days=(AggRow("p001", "2026-11-19", EnergyTotals()),),
    ))
    store.add_aggregates("day", TZ.key, [AggRow("p001", "2026-11-01", EnergyTotals())], source="import:1")
    (run,) = run_analyse(discharge_states(DAY_START + 8 * H)).runs
    store.insert_run(run_row(run, pack_id="p001", segment_id=None))
    ctx = load_context(store, "p001", TZ)
    assert ctx.live_start_utc == datetime(2026, 11, 19, tzinfo=TZ).astimezone(UTC)
    assert ctx.days == {"2026-11-19": "live", "2026-11-01": "import:1"}
    assert ctx.runs == ((run.start_utc, run.end_utc),)
    assert load_context(store, "p404", TZ) == StoreContext(None, {}, ())


# -- fetching against the fake Recorder ----------------------------------------------------------


async def test_dry_run_fetches_states_per_day_and_hourly_statistics() -> None:
    fake = FakeRecorder()
    start = DAY_START + 8 * H
    for entity_id, entity_rows in discharge_states(start).items():
        fake.add_history(entity_id, entity_rows)
    fake.add_history(ENT.voltage, [(DAY_START - H, "51.0"), (DAY_START + 24 * H, "51.5")])
    ids = hi.default_statistics("p001")
    for sid in ids.ids():
        fake.add_stat(sid, DAY_START + 30 * H - 2 * H, 1.0)
        fake.add_stat(sid, DAY_START + 30 * H - H, 3.0)
    cat = make_catalog()
    req = request(cat, end=(DAY_START + 48 * H).isoformat())
    async with session(TOKEN, fake.factory()) as ws:
        plan = await hi.dry_run(ws, req, context=StoreContext(None, {}, ()), catalog=cat, tz=TZ, now=NOW)
    history_calls = fake.calls("history/history_during_period")
    assert [c["include_start_time_state"] for c in history_calls] == [True, False]
    assert history_calls[1]["start_time"] == (DAY_START + 24 * H - timedelta(seconds=1)).isoformat()
    assert history_calls[0]["significant_changes_only"] is False
    (stat_call,) = fake.calls("recorder/statistics_during_period")
    assert stat_call["period"] == "hour" and stat_call["types"] == ["change"]
    assert plan.report["runs"]["accepted"] == 1
    assert plan.report["source_resolution"]["hours_statistics"] == 2
    by_hour = {hp.start: hp for hp in plan.hours}
    assert by_hour[DAY_START + 29 * H].totals.charged_kwh == pytest.approx(2.0)


async def test_dry_run_empty_window_fetches_nothing() -> None:
    fake = FakeRecorder()
    cat = make_catalog()
    req = parse_request({"pack_id": "p001", "start": (NOW - H).isoformat(), "end": (NOW + H).isoformat()}, cat)
    async with session(TOKEN, fake.factory()) as ws:
        plan = await hi.dry_run(ws, req, context=StoreContext(None, {}, ()), catalog=cat, tz=TZ, now=NOW)
    assert fake.calls("history/history_during_period") == []
    assert plan.report["window"]["hours"] == 0
    assert plan.days == []


def test_summary() -> None:
    assert hi.summary(hi.ApplyResult(3, 2, ("2026-11-11",), 1)) == {
        "import_id": 3, "days_written": 2, "days_skipped": ["2026-11-11"], "runs_written": 1}
