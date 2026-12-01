"""Hourly usage totals as Home Assistant long-term (external) statistics (contract C8).

Per pack ``jkbms2mqtt:<pack_id>_charged_energy`` / ``_discharged_energy`` (kWh) and
``_charged_capacity`` / ``_discharged_capacity`` (Ah); for the bank
``jkbms2mqtt:bank_charged_energy`` / ``_discharged_energy`` (kWh). Every statistic has
``has_sum``: its ``sum`` is the cumulative recorded usage at the *end* of the hour that
starts at ``start``, and ``state`` repeats it. The card reads them with
``recorder/statistics_during_period`` (``types: ["change"]``). They survive Recorder
purges, uninstalls of this add-on and the loss of ``/data`` (PLAN §8 "Alles weg").

Derivation. Home Assistant long-term statistics are hourly; the store keeps UTC
minutes (``minute_agg``) for 48 h and local days forever. Hours are therefore derived
from minutes while those exist, and each hour is exported once it is complete
(``hour end + settle_s``, so the minute writer has flushed it):

- A cursor per statistic in the store's ``meta`` (``ha_statistics:<statistic_id>`` =
  ``{"hour", "sum"}``) holds the last exported hour and its sum. Export resumes after
  it, so after a restart nothing is exported twice and nothing is rewritten.
- Before exporting, the last row Home Assistant already holds is read back. If it is
  later than the cursor (a crash between sending and saving the cursor, a store
  restored from an older snapshot, a store lost altogether) export continues after
  *that* row and from *its* sum — an exported hour is never rewritten and the sum
  never drops.
- An hour without any minute row (a measurement gap, the add-on stopped) is exported
  with an unchanged sum: no usage is invented and a gap is never presented as zero
  use with full coverage — coverage lives in the store, not in the statistic. Hours
  older than the minute retention can no longer be derived; they are skipped (sum
  unchanged, logged) and their usage stays in the store's day totals only.
- Re-sending the same hours with the same sums is harmless: Home Assistant updates the
  existing row of an hour (``_import_statistics_with_session``).

An archived pack's statistics stop at its last hour with data (no endless gap rows).

Bank hours sum the packs that belonged to the bank at that hour: the configuration
segment covering the hour (``config_segments.pack_ids``), else every pack marked
expected — archived packs included, so later archiving never rewrites history.

Protocol facts, from Home Assistant core ``0f6a0a7df71f93f57a6a6f76daa6269f64260b0d``:

- ``components/recorder/websocket_api.py`` ``ws_import_statistics``:
  ``recorder/import_statistics`` is ``require_admin``; ``metadata`` requires
  ``has_sum``, ``name``, ``source``, ``statistic_id``, ``unit_of_measurement`` and
  takes ``mean_type`` (``StatisticMeanType``: 0 none, 1 arithmetic, 2 circular) and
  ``unit_class``; without either a deprecation warning says it "will stop working in
  HA Core 2026.11", so both are always sent (``has_mean`` is the deprecated
  predecessor of ``mean_type`` and is not sent). ``stats`` rows take ``start``
  (datetime), ``sum``, ``state`` (and ``mean``/``min``/``max``/``last_reset``). A
  statistic id that is not an entity id goes to ``async_add_external_statistics``.
  The command answers once the job is queued, not when it is written.
- ``components/recorder/statistics.py``: ``VALID_STATISTIC_ID`` (copied below) —
  ``<domain>:<object_id>``, lowercase slugs, no double or edge underscores;
  ``async_add_external_statistics`` requires ``source`` == the domain part;
  ``_async_import_statistics`` rejects naive timestamps and any ``start`` not at the
  top of the hour, and checks ``unit_of_measurement`` against the ``unit_class``
  converter (``energy`` accepts ``kWh``; there is no converter for ``Ah``, so the Ah
  statistics use ``unit_class: null``, which skips the check).
  ``_augment_result_with_change``: ``change`` = sum − the sum of the previous row
  (0 before the first), hence cumulative sums. ``_reduce_statistic``: a day / month
  row carries the last hourly ``sum`` of that period.
- ``components/recorder/models/statistics.py``: ``StatisticMeanType``,
  ``StatisticMetaData`` (``has_mean`` "deprecated … will be removed").
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.ha_ws import (
    WS_TIMEOUT_S,
    AuthFailed,
    CommandError,
    HaWebSocket,
    WsFactory,
    session,
    supervisor_token,
)
from jkbms2mqtt.store import Store, StoreWriter

logger = logging.getLogger(__name__)

DOMAIN: Final = "jkbms2mqtt"
HOUR: Final = timedelta(hours=1)
SETTLE_S: Final = 180.0
MINUTE_RETENTION: Final = timedelta(hours=48)
CURSOR_PREFIX: Final = "ha_statistics:"
EXPORT_INTERVAL_S: Final = 300.0
SUM_DECIMALS: Final = 6
# Far enough back for any Home Assistant install; month rows keep the search small.
SEARCH_START: Final = datetime(2000, 1, 1, tzinfo=UTC)

# components/recorder/statistics.py VALID_STATISTIC_ID (core 0f6a0a7d…).
VALID_STATISTIC_ID: Final = re.compile(r"^(?!.+__)(?!_)[\da-z_]+(?<!_):(?!_)[\da-z_]+(?<!_)$")
MEAN_TYPE_NONE: Final = 0

# object-id suffix -> (EnergyTotals field, unit, unit_class, display name suffix)
PACK_KINDS: Final[tuple[tuple[str, str, str, str | None, str], ...]] = (
    ("charged_energy", "charged_kwh", "kWh", "energy", "charged energy"),
    ("discharged_energy", "discharged_kwh", "kWh", "energy", "discharged energy"),
    ("charged_capacity", "charged_ah", "Ah", None, "charged capacity"),
    ("discharged_capacity", "discharged_ah", "Ah", None, "discharged capacity"),
)
BANK_KINDS: Final = PACK_KINDS[:2]
BANK_NAME: Final = "Battery bank"


def statistic_id(object_id: str) -> str:
    """``jkbms2mqtt:<object_id>``; raises ``ValueError`` for an id HA would refuse."""
    sid = f"{DOMAIN}:{object_id}"
    if not VALID_STATISTIC_ID.match(sid):
        raise ValueError(f"invalid statistic id {sid!r}")
    return sid


def pack_statistic_id(pack_id: str, kind: str) -> str:
    return statistic_id(f"{pack_id}_{kind}")


@dataclass(frozen=True)
class StatSeries:
    """One external statistic and where its hourly values come from."""

    statistic_id: str
    name: str
    unit: str
    unit_class: str | None
    field: str                    # EnergyTotals attribute
    pack_id: str | None = None    # None: the bank

    def metadata(self) -> dict[str, Any]:
        return {
            "source": DOMAIN,
            "statistic_id": self.statistic_id,
            "name": self.name,
            "unit_of_measurement": self.unit,
            "unit_class": self.unit_class,
            "has_sum": True,
            "mean_type": MEAN_TYPE_NONE,
        }


def pack_series(pack_id: str, name: str) -> list[StatSeries]:
    return [
        StatSeries(pack_statistic_id(pack_id, kind), f"{name} {label}", unit, unit_class, attr, pack_id)
        for kind, attr, unit, unit_class, label in PACK_KINDS
    ]


def bank_series() -> list[StatSeries]:
    return [
        StatSeries(statistic_id(f"bank_{kind}"), f"{BANK_NAME} {label}", unit, unit_class, attr)
        for kind, attr, unit, unit_class, label in BANK_KINDS
    ]


# -- pure derivation ------------------------------------------------------------------------


def floor_hour(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def parse_utc(text: str) -> datetime:
    """An ISO timestamp from the store; a naive one is taken as UTC."""
    t = datetime.fromisoformat(text)
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


@dataclass(frozen=True)
class MinuteRow:
    pack_id: str
    minute_utc: datetime
    totals: EnergyTotals


def hourly_totals(rows: Iterable[MinuteRow]) -> dict[str, dict[datetime, EnergyTotals]]:
    """Minute rows summed per pack and UTC hour."""
    out: dict[str, dict[datetime, EnergyTotals]] = {}
    for row in rows:
        hours = out.setdefault(row.pack_id, {})
        hour = floor_hour(row.minute_utc)
        hours[hour] = hours.get(hour, EnergyTotals()) + row.totals
    return out


@dataclass(frozen=True)
class Segment:
    start_utc: datetime
    end_utc: datetime | None
    pack_ids: tuple[str, ...]


def parse_pack_ids(text: str) -> tuple[str, ...]:
    """``config_segments.pack_ids``: a JSON list, or comma separated."""
    try:
        value = json.loads(text)
    except ValueError:
        value = text.split(",")
    if not isinstance(value, list):
        value = [value]
    return tuple(p for p in (str(v).strip() for v in value) if p)


def bank_members(hour: datetime, segments: Sequence[Segment], expected: Sequence[str]) -> tuple[str, ...]:
    """Packs whose usage counts for the bank in ``hour`` (see module docstring)."""
    for seg in segments:
        if seg.start_utc <= hour and (seg.end_utc is None or hour < seg.end_utc):
            return seg.pack_ids
    return tuple(expected)


def bank_hourly(
    per_pack: Mapping[str, Mapping[datetime, EnergyTotals]],
    segments: Sequence[Segment],
    expected: Sequence[str],
) -> dict[datetime, EnergyTotals]:
    """Bank totals per hour: the sum over that hour's member packs that have data."""
    hours = sorted({h for values in per_pack.values() for h in values})
    out: dict[datetime, EnergyTotals] = {}
    for hour in hours:
        present = [per_pack[p][hour] for p in bank_members(hour, segments, expected)
                   if hour in per_pack.get(p, {})]
        if present:
            out[hour] = sum(present, EnergyTotals())
    return out


@dataclass(frozen=True)
class Cursor:
    """The last exported hour (its start) and its cumulative sum."""

    hour: datetime
    sum: float

    def to_json(self) -> str:
        return json.dumps({"hour": self.hour.isoformat(), "sum": self.sum})

    @classmethod
    def from_json(cls, text: str) -> Cursor | None:
        try:
            raw = json.loads(text)
            return cls(parse_utc(str(raw["hour"])), float(raw["sum"]))
        except (ValueError, KeyError, TypeError):
            return None


@dataclass(frozen=True)
class StatRow:
    start: datetime
    sum: float
    gap: bool   # no minute data in this hour: sum unchanged

    def payload(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "sum": self.sum, "state": self.sum}


def later_cursor(store_cursor: Cursor | None, ha_cursor: Cursor | None) -> Cursor | None:
    """Continue after whichever is later; Home Assistant's row wins a tie."""
    if store_cursor is None:
        return ha_cursor
    if ha_cursor is None or ha_cursor.hour < store_cursor.hour:
        return store_cursor
    return ha_cursor


def plan_rows(
    cursor: Cursor | None,
    values: Mapping[datetime, float],
    *,
    last_hour: datetime,
    oldest_hour: datetime,
) -> list[StatRow]:
    """Rows for every complete hour after ``cursor`` up to ``last_hour``.

    Without a cursor, export starts at the first hour with data. Hours before
    ``oldest_hour`` (minute data purged) are skipped with an unchanged sum.
    """
    if cursor is not None:
        start, total = cursor.hour + HOUR, cursor.sum
        if start < oldest_hour:
            logger.warning(
                "statistics: hours from %s to %s are not exported: older than the minute "
                "retention (any usage in them stays in the store's day totals)",
                start.isoformat(), oldest_hour.isoformat(),
            )
            start = oldest_hour
    else:
        usable = [h for h in values if h >= oldest_hour]
        if not usable:
            return []
        start, total = min(usable), 0.0
    rows: list[StatRow] = []
    hour = start
    while hour <= last_hour:
        value = values.get(hour)
        if value is not None:
            total += value
        rows.append(StatRow(hour, round(total, SUM_DECIMALS), value is None))
        hour += HOUR
    return rows


# -- store access (writer thread) -------------------------------------------------------------


@dataclass(frozen=True)
class PackInfo:
    pack_id: str
    name: str
    expected: bool
    archived: bool


@dataclass(frozen=True)
class ExportInput:
    packs: tuple[PackInfo, ...]
    minutes: tuple[MinuteRow, ...]
    segments: tuple[Segment, ...]
    cursors: Mapping[str, Cursor]


def collect(store: Store, since: datetime) -> ExportInput:
    """Everything an export needs, read in one go on the writer thread."""
    conn = store.conn
    packs = tuple(
        PackInfo(str(r[0]), str(r[1]), bool(r[2]), bool(r[3]))
        for r in conn.execute(
            "SELECT pack_id, name, expected, archived FROM packs ORDER BY sort_key, pack_id"
        )
    )
    # Lexical pre-filter on the date-time prefix, exact filter after parsing (the
    # store's timestamps are ISO 8601; the offset spelling may vary).
    lower = (since - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    minutes = tuple(
        row
        for row in (
            MinuteRow(str(r[0]), parse_utc(str(r[1])), EnergyTotals(r[2], r[3], r[4], r[5], r[6]))
            for r in conn.execute(
                "SELECT pack_id, minute_utc, charged_ah, discharged_ah, charged_kwh, "
                "discharged_kwh, covered_s FROM minute_agg WHERE minute_utc >= ?",
                (lower,),
            )
        )
        if row.minute_utc >= since
    )
    segments = tuple(
        Segment(
            parse_utc(str(r[0])),
            None if r[1] is None else parse_utc(str(r[1])),
            parse_pack_ids(str(r[2])),
        )
        for r in conn.execute("SELECT start_utc, end_utc, pack_ids FROM config_segments ORDER BY start_utc")
    )
    cursors: dict[str, Cursor] = {}
    for key, value in conn.execute("SELECT key, value FROM meta WHERE key LIKE ?", (f"{CURSOR_PREFIX}%",)):
        cursor = Cursor.from_json(str(value))
        if cursor is not None:
            cursors[str(key).removeprefix(CURSOR_PREFIX)] = cursor
    return ExportInput(packs, minutes, segments, cursors)


def save_cursor(store: Store, sid: str, cursor: Cursor) -> None:
    store.set_meta(f"{CURSOR_PREFIX}{sid}", cursor.to_json())


def _saver(sid: str, cursor: Cursor) -> Callable[[Store], None]:
    return lambda store: save_cursor(store, sid, cursor)


# -- Home Assistant side ----------------------------------------------------------------------


def _last_sum_rows(result: object) -> dict[str, Cursor]:
    """The last row with a sum per statistic of a ``statistics_during_period`` answer."""
    out: dict[str, Cursor] = {}
    if not isinstance(result, dict):
        return out
    for sid, rows in result.items():
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("sum"), int | float) and "start" in row:
                start = datetime.fromtimestamp(float(row["start"]) / 1000, tz=UTC)
                if sid not in out or start >= out[sid].hour:
                    out[str(sid)] = Cursor(start, float(row["sum"]))
    return out


async def _during(ws: HaWebSocket, sids: Sequence[str], start: datetime, period: str) -> object:
    return await ws.call(
        {
            "type": "recorder/statistics_during_period",
            "start_time": start.isoformat(),
            "statistic_ids": list(sids),
            "period": period,
            "types": ["sum"],
        }
    )


async def ha_last_rows(
    ws: HaWebSocket, sids: Sequence[str], cursors: Mapping[str, Cursor]
) -> dict[str, Cursor]:
    """The latest hour Home Assistant holds for each statistic (absent: none).

    With a store cursor only the hours from that cursor on are read; without
    one, month rows (each carrying its last hourly sum) find the last month,
    then that month's hours give the last hour.
    """
    found: dict[str, Cursor] = {}
    known = [s for s in sids if s in cursors]
    if known:
        start = min(cursors[s].hour for s in known)
        found.update(_last_sum_rows(await _during(ws, known, start, "hour")))
    unknown = [s for s in sids if s not in cursors]
    if unknown:
        months = _last_sum_rows(await _during(ws, unknown, SEARCH_START, "month"))
        if months:
            start = min(c.hour for c in months.values())
            hours = _last_sum_rows(await _during(ws, sorted(months), start, "hour"))
            found.update({s: hours.get(s, c) for s, c in months.items()})
    return found


async def import_rows(ws: HaWebSocket, series: StatSeries, rows: Sequence[StatRow]) -> None:
    await ws.call(
        {
            "type": "recorder/import_statistics",
            "metadata": series.metadata(),
            "stats": [row.payload() for row in rows],
        }
    )


# -- orchestration ---------------------------------------------------------------------------


@dataclass
class ExportResult:
    exported: dict[str, int] = field(default_factory=dict)   # statistic id -> hours sent
    gap_hours: dict[str, int] = field(default_factory=dict)
    error: str | None = None


def all_series(inp: ExportInput) -> list[StatSeries]:
    series = [s for p in inp.packs for s in pack_series(p.pack_id, p.name)]
    return [*series, *bank_series()]


def series_values(
    inp: ExportInput, per_pack: Mapping[str, Mapping[datetime, EnergyTotals]]
) -> dict[str, dict[datetime, float]]:
    """Hourly values per statistic id."""
    expected = [p.pack_id for p in inp.packs if p.expected]
    bank = bank_hourly(per_pack, inp.segments, expected)
    out: dict[str, dict[datetime, float]] = {}
    for s in all_series(inp):
        source = bank if s.pack_id is None else per_pack.get(s.pack_id, {})
        out[s.statistic_id] = {h: float(getattr(t, s.field)) for h, t in source.items()}
    return out


async def export_statistics(
    writer: StoreWriter,
    *,
    now: datetime,
    token: str | None = None,
    ws_factory: WsFactory | None = None,
    settle_s: float = SETTLE_S,
    retention: timedelta = MINUTE_RETENTION,
    timeout_s: float = WS_TIMEOUT_S,
) -> ExportResult:
    """Export every complete, not yet exported hour. Never raises; see ``error``."""
    result = ExportResult()
    tok = supervisor_token(token)
    if not tok:
        result.error = "no SUPERVISOR_TOKEN (not running as an add-on)"
        return result
    oldest = floor_hour(now - retention) + HOUR
    last = floor_hour(now - timedelta(seconds=settle_s)) - HOUR
    try:
        inp = await writer.run(lambda store: collect(store, oldest))
        per_pack = hourly_totals(inp.minutes)
        values = series_values(inp, per_pack)
        series = all_series(inp)
        archived = {p.pack_id for p in inp.packs if p.archived}
        async with asyncio.timeout(timeout_s), session(tok, ws_factory) as ws:
            in_ha = await ha_last_rows(ws, [s.statistic_id for s in series], inp.cursors)
            for s in series:
                sid = s.statistic_id
                if s.pack_id in archived and not values[sid]:
                    continue  # an archived pack's statistic stops at its last data
                cursor = later_cursor(inp.cursors.get(sid), in_ha.get(sid))
                rows = plan_rows(cursor, values[sid], last_hour=last, oldest_hour=oldest)
                if not rows:
                    if cursor is not None and cursor != inp.cursors.get(sid):
                        await writer.run(_saver(sid, cursor))
                    continue
                await import_rows(ws, s, rows)
                done = Cursor(rows[-1].start, rows[-1].sum)
                await writer.run(_saver(sid, done))
                result.exported[sid] = len(rows)
                result.gap_hours[sid] = sum(r.gap for r in rows)
    except AuthFailed as exc:
        result.error = f"WebSocket authentication failed ({exc}); is homeassistant_api enabled?"
    except CommandError as exc:
        result.error = f"Home Assistant refused a statistics command ({exc})"
    except TimeoutError:
        result.error = "Home Assistant did not answer in time"
    except (OSError, ValueError) as exc:
        result.error = f"could not reach Home Assistant ({exc})"
    except Exception as exc:  # websockets' ConnectionClosed, sqlite errors: never fatal
        result.error = f"{type(exc).__name__}: {exc}"
    if result.error:
        logger.warning("statistics: export incomplete: %s", result.error)
    elif result.exported:
        logger.info("statistics: exported %s", ", ".join(f"{k} ({v} h)" for k, v in result.exported.items()))
    return result


async def export_loop(
    writer: StoreWriter,
    *,
    interval_s: float = EXPORT_INTERVAL_S,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    **kwargs: Any,
) -> None:
    """Run ``export_statistics`` every ``interval_s`` until cancelled."""
    while True:
        await export_statistics(writer, now=clock(), **kwargs)
        await asyncio.sleep(interval_s)
