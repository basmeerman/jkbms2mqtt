"""Unit tests for usage.py: the live usage / capacity pipeline (contract C7, C8).

The end-to-end replay is in ``tests/integration/test_bbc_pipeline.py``; these tests pin the
rules one at a time with a fake clock, one pack and a real store run synchronously.
"""

from __future__ import annotations

import dataclasses
import io
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.capacity import (
    SOC_DC_ESTIMATE_V1,
    RejectReason,
    RunDetector,
    RunResult,
    profile_for,
)
from jkbms2mqtt.catalog import Catalog, CatalogEvent
from jkbms2mqtt.energy import EnergyTotals, Integrator, Sample
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, JkRealtime, decode_realtime
from jkbms2mqtt.store import AggRow, CounterRow, Store, StorePaths
from jkbms2mqtt.usage import (
    MAX_ATTRIBUTES_BYTES,
    PACK_STATE_PREFIX,
    RestoredUsage,
    StoredRun,
    UsagePipeline,
    bounded,
    detector_state_from_json,
    dumps,
    resolve_time_zone,
    run_result_from_json,
    run_row,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
AMS = ZoneInfo("Europe/Amsterdam")


def _live(*, soc: int = 60, current: float = -10.0, ah: float = 314.0) -> JkRealtime:
    return dataclasses.replace(
        decode_realtime([0] * RT_BLOCK_WORDS), soc_percentage=soc, total_current_a=current,
        total_voltage_v=52.0, nominal_capacity_ah=ah, cell_count=16,
    )


@dataclass
class Rig:
    """One catalog, one pipeline, a store run synchronously; the clock in seconds after T0."""

    tmp: Path
    addresses: tuple[int, ...] = (1,)
    restored: RestoredUsage | None = None
    profile_id_settings: tuple[int, int, int] = (95, 15, 80)
    with_store: bool = True
    t: float = 0.0
    catalog: Catalog = field(init=False)
    pipeline: UsagePipeline = field(init=False)
    store: Store | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.catalog = Catalog(source="passive", monotonic=lambda: self.t, utc=self.utc)
        self.catalog.seed(self.addresses)
        submit: Callable[[Callable[[Store], object]], object] | None = None
        if self.with_store:
            self.store = Store.open(StorePaths(live=self.tmp / "bbc.sqlite3",
                                               data_snapshot=self.tmp / "s.sqlite3",
                                               config_snapshot=self.tmp / "c.sqlite3"), now=T0)
            self.store.save_catalog(self.catalog.state())
            store = self.store
            submit = lambda job: job(store)  # noqa: E731
        self.pipeline = UsagePipeline(
            self.catalog, profile=profile_for(*self.profile_id_settings), tz=AMS,
            restored=self.restored, submit=submit,
        )
        self.pipeline.attach()

    def utc(self) -> datetime:
        return T0 + timedelta(seconds=self.t)

    def sample(self, address: int = 1, *, dt: float = 5.0, **kw: Any) -> None:
        self.t += dt
        self.catalog.on_sample(address, self.t, self.utc(), _live(**kw))

    def pack_id(self, address: int = 1) -> str:
        pack = self.catalog.pack_at(address)
        assert pack is not None
        return pack.pack_id

    def rows(self, sql: str) -> list[tuple[Any, ...]]:
        assert self.store is not None
        return list(self.store.conn.execute(sql))


# -- time zone ----------------------------------------------------------------------------------


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_time_zone_from_home_assistant() -> None:
    seen: list[Any] = []

    def opener(request: Any) -> _Response:
        seen.append(request)
        return _Response(json.dumps({"time_zone": "Europe/Amsterdam"}).encode())

    assert resolve_time_zone("tok", {"TZ": "UTC"}, opener) == AMS
    assert seen[0].full_url == "http://supervisor/core/api/config"
    assert seen[0].headers["Authorization"] == "Bearer tok"


def test_time_zone_falls_back_to_tz(caplog: pytest.LogCaptureFixture) -> None:
    def opener(_request: Any) -> _Response:
        raise OSError("no supervisor")

    assert resolve_time_zone("tok", {"TZ": "Europe/Amsterdam"}, opener) == AMS
    assert "cannot read Home Assistant's time zone" in caplog.text


def test_unknown_time_zone_falls_back_to_utc(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    opener = lambda _r: _Response(b'{"time_zone": "Mars/Olympus"}')  # noqa: E731
    assert resolve_time_zone("tok", {"TZ": "Not/AZone"}, opener) == ZoneInfo("UTC")
    assert "unknown" in caplog.text
    assert resolve_time_zone(None, {}) == ZoneInfo("UTC")


# -- codecs -------------------------------------------------------------------------------------


def test_detector_state_and_run_round_trip() -> None:
    det = RunDetector(nominal_ah=314.0, nominal_kwh=16.077)
    integ = Integrator()
    for k, soc in enumerate([96, 95, 94, 94, 93]):
        smp = Sample(T0 + timedelta(seconds=5 * k), 5.0 * k, 52.0, -40.0, soc, 0)
        det.feed(smp, integ.feed(smp, 15.0), integ.totals, temp_c=11.0)
    state = det.state
    assert state.candidate is not None and state.anchor is not None
    assert detector_state_from_json(json.loads(dumps(asdict(state)))) == state
    result = RunResult(
        profile_id="p", accepted=False, reason=RejectReason.SOC_JUMP, start_utc=T0, end_utc=T0,
        confirmed_utc=T0, soc_start_pct=96, soc_end_pct=10, discharged_kwh=1.0, charged_kwh=0.0,
        net_discharged_kwh=1.0, discharged_ah=2.0, charged_ah=0.0, est_full_kwh=None,
        nominal_kwh=16.0, temp_min_c=None, temp_max_c=None, current_mean_a=None,
        current_max_a=0.0, coverage=None,
    )
    assert run_result_from_json(json.loads(dumps(asdict(result)))) == result
    with pytest.raises(TypeError):
        dumps({"x": object()})


def test_bounded_keeps_attributes_small() -> None:
    big = [{"n": i, "pad": "x" * 200} for i in range(100)]
    runs = bounded({"runs": list(big), "runs_truncated": False}, "runs", "runs_truncated")
    assert len(dumps(runs)) < MAX_ATTRIBUTES_BYTES and runs["runs_truncated"] is True
    assert runs["runs"][0]["n"] == 0            # newest first: the oldest (tail) goes
    trend = bounded({"trend": list(big)}, "trend", None)
    assert len(dumps(trend)) < MAX_ATTRIBUTES_BYTES and trend["trend"][-1]["n"] == 99


# -- integration rules ----------------------------------------------------------------------------


def test_ignored_and_gap_samples(tmp_path: Path) -> None:
    """CAP-02: a repeated time stamp is ignored; a new source is a gap, recorded with reason."""
    rig = Rig(tmp_path)
    rig.sample()
    rig.sample()
    rig.sample(dt=0.0)                 # same t: ignored, nothing else changes
    rig.pipeline.new_source()          # reconnect
    rig.sample()
    rig.sample(dt=60.0)                # also closes the minute
    gaps = rig.rows("SELECT reason, end_utc FROM gaps ORDER BY gap_id")
    assert [g[0] for g in gaps] == ["source_switch", "measurement_gap"]
    pack_id = rig.pack_id()
    totals = rig.pipeline.counters(pack_id)
    assert totals is not None and totals.gap_s == pytest.approx(65.0)
    assert totals.covered_s == pytest.approx(5.0)
    # Window up to the last complete minute (12:01): 55 s expected since monitoring began.
    assert rig.pipeline.usage_24h(pack_id, rig.utc()).gap_s == pytest.approx(50.0)


def test_archived_pack_is_not_counted_in_the_bank(tmp_path: Path) -> None:
    rig = Rig(tmp_path, addresses=(1, 2))
    rig.catalog.archive(rig.pack_id(2))
    for _ in range(14):
        rig.sample(1)
        rig.sample(2, dt=0.0001)
    one = rig.pipeline.counters(rig.pack_id(1))
    two = rig.pipeline.counters(rig.pack_id(2))
    assert one is not None and two is not None and two.discharged_ah > 0
    assert rig.pipeline.bank_persisted.discharged_ah == pytest.approx(one.discharged_ah)


def test_old_minutes_leave_memory_and_store(tmp_path: Path) -> None:
    old = T0 - timedelta(hours=49)
    restored = RestoredUsage(minutes=[AggRow("p001", old.isoformat(), EnergyTotals(discharged_ah=1.0))])
    rig = Rig(tmp_path, restored=restored)
    for _ in range(14):
        rig.sample()
    usage = rig.pipeline.usage_24h(rig.pack_id(), rig.utc())
    assert 0 < usage.discharged_ah < 0.2       # the 49 h old minute is outside the window
    assert rig.rows("SELECT count(*) FROM minute_agg WHERE minute_utc < '2026-12-01'") == [(0,)]


def test_without_store_nothing_is_written(tmp_path: Path) -> None:
    rig = Rig(tmp_path, with_store=False)
    for _ in range(14):
        rig.sample()
    rig.pipeline.close()
    assert rig.pipeline.counters(rig.pack_id()) is not None


def test_usage_of_a_pack_never_sampled(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.t = 3600.0
    usage = rig.pipeline.usage_24h(rig.pack_id(), rig.utc())
    assert usage.discharged_kwh == 0.0
    assert usage.coverage.ratio == 0.0     # expected since the pack was created, nothing covered
    assert rig.pipeline.counters(rig.pack_id()) is None and rig.pipeline.efc(rig.pack_id()) is None
    assert rig.pipeline.counters("p999") is None
    assert rig.pipeline.runs("p999") == []


def test_restart_restores_counters_and_records_the_gap(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    for _ in range(14):
        rig.sample()
    rig.pipeline.close()
    rig.pipeline.close()               # nothing pending: only the detector state is written
    pack_id = rig.pack_id()
    before = rig.pipeline.counters(pack_id)
    assert rig.store is not None
    store = rig.store
    restored = RestoredUsage(
        counters=store.load_counters(), minutes=store.load_minutes(T0), runs=store.load_runs(),
        segments=store.load_segments(),
        meta={**store.meta_with_prefix(PACK_STATE_PREFIX),
              "usage_bank_counters": store.get_meta("usage_bank_counters") or ""},
    )
    again = Rig(tmp_path / "again", restored=restored, t=rig.t + 100.0)
    assert again.pipeline.counters(pack_id) == before
    assert again.pipeline.bank_persisted.discharged_ah == pytest.approx(before.discharged_ah)
    again.sample()
    again.pipeline.close()
    after = again.pipeline.counters(pack_id)
    assert after is not None and before is not None
    assert after.gap_s == pytest.approx(before.gap_s + 105.0)
    assert after.discharged_ah == pytest.approx(before.discharged_ah)
    assert again.rows("SELECT reason FROM gaps") == [("restart",)]


def test_detector_state_of_another_profile_is_dropped(tmp_path: Path) -> None:
    state = RunDetector(nominal_ah=314.0, nominal_kwh=16.077).state
    meta = {PACK_STATE_PREFIX + "p001": dumps({"profile": "other", "detector": asdict(state),
                                               "efc": [[314.0, 0.0]]})}
    rig = Rig(tmp_path, restored=RestoredUsage(meta=meta))
    rig.sample()
    assert rig.pipeline.efc(rig.pack_id()) is None    # no checkpoint yet
    meta = {PACK_STATE_PREFIX + "p001": dumps({"profile": SOC_DC_ESTIMATE_V1.profile_id,
                                               "detector": asdict(state), "efc": []}),
            "unrelated": "x"}
    Rig(tmp_path / "b", restored=RestoredUsage(meta=meta)).sample()


def test_efc_spans_nominal_changes(tmp_path: Path) -> None:
    """``EFC since monitoring`` divides each nominal interval by its own nominal Ah."""
    rig = Rig(tmp_path)
    for _ in range(13):
        rig.sample(current=-314.0)
    for _ in range(12):
        rig.sample(current=-157.0, ah=157.0)
    rig.pipeline.close()
    efc = rig.pipeline.efc(rig.pack_id())
    first = (12 * 5 * 314 + (314 + 157) / 2 * 5) / 3600     # Ah at 314 Ah nominal
    second = 11 * 5 * 157 / 3600                               # Ah at 157 Ah nominal
    assert efc == pytest.approx(first / 314 + second / 157)


# -- configuration segments (CAP-13) --------------------------------------------------------------


def test_segments_follow_membership_nominal_and_profile(tmp_path: Path) -> None:
    rig = Rig(tmp_path, addresses=(1, 2))
    usage = rig.pipeline
    rig.sample(1)
    rig.sample(2)                                     # nominals learned: refinements only
    assert len(usage.segments()) == 1
    rig.catalog.on_sample(1, rig.t + 1, rig.utc(), _live(ah=280.0))   # nominal changed
    rig.catalog.archive(rig.pack_id(2))                               # membership changed
    rig.pipeline.on_catalog(CatalogEvent.FRESHNESS)                   # not a configuration change
    reasons = [r[0] for r in rig.rows("SELECT reason FROM config_segments ORDER BY segment_id")]
    assert reasons == ["start", "nominal", "membership"]
    segs = usage.segments()
    assert [s.end_utc is None for s in segs] == [False, False, True]
    # Pack 2 was a member until it was archived; its comparable period ends there.
    pid2 = rig.pack_id(2)
    assert usage.pack_since(pid2) == segs[0].start_utc
    assert usage.pack_capacity(pid2)[1]["segment"]["id"] == segs[1].index
    # Pack 1's nominal changed: its comparable period starts with the new nominal.
    assert usage.pack_since(rig.pack_id(1)) == segs[1].start_utc
    assert usage.pack_since("p999") is None
    assert usage._latest_segment_of("p999") is None


def test_profile_change_starts_a_segment_and_hides_other_series(tmp_path: Path) -> None:
    first = Rig(tmp_path)
    assert first.store is not None
    restored = RestoredUsage(segments=first.store.load_segments())
    rig = Rig(tmp_path / "b", restored=restored, profile_id_settings=(95, 40, 50))
    a, b = rig.pipeline.segments()
    assert (a.profile_id, b.profile_id) == ("soc_dc_estimate_v1", "soc_dc_estimate_v1[s95,e40,d50]")
    assert rig.pipeline.pack_since(rig.pack_id()) == b.start_utc
    state, attrs = rig.pipeline.bank_capacity()
    assert state is None and attrs["trend"] == [] and attrs["status"] == "Incomplete"


def test_bank_capacity_with_a_stored_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.sample()
    pid = rig.pack_id()
    run = RunResult(
        profile_id=SOC_DC_ESTIMATE_V1.profile_id, accepted=True, reason=None,
        start_utc=rig.utc() + timedelta(hours=1), end_utc=rig.utc() + timedelta(hours=6),
        confirmed_utc=rig.utc() + timedelta(hours=7), soc_start_pct=95, soc_end_pct=15,
        discharged_kwh=12.6, charged_kwh=0.0, net_discharged_kwh=12.6, discharged_ah=250.0,
        charged_ah=0.0, est_full_kwh=15.75, nominal_kwh=16.077, temp_min_c=None, temp_max_c=None,
        current_mean_a=45.0, current_max_a=45.0, coverage=1.0,
    )
    rig.pipeline._packs[pid].runs.append(StoredRun(1, pid, 1, run))
    state, attrs = rig.pipeline.bank_capacity()
    assert state == 15.75 and attrs["status"] == "Provisional"
    assert attrs["first_valid"] == {"kwh": 15.75, "utc": "2026-12-01T18:00:05Z"}
    assert attrs["lifetime_accepted_runs"] == 1


def test_imported_runs_join_in_time_order(tmp_path: Path) -> None:
    """A confirmed history import hands its stored runs over; they are older than the live
    run stored before them, and the estimate takes the latest runs in time, not in run_id."""
    rig = Rig(tmp_path)
    rig.sample()
    pid = rig.pack_id()

    def result(days_ago: int, kwh: float) -> RunResult:
        start = rig.utc() - timedelta(days=days_ago)
        return RunResult(
            profile_id=SOC_DC_ESTIMATE_V1.profile_id, accepted=True, reason=None,
            start_utc=start, end_utc=start + timedelta(hours=5), confirmed_utc=start + timedelta(hours=6),
            soc_start_pct=95, soc_end_pct=15, discharged_kwh=12.6, charged_kwh=0.0,
            net_discharged_kwh=12.6, discharged_ah=250.0, charged_ah=1.5, est_full_kwh=kwh,
            nominal_kwh=16.077, temp_min_c=None, temp_max_c=None, current_mean_a=45.0,
            current_max_a=45.0, coverage=1.0,
        )

    live = result(1, 15.0)
    rig.pipeline._packs[pid].runs.append(StoredRun(1, pid, 1, live))
    version = rig.pipeline.version
    rig.pipeline.add_runs([])
    assert rig.pipeline.version == version
    imported = [dataclasses.replace(run_row(result(d, 16.0), pack_id=pid, segment_id=None, import_id=1),
                                    run_id=1 + d) for d in (30, 20)]
    rig.pipeline.add_runs(imported)
    assert rig.pipeline.version == version + 1
    runs = rig.pipeline.runs(pid)
    assert [r.result.est_full_kwh for r in runs] == [16.0, 16.0, 15.0]
    assert [r.run_id for r in runs] == [31, 21, 1]
    assert runs[0].result == result(30, 16.0)      # details round-trip (usage.run_row)
    assert imported[0].charge_ah == 1.5             # Ah charged within the run, as live rows


def test_restored_counter_row_is_used(tmp_path: Path) -> None:
    row = CounterRow("p001", T0, EnergyTotals(discharged_ah=5.0), T0)
    rig = Rig(tmp_path, restored=RestoredUsage(counters={"p001": row}))
    assert rig.pipeline.monitoring_since("p001") == T0
    assert rig.pipeline.counters("p001") == EnergyTotals(discharged_ah=5.0)
