"""Hourly external statistics export (contract C8, CAP-14, PLAN §8 "Alles weg").

The fake Recorder in ``tests/fake_ha.py`` enforces Home Assistant's own checks for
``recorder/import_statistics`` and answers ``recorder/statistics_during_period`` the way
core computes it, so a payload it accepts is one Home Assistant accepts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt import ha_statistics as hs
from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.ha_statistics import (
    Cursor,
    MinuteRow,
    Segment,
    StatRow,
    bank_hourly,
    bank_members,
    export_loop,
    export_statistics,
    hourly_totals,
    later_cursor,
    pack_series,
    parse_pack_ids,
    plan_rows,
    statistic_id,
)
from jkbms2mqtt.ha_ws import session
from jkbms2mqtt.store import Store, StorePaths, StoreWriter
from tests.fake_ha import TOKEN, FakeRecorder

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
H = timedelta(hours=1)


@pytest.fixture
def paths(tmp_path: Path) -> StorePaths:
    return StorePaths(
        live=tmp_path / "bbc.sqlite3",
        data_snapshot=tmp_path / "snap.sqlite3",
        config_snapshot=tmp_path / "cfg.sqlite3",
    )


@pytest.fixture
def writer(paths: StorePaths) -> Iterator[StoreWriter]:
    w = StoreWriter(Store.open(paths, now=T0))
    add_pack(w.store, "p001", "BMS 0")
    add_pack(w.store, "p002", "BMS 2")
    yield w
    with contextlib.suppress(RuntimeError):  # a test may have closed it already
        w.close()


def add_pack(store: Store, pack_id: str, name: str, *, expected: bool = True, archived: bool = False) -> None:
    store.conn.execute(
        "INSERT INTO packs (pack_id, name, created_utc, sort_key, expected, archived) VALUES (?,?,?,?,?,?)",
        (pack_id, name, T0.isoformat(), int(pack_id[1:]), int(expected), int(archived)),
    )


def add_minutes(store: Store, pack_id: str, start: datetime, minutes: int, *, kwh: float = 0.01,
                ah: float = 0.2, fmt: str = "iso") -> None:
    for m in range(minutes):
        t = start + timedelta(minutes=m)
        text = {"iso": t.isoformat(), "z": t.isoformat().replace("+00:00", "Z"),
                "naive": t.replace(tzinfo=None).isoformat()}[fmt]
        store.conn.execute(
            "INSERT INTO minute_agg (pack_id, minute_utc, charged_ah, discharged_ah, charged_kwh, "
            "discharged_kwh, covered_s) VALUES (?,?,?,?,?,?,?)",
            (pack_id, text, ah, ah / 2, kwh, kwh / 2, 60.0),
        )


async def run(writer: StoreWriter, fake: FakeRecorder, now: datetime, **kw: Any) -> hs.ExportResult:
    return await export_statistics(writer, now=now, token=TOKEN, ws_factory=fake.factory(), **kw)


# -- ids and payload shape ------------------------------------------------------------------


def test_statistic_ids_follow_home_assistant_rules() -> None:
    """C8: ``jkbms2mqtt:<pack_id>_charged_energy``; ids HA would refuse are refused here."""
    assert statistic_id("p001_charged_energy") == "jkbms2mqtt:p001_charged_energy"
    assert hs.pack_statistic_id("p012", "discharged_energy") == "jkbms2mqtt:p012_discharged_energy"
    for bad in ("P001_x", "p001__x", "_p001", "p001_", "p-1"):
        with pytest.raises(ValueError, match="invalid statistic id"):
            statistic_id(bad)


def test_metadata_shape() -> None:
    """mean_type + unit_class always sent (deprecated absence), no has_mean, source == domain."""
    energy, _, ah, _ = pack_series("p001", "BMS 0")
    assert energy.metadata() == {
        "source": "jkbms2mqtt", "statistic_id": "jkbms2mqtt:p001_charged_energy",
        "name": "BMS 0 charged energy", "unit_of_measurement": "kWh", "unit_class": "energy",
        "has_sum": True, "mean_type": 0,
    }
    assert ah.metadata()["unit_of_measurement"] == "Ah"
    assert ah.metadata()["unit_class"] is None
    assert [s.statistic_id for s in hs.bank_series()] == [
        "jkbms2mqtt:bank_charged_energy", "jkbms2mqtt:bank_discharged_energy"]
    assert StatRow(T0, 1.5, False).payload() == {"start": T0.isoformat(), "sum": 1.5, "state": 1.5}


# -- pure derivation ------------------------------------------------------------------------


def test_plan_rows_cumulative_and_gap_hours_keep_sum() -> None:
    """Sum is cumulative and never drops; an hour without data keeps the sum (gap ≠ zero use)."""
    values = {T0: 1.0, T0 + H: 0.5, T0 + 3 * H: 2.0}
    rows = plan_rows(None, values, last_hour=T0 + 4 * H, oldest_hour=T0 - 10 * H)
    assert [(r.start, r.sum, r.gap) for r in rows] == [
        (T0, 1.0, False), (T0 + H, 1.5, False), (T0 + 2 * H, 1.5, True),
        (T0 + 3 * H, 3.5, False), (T0 + 4 * H, 3.5, True)]
    sums = [r.sum for r in rows]
    assert sums == sorted(sums)


def test_plan_rows_resumes_after_cursor() -> None:
    values = {T0: 1.0, T0 + H: 0.5}
    rows = plan_rows(Cursor(T0, 10.0), values, last_hour=T0 + H, oldest_hour=T0 - 10 * H)
    assert [(r.start, r.sum) for r in rows] == [(T0 + H, 10.5)]
    assert plan_rows(Cursor(T0 + H, 10.5), values, last_hour=T0 + H, oldest_hour=T0) == []
    assert plan_rows(None, {}, last_hour=T0, oldest_hour=T0) == []


def test_plan_rows_skips_purged_hours(caplog: pytest.LogCaptureFixture) -> None:
    """Hours older than the minute retention are not derived again; the sum continues."""
    with caplog.at_level(logging.WARNING):
        rows = plan_rows(Cursor(T0 - 5 * H, 7.0), {T0: 1.0}, last_hour=T0, oldest_hour=T0)
    assert [(r.start, r.sum) for r in rows] == [(T0, 8.0)]
    assert "older than the minute retention" in caplog.text
    # Without a cursor, data before the oldest hour is ignored.
    rows = plan_rows(None, {T0 - 2 * H: 5.0, T0: 1.0}, last_hour=T0, oldest_hour=T0 - H)
    assert [(r.start, r.sum) for r in rows] == [(T0, 1.0)]
    assert plan_rows(None, {T0 - 2 * H: 5.0}, last_hour=T0, oldest_hour=T0 - H) == []


def test_later_cursor() -> None:
    a, b = Cursor(T0, 1.0), Cursor(T0 + H, 2.0)
    assert later_cursor(None, None) is None
    assert later_cursor(None, a) == a
    assert later_cursor(a, None) == a
    assert later_cursor(b, a) == b
    assert later_cursor(a, b) == b
    assert later_cursor(a, Cursor(T0, 1.5)) == Cursor(T0, 1.5)  # HA wins a tie


def test_cursor_json_round_trip_and_garbage() -> None:
    c = Cursor(T0, 3.25)
    assert Cursor.from_json(c.to_json()) == c
    for bad in ("nope", "{}", '{"hour": "x", "sum": 1}', '{"hour": null, "sum": "a"}', "[]"):
        assert Cursor.from_json(bad) is None


def test_hourly_totals_and_bank() -> None:
    rows = [MinuteRow("p001", T0 + timedelta(minutes=m), EnergyTotals(charged_kwh=1.0)) for m in (0, 59, 60)]
    rows.append(MinuteRow("p002", T0, EnergyTotals(charged_kwh=5.0)))
    per = hourly_totals(rows)
    assert per["p001"][T0].charged_kwh == 2.0
    assert per["p001"][T0 + H].charged_kwh == 1.0
    bank = bank_hourly(per, [], ["p001", "p002"])
    assert bank[T0].charged_kwh == 7.0
    assert bank[T0 + H].charged_kwh == 1.0
    # A segment limits the members; an hour without member data is a bank gap.
    seg = [Segment(T0, T0 + H, ("p002",)), Segment(T0 + H, None, ("p003",))]
    bank = bank_hourly(per, seg, ["p001", "p002"])
    assert bank == {T0: EnergyTotals(charged_kwh=5.0)}
    assert bank_members(T0 - H, seg, ["p001"]) == ("p001",)


def test_parse_pack_ids() -> None:
    assert parse_pack_ids('["p001", "p002"]') == ("p001", "p002")
    assert parse_pack_ids("p001, p002,") == ("p001", "p002")
    assert parse_pack_ids('"p001"') == ("p001",)


def test_last_sum_rows_ignores_malformed() -> None:
    assert hs._last_sum_rows(None) == {}
    assert hs._last_sum_rows({"a:b": "x", "c:d": [1, {"start": 0}, {"sum": 1.0}]}) == {}
    ms = int(T0.timestamp() * 1000)
    found = hs._last_sum_rows({"a:b": [{"start": ms + 3_600_000, "sum": 2}, {"start": ms, "sum": 1}]})
    assert found == {"a:b": Cursor(T0 + H, 2.0)}


# -- export against the fake Recorder --------------------------------------------------------


async def test_export_payload_accepted_and_sums_monotonic(writer: StoreWriter) -> None:
    """Complete hours only; HA-valid payloads; cumulative sums; gap hour keeps the sum."""
    add_minutes(writer.store, "p001", T0, 180)                     # 10:00–12:59
    add_minutes(writer.store, "p002", T0, 60, fmt="z")             # 10:00–10:59 only
    add_minutes(writer.store, "p002", T0 + 2 * H, 30, fmt="naive")  # 12:00–12:29
    fake = FakeRecorder()
    result = await run(writer, fake, T0 + 3 * H + timedelta(minutes=5))
    assert result.error is None
    sid = "jkbms2mqtt:p001_charged_energy"
    assert [s for _, s in fake.sums(sid)] == pytest.approx([0.6, 1.2, 1.8])
    assert fake.meta[sid]["mean_type"] == 0
    p2 = fake.sums("jkbms2mqtt:p002_charged_energy")
    assert [h for h, _ in p2] == [T0, T0 + H, T0 + 2 * H]
    assert [s for _, s in p2] == pytest.approx([0.6, 0.6, 0.9])   # 11:00 is a gap: unchanged
    assert result.gap_hours["jkbms2mqtt:p002_charged_energy"] == 1
    bank = fake.sums("jkbms2mqtt:bank_charged_energy")
    assert [s for _, s in bank] == pytest.approx([1.2, 1.8, 2.7])
    assert fake.sums("jkbms2mqtt:p001_discharged_capacity")[-1][1] == pytest.approx(18.0)
    for calls in fake.calls("recorder/import_statistics"):
        sums = [row["sum"] for row in calls["stats"]]
        assert sums == sorted(sums)


async def test_settle_time_holds_back_the_running_hour(writer: StoreWriter) -> None:
    add_minutes(writer.store, "p001", T0, 60)
    fake = FakeRecorder()
    await run(writer, fake, T0 + H + timedelta(seconds=60))   # within settle_s of 11:00
    assert fake.calls("recorder/import_statistics") == []
    await run(writer, fake, T0 + H + timedelta(seconds=200))
    assert [h for h, _ in fake.sums("jkbms2mqtt:p001_charged_energy")] == [T0]


async def test_no_double_export_after_restart(writer: StoreWriter, paths: StorePaths) -> None:
    """The cursor in meta survives a restart: the same hours are never sent again."""
    add_minutes(writer.store, "p001", T0, 120)
    fake = FakeRecorder()
    now = T0 + 2 * H + timedelta(minutes=5)
    assert (await run(writer, fake, now)).exported
    sent = len(fake.calls("recorder/import_statistics"))
    assert (await run(writer, fake, now)).exported == {}
    writer.close()
    again = StoreWriter(Store.open(paths, now=now))
    try:
        assert (await run(again, fake, now)).exported == {}
        assert len(fake.calls("recorder/import_statistics")) == sent
        add_minutes(again.store, "p001", T0 + 2 * H, 60)
        result = await run(again, fake, now + H)
        assert result.exported["jkbms2mqtt:p001_charged_energy"] == 1
        assert [s for _, s in fake.sums("jkbms2mqtt:p001_charged_energy")] == pytest.approx([0.6, 1.2, 1.8])
    finally:
        again.close()


async def test_lost_cursor_resumes_from_home_assistant(writer: StoreWriter) -> None:
    """Crash between send and cursor save, or a lost store: HA's last row wins, nothing rewritten."""
    add_minutes(writer.store, "p001", T0, 120)
    fake = FakeRecorder()
    now = T0 + 2 * H + timedelta(minutes=5)
    await run(writer, fake, now)
    writer.store.conn.execute("DELETE FROM meta WHERE key LIKE 'ha_statistics:%'")
    before = dict(fake.stats)
    calls = len(fake.calls("recorder/import_statistics"))
    result = await run(writer, fake, now)
    assert result.exported == {}
    assert len(fake.calls("recorder/import_statistics")) == calls
    assert fake.stats == before
    # The adopted cursor was saved: the next run reads only hours from it on.
    assert writer.store.get_meta("ha_statistics:jkbms2mqtt:p001_charged_energy") is not None


async def test_store_reset_continues_home_assistant_sum(writer: StoreWriter) -> None:
    """PLAN §8 "Alles weg": a fresh store continues the sum HA already holds."""
    fake = FakeRecorder()
    sid = "jkbms2mqtt:p001_charged_energy"
    fake.add_stat(sid, T0 - 30 * 24 * H, 400.0)    # an earlier month
    fake.add_stat(sid, T0 - H, 500.0)              # last row before the new store's data
    add_minutes(writer.store, "p001", T0, 60)
    await run(writer, fake, T0 + H + timedelta(minutes=5))
    assert fake.sums(sid)[-1] == (T0, pytest.approx(500.6))


async def test_restored_store_with_stale_cursor(writer: StoreWriter) -> None:
    """A snapshot's older cursor never rewrites hours HA already has."""
    add_minutes(writer.store, "p001", T0, 180)
    fake = FakeRecorder()
    now = T0 + 3 * H + timedelta(minutes=5)
    await run(writer, fake, now)
    sid = "jkbms2mqtt:p001_charged_energy"
    hs.save_cursor(writer.store, sid, Cursor(T0, 0.6))   # as if restored from an older snapshot
    starts = len(fake.calls("recorder/import_statistics"))
    assert (await run(writer, fake, now)).exported.get(sid) is None
    assert len(fake.calls("recorder/import_statistics")) == starts
    # HA lost rows the store had exported (statistics deleted): the store cursor wins.
    fake.stats[sid] = {T0: {"sum": 0.6, "state": 0.6}}
    add_minutes(writer.store, "p001", T0 + 3 * H, 60)
    await run(writer, fake, now + H)
    assert fake.sums(sid)[-1] == (T0 + 3 * H, pytest.approx(2.4))


async def test_archived_pack_without_data_is_skipped(writer: StoreWriter) -> None:
    add_pack(writer.store, "p003", "BMS 3", archived=True)
    add_minutes(writer.store, "p001", T0, 60)
    fake = FakeRecorder()
    result = await run(writer, fake, T0 + H + timedelta(minutes=5))
    assert not any("p003" in sid for sid in result.exported)
    assert "jkbms2mqtt:p003_charged_energy" not in fake.stats


async def test_segment_members_from_store(writer: StoreWriter) -> None:
    add_minutes(writer.store, "p001", T0, 60)
    add_minutes(writer.store, "p002", T0, 60)
    writer.store.conn.execute(
        "INSERT INTO config_segments (start_utc, end_utc, pack_ids, reason) VALUES (?,?,?,?)",
        (T0.isoformat(), None, '["p002"]', "test"),
    )
    writer.store.conn.execute(
        "INSERT INTO config_segments (start_utc, end_utc, pack_ids, reason) VALUES (?,?,?,?)",
        ((T0 - 9 * H).isoformat(), T0.isoformat(), "p001", "test"),
    )
    fake = FakeRecorder()
    await run(writer, fake, T0 + H + timedelta(minutes=5))
    assert fake.sums("jkbms2mqtt:bank_charged_energy") == [(T0, pytest.approx(0.6))]


@pytest.mark.parametrize(
    ("setup", "expect"),
    [
        ("token", "no SUPERVISOR_TOKEN"),
        ("auth", "authentication failed"),
        ("refuse", "refused a statistics command"),
        ("oserror", "could not reach"),
        ("timeout", "did not answer in time"),
        ("other", "RuntimeError"),
    ],
)
async def test_export_errors_never_raise(
    writer: StoreWriter, setup: str, expect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_minutes(writer.store, "p001", T0, 60)
    fake = FakeRecorder()
    factory = fake.factory()
    token: str | None = TOKEN
    kw: dict[str, Any] = {}
    if setup == "token":
        token = None
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    elif setup == "auth":
        fake.auth_ok = False
    elif setup == "refuse":
        fake.fail["recorder/import_statistics"] = "unauthorized"
    elif setup == "oserror":
        @asynccontextmanager
        async def broken() -> AsyncIterator[FakeRecorder]:
            raise OSError("no route")
            yield fake  # pragma: no cover - never reached

        factory = broken
    elif setup == "timeout":
        @asynccontextmanager
        async def slow() -> AsyncIterator[FakeRecorder]:
            await asyncio.sleep(10)
            yield fake  # pragma: no cover - never reached

        factory = slow
        kw["timeout_s"] = 0.01
    else:
        def boom(_store: Store) -> None:
            raise RuntimeError("disk on fire")

        monkeypatch.setattr(hs, "collect", lambda store, since: boom(store))
    result = await export_statistics(writer, now=T0 + 2 * H, token=token, ws_factory=factory, **kw)
    assert result.error is not None
    assert expect in result.error


async def test_export_loop_runs_until_cancelled(writer: StoreWriter) -> None:
    add_minutes(writer.store, "p001", T0, 60)
    fake = FakeRecorder()
    ticks = iter([T0 + H + timedelta(minutes=5), T0 + 2 * H])

    def clock() -> datetime:
        try:
            return next(ticks)
        except StopIteration:
            raise asyncio.CancelledError from None

    with pytest.raises(asyncio.CancelledError):
        await export_loop(writer, interval_s=0, clock=clock, token=TOKEN, ws_factory=fake.factory())
    assert fake.sums("jkbms2mqtt:p001_charged_energy") == [(T0, pytest.approx(0.6))]


async def test_session_uses_shared_client() -> None:
    fake = FakeRecorder()
    async with session(TOKEN, fake.factory()) as ws:
        assert await ws.call({"type": "recorder/statistics_during_period", "start_time": T0.isoformat(),
                              "statistic_ids": ["a:b"], "period": "hour"}) == {}


async def test_ha_last_rows_with_every_cursor_known() -> None:
    fake = FakeRecorder()
    fake.add_stat("a:b", T0 + H, 3.0)
    async with session(TOKEN, fake.factory()) as ws:
        found = await hs.ha_last_rows(ws, ["a:b"], {"a:b": Cursor(T0, 1.0)})
    assert found == {"a:b": Cursor(T0 + H, 3.0)}
    assert [c["period"] for c in fake.calls("recorder/statistics_during_period")] == ["hour"]


def test_collect_ignores_unreadable_cursor(writer: StoreWriter) -> None:
    writer.store.set_meta("ha_statistics:jkbms2mqtt:p001_charged_energy", "garbage")
    hs.save_cursor(writer.store, "jkbms2mqtt:p002_charged_energy", Cursor(T0, 1.0))
    inp = hs.collect(writer.store, T0)
    assert inp.cursors == {"jkbms2mqtt:p002_charged_energy": Cursor(T0, 1.0)}
