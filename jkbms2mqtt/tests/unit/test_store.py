"""Tests for store.py — SQLite store, migrations, snapshots and restore (contract C2, PLAN §8)."""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jkbms2mqtt.catalog import Catalog, CatalogState
from jkbms2mqtt.store import (
    MIGRATIONS,
    SCHEMA_VERSION,
    Migration,
    RestoreSource,
    Store,
    StoreError,
    StorePaths,
    StoreWriter,
    main,
    migrate,
    save_job,
    take_snapshot,
    user_version,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[2] / "src"

PLAN_TABLES = {
    "meta", "packs", "bindings", "config_segments", "counters", "minute_agg",
    "day_agg", "month_agg", "runs", "imports",
}


@pytest.fixture
def paths(tmp_path: Path) -> StorePaths:
    (tmp_path / "data").mkdir()
    (tmp_path / "config").mkdir()
    return StorePaths(
        live=tmp_path / "data" / "bbc.sqlite3",
        data_snapshot=tmp_path / "data" / "bbc.snapshot.sqlite3",
        config_snapshot=tmp_path / "config" / "bbc.snapshot.sqlite3",
    )


def catalog_with(addresses: list[int]) -> Catalog:
    cat = Catalog(monotonic=lambda: 0.0, utc=lambda: T0)
    cat.seed(addresses)
    return cat


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


class TestSchema:
    def test_empty_start_creates_schema_v1_with_every_planned_table(self, paths: StorePaths) -> None:
        """C2: schema v1 holds all PLAN §3 tables; WAL; user_version is the schema version."""
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        assert user_version(store.conn) == SCHEMA_VERSION == 1
        assert tables(store.conn) >= PLAN_TABLES
        assert store.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store.get_meta("created_utc") == T0.isoformat()
        assert store.gaps() == []
        assert not paths.pre_migration(1).exists()  # nothing to save from an empty file
        store.close()

    def test_one_open_binding_per_address(self, paths: StorePaths) -> None:
        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([1]).state())
        with pytest.raises(sqlite3.IntegrityError):
            store.conn.execute(
                "INSERT INTO bindings (binding_id, pack_id, bus_address, bms_name, valid_from_utc, reason)"
                " VALUES (9, 'p001', 1, 'BMS_1', 'x', 'test')"
            )
        store.close()


class TestCatalogPersistence:
    def test_catalog_survives_a_restart(self, paths: StorePaths) -> None:
        """CAP-06 / CAP-14: identity, bindings, archive state and names survive a restart."""
        cat = catalog_with([0, 2])
        cat.rename("p001", "Master")
        cat.archive("p002")
        cat.register_replacement(2)
        cat.observe_serial(0, "S0")
        store = Store.open(paths, now=T0)
        store.save_catalog(cat.state())
        store.save_catalog(cat.state())  # idempotent upsert
        store.close()

        again = Store.open(paths, now=T0 + timedelta(hours=1))
        assert again.restored_from is RestoreSource.LIVE
        state = again.load_catalog()
        assert state == cat.state()
        restored = Catalog(state, monotonic=lambda: 0.0, utc=lambda: T0)
        assert restored.packs() == cat.packs()
        assert restored.confirm(5).pack_id == "p004"  # never reused
        again.close()

    def test_failed_save_rolls_back(self, paths: StorePaths) -> None:
        store = Store.open(paths, now=T0)
        good = catalog_with([1]).state()
        store.save_catalog(good)
        # A second open binding on the same address violates the schema; the
        # whole save, meta included, must roll back.
        second_open = replace(good.bindings[0], binding_id=2)
        with pytest.raises(sqlite3.IntegrityError):
            store.save_catalog(replace(good, bindings=(*good.bindings, second_open), next_pack_number=5))
        assert store.get_meta("next_pack_number") == "2"
        store.close()


class TestMigration:
    def test_migration_copies_first_and_runs_in_one_transaction(self, paths: StorePaths) -> None:
        """OPS-02: pre-migration copy bbc.pre-v<N>.sqlite3 holds the old data; a step is atomic."""
        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([3]).state())
        store.close()

        def v2(conn: sqlite3.Connection) -> None:
            conn.execute("ALTER TABLE packs ADD COLUMN colour TEXT")

        migrations: Mapping[int, Migration] = {**MIGRATIONS, 2: v2}
        upgraded = Store.open(paths, now=T0, migrations=migrations, target=2)
        assert user_version(upgraded.conn) == 2
        assert upgraded.restored_from is RestoreSource.LIVE
        upgraded.close()
        copy = open_ro(paths.pre_migration(2))
        assert user_version(copy) == 1
        assert copy.execute("SELECT pack_id FROM packs").fetchall() == [("p001",)]
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        copy.close()

    def test_failed_step_leaves_the_previous_version(self, paths: StorePaths) -> None:
        Store.open(paths, now=T0).close()

        def broken(conn: sqlite3.Connection) -> None:
            conn.execute("CREATE TABLE half_done (x INTEGER)")
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            Store.open(paths, now=T0, migrations={**MIGRATIONS, 2: broken}, target=2)
        conn = open_ro(paths.live)
        assert user_version(conn) == 1
        assert "half_done" not in tables(conn)
        conn.close()

    def test_migrate_is_a_no_op_at_target(self, paths: StorePaths) -> None:
        store = Store.open(paths, now=T0)
        assert migrate(store.conn, paths) == SCHEMA_VERSION
        store.close()

    def test_a_newer_live_database_is_never_replaced(self, paths: StorePaths) -> None:
        """Rollback to an older add-on: refuse rather than overwrite with an older snapshot."""
        store = Store.open(paths, now=T0)
        store.snapshot(paths.data_snapshot, now=T0)
        store.conn.execute("PRAGMA user_version = 7")
        store.close()
        with pytest.raises(StoreError, match="schema v7, newer than this add-on's v1"):
            Store.open(paths, now=T0)
        assert user_version(open_ro(paths.live)) == 7


class TestRestoreOrder:
    def _snapshot_of(self, paths: StorePaths, dest: Path, addresses: list[int], when: datetime) -> None:
        live = dest.with_name(f"source-{dest.parent.name}.sqlite3")
        store = Store.open(StorePaths(live=live, data_snapshot=dest, config_snapshot=dest), now=when)
        store.save_catalog(catalog_with(addresses).state())
        store.snapshot(dest, now=when)
        store.close()

    def test_live_wins(self, paths: StorePaths) -> None:
        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([1]).state())
        store.close()
        self._snapshot_of(paths, paths.data_snapshot, [5], T0)
        again = Store.open(paths, now=T0)
        assert again.restored_from is RestoreSource.LIVE
        assert [p.pack_id for p in again.load_catalog().packs] == ["p001"]
        assert again.load_catalog().bindings[0].bus_address == 1
        again.close()

    def test_data_snapshot_then_config_snapshot_then_empty(
        self, paths: StorePaths, caplog: pytest.LogCaptureFixture
    ) -> None:
        """PLAN §8: HA backup restore → /data snapshot; reinstall → /config snapshot; gap recorded."""
        snap_time = T0 - timedelta(hours=2)
        self._snapshot_of(paths, paths.data_snapshot, [2], snap_time)
        self._snapshot_of(paths, paths.config_snapshot, [6], snap_time)

        with caplog.at_level(logging.WARNING):
            store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.DATA_SNAPSHOT
        assert store.load_catalog().bindings[0].bus_address == 2
        assert store.gaps() == [(None, snap_time.isoformat(), T0.isoformat(), "restore:data_snapshot")]
        assert store.get_meta("restored_from") == "data_snapshot"
        assert "restored from" in caplog.text
        assert store.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        store.close()

        for f in (paths.live, *paths.sidecars(), paths.data_snapshot):
            f.unlink(missing_ok=True)
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.CONFIG_SNAPSHOT
        assert store.load_catalog().bindings[0].bus_address == 6
        assert store.gaps()[-1][3] == "restore:config_snapshot"
        store.close()

        for f in (paths.live, *paths.sidecars(), paths.config_snapshot):
            f.unlink(missing_ok=True)
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        assert store.load_catalog() == CatalogState()
        store.close()

    def test_corrupt_live_is_set_aside_and_snapshot_used(self, paths: StorePaths) -> None:
        self._snapshot_of(paths, paths.data_snapshot, [4], T0)
        paths.live.write_bytes(b"not a database at all" * 100)
        Path(f"{paths.live}-wal").write_bytes(b"junk")
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.DATA_SNAPSHOT
        store.close()
        aside = sorted(p.name for p in paths.live.parent.glob("bbc.unusable-*"))
        assert {"bbc.unusable-20261201T120000Z.sqlite3", "bbc.unusable-20261201T120000Z.sqlite3-wal"} <= set(aside)

    def test_an_orphaned_wal_is_not_replayed_into_a_new_database(self, paths: StorePaths) -> None:
        Path(f"{paths.live}-wal").write_bytes(b"junk")
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        store.close()

    def test_unusable_snapshots_are_skipped(self, paths: StorePaths, caplog: pytest.LogCaptureFixture) -> None:
        paths.data_snapshot.write_bytes(b"garbage" * 1000)
        self._snapshot_of(paths, paths.config_snapshot, [3], T0)
        conn = sqlite3.connect(paths.config_snapshot)
        conn.execute("PRAGMA user_version = 9")
        conn.close()
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        assert "skipping" in caplog.text
        store.close()

    def test_empty_schema_file_counts_as_missing(self, paths: StorePaths) -> None:
        sqlite3.connect(paths.data_snapshot).close()  # zero-version database
        sqlite3.connect(paths.live).execute("CREATE TABLE t (x)").connection.close()
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        store.close()

    def test_failed_integrity_check_is_unusable(
        self, paths: StorePaths, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        self._snapshot_of(paths, paths.data_snapshot, [4], T0)
        real_connect = sqlite3.connect

        class Checked:
            def __init__(self, conn: sqlite3.Connection) -> None:
                self.conn = conn

            def execute(self, sql: str) -> object:
                if sql == "PRAGMA quick_check":
                    return self.conn.execute("SELECT 'page 3 is never used'")
                return self.conn.execute(sql)

            def close(self) -> None:
                self.conn.close()

        def connect(target: object, *args: object, **kw: object) -> object:
            conn = real_connect(target, *args, **kw)  # type: ignore[call-overload]
            if str(target).startswith("file:") and "snapshot" in str(target):
                return Checked(conn)
            return conn

        monkeypatch.setattr(sqlite3, "connect", connect)
        store = Store.open(paths, now=T0)
        assert store.restored_from is RestoreSource.EMPTY
        assert "failed its integrity check: page 3 is never used" in caplog.text
        store.close()


class TestSnapshots:
    def test_snapshot_during_concurrent_writes_is_consistent(self, paths: StorePaths) -> None:
        """C2 / PLAN §8: the online backup API copies a consistent state while another
        connection keeps writing. Each write transaction inserts a pair; a torn
        copy would show an odd count or a mismatched pair."""
        store = Store.open(paths, now=T0)
        store.conn.execute("CREATE TABLE pairs (batch INTEGER, side INTEGER)")
        stop = threading.Event()
        written = 0

        def writer() -> None:
            nonlocal written
            conn = sqlite3.connect(paths.live, isolation_level=None, timeout=10)
            while not stop.is_set():
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("INSERT INTO pairs VALUES (?, 0)", (written,))
                conn.execute("INSERT INTO pairs VALUES (?, 1)", (written,))
                conn.execute("COMMIT")
                written += 1
            conn.close()

        thread = threading.Thread(target=writer)
        thread.start()
        counts = []
        try:
            for i in range(10):
                dest = paths.data_snapshot.with_name(f"snap{i}.sqlite3")
                assert main(["snapshot", "--db", str(paths.live), "--out", str(dest)], now=lambda: T0) == 0
                snap = open_ro(dest)
                (check,) = snap.execute("PRAGMA integrity_check").fetchone()
                (count,) = snap.execute("SELECT count(*) FROM pairs").fetchone()
                (unpaired,) = snap.execute(
                    "SELECT count(*) FROM (SELECT batch FROM pairs GROUP BY batch HAVING count(*) != 2)"
                ).fetchone()
                assert snap.execute("SELECT value FROM meta WHERE key='snapshot_utc'").fetchone() == (
                    T0.isoformat(),
                )
                snap.close()
                assert (check, count % 2, unpaired) == ("ok", 0, 0)
                assert not Path(f"{dest}-wal").exists()
                counts.append(count)
        finally:
            stop.set()
            thread.join()
        assert written > 0 and counts[-1] > 0
        store.close()

    def test_cli_without_database_succeeds(self, paths: StorePaths, capsys: pytest.CaptureFixture[str]) -> None:
        assert main(["snapshot", "--db", str(paths.live), "--out", str(paths.data_snapshot)]) == 0
        assert "nothing to snapshot" in capsys.readouterr().out
        assert not paths.data_snapshot.exists()

    def test_cli_reports_failure(self, paths: StorePaths, capsys: pytest.CaptureFixture[str]) -> None:
        Store.open(paths, now=T0).close()
        out = paths.live.parent / "missing-dir" / "snap.sqlite3"
        assert main(["snapshot", "--db", str(paths.live), "--out", str(out)]) == 1
        assert "failed" in capsys.readouterr().err

    def test_cli_runs_as_a_module(self, paths: StorePaths) -> None:
        """backup_pre runs `python3 -m jkbms2mqtt.store snapshot` in the container."""
        Store.open(paths, now=T0).close()
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        result = subprocess.run(
            [sys.executable, "-m", "jkbms2mqtt.store", "snapshot",
             "--db", str(paths.live), "--out", str(paths.data_snapshot)],
            capture_output=True, text=True, env=env, check=False,
        )
        assert result.returncode == 0, result.stderr
        assert user_version(open_ro(paths.data_snapshot)) == 1

    def test_daily_snapshot_to_config(self, paths: StorePaths) -> None:
        """PLAN §8: a copy in addon_config that survives an uninstall, at most once a day."""
        store = Store.open(paths, now=T0)
        now = datetime.now(UTC)
        assert store.maybe_daily_snapshot(now) is True
        assert paths.config_snapshot.is_file()
        assert store.maybe_daily_snapshot(now + timedelta(hours=23)) is False
        assert store.maybe_daily_snapshot(now + timedelta(hours=25)) is True
        store.close()

    def test_daily_snapshot_failure_is_logged(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        paths = StorePaths(
            live=tmp_path / "bbc.sqlite3",
            data_snapshot=tmp_path / "s.sqlite3",
            config_snapshot=tmp_path / "no-addon-config" / "bbc.snapshot.sqlite3",
        )
        store = Store.open(paths, now=T0)
        assert store.maybe_daily_snapshot(T0) is False
        assert "daily snapshot" in caplog.text
        store.close()

    def test_take_snapshot_of_a_store_file(self, paths: StorePaths) -> None:
        store = Store.open(paths, now=T0)
        store.close()
        take_snapshot(paths.live, paths.data_snapshot, now=T0)
        assert user_version(open_ro(paths.data_snapshot)) == 1


class TestWriter:
    async def test_jobs_run_in_order_on_one_thread(self, paths: StorePaths) -> None:
        writer = StoreWriter(Store.open(paths, now=T0))
        threads: set[str] = set()

        def job(store: Store) -> str | None:
            threads.add(threading.current_thread().name)
            return store.get_meta("next_pack_number")

        writer.submit(save_job(catalog_with([1, 2]).state()))
        assert await writer.run(job) == "3"
        assert len(threads) == 1 and threads.pop().startswith("bbc-store")
        writer.close()
        with pytest.raises(sqlite3.ProgrammingError):
            writer.store.get_meta("x")

    async def test_a_failed_job_is_logged(self, paths: StorePaths, caplog: pytest.LogCaptureFixture) -> None:
        writer = StoreWriter(Store.open(paths, now=T0))

        def fail(store: Store) -> None:
            raise sqlite3.OperationalError("disk full")

        writer.submit(fail)
        writer.close()  # waits for queued jobs
        assert "store: write failed: OperationalError: disk full" in caplog.text


class TestUsageTables:
    def test_checkpoint_is_one_additive_transaction(self, paths: StorePaths) -> None:
        """CAP-14: counters absolute, minute/day/month additive; a failed batch changes nothing."""
        from jkbms2mqtt.energy import EnergyTotals
        from jkbms2mqtt.store import AggRow, CounterRow, GapRow, UsageBatch

        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([1]).state())
        one = EnergyTotals(1.0, 2.0, 0.05, 0.1, 60.0, 0.0)
        batch = UsageBatch(
            tz="Europe/Amsterdam",
            counters=(CounterRow("p001", T0, one, T0 + timedelta(minutes=1)),),
            minutes=(AggRow("p001", T0.isoformat(), one),),
            days=(AggRow("p001", "2026-12-01", one),),
            months=(AggRow("p001", "2026-12", one),),
            gaps=(GapRow("p001", T0, T0 + timedelta(seconds=30), "restart"),),
            meta={"usage_pack:p001": "{}"},
            purge_minutes_before=T0 - timedelta(hours=48),
        )
        store.save_usage(batch)
        store.save_usage(batch)
        assert store.load_counters()["p001"].totals == one
        (minute,) = store.load_minutes(T0)
        assert minute.totals == one + one
        assert store.load_minutes(T0 + timedelta(minutes=1)) == []
        assert list(store.conn.execute("SELECT discharged_ah, tz FROM day_agg")) == [
            (4.0, "Europe/Amsterdam")]
        assert store.meta_with_prefix("usage_pack:") == {"usage_pack:p001": "{}"}
        store.save_usage(UsageBatch(tz="UTC"))       # nothing to write, nothing to purge
        bad = UsageBatch(tz="UTC", counters=(CounterRow("p001", T0, one + one, None),),
                         gaps=(GapRow("p999", None, T0, "x"),))
        with pytest.raises(sqlite3.IntegrityError):
            store.save_usage(bad)
        assert store.load_counters()["p001"].totals == one
        store.close()

    @pytest.mark.parametrize("import_first", [True, False])
    def test_live_and_imported_months_add_up_in_either_order(
        self, paths: StorePaths, import_first: bool
    ) -> None:
        """One key format (``day_key`` / ``month_key``), one additive write for every writer:
        an imported day is never overwritten and the month holds both, whatever came first."""
        from datetime import date

        from jkbms2mqtt.energy import EnergyTotals
        from jkbms2mqtt.store import AggRow, UsageBatch, day_key, month_key

        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([1]).state())
        nov10, nov30 = date(2026, 11, 10), date(2026, 11, 30)
        assert (day_key(nov10), month_key(nov10)) == ("2026-11-10", "2026-11")
        live = UsageBatch(tz="Europe/Amsterdam",
                          days=(AggRow("p001", day_key(nov30), EnergyTotals(discharged_kwh=1.0)),),
                          months=(AggRow("p001", month_key(nov30), EnergyTotals(discharged_kwh=1.0)),))

        def imported() -> None:
            with store.transaction():
                store.add_aggregates("day", "Europe/Amsterdam",
                                     [AggRow("p001", day_key(nov10), EnergyTotals(discharged_kwh=5.0))],
                                     source="import:1")
                store.add_aggregates("month", "Europe/Amsterdam",
                                     [AggRow("p001", month_key(nov10), EnergyTotals(discharged_kwh=5.0))],
                                     source="import:1")

        for step in ((imported, lambda: store.save_usage(live)) if import_first
                     else (lambda: store.save_usage(live), imported)):
            step()
        store.save_usage(live)                       # live goes on in the same month
        days = {row.key: (row.totals.discharged_kwh, src) for row, src in store.load_aggregates("day", "p001")}
        assert days == {"2026-11-10": (5.0, "import:1"), "2026-11-30": (2.0, "live")}
        ((month, _),) = store.load_aggregates("month", "p001")
        assert (month.key, month.totals.discharged_kwh) == ("2026-11", 7.0)
        store.close()

    def test_runs_and_segments(self, paths: StorePaths) -> None:
        from jkbms2mqtt.store import RunRow, SegmentRow

        store = Store.open(paths, now=T0)
        store.save_catalog(catalog_with([1]).state())
        seg = SegmentRow(1, T0, None, '["p001"]', "soc_dc_estimate_v1", "start", '{"members":[]}')
        store.save_segment(seg)
        store.save_segment(replace(seg, end_utc=T0 + timedelta(days=1)))
        run = RunRow(1, "p001", "soc_dc_estimate_v1", True, None, T0, T0 + timedelta(hours=5),
                     95, 15, 12.6, 0.0, 15.75, 1.0, 1, "{}", T0 + timedelta(hours=6))
        assert store.insert_run(run) == 1
        assert store.load_runs() == [run]
        # Without an id the store assigns the next one, so writers never collide.
        assert store.insert_run(replace(run, run_id=None, import_id=None)) == 2
        assert store.load_segments() == [replace(seg, end_utc=T0 + timedelta(days=1))]
        store.close()
