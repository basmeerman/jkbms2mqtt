"""Optional, repeatable import of existing Home Assistant history (spec §10, CAP-15).

Two steps, never one: a **dry run** reads the history and reports what an import would
store; only an explicit **confirm** of that dry run writes, in one transaction. Nothing
here talks to a BMS; live monitoring keeps running (the store work is one short
transaction on the writer thread).

Sources, both read over the supported WebSocket API (no database access):

- **States** (``history/history_during_period``) of the pack's voltage, current and SoC
  entities — by default the pack's current binding, ``sensor.<bms_name>_total_voltage``,
  ``…_total_current`` and ``…_state_of_charge``. Recorder keeps one row per state
  change; a value holds until the next row (Home Assistant's own semantics) and
  ``unavailable`` / ``unknown`` / non-numeric rows are breaks. Every change of any of
  the three makes one sample of the latest values, fed to the same
  :class:`~jkbms2mqtt.energy.Integrator` (gap limit ``3·T``) and
  :class:`~jkbms2mqtt.capacity.RunDetector` (``soc_dc_estimate_v1``) as live data, so
  the same quality rules apply: a sample spacing over ``3·T`` is a gap (no energy, no
  extrapolation) and freezes a run candidate. Only such fine-grained states can yield
  capacity runs.
- **Long-term statistics** (``recorder/statistics_during_period``, ``period: "hour"``,
  ``types: ["change"]``) of four counters with sum semantics — by default this
  add-on's own ``jkbms2mqtt:<pack_id>_charged_energy`` / ``_discharged_energy`` (kWh)
  and ``_charged_capacity`` / ``_discharged_capacity`` (Ah), the way back after the
  store was lost (PLAN §8). Hourly counters feed **usage only, never capacity runs**: an
  hour of totals is not a realtime frame. An hour is used only when all four counters
  have a non-negative change; its coverage is recorded as unknown (0 s), not claimed.
  Hourly *mean* statistics of voltage/current are never used: a mean hides charge and
  discharge within the hour, so it has no reliable counter semantics.

Per hour the source is resolved as: excluded (reason below) → hourly statistics →
states → none. Usage is stored as local-day rows (``day_agg``, ``source =
'import:<id>'``) plus additive ``month_agg`` increments; accepted and rejected runs go
to ``runs`` with their ``import_id``. ``imports`` keeps the provenance: source, import
time, original period, entities, statistics, profile, coverage and every written day.
The lifetime ``counters`` are left alone: they stay the live monitoring integral, and
the monitoring start stays visible.

Exclusions (reported per interval, never stored):

- ``live_data`` — the day holds live data, or lies at/after the local day the live
  monitoring of this pack started: live registration wins, whole days, so a day is
  never half live and half imported.
- ``already_imported`` — a previous import stored that day; re-running adds nothing.
- ``other_pack_bound`` / ``not_bound_to_pack`` — the bus address belonged to another
  pack then (identity); hours before the first binding on the address are imported
  under the user's chosen identity (``identity: "user_asserted"``).
- ``no_source_data`` — neither usable statistics nor states: nothing is invented.

The window is whole local days (HA time zone): the start rounds up and the end down to
local midnight, never past the start of today.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from jkbms2mqtt.capacity import SOC_DC_ESTIMATE_V1, RunDetector, RunResult, SocDcEstimateV1
from jkbms2mqtt.catalog import Binding, Catalog, CatalogError
from jkbms2mqtt.energy import EnergyTotals, Integrator, Sample, bucketize
from jkbms2mqtt.ha_statistics import HOUR, floor_hour, pack_statistic_id, parse_utc
from jkbms2mqtt.ha_ws import HaWebSocket
from jkbms2mqtt.store import Store

SOURCE: Final = "ha_recorder"
REPORT_SCHEMA: Final = 1
STATES: Final = "states"
STATISTICS: Final = "statistics"
CHUNK: Final = timedelta(days=1)
MAX_WINDOW: Final = timedelta(days=3660)
MAX_REPORT_INTERVALS: Final = 200
MAX_REPORT_RUNS: Final = 20
NEGATIVE_TOLERANCE: Final = 1e-6
DEFAULT_CYCLE_S: Final = 4.84

LIVE_DATA: Final = "live_data"
ALREADY_IMPORTED: Final = "already_imported"
OTHER_PACK_BOUND: Final = "other_pack_bound"
NOT_BOUND_TO_PACK: Final = "not_bound_to_pack"
NO_SOURCE_DATA: Final = "no_source_data"


class ImportRequestError(ValueError):
    """An import command that cannot be carried out; the message is for the user."""


# -- request ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class EntityMap:
    voltage: str
    current: str
    soc: str

    def ids(self) -> tuple[str, str, str]:
        return (self.voltage, self.current, self.soc)


@dataclass(frozen=True)
class StatisticMap:
    charged_kwh: str
    discharged_kwh: str
    charged_ah: str
    discharged_ah: str

    def ids(self) -> tuple[str, str, str, str]:
        return (self.charged_kwh, self.discharged_kwh, self.charged_ah, self.discharged_ah)


@dataclass(frozen=True)
class ImportRequest:
    pack_id: str
    start_utc: datetime
    end_utc: datetime
    entities: EntityMap
    statistics: StatisticMap
    bus_address: int
    cycle_s: float

    def to_json(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "start": self.start_utc.isoformat(),
            "end": self.end_utc.isoformat(),
            "entities": asdict(self.entities),
            "statistics": asdict(self.statistics),
            "bus_address": self.bus_address,
            "cycle_s": self.cycle_s,
        }


def default_entities(bms_name: str) -> EntityMap:
    prefix = f"sensor.{bms_name.lower()}"
    return EntityMap(f"{prefix}_total_voltage", f"{prefix}_total_current", f"{prefix}_state_of_charge")


def default_statistics(pack_id: str) -> StatisticMap:
    return StatisticMap(
        pack_statistic_id(pack_id, "charged_energy"),
        pack_statistic_id(pack_id, "discharged_energy"),
        pack_statistic_id(pack_id, "charged_capacity"),
        pack_statistic_id(pack_id, "discharged_capacity"),
    )


def _timestamp(command: Mapping[str, Any], key: str) -> datetime:
    raw = command.get(key)
    if not isinstance(raw, str):
        raise ImportRequestError(f"'{key}' must be an ISO 8601 timestamp")
    try:
        when = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ImportRequestError(f"'{key}' is not an ISO 8601 timestamp: {raw!r}") from exc
    if when.tzinfo is None:
        raise ImportRequestError(f"'{key}' needs a UTC offset (e.g. 2026-11-01T00:00:00+01:00)")
    return when.astimezone(UTC)


def _override[T: (EntityMap, StatisticMap)](command: Mapping[str, Any], key: str, default: T) -> T:
    raw = command.get(key)
    if raw is None:
        return default
    if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
        raise ImportRequestError(f"'{key}' must be an object of strings")
    fields = asdict(default)
    unknown = set(raw) - set(fields)
    if unknown:
        raise ImportRequestError(f"unknown '{key}' keys: {sorted(unknown)}")
    return type(default)(**(fields | raw))


def parse_request(command: Mapping[str, Any], catalog: Catalog) -> ImportRequest:
    """A request from a command: ``pack_id``, ``start``, ``end`` and optional overrides.

    Optional: ``entities`` (``voltage``/``current``/``soc``), ``statistics``
    (``charged_kwh``/``discharged_kwh``/``charged_ah``/``discharged_ah``) and
    ``cycle_s`` (the sample cycle T of the recorded data; default the pack's current T).
    """
    pack_id = command.get("pack_id")
    if not isinstance(pack_id, str):
        raise ImportRequestError("'pack_id' is required")
    try:
        pack = catalog.pack(pack_id)
    except CatalogError as exc:
        raise ImportRequestError(f"unknown pack_id {pack_id!r}") from exc
    start, end = _timestamp(command, "start"), _timestamp(command, "end")
    if not start < end:
        raise ImportRequestError("'start' must be before 'end'")
    if end - start > MAX_WINDOW:
        raise ImportRequestError("the window may span at most 10 years")
    cycle = command.get("cycle_s", catalog.cycle_s(pack_id))
    if not isinstance(cycle, int | float) or isinstance(cycle, bool) or not 0 < cycle <= 3600:
        raise ImportRequestError("'cycle_s' must be a number of seconds in (0, 3600]")
    return ImportRequest(
        pack_id=pack_id,
        start_utc=start,
        end_utc=end,
        entities=_override(command, "entities", default_entities(pack.bms_name)),
        statistics=_override(command, "statistics", default_statistics(pack_id)),
        bus_address=pack.bus_address,
        cycle_s=float(cycle),
    )


# -- fetching ---------------------------------------------------------------------------------


StateRows = dict[str, list[tuple[datetime, str]]]
StatChanges = dict[str, dict[datetime, float | None]]


def parse_history(result: object) -> StateRows:
    """``history/history_during_period`` (compressed format: ``s`` state, ``lu`` seconds)."""
    out: StateRows = {}
    if not isinstance(result, dict):
        return out
    for entity_id, rows in result.items():
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("lu"), int | float) and "s" in row:
                when = datetime.fromtimestamp(float(row["lu"]), tz=UTC)
                out.setdefault(str(entity_id), []).append((when, str(row["s"])))
    return out


def parse_statistics(result: object) -> StatChanges:
    """``recorder/statistics_during_period`` hourly ``change`` (``start`` in ms)."""
    out: StatChanges = {}
    if not isinstance(result, dict):
        return out
    for sid, rows in result.items():
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("start"), int | float):
                change = row.get("change")
                value = float(change) if isinstance(change, int | float) else None
                when = datetime.fromtimestamp(float(row["start"]) / 1000, tz=UTC)
                out.setdefault(str(sid), {})[when] = value
    return out


async def fetch_states(
    ws: HaWebSocket, entity_ids: Sequence[str], start: datetime, end: datetime, *, chunk: timedelta = CHUNK
) -> StateRows:
    """Every recorded row of ``entity_ids`` in ``[start, end)``, one day per request.

    The first request includes the state at ``start`` (``include_start_time_state``; Home
    Assistant stamps it ``start``), so the value holding at the window start is known;
    rows are de-duplicated.
    """
    out: StateRows = {e: [] for e in entity_ids}
    cur = start
    first = True
    while cur < end:
        nxt = min(cur + chunk, end)
        # Recorder returns rows with start < last_updated < end: overlap each later
        # chunk by a second so a row exactly on a boundary is not lost.
        result = await ws.call(
            {
                "type": "history/history_during_period",
                "start_time": (cur if first else cur - timedelta(seconds=1)).isoformat(),
                "end_time": nxt.isoformat(),
                "entity_ids": list(entity_ids),
                "include_start_time_state": first,
                "significant_changes_only": False,
                "minimal_response": False,
                "no_attributes": True,
            }
        )
        for entity_id, rows in parse_history(result).items():
            out.setdefault(entity_id, []).extend(rows)
        first = False
        cur = nxt
    return {e: sorted(set(rows)) for e, rows in out.items()}


async def fetch_statistics(
    ws: HaWebSocket, statistic_ids: Sequence[str], start: datetime, end: datetime
) -> StatChanges:
    result = await ws.call(
        {
            "type": "recorder/statistics_during_period",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "statistic_ids": list(statistic_ids),
            "period": "hour",
            "types": ["change"],
            "units": {"energy": "kWh"},
        }
    )
    return parse_statistics(result)


# -- store context ----------------------------------------------------------------------------


@dataclass(frozen=True)
class StoreContext:
    """What the store already holds for the pack."""

    live_start_utc: datetime | None
    days: Mapping[str, str]                       # local day (ISO) -> source
    runs: tuple[tuple[datetime, datetime], ...]   # existing run spans


def day_start_utc(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tzinfo=tz).astimezone(UTC)


def load_context(store: Store, pack_id: str, tz: ZoneInfo) -> StoreContext:
    """Live monitoring start, existing day rows and runs (run on the writer thread)."""
    conn = store.conn
    starts: list[datetime] = []
    row = conn.execute("SELECT monitoring_start_utc FROM counters WHERE pack_id = ?", (pack_id,)).fetchone()
    if row is not None:
        starts.append(parse_utc(str(row[0])))
    for (minute,) in conn.execute("SELECT minute_utc FROM minute_agg WHERE pack_id = ?", (pack_id,)):
        starts.append(parse_utc(str(minute)))
    days: dict[str, str] = {}
    for day, source in conn.execute("SELECT day, source FROM day_agg WHERE pack_id = ?", (pack_id,)):
        days[str(day)] = str(source)
        if source == "live":
            starts.append(day_start_utc(date.fromisoformat(str(day)), tz))
    runs = tuple(
        (parse_utc(str(a)), parse_utc(str(b)))
        for a, b in conn.execute("SELECT start_utc, end_utc FROM runs WHERE pack_id = ?", (pack_id,))
    )
    return StoreContext(min(starts, default=None), days, runs)


# -- analysis (pure) ---------------------------------------------------------------------------


def local_window(start: datetime, end: datetime, tz: ZoneInfo, now: datetime) -> tuple[datetime, datetime]:
    """``[start, end)`` shrunk to whole local days, never past the start of today."""
    first = start.astimezone(tz).date()
    if day_start_utc(first, tz) < start:
        first += timedelta(days=1)
    last = min(end, now).astimezone(tz).date()  # exclusive end day: its midnight <= min(end, now)
    return day_start_utc(first, tz), day_start_utc(max(last, first), tz)


def _overlaps(a0: datetime, a1: datetime, b0: datetime, b1: datetime | None) -> bool:
    return a0 < (b1 or datetime.max.replace(tzinfo=UTC)) and b0 < a1


def identity_of(
    hour: datetime, pack_id: str, address: int, bindings: Sequence[Binding]
) -> tuple[str | None, str | None]:
    """``(identity, exclusion)`` of ``pack_id`` behind ``address`` during ``hour``."""
    end = hour + HOUR
    on_addr = [b for b in bindings if b.bus_address == address]
    if any(b.pack_id != pack_id and _overlaps(hour, end, b.valid_from_utc, b.valid_to_utc) for b in on_addr):
        return None, OTHER_PACK_BOUND
    if any(b.pack_id == pack_id and _overlaps(hour, end, b.valid_from_utc, b.valid_to_utc) for b in on_addr):
        return "binding", None
    first = min((b.valid_from_utc for b in on_addr), default=None)
    if first is None or end <= first:
        return "user_asserted", None
    return None, NOT_BOUND_TO_PACK


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def build_samples(
    rows: StateRows, entities: EntityMap, start: datetime, end: datetime
) -> list[tuple[Sample | None, datetime]]:
    """Merged samples in ``[start, end)``: ``(sample, t)``, ``(None, t)`` for a break.

    Rows before ``start`` only set the value holding at ``start``.
    """
    events = sorted(
        (t, key, _number(state))
        for key, entity_id in (("v", entities.voltage), ("i", entities.current), ("soc", entities.soc))
        for t, state in rows.get(entity_id, [])
    )
    current: dict[str, float | None] = {"v": None, "i": None, "soc": None}
    out: list[tuple[Sample | None, datetime]] = []
    seq = 0
    idx = 0
    while idx < len(events):
        t = events[idx][0]
        while idx < len(events) and events[idx][0] == t:
            current[events[idx][1]] = events[idx][2]
            idx += 1
        if t < start or t >= end:
            continue
        v, i, soc = current["v"], current["i"], current["soc"]
        if v is None or i is None:
            seq += 1
            out.append((None, t))
            continue
        soc_pct = None if soc is None else round(soc)
        out.append((Sample(t, t.timestamp(), v, i, soc_pct, seq), t))
    return out


class HourBuckets:
    """UTC hour buckets (the hours of Home Assistant long-term statistics)."""

    def key(self, t_utc: datetime) -> datetime:
        return floor_hour(t_utc)

    def bounds(self, key: datetime) -> tuple[datetime, datetime]:
        return key, key + HOUR


@dataclass(frozen=True)
class StatesResult:
    hours: dict[datetime, EnergyTotals]
    runs: list[RunResult]
    samples: int
    median_spacing_s: float | None


def integrate_states(
    samples: Sequence[tuple[Sample | None, datetime]],
    eligible: set[datetime],
    *,
    max_gap_s: float,
    nominal_ah: float | None,
    nominal_kwh: float | None,
    profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
) -> StatesResult:
    """Live rules on imported samples: energy per eligible hour and capacity runs."""
    integrator = Integrator()
    detector = RunDetector(profile, nominal_ah=nominal_ah, nominal_kwh=nominal_kwh)
    hours: dict[datetime, EnergyTotals] = {}
    runs: list[RunResult] = []
    spacings: list[float] = []
    count = 0
    seq_shift = 0
    prev_t: datetime | None = None
    for raw, t in samples:
        if raw is None or floor_hour(t) not in eligible:
            seq_shift += 1   # a break: the next sample never bridges back
            prev_t = None
            continue
        sample = replace(raw, source_seq=raw.source_seq + seq_shift)
        count += 1
        if prev_t is not None:
            spacings.append((t - prev_t).total_seconds())
        prev_t = t
        interval = integrator.feed(sample, max_gap_s)
        if interval is not None:
            for hour, totals in bucketize(interval, HourBuckets()):
                if hour in eligible:
                    hours[hour] = hours.get(hour, EnergyTotals()) + totals
        result = detector.feed(sample, interval, integrator.totals)
        if result is not None:
            runs.append(result)
    spacings.sort()
    median = spacings[len(spacings) // 2] if spacings else None
    return StatesResult(hours, runs, count, median)


def statistics_hour(stats: StatChanges, smap: StatisticMap, hour: datetime) -> EnergyTotals | str | None:
    """Usage of one hour from the four counters; a reason string when unusable."""
    values = [stats.get(sid, {}).get(hour) for sid in smap.ids()]
    if any(v is None for v in values):
        return None
    clean = [float(v or 0.0) for v in values]
    if any(v < -NEGATIVE_TOLERANCE for v in clean):
        return "counter_decrease"
    c_kwh, d_kwh, c_ah, d_ah = (max(v, 0.0) for v in clean)
    return EnergyTotals(charged_ah=c_ah, discharged_ah=d_ah, charged_kwh=c_kwh, discharged_kwh=d_kwh)


@dataclass(frozen=True)
class HourPlan:
    start: datetime
    identity: str | None
    excluded: str | None
    source: str | None
    totals: EnergyTotals


@dataclass(frozen=True)
class DayRow:
    day: date
    totals: EnergyTotals
    sources: tuple[str, ...]


@dataclass
class ImportPlan:
    request: ImportRequest
    tz: str
    window: tuple[datetime, datetime]
    days: list[DayRow]
    runs: list[RunResult]
    report: dict[str, Any]
    fingerprint: str = ""
    hours: list[HourPlan] = field(default_factory=list)


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _totals_json(t: EnergyTotals) -> dict[str, float]:
    return {
        "charged_kwh": round(t.charged_kwh, 6),
        "discharged_kwh": round(t.discharged_kwh, 6),
        "charged_ah": round(t.charged_ah, 6),
        "discharged_ah": round(t.discharged_ah, 6),
        "covered_s": round(t.covered_s, 3),
        "gap_s": round(t.gap_s, 3),
    }


def run_json(run: RunResult) -> dict[str, Any]:
    out = {k: (_iso(v) if isinstance(v, datetime) else v) for k, v in asdict(run).items()}
    out["reason"] = None if run.reason is None else run.reason.value
    return out


def _merge_intervals(hours: Sequence[HourPlan]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for h in hours:
        key = (h.source, h.excluded, h.identity)
        last = merged[-1] if merged else None
        if last is not None and last["_key"] == key and last["end_utc"] == _iso(h.start):
            last["end_utc"] = _iso(h.start + HOUR)
            last["_totals"] = last["_totals"] + h.totals
            continue
        merged.append({"_key": key, "start_utc": _iso(h.start), "end_utc": _iso(h.start + HOUR),
                       "source": h.source, "excluded": h.excluded, "identity": h.identity,
                       "_totals": h.totals})
    for item in merged:
        del item["_key"]
        item.update(_totals_json(item.pop("_totals")))
    return merged


def analyse(
    request: ImportRequest,
    *,
    states: StateRows,
    statistics: StatChanges,
    context: StoreContext,
    bindings: Sequence[Binding],
    nominal_ah: float | None,
    nominal_kwh: float | None,
    tz: ZoneInfo,
    now: datetime,
    pack_name: str | None = None,
    profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
) -> ImportPlan:
    """The dry run: what an import of ``request`` would store, and why not the rest."""
    w_start, w_end = local_window(request.start_utc, request.end_utc, tz, now)
    live_from = (
        None if context.live_start_utc is None
        else day_start_utc(context.live_start_utc.astimezone(tz).date(), tz)
    )
    all_hours: list[datetime] = []
    h = w_start
    while h < w_end:
        all_hours.append(h)
        h += HOUR

    pre: dict[datetime, tuple[str | None, str | None]] = {}
    for hour in all_hours:
        day = hour.astimezone(tz).date().isoformat()
        identity, excluded = identity_of(hour, request.pack_id, request.bus_address, bindings)
        existing = context.days.get(day)
        if existing is not None:
            excluded = LIVE_DATA if existing == "live" else ALREADY_IMPORTED
        elif live_from is not None and hour >= live_from:
            excluded = LIVE_DATA
        pre[hour] = (identity, excluded)
    eligible = {hour for hour, (_, excluded) in pre.items() if excluded is None}

    max_gap_s = profile.max_gap_s(request.cycle_s)
    samples = build_samples(states, request.entities, w_start, w_end)
    sres = integrate_states(samples, eligible, max_gap_s=max_gap_s, nominal_ah=nominal_ah,
                            nominal_kwh=nominal_kwh, profile=profile)
    # Capacity analysis only on realtime-grade states (typical spacing within 3·T);
    # coarser data is usage-only, and its gap-ridden candidates are not even reported.
    fine_grained = sres.median_spacing_s is not None and sres.median_spacing_s <= max_gap_s
    candidates = sres.runs if fine_grained else []

    hours: list[HourPlan] = []
    stat_rejects: dict[str, int] = {}
    for hour in all_hours:
        identity, excluded = pre[hour]
        if excluded is not None:
            hours.append(HourPlan(hour, identity, excluded, None, EnergyTotals()))
            continue
        stat = statistics_hour(statistics, request.statistics, hour)
        if isinstance(stat, str):
            stat_rejects[stat] = stat_rejects.get(stat, 0) + 1
            stat = None
        state_totals = sres.hours.get(hour)
        if stat is not None:
            hours.append(HourPlan(hour, identity, None, STATISTICS, stat))
        elif state_totals is not None and state_totals.covered_s > 0:
            hours.append(HourPlan(hour, identity, None, STATES, state_totals))
        else:
            hours.append(HourPlan(hour, identity, NO_SOURCE_DATA, None, EnergyTotals()))

    by_day: dict[date, list[HourPlan]] = {}
    for hp in hours:
        if hp.source is not None:
            by_day.setdefault(hp.start.astimezone(tz).date(), []).append(hp)
    days = [
        DayRow(day, sum((hp.totals for hp in hps), EnergyTotals()),
               tuple(sorted({hp.source for hp in hps if hp.source})))
        for day, hps in sorted(by_day.items())
    ]
    # Runs lie in eligible hours with state data by construction (samples outside them are
    # breaks); an existing run over the same span still wins.
    runs = [r for r in candidates
            if not any(_overlaps(r.start_utc, r.end_utc, a, b) for a, b in context.runs)]

    usage = sum((d.totals for d in days), EnergyTotals())
    by_source = {
        src: _totals_json(sum((hp.totals for hp in hours if hp.source == src), EnergyTotals()))
        for src in (STATES, STATISTICS)
    }
    excluded_counts: dict[str, int] = {}
    for hp in hours:
        if hp.excluded:
            excluded_counts[hp.excluded] = excluded_counts.get(hp.excluded, 0) + 1
    intervals = _merge_intervals(hours)
    accepted = [r for r in runs if r.accepted]
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA,
        "pack": {"pack_id": request.pack_id, "name": pack_name, "bus_address": request.bus_address,
                 "identity": sorted({hp.identity for hp in hours if hp.source and hp.identity})},
        "request": request.to_json(),
        "window": {"start_utc": _iso(w_start), "end_utc": _iso(w_end), "tz": tz.key,
                   "hours": len(all_hours)},
        "profile": profile.profile_id,
        "cycle_s": request.cycle_s,
        "max_gap_s": max_gap_s,
        "source_resolution": {
            "hours_statistics": sum(hp.source == STATISTICS for hp in hours),
            "hours_states": sum(hp.source == STATES for hp in hours),
            "hours_excluded": sum(hp.excluded is not None for hp in hours),
            "statistics_unusable_hours": stat_rejects,
        },
        "coverage": {
            "state_samples": sres.samples,
            "median_sample_spacing_s": sres.median_spacing_s,
            "fine_grained": fine_grained,
            "states_covered_s": round(by_source[STATES]["covered_s"], 3),
            "states_gap_s": round(by_source[STATES]["gap_s"], 3),
            "statistics_hours_coverage": "unknown",
        },
        "overlap": {
            "live_start_utc": None if context.live_start_utc is None else _iso(context.live_start_utc),
            "live_data_hours": excluded_counts.get(LIVE_DATA, 0),
            "already_imported_hours": excluded_counts.get(ALREADY_IMPORTED, 0),
            "existing_runs_skipped": len(candidates) - len(runs),
        },
        "usage": _totals_json(usage) | {"by_source": by_source},
        "days_to_write": len(days),
        "runs": {
            "basis": "states only (hourly statistics never yield capacity runs)"
            if fine_grained or not sres.samples
            else "none: states too coarse for capacity (usage only)",
            "accepted": len(accepted),
            "rejected": len(runs) - len(accepted),
            "items": [run_json(r) for r in runs[-MAX_REPORT_RUNS:]],
            "truncated": len(runs) > MAX_REPORT_RUNS,
        },
        "excluded": {"hours_by_reason": excluded_counts},
        "intervals": intervals[:MAX_REPORT_INTERVALS],
        "intervals_truncated": len(intervals) > MAX_REPORT_INTERVALS,
    }
    plan = ImportPlan(request, tz.key, (w_start, w_end), days, runs, report, hours=hours)
    plan.fingerprint = fingerprint(plan)
    report["fingerprint"] = plan.fingerprint
    return plan


def fingerprint(plan: ImportPlan) -> str:
    body = json.dumps(
        {
            "request": plan.request.to_json(),
            "window": [_iso(plan.window[0]), _iso(plan.window[1])],
            "days": [[d.day.isoformat(), _totals_json(d.totals)] for d in plan.days],
            "runs": [run_json(r) for r in plan.runs],
        },
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()[:16]


# -- confirm (writer thread, one transaction) ------------------------------------------------


@dataclass(frozen=True)
class ApplyResult:
    import_id: int | None
    days_written: int
    days_skipped: tuple[str, ...]      # appeared in the store after the dry run (live wins)
    runs_written: int


def _month_key(day: date) -> str:
    return day.replace(day=1).isoformat()


def apply_plan(store: Store, plan: ImportPlan, *, now: datetime) -> ApplyResult:
    """Write ``plan`` in one transaction; existing day rows are never touched.

    Days that gained a row since the dry run (live data, another import) are skipped
    with the runs inside them. When nothing is left, nothing is written — not even an
    ``imports`` row: re-running an import adds nothing.
    """
    conn = store.conn
    tz = ZoneInfo(plan.tz)
    req = plan.request
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = {
            str(r[0]) for r in conn.execute("SELECT day FROM day_agg WHERE pack_id = ?", (req.pack_id,))
        }
        days = [d for d in plan.days if d.day.isoformat() not in existing]
        skipped = tuple(sorted(d.day.isoformat() for d in plan.days if d.day.isoformat() in existing))
        kept = {d.day for d in days}
        runs = [
            r for r in plan.runs
            if {r.start_utc.astimezone(tz).date(), r.end_utc.astimezone(tz).date()} <= kept
        ]
        if not days:
            conn.execute("ROLLBACK")
            return ApplyResult(None, 0, skipped, 0)
        details = {
            "fingerprint": plan.fingerprint,
            "request": req.to_json(),
            "window": [_iso(plan.window[0]), _iso(plan.window[1])],
            "tz": plan.tz,
            "profile": plan.report.get("profile"),
            "coverage": plan.report.get("coverage"),
            "days": {d.day.isoformat(): _totals_json(d.totals) | {"sources": list(d.sources)} for d in days},
            "days_skipped": list(skipped),
            "runs": len(runs),
        }
        cur = conn.execute(
            "INSERT INTO imports (source, created_utc, pack_id, period_start_utc, period_end_utc, "
            "status, details) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (SOURCE, _iso(now), req.pack_id, _iso(plan.window[0]), _iso(plan.window[1]), "completed",
             json.dumps(details, sort_keys=True)),
        )
        import_id = int(cur.lastrowid or 0)
        source = f"import:{import_id}"
        conn.executemany(
            "INSERT INTO day_agg (pack_id, day, tz, charged_ah, discharged_ah, charged_kwh, "
            "discharged_kwh, covered_s, source) VALUES (?,?,?,?,?,?,?,?,?)",
            [(req.pack_id, d.day.isoformat(), plan.tz, d.totals.charged_ah, d.totals.discharged_ah,
              d.totals.charged_kwh, d.totals.discharged_kwh, d.totals.covered_s, source) for d in days],
        )
        months: dict[str, EnergyTotals] = {}
        for d in days:
            months[_month_key(d.day)] = months.get(_month_key(d.day), EnergyTotals()) + d.totals
        conn.executemany(
            "INSERT INTO month_agg (pack_id, month, tz, charged_ah, discharged_ah, charged_kwh, "
            "discharged_kwh, covered_s, source) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(pack_id, month) DO UPDATE SET "
            "charged_ah = charged_ah + excluded.charged_ah, "
            "discharged_ah = discharged_ah + excluded.discharged_ah, "
            "charged_kwh = charged_kwh + excluded.charged_kwh, "
            "discharged_kwh = discharged_kwh + excluded.discharged_kwh, "
            "covered_s = covered_s + excluded.covered_s",
            [(req.pack_id, month, plan.tz, t.charged_ah, t.discharged_ah, t.charged_kwh,
              t.discharged_kwh, t.covered_s, source) for month, t in sorted(months.items())],
        )
        conn.executemany(
            "INSERT INTO runs (pack_id, profile, status, reason, direction, start_utc, end_utc, "
            "soc_start_pct, soc_end_pct, energy_kwh, charge_ah, estimate_kwh, coverage, "
            "segment_id, import_id, details, created_utc) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(req.pack_id, r.profile_id, "accepted" if r.accepted else "rejected",
              None if r.reason is None else r.reason.value, "discharge", _iso(r.start_utc),
              _iso(r.end_utc), r.soc_start_pct, r.soc_end_pct, r.net_discharged_kwh,
              r.discharged_ah - r.charged_ah, r.est_full_kwh, r.coverage, None, import_id,
              json.dumps(run_json(r) | {"source": SOURCE}, sort_keys=True), _iso(now)) for r in runs],
        )
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return ApplyResult(import_id, len(days), skipped, len(runs))


# -- orchestration ----------------------------------------------------------------------------


async def dry_run(
    ws: HaWebSocket,
    request: ImportRequest,
    *,
    context: StoreContext,
    catalog: Catalog,
    tz: ZoneInfo,
    now: datetime,
) -> ImportPlan:
    """Fetch the history of ``request`` and analyse it (nothing is written)."""
    w_start, w_end = local_window(request.start_utc, request.end_utc, tz, now)
    states: StateRows = {}
    stats: StatChanges = {}
    if w_start < w_end:
        states = await fetch_states(ws, request.entities.ids(), w_start, w_end)
        stats = await fetch_statistics(ws, request.statistics.ids(), w_start, w_end)
    nominal = catalog.nominal(request.pack_id)
    return analyse(
        request,
        states=states,
        statistics=stats,
        context=context,
        bindings=catalog.bindings(),
        nominal_ah=None if nominal is None else nominal.capacity_ah,
        nominal_kwh=None if nominal is None else nominal.energy_kwh,
        tz=tz,
        now=now,
        pack_name=catalog.pack(request.pack_id).name,
    )


def summary(result: ApplyResult) -> dict[str, Any]:
    return {
        "import_id": result.import_id,
        "days_written": result.days_written,
        "days_skipped": list(result.days_skipped),
        "runs_written": result.runs_written,
    }
