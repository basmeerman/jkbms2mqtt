"""SQLite store for the pack catalog, measured energy and capacity runs (contract C2).

One file, ``/data/bbc.sqlite3``, in WAL mode, written by one thread
(``StoreWriter``). The schema version is ``PRAGMA user_version``; migrations
run in code, each in one transaction, after a copy of the database to
``/data/bbc.pre-v<N>.sqlite3``.

Backup and recovery (PLAN §8):

- ``python3 -m jkbms2mqtt.store snapshot`` (the add-on's ``backup_pre``)
  writes a consistent copy through SQLite's online backup API to
  ``/data/bbc.snapshot.sqlite3``. The live file and its ``-wal`` / ``-shm``
  are excluded from Home Assistant backups, so a backup holds exactly that one
  consistent file, taken without stopping the add-on.
- Once a day the same copy goes to ``/config/bbc.snapshot.sqlite3`` (the
  add-on's own ``addon_configs`` folder), which survives an uninstall.
- At start: the live database, else the ``/data`` snapshot, else the
  ``/config`` snapshot, else an empty database. A restore records a gap so
  energy integration never bridges the time the snapshot missed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sqlite3
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import Enum, unique
from pathlib import Path
from typing import Final, Literal

from jkbms2mqtt.catalog import Binding, CatalogState, PackRecord
from jkbms2mqtt.energy import EnergyTotals

logger = logging.getLogger(__name__)

SCHEMA_VERSION: Final = 1
DAY_S: Final = 86400.0

# Schema v1 holds every table of PLAN §3 so later phases need no migration.
# Times are ISO 8601 UTC text; energy in Ah / kWh; durations in seconds.
SCHEMA_V1: Final[tuple[str, ...]] = (
    """CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL)""",
    """CREATE TABLE packs (
        pack_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_utc TEXT NOT NULL,
        sort_key INTEGER NOT NULL,
        expected INTEGER NOT NULL DEFAULT 1,
        archived INTEGER NOT NULL DEFAULT 0,
        serial TEXT,
        identity_conflict INTEGER NOT NULL DEFAULT 0,
        conflict_serial TEXT,
        cell_count INTEGER,
        nominal_capacity_ah REAL,
        last_seen_utc TEXT,
        cycle_s REAL)""",
    """CREATE TABLE bindings (
        binding_id INTEGER PRIMARY KEY,
        pack_id TEXT NOT NULL REFERENCES packs(pack_id),
        bus_address INTEGER NOT NULL,
        bms_name TEXT NOT NULL,
        valid_from_utc TEXT NOT NULL,
        valid_to_utc TEXT,
        reason TEXT NOT NULL)""",
    """CREATE UNIQUE INDEX bindings_one_open_per_address
        ON bindings(bus_address) WHERE valid_to_utc IS NULL""",
    # Bank composition / measuring profile over time (CAP-13 trend segments).
    """CREATE TABLE config_segments (
        segment_id INTEGER PRIMARY KEY,
        start_utc TEXT NOT NULL,
        end_utc TEXT,
        pack_ids TEXT NOT NULL,
        profile TEXT,
        reason TEXT NOT NULL,
        details TEXT)""",
    # Lasting integrals per pack since monitoring start; never reset by the BMS.
    """CREATE TABLE counters (
        pack_id TEXT PRIMARY KEY REFERENCES packs(pack_id),
        monitoring_start_utc TEXT NOT NULL,
        charged_ah REAL NOT NULL DEFAULT 0,
        discharged_ah REAL NOT NULL DEFAULT 0,
        charged_kwh REAL NOT NULL DEFAULT 0,
        discharged_kwh REAL NOT NULL DEFAULT 0,
        covered_s REAL NOT NULL DEFAULT 0,
        gap_s REAL NOT NULL DEFAULT 0,
        checkpoint_utc TEXT)""",
    """CREATE TABLE minute_agg (
        pack_id TEXT NOT NULL REFERENCES packs(pack_id),
        minute_utc TEXT NOT NULL,
        charged_ah REAL NOT NULL DEFAULT 0,
        discharged_ah REAL NOT NULL DEFAULT 0,
        charged_kwh REAL NOT NULL DEFAULT 0,
        discharged_kwh REAL NOT NULL DEFAULT 0,
        covered_s REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (pack_id, minute_utc))""",
    # Calendar day in the Home Assistant time zone (23 / 25 h days at DST).
    """CREATE TABLE day_agg (
        pack_id TEXT NOT NULL REFERENCES packs(pack_id),
        day TEXT NOT NULL,
        tz TEXT NOT NULL,
        charged_ah REAL NOT NULL DEFAULT 0,
        discharged_ah REAL NOT NULL DEFAULT 0,
        charged_kwh REAL NOT NULL DEFAULT 0,
        discharged_kwh REAL NOT NULL DEFAULT 0,
        covered_s REAL NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'live',
        PRIMARY KEY (pack_id, day))""",
    """CREATE TABLE month_agg (
        pack_id TEXT NOT NULL REFERENCES packs(pack_id),
        month TEXT NOT NULL,
        tz TEXT NOT NULL,
        charged_ah REAL NOT NULL DEFAULT 0,
        discharged_ah REAL NOT NULL DEFAULT 0,
        charged_kwh REAL NOT NULL DEFAULT 0,
        discharged_kwh REAL NOT NULL DEFAULT 0,
        covered_s REAL NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'live',
        PRIMARY KEY (pack_id, month))""",
    # Capacity runs, accepted and rejected (with reason), per profile.
    """CREATE TABLE runs (
        run_id INTEGER PRIMARY KEY,
        pack_id TEXT NOT NULL REFERENCES packs(pack_id),
        profile TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('accepted', 'rejected')),
        reason TEXT,
        direction TEXT,
        start_utc TEXT NOT NULL,
        end_utc TEXT NOT NULL,
        soc_start_pct REAL,
        soc_end_pct REAL,
        energy_kwh REAL,
        charge_ah REAL,
        estimate_kwh REAL,
        coverage REAL,
        segment_id INTEGER REFERENCES config_segments(segment_id),
        import_id INTEGER REFERENCES imports(import_id),
        details TEXT,
        created_utc TEXT NOT NULL)""",
    """CREATE TABLE imports (
        import_id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        created_utc TEXT NOT NULL,
        pack_id TEXT REFERENCES packs(pack_id),
        period_start_utc TEXT,
        period_end_utc TEXT,
        status TEXT NOT NULL,
        details TEXT)""",
    # Intervals energy integration must not bridge: restores, outages.
    """CREATE TABLE gaps (
        gap_id INTEGER PRIMARY KEY,
        pack_id TEXT REFERENCES packs(pack_id),
        start_utc TEXT,
        end_utc TEXT NOT NULL,
        reason TEXT NOT NULL)""",
)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA_V1:
        conn.execute(statement)


Migration = Callable[[sqlite3.Connection], None]
MIGRATIONS: Final[Mapping[int, Migration]] = {1: _migrate_v1}


class StoreError(RuntimeError):
    """The store cannot be used; the bridge runs on without it."""


@unique
class RestoreSource(str, Enum):
    LIVE = "live"
    DATA_SNAPSHOT = "data_snapshot"
    CONFIG_SNAPSHOT = "config_snapshot"
    EMPTY = "empty"


@dataclass(frozen=True)
class StorePaths:
    live: Path = Path("/data/bbc.sqlite3")
    data_snapshot: Path = Path("/data/bbc.snapshot.sqlite3")
    config_snapshot: Path = Path("/config/bbc.snapshot.sqlite3")

    def pre_migration(self, version: int) -> Path:
        return self.live.with_name(f"bbc.pre-v{version}.sqlite3")

    def sidecars(self) -> tuple[Path, Path]:
        return (Path(f"{self.live}-wal"), Path(f"{self.live}-shm"))


def day_key(day: date) -> str:
    """``day_agg.day``: the local calendar day, ``YYYY-MM-DD``."""
    return day.isoformat()


def month_key(day: date) -> str:
    """``month_agg.month``: the local calendar month of ``day``, ``YYYY-MM``."""
    return day.strftime("%Y-%m")


AggKind = Literal["day", "month"]
_AGG_TABLES: Final[Mapping[str, tuple[str, str]]] = {
    "day": ("day_agg", "day"), "month": ("month_agg", "month")}
# Minute, day and month rows only ever grow: every writer (live checkpoints, history
# import) adds to what is stored, so neither can overwrite the other's usage.
_ADD: Final = (
    "charged_ah=charged_ah+excluded.charged_ah, "
    "discharged_ah=discharged_ah+excluded.discharged_ah, "
    "charged_kwh=charged_kwh+excluded.charged_kwh, "
    "discharged_kwh=discharged_kwh+excluded.discharged_kwh, "
    "covered_s=covered_s+excluded.covered_s"
)


def _iso(when: datetime | None) -> str | None:
    return None if when is None else when.astimezone(UTC).isoformat()


def _dt(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def _connect(path: Path) -> sqlite3.Connection:
    # Autocommit: every transaction is explicit (BEGIN ... COMMIT).
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10.0)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def user_version(conn: sqlite3.Connection) -> int:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    return int(version)


def copy_database(source: sqlite3.Connection, dest: Path) -> None:
    """Consistent copy of ``source`` to ``dest`` (online backup API, atomic rename).

    The copy is a self-contained rollback-journal file — no ``-wal`` beside
    it — so it can be put in a backup or moved around as one file.
    """
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")
    finally:
        target.close()
    tmp.replace(dest)


def _probe(path: Path, target: int) -> int | None:
    """``user_version`` of a usable database file at ``path``, else ``None``.

    Usable: it opens, passes ``quick_check``, and holds a schema (version
    >= 1). A version newer than ``target`` raises: that data belongs to a
    newer add-on and must not be replaced by an older copy.
    """
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            (check,) = conn.execute("PRAGMA quick_check").fetchone()
            version = user_version(conn)
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        logger.warning("store: %s is unusable: %s", path, exc)
        return None
    if check != "ok":
        logger.warning("store: %s failed its integrity check: %s", path, check)
        return None
    if version > target:
        raise StoreError(
            f"{path} has schema v{version}, newer than this add-on's v{target}. "
            f"Update the add-on, or restore {path.with_name(f'bbc.pre-v{version}.sqlite3')}"
        )
    return version if version >= 1 else None


def migrate(
    conn: sqlite3.Connection,
    paths: StorePaths,
    *,
    migrations: Mapping[int, Migration] = MIGRATIONS,
    target: int = SCHEMA_VERSION,
) -> int:
    """Bring ``conn`` to schema ``target``; returns the version it started at.

    A database that holds a schema is first copied to
    ``bbc.pre-v<target>.sqlite3`` — the way back for an older add-on. Each
    step runs in one transaction together with its ``user_version`` bump, so
    a failed step leaves the previous version intact.
    """
    start = user_version(conn)
    if start >= target:
        return start
    if start >= 1:
        copy_database(conn, paths.pre_migration(target))
        logger.info("store: copied schema v%d to %s before migrating", start, paths.pre_migration(target))
    for version in range(start + 1, target + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            migrations[version](conn)
            conn.execute(f"PRAGMA user_version = {version:d}")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        logger.info("store: migrated to schema v%d", version)
    return start


@dataclass(frozen=True)
class CounterRow:
    """Lasting integrals of one pack, as of ``checkpoint_utc``."""

    pack_id: str
    monitoring_start_utc: datetime
    totals: EnergyTotals
    checkpoint_utc: datetime | None


@dataclass(frozen=True)
class AggRow:
    """Energy of one pack in one bucket: a UTC minute, a local day or month (ISO text key)."""

    pack_id: str
    key: str
    totals: EnergyTotals


@dataclass(frozen=True)
class GapRow:
    pack_id: str | None
    start_utc: datetime | None
    end_utc: datetime
    reason: str


@dataclass(frozen=True)
class UsageBatch:
    """Everything one checkpoint writes (``Store.save_usage``)."""

    tz: str
    counters: tuple[CounterRow, ...] = ()
    minutes: tuple[AggRow, ...] = ()
    days: tuple[AggRow, ...] = ()
    months: tuple[AggRow, ...] = ()
    gaps: tuple[GapRow, ...] = ()
    meta: Mapping[str, str] = field(default_factory=dict)
    purge_minutes_before: datetime | None = None


@dataclass(frozen=True)
class RunRow:
    """A capacity run (accepted or rejected); ``details`` is the full result as JSON
    (``usage.run_row``). ``run_id`` ``None``: the store assigns it."""

    run_id: int | None
    pack_id: str
    profile: str
    accepted: bool
    reason: str | None
    start_utc: datetime
    end_utc: datetime
    soc_start_pct: float
    soc_end_pct: float
    energy_kwh: float           # net discharged kWh
    charge_ah: float            # Ah charged within the run
    estimate_kwh: float | None
    coverage: float | None
    segment_id: int | None
    details: str
    created_utc: datetime
    import_id: int | None = None   # set for a run from a history import


@dataclass(frozen=True)
class ImportRow:
    """Provenance of one history import (``imports``); ``details`` is JSON."""

    source: str
    created_utc: datetime
    pack_id: str
    period_start_utc: datetime
    period_end_utc: datetime
    status: str
    details: str


@dataclass(frozen=True)
class SegmentRow:
    """A configuration segment; ``pack_ids`` and ``details`` are JSON."""

    segment_id: int
    start_utc: datetime
    end_utc: datetime | None
    pack_ids: str
    profile: str
    reason: str
    details: str


def _energy(t: EnergyTotals) -> tuple[float, float, float, float]:
    return (t.charged_ah, t.discharged_ah, t.charged_kwh, t.discharged_kwh)


class Store:
    """The open database. Not thread-safe: use it from one thread (``StoreWriter``)."""

    def __init__(self, conn: sqlite3.Connection, paths: StorePaths, restored_from: RestoreSource) -> None:
        self.conn = conn
        self.paths = paths
        self.restored_from = restored_from

    @classmethod
    def open(
        cls,
        paths: StorePaths | None = None,
        *,
        now: datetime,
        migrations: Mapping[int, Migration] = MIGRATIONS,
        target: int = SCHEMA_VERSION,
    ) -> Store:
        """Open the live database, restoring it if needed (see module docstring)."""
        paths = paths or StorePaths()
        paths.live.parent.mkdir(parents=True, exist_ok=True)
        source = RestoreSource.LIVE
        if _probe(paths.live, target) is None:
            _set_aside(paths, now)
            # A -wal left without its database would be replayed into the new one.
            for sidecar in paths.sidecars():
                sidecar.unlink(missing_ok=True)
            source = _restore(paths, target)
        conn = _connect(paths.live)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            migrate(conn, paths, migrations=migrations, target=target)
            store = cls(conn, paths, source)
            store._after_open(now)
        except BaseException:
            conn.close()
            raise
        return store

    def _after_open(self, now: datetime) -> None:
        if self.restored_from is RestoreSource.EMPTY:
            self.set_meta("created_utc", _iso(now) or "")
            return
        if self.restored_from is RestoreSource.LIVE:
            return
        snapshot_utc = self.get_meta("snapshot_utc")
        self.conn.execute(
            "INSERT INTO gaps (pack_id, start_utc, end_utc, reason) VALUES (NULL, ?, ?, ?)",
            (snapshot_utc, _iso(now), f"restore:{self.restored_from.value}"),
        )
        self.set_meta("restored_from", self.restored_from.value)
        self.set_meta("restored_utc", _iso(now) or "")

    def close(self) -> None:
        self.conn.close()

    # -- meta -----------------------------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def gaps(self) -> list[tuple[str | None, str | None, str, str]]:
        """``(pack_id, start_utc, end_utc, reason)`` of every recorded gap."""
        return [
            (row[0], row[1], row[2], row[3])
            for row in self.conn.execute(
                "SELECT pack_id, start_utc, end_utc, reason FROM gaps ORDER BY gap_id"
            )
        ]

    # -- catalog --------------------------------------------------------------------

    def load_catalog(self) -> CatalogState:
        packs = tuple(
            PackRecord(
                pack_id=r[0], name=r[1], created_utc=datetime.fromisoformat(r[2]), sort_key=r[3],
                expected=bool(r[4]), archived=bool(r[5]), serial=r[6],
                identity_conflict=bool(r[7]), conflict_serial=r[8], cell_count=r[9],
                nominal_capacity_ah=r[10], last_seen_utc=_dt(r[11]), cycle_s=r[12],
            )
            for r in self.conn.execute(
                "SELECT pack_id, name, created_utc, sort_key, expected, archived, serial, "
                "identity_conflict, conflict_serial, cell_count, nominal_capacity_ah, "
                "last_seen_utc, cycle_s FROM packs ORDER BY sort_key, pack_id"
            )
        )
        bindings = tuple(
            Binding(
                binding_id=r[0], pack_id=r[1], bus_address=r[2], bms_name=r[3],
                valid_from_utc=datetime.fromisoformat(r[4]), valid_to_utc=_dt(r[5]), reason=r[6],
            )
            for r in self.conn.execute(
                "SELECT binding_id, pack_id, bus_address, bms_name, valid_from_utc, "
                "valid_to_utc, reason FROM bindings ORDER BY binding_id"
            )
        )
        return CatalogState(
            packs=packs,
            bindings=bindings,
            next_pack_number=int(self.get_meta("next_pack_number") or 1),
            seeded=self.get_meta("catalog_seeded") == "1",
        )

    def save_catalog(self, state: CatalogState) -> None:
        """Write the whole catalog in one transaction (it is a few rows)."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.executemany(
                "INSERT INTO packs (pack_id, name, created_utc, sort_key, expected, archived, "
                "serial, identity_conflict, conflict_serial, cell_count, nominal_capacity_ah, "
                "last_seen_utc, cycle_s) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(pack_id) DO UPDATE SET name=excluded.name, "
                "sort_key=excluded.sort_key, expected=excluded.expected, "
                "archived=excluded.archived, serial=excluded.serial, "
                "identity_conflict=excluded.identity_conflict, "
                "conflict_serial=excluded.conflict_serial, cell_count=excluded.cell_count, "
                "nominal_capacity_ah=excluded.nominal_capacity_ah, "
                "last_seen_utc=excluded.last_seen_utc, cycle_s=excluded.cycle_s",
                [
                    (p.pack_id, p.name, _iso(p.created_utc), p.sort_key, int(p.expected),
                     int(p.archived), p.serial, int(p.identity_conflict), p.conflict_serial,
                     p.cell_count, p.nominal_capacity_ah, _iso(p.last_seen_utc), p.cycle_s)
                    for p in state.packs
                ],
            )
            # Closing a binding and opening another on its address happen
            # together; write the closed ones first so the partial unique index
            # never sees two open bindings on one address.
            ordered = sorted(state.bindings, key=lambda b: (b.valid_to_utc is None, b.binding_id))
            self.conn.executemany(
                "INSERT INTO bindings (binding_id, pack_id, bus_address, bms_name, "
                "valid_from_utc, valid_to_utc, reason) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(binding_id) DO UPDATE SET valid_to_utc=excluded.valid_to_utc",
                [
                    (b.binding_id, b.pack_id, b.bus_address, b.bms_name,
                     _iso(b.valid_from_utc), _iso(b.valid_to_utc), b.reason)
                    for b in ordered
                ],
            )
            self.set_meta("next_pack_number", str(state.next_pack_number))
            self.set_meta("catalog_seeded", "1" if state.seeded else "0")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # -- usage and capacity (usage.py) ----------------------------------------------

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """One write transaction; rolled back when the block raises."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def save_usage(self, batch: UsageBatch) -> None:
        """One closed-minute checkpoint, in one transaction (PLAN §8).

        Counters are written as absolute values; minute / day / month rows are
        *added* to what is stored, so a partial minute written at shutdown and
        the rest of it after the restart never count anything twice.
        """
        with self.transaction():
            self.conn.executemany(
                "INSERT INTO counters (pack_id, monitoring_start_utc, charged_ah, discharged_ah, "
                "charged_kwh, discharged_kwh, covered_s, gap_s, checkpoint_utc) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(pack_id) DO UPDATE SET "
                "charged_ah=excluded.charged_ah, discharged_ah=excluded.discharged_ah, "
                "charged_kwh=excluded.charged_kwh, discharged_kwh=excluded.discharged_kwh, "
                "covered_s=excluded.covered_s, gap_s=excluded.gap_s, "
                "checkpoint_utc=excluded.checkpoint_utc",
                [
                    (c.pack_id, _iso(c.monitoring_start_utc), *_energy(c.totals), c.totals.covered_s,
                     c.totals.gap_s, _iso(c.checkpoint_utc))
                    for c in batch.counters
                ],
            )
            self.conn.executemany(
                "INSERT INTO minute_agg (pack_id, minute_utc, charged_ah, discharged_ah, charged_kwh, "
                f"discharged_kwh, covered_s) VALUES (?,?,?,?,?,?,?) "
                f"ON CONFLICT(pack_id, minute_utc) DO UPDATE SET {_ADD}",
                [(r.pack_id, r.key, *_energy(r.totals), r.totals.covered_s) for r in batch.minutes],
            )
            self.add_aggregates("day", batch.tz, batch.days)
            self.add_aggregates("month", batch.tz, batch.months)
            self.conn.executemany(
                "INSERT INTO gaps (pack_id, start_utc, end_utc, reason) VALUES (?,?,?,?)",
                [(g.pack_id, _iso(g.start_utc), _iso(g.end_utc), g.reason) for g in batch.gaps],
            )
            for key, value in batch.meta.items():
                self.set_meta(key, value)
            if batch.purge_minutes_before is not None:
                self.conn.execute(
                    "DELETE FROM minute_agg WHERE minute_utc < ?", (_iso(batch.purge_minutes_before),)
                )

    def add_aggregates(self, kind: AggKind, tz: str, rows: Sequence[AggRow], *, source: str = "live") -> None:
        """Add ``rows`` (keys from ``day_key`` / ``month_key``) to the day or month table.

        Additive for every writer: a row that exists keeps its ``source`` and grows.
        """
        table, column = _AGG_TABLES[kind]
        self.conn.executemany(
            f"INSERT INTO {table} (pack_id, {column}, tz, charged_ah, discharged_ah, charged_kwh, "
            f"discharged_kwh, covered_s, source) VALUES (?,?,?,?,?,?,?,?,?) "
            f"ON CONFLICT(pack_id, {column}) DO UPDATE SET {_ADD}",
            [(r.pack_id, r.key, tz, *_energy(r.totals), r.totals.covered_s, source) for r in rows],
        )

    def load_aggregates(self, kind: AggKind, pack_id: str) -> list[tuple[AggRow, str]]:
        """``(row, source)`` of one pack's day or month rows, oldest first."""
        table, column = _AGG_TABLES[kind]
        return [
            (AggRow(pack_id, r[0], EnergyTotals(r[1], r[2], r[3], r[4], r[5])), str(r[6]))
            for r in self.conn.execute(
                f"SELECT {column}, charged_ah, discharged_ah, charged_kwh, discharged_kwh, covered_s, "
                f"source FROM {table} WHERE pack_id = ? ORDER BY {column}",
                (pack_id,),
            )
        ]

    def load_counters(self) -> dict[str, CounterRow]:
        return {
            r[0]: CounterRow(
                pack_id=r[0], monitoring_start_utc=datetime.fromisoformat(r[1]),
                totals=EnergyTotals(r[2], r[3], r[4], r[5], r[6], r[7]), checkpoint_utc=_dt(r[8]),
            )
            for r in self.conn.execute(
                "SELECT pack_id, monitoring_start_utc, charged_ah, discharged_ah, charged_kwh, "
                "discharged_kwh, covered_s, gap_s, checkpoint_utc FROM counters"
            )
        }

    def load_minutes(self, since_utc: datetime) -> list[AggRow]:
        """Minute rows from ``since_utc`` on, oldest first."""
        return [
            AggRow(r[0], r[1], EnergyTotals(r[2], r[3], r[4], r[5], r[6]))
            for r in self.conn.execute(
                "SELECT pack_id, minute_utc, charged_ah, discharged_ah, charged_kwh, discharged_kwh, "
                "covered_s FROM minute_agg WHERE minute_utc >= ? ORDER BY minute_utc, pack_id",
                (_iso(since_utc),),
            )
        ]

    def first_minute(self, pack_id: str) -> datetime | None:
        """The oldest minute row of ``pack_id`` still stored."""
        (first,) = self.conn.execute(
            "SELECT min(minute_utc) FROM minute_agg WHERE pack_id = ?", (pack_id,)
        ).fetchone()
        return _dt(first)

    def insert_run(self, run: RunRow) -> int:
        """Store a run; returns its ``run_id`` (assigned here when ``run.run_id`` is ``None``)."""
        cur = self.conn.execute(
            "INSERT INTO runs (run_id, pack_id, profile, status, reason, direction, start_utc, "
            "end_utc, soc_start_pct, soc_end_pct, energy_kwh, charge_ah, estimate_kwh, coverage, "
            "segment_id, import_id, details, created_utc) "
            "VALUES (?,?,?,?,?,'discharge',?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.run_id, run.pack_id, run.profile, "accepted" if run.accepted else "rejected",
             run.reason, _iso(run.start_utc), _iso(run.end_utc), run.soc_start_pct, run.soc_end_pct,
             run.energy_kwh, run.charge_ah, run.estimate_kwh, run.coverage, run.segment_id,
             run.import_id, run.details, _iso(run.created_utc)),
        )
        return int(cur.lastrowid or 0)

    def insert_import(self, row: ImportRow) -> int:
        """Record a history import; returns its ``import_id``."""
        cur = self.conn.execute(
            "INSERT INTO imports (source, created_utc, pack_id, period_start_utc, period_end_utc, "
            "status, details) VALUES (?,?,?,?,?,?,?)",
            (row.source, _iso(row.created_utc), row.pack_id, _iso(row.period_start_utc),
             _iso(row.period_end_utc), row.status, row.details),
        )
        return int(cur.lastrowid or 0)

    def load_runs(self) -> list[RunRow]:
        """Every capacity run in ``run_id`` order (an imported run can be older than live
        runs stored before it); the full result is in ``details``."""
        return [
            RunRow(
                run_id=r[0], pack_id=r[1], profile=r[2], accepted=r[3] == "accepted", reason=r[4],
                start_utc=datetime.fromisoformat(r[5]), end_utc=datetime.fromisoformat(r[6]),
                soc_start_pct=r[7], soc_end_pct=r[8], energy_kwh=r[9], charge_ah=r[10],
                estimate_kwh=r[11], coverage=r[12], segment_id=r[13], details=r[14],
                created_utc=datetime.fromisoformat(r[15]), import_id=r[16],
            )
            for r in self.conn.execute(
                "SELECT run_id, pack_id, profile, status, reason, start_utc, end_utc, soc_start_pct, "
                "soc_end_pct, energy_kwh, charge_ah, estimate_kwh, coverage, segment_id, details, "
                "created_utc, import_id FROM runs ORDER BY run_id"
            )
        ]

    def save_segment(self, segment: SegmentRow) -> None:
        """Insert a configuration segment, or update it (its end, refined members)."""
        self.conn.execute(
            "INSERT INTO config_segments (segment_id, start_utc, end_utc, pack_ids, profile, reason, "
            "details) VALUES (?,?,?,?,?,?,?) ON CONFLICT(segment_id) DO UPDATE SET "
            "end_utc=excluded.end_utc, pack_ids=excluded.pack_ids, details=excluded.details",
            (segment.segment_id, _iso(segment.start_utc), _iso(segment.end_utc), segment.pack_ids,
             segment.profile, segment.reason, segment.details),
        )

    def load_segments(self) -> list[SegmentRow]:
        return [
            SegmentRow(r[0], datetime.fromisoformat(r[1]), _dt(r[2]), r[3], r[4], r[5], r[6])
            for r in self.conn.execute(
                "SELECT segment_id, start_utc, end_utc, pack_ids, profile, reason, details "
                "FROM config_segments ORDER BY segment_id"
            )
        ]

    def meta_with_prefix(self, prefix: str) -> dict[str, str]:
        return {
            str(k): str(v)
            for k, v in self.conn.execute(
                "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
            )
        }

    # -- snapshots ------------------------------------------------------------------

    def snapshot(self, dest: Path, *, now: datetime) -> None:
        """Consistent copy of the live database to ``dest``, stamped with ``now``."""
        take_snapshot(self.paths.live, dest, now=now)

    def maybe_daily_snapshot(self, now: datetime) -> bool:
        """Copy to the ``/config`` snapshot when it is missing or a day old.

        Failures (no ``addon_config`` map in a standalone container) are logged.
        """
        dest = self.paths.config_snapshot
        try:
            if dest.is_file() and now.timestamp() - dest.stat().st_mtime < DAY_S:
                return False
            self.snapshot(dest, now=now)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("store: daily snapshot to %s failed: %s", dest, exc)
            return False
        logger.info("store: daily snapshot written to %s", dest)
        return True


def take_snapshot(live: Path, dest: Path, *, now: datetime) -> None:
    """Online-backup copy of the database at ``live`` to ``dest``.

    Safe while the add-on writes: the backup API copies a consistent state
    under a read transaction, from a connection of its own.
    """
    source = sqlite3.connect(f"file:{live}?mode=ro", uri=True, timeout=10.0)
    try:
        copy_database(source, dest)
    finally:
        source.close()
    stamp = sqlite3.connect(dest, isolation_level=None)
    try:
        stamp.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('snapshot_utc', ?)", (_iso(now),)
        )
    finally:
        stamp.close()


def _set_aside(paths: StorePaths, now: datetime) -> None:
    """Move an unusable live database (and its sidecars) out of the way, keeping it."""
    if not paths.live.exists():
        return
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    aside = paths.live.with_name(f"bbc.unusable-{stamp}.sqlite3")
    paths.live.replace(aside)
    for sidecar in paths.sidecars():
        if sidecar.exists():
            sidecar.replace(Path(f"{aside}{sidecar.name.removeprefix(paths.live.name)}"))
    logger.warning("store: unusable database moved to %s", aside)


def _restore(paths: StorePaths, target: int) -> RestoreSource:
    """Put the newest usable snapshot in place of the missing live database."""
    for source, candidate in (
        (RestoreSource.DATA_SNAPSHOT, paths.data_snapshot),
        (RestoreSource.CONFIG_SNAPSHOT, paths.config_snapshot),
    ):
        try:
            usable = _probe(candidate, target) is not None
        except StoreError as exc:
            logger.warning("store: skipping %s: %s", candidate, exc)
            continue
        if not usable:
            continue
        src = sqlite3.connect(f"file:{candidate}?mode=ro", uri=True)
        try:
            copy_database(src, paths.live)
        finally:
            src.close()
        logger.warning(
            "store: no live database; restored from %s. Energy counting resumes with a "
            "gap for the time since that snapshot", candidate,
        )
        return source
    return RestoreSource.EMPTY


# -- single writer ---------------------------------------------------------------------


class StoreWriter:
    """Runs every store call on one dedicated thread, in submission order."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bbc-store")

    def submit(self, fn: Callable[[Store], object]) -> Future[object]:
        """Queue ``fn(store)``; a failure is logged, never raised to the caller."""
        future = self._executor.submit(fn, self.store)
        future.add_done_callback(_log_failure)
        return future

    async def run[T](self, fn: Callable[[Store], T]) -> T:
        """Run ``fn(store)`` on the writer thread and await its result."""
        return await asyncio.get_running_loop().run_in_executor(self._executor, fn, self.store)

    def close(self) -> None:
        """Finish queued work, then close the database."""
        self._executor.submit(self.store.close)
        self._executor.shutdown(wait=True)


def save_job(state: CatalogState) -> Callable[[Store], None]:
    """A writer job saving ``state`` — taken on the event loop, written on the writer."""
    return lambda store: store.save_catalog(state)


def _log_failure(future: Future[object]) -> None:
    exc = future.exception()
    if exc is not None:
        logger.error("store: write failed: %s: %s", type(exc).__name__, exc)


# -- CLI: python -m jkbms2mqtt.store snapshot ----------------------------------------------


def main(
    argv: Sequence[str] | None = None, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> int:
    """``snapshot``: consistent copy for a Home Assistant backup (``backup_pre``)."""
    parser = argparse.ArgumentParser(prog="python -m jkbms2mqtt.store")
    parser.add_argument("command", choices=["snapshot"])
    parser.add_argument("--db", type=Path, default=StorePaths().live)
    parser.add_argument("--out", type=Path, default=StorePaths().data_snapshot)
    args = parser.parse_args(argv)
    live: Path = args.db
    out: Path = args.out
    if not live.is_file():
        print(f"no database at {live}; nothing to snapshot")
        return 0
    try:
        take_snapshot(live, out, now=now())
    except (OSError, sqlite3.Error) as exc:
        print(f"snapshot of {live} failed: {exc}", file=sys.stderr)
        return 1
    print(f"snapshot of {live} written to {out}")
    return 0


if __name__ == "__main__":  # pragma: no cover - entrypoint
    with contextlib.suppress(KeyboardInterrupt):
        raise SystemExit(main())
