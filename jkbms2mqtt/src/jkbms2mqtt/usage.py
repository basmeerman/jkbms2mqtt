"""Measured usage and capacity runs, live: the glue between catalog, energy, capacity and store.

``UsagePipeline`` is a ``Catalog`` sample sink (contract C7, PLAN §3). Per pack it keeps an
``energy.Integrator`` and a ``capacity.RunDetector``; every good reading of either topology
arrives here through ``Catalog.on_sample``, so both modes integrate identically.

Integration rules (spec §10 "Gemeten gebruik"):

* The gap limit is the catalog's ``gap_limit_s`` (3·T of that pack).
* ``source_seq`` changes on every MQTT session, bus reconnect and add-on start (``new_source``),
  so the interval across one is a gap, never bridged. A topology switch is an add-on restart.
* A restart is a gap: the integrators start empty and their first sample closes nothing. The
  span from the stored checkpoint to that first sample is recorded in ``gaps`` and counted in
  ``gap_s``. A store restored from a snapshot is a restart too (``store.Store`` adds its gap).
* The run detector only sees samples the integrator accepted (``capacity`` module docstring).

Persistence (PLAN §8): once per *closed* UTC minute of a pack, in one transaction, the store
receives that pack's minute rows, the additions to its local day / month rows, its counters
(absolute, as of the checkpoint) and the detector state. Minute rows older than 48 h are
purged. A crash loses at most the open minute, which the restart then counts as gap — never
twice. On a clean stop the open minute is written too (rows are additive).

Publication values are the *checkpointed* counters, so a ``total_increasing`` sensor never
moves backwards across a restart. Restoring an older snapshot could still move them back; the
published high-water marks (``highwater.py``) prevent that: ``apply_high_water`` raises a
restored counter that fell short to its mark and records the shortfall as a gap
(``restore_shortfall``). When the stored usage cannot be read at all (``counters_known``
False) no lifetime counters are published — never counters restarting from 0.

A pack's open minute is also written when the pack stops being current (``on_catalog``,
freshness), so a pack that falls silent does not keep its last partial minute out of the
minute rows — and out of the hourly statistics export — until the process stops.

Configuration changes are coalesced (``segment_coalesce_s``): a burst of catalog changes
(packs discovered, nominals learned) opens one segment, started at the first change.

Day and month buckets use the Home Assistant time zone (``resolve_time_zone``).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jkbms2mqtt.bank import max_probe_temp
from jkbms2mqtt.capacity import (
    SOC_DC_ESTIMATE_V1,
    BankEstimate,
    BankStatus,
    Candidate,
    ConfigSegment,
    DetectorState,
    EstimateStatus,
    PackEstimate,
    RejectReason,
    RunDetector,
    RunPoint,
    RunResult,
    RunStats,
    SocAnchor,
    SocDcEstimateV1,
    TrendPoint,
    annual_development,
    bank_estimate,
    bank_trend,
    current_estimate,
    first_valid_estimate,
    lifetime_accepted_runs,
    lifetime_capacity_change,
)
from jkbms2mqtt.catalog import Catalog, CatalogEvent, Freshness, PackSample
from jkbms2mqtt.energy import (
    ZERO,
    Coverage,
    EfcInterval,
    EfcPackShare,
    EnergyTotals,
    GapReason,
    Integrator,
    Interval,
    LocalDayBuckets,
    LocalMonthBuckets,
    MinuteBuckets,
    Sample,
    bank_coverage,
    bank_efc_interval,
    bucketize,
    equivalent_full_cycles,
    pack_coverage,
)
from jkbms2mqtt.store import (
    AggRow,
    CounterRow,
    GapRow,
    RunRow,
    SegmentRow,
    UsageBatch,
    day_key,
    month_key,
)

if TYPE_CHECKING:
    from jkbms2mqtt.highwater import HighWater
    from jkbms2mqtt.store import Store

logger = logging.getLogger(__name__)

MINUTE_RETENTION: Final = timedelta(hours=48)
WINDOW_24H: Final = timedelta(hours=24)
PACK_STATE_PREFIX: Final = "usage_pack:"
BANK_COUNTERS_KEY: Final = "usage_bank_counters"
# A high-water mark raises a restored counter only by more than its published resolution
# (3 decimals kWh, 2 decimals Ah): a mark read back from a rounded MQTT state is no shortfall.
RAISE_TOLERANCE: Final[dict[str, float]] = {
    "charged_kwh": 0.0005, "discharged_kwh": 0.0005, "charged_ah": 0.005, "discharged_ah": 0.005,
}
SHORTFALL_REASON: Final = "restore_shortfall"

Submit = Callable[[Callable[["Store"], object]], object]
"""``StoreWriter.submit``: queue a job for the single writer thread."""


# -- time zone ------------------------------------------------------------------------------

CORE_CONFIG_URL: Final = "http://supervisor/core/api/config"
Opener = Callable[[urllib.request.Request], Any]


def resolve_time_zone(
    token: str | None,
    env: Mapping[str, str],
    opener: Opener | None = None,
) -> ZoneInfo:
    """Home Assistant's time zone for day and month totals.

    Asked from the Core API through the Supervisor (``homeassistant_api``) when a token is
    available; otherwise, or when that fails, the ``TZ`` environment variable; otherwise UTC.
    """
    if token:
        request = urllib.request.Request(CORE_CONFIG_URL, headers={"Authorization": f"Bearer {token}"})
        open_ = opener or (lambda r: urllib.request.urlopen(r, timeout=10))
        try:
            with open_(request) as response:
                name = json.loads(response.read()).get("time_zone")
            return _zone(str(name), "Home Assistant")
        except Exception as exc:
            logger.warning("usage: cannot read Home Assistant's time zone (%s); trying TZ", exc)
    name = env.get("TZ", "").strip()
    if name:
        try:
            return _zone(name, "TZ")
        except ValueError as exc:
            logger.warning("usage: %s", exc)
    logger.info("usage: day and month totals use UTC (no Home Assistant time zone, TZ unset)")
    return ZoneInfo("UTC")


def _zone(name: str, origin: str) -> ZoneInfo:
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"time zone {name!r} from {origin} is unknown") from exc
    logger.info("usage: day and month totals in time zone %s (from %s)", name, origin)
    return zone


# -- JSON codecs for the persisted detector state and run results ------------------------------


def _json_default(value: object) -> object:
    # Enums here are str enums, which json writes as their value by itself.
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def dumps(value: object) -> str:
    return json.dumps(value, default=_json_default, separators=(",", ":"))


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _opt_dt(text: str | None) -> datetime | None:
    return None if text is None else _dt(text)


def _totals(d: Mapping[str, float]) -> EnergyTotals:
    return EnergyTotals(**d)


def _point(d: Mapping[str, Any]) -> RunPoint:
    return RunPoint(_dt(d["t_utc"]), int(d["soc_pct"]), _totals(d["totals"]))


def _reason(value: str | None) -> RejectReason | None:
    return None if value is None else RejectReason(value)


def detector_state_from_json(d: Mapping[str, Any]) -> DetectorState:
    cand = d.get("candidate")
    anchor = d.get("anchor")
    return DetectorState(
        candidate=None if cand is None else Candidate(
            start=_point(cand["start"]),
            end=_point(cand["end"]),
            stats=RunStats(**cand["stats"]),
            end_stats=RunStats(**cand["end_stats"]),
            min_soc=int(cand["min_soc"]),
            freeze_reason=_reason(cand["freeze_reason"]),
            fatal_reason=_reason(cand["fatal_reason"]),
        ),
        anchor=None if anchor is None else SocAnchor(int(anchor["soc_pct"]), float(anchor["net_ah"])),
        last_t_utc=_opt_dt(d.get("last_t_utc")),
        soc_jumps=int(d.get("soc_jumps", 0)),
    )


def run_result_from_json(d: Mapping[str, Any]) -> RunResult:
    values = dict(d)
    for key in ("start_utc", "end_utc", "confirmed_utc"):
        values[key] = _dt(values[key])
    values["reason"] = _reason(values["reason"])
    return RunResult(**values)


def _iso_z(when: datetime | None) -> str | None:
    if when is None:
        return None
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _minute_key(minute: datetime) -> str:
    return minute.astimezone(UTC).isoformat()


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


# -- restored state ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StoredRun:
    run_id: int | None          # None until the store assigned it (a run of this process)
    pack_id: str
    segment_id: int | None
    result: RunResult
    imported: bool = False      # from a history import: predates monitoring, no segment


def run_row(
    result: RunResult, *, pack_id: str, segment_id: int | None, import_id: int | None = None
) -> RunRow:
    """The store row of a capacity run, live or imported (``details`` round-trips through
    ``run_result_from_json``). The store assigns ``run_id``."""
    return RunRow(
        run_id=None, pack_id=pack_id, profile=result.profile_id,
        accepted=result.accepted, reason=None if result.reason is None else result.reason.value,
        start_utc=result.start_utc, end_utc=result.end_utc,
        soc_start_pct=result.soc_start_pct, soc_end_pct=result.soc_end_pct,
        energy_kwh=result.net_discharged_kwh, charge_ah=result.charged_ah,
        estimate_kwh=result.est_full_kwh, coverage=result.coverage,
        segment_id=segment_id, details=dumps(asdict(result)),
        created_utc=result.confirmed_utc, import_id=import_id,
    )


@dataclass(frozen=True)
class RestoredUsage:
    """What the store holds for usage and capacity, read once at start."""

    counters: Mapping[str, CounterRow] = field(default_factory=dict)
    minutes: Sequence[AggRow] = ()
    runs: Sequence[RunRow] = ()
    segments: Sequence[SegmentRow] = ()
    meta: Mapping[str, str] = field(default_factory=dict)


def load_restored(now: datetime) -> Callable[[Store], RestoredUsage]:
    """A writer job reading the usage state (minute rows of the last 48 h)."""

    def job(store: Store) -> RestoredUsage:
        meta = store.meta_with_prefix(PACK_STATE_PREFIX)
        bank = store.get_meta(BANK_COUNTERS_KEY)
        if bank is not None:
            meta[BANK_COUNTERS_KEY] = bank
        return RestoredUsage(
            counters=store.load_counters(),
            minutes=store.load_minutes(now - MINUTE_RETENTION),
            runs=store.load_runs(),
            segments=store.load_segments(),
            meta=meta,
        )

    return job


# -- per pack ---------------------------------------------------------------------------------


@dataclass
class _PackUsage:
    pack_id: str
    monitoring_start_utc: datetime | None = None
    persisted: EnergyTotals = ZERO              # as of ``checkpoint_utc`` (published)
    checkpoint_utc: datetime | None = None
    integrator: Integrator | None = None        # created at the first sample of this process
    detector: RunDetector | None = None
    restored_detector: DetectorState | None = None
    closed: dict[datetime, EnergyTotals] = field(default_factory=dict)   # flushed minutes, 48 h
    pending: dict[datetime, EnergyTotals] = field(default_factory=dict)  # not yet flushed
    pending_gap_s: float = 0.0
    pending_gaps: list[GapRow] = field(default_factory=list)
    last_sample_utc: datetime | None = None
    # EFC since monitoring: (nominal Ah, discharged Ah when it took effect).
    efc: list[tuple[float | None, float]] = field(default_factory=list)
    runs: list[StoredRun] = field(default_factory=list)


@dataclass(frozen=True)
class Usage24h:
    charged_kwh: float
    discharged_kwh: float
    charged_ah: float
    discharged_ah: float
    coverage: Coverage
    window_start_utc: datetime
    window_end_utc: datetime

    @property
    def gap_s(self) -> float:
        return max(0.0, self.coverage.expected_s - self.coverage.covered_s)

    def attributes(self) -> dict[str, Any]:
        ratio = self.coverage.ratio
        return {
            "charged_kwh": round(self.charged_kwh, 3),
            "discharged_kwh": round(self.discharged_kwh, 3),
            "charged_ah": round(self.charged_ah, 2),
            "discharged_ah": round(self.discharged_ah, 2),
            "coverage": None if ratio is None else round(ratio, 4),
            "gap_s": round(self.gap_s, 1),
            "window_start_utc": _iso_z(self.window_start_utc),
            "window_end_utc": _iso_z(self.window_end_utc),
        }


@dataclass(frozen=True)
class SegmentInfo:
    """A configuration segment as stored, with its reason."""

    segment: ConfigSegment
    reason: str


class UsagePipeline:
    """Process-wide sample sink: integrates, detects runs, checkpoints (module docstring)."""

    def __init__(
        self,
        catalog: Catalog,
        *,
        profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
        tz: ZoneInfo,
        restored: RestoredUsage | None = None,
        submit: Submit | None = None,
        missing_fields: frozenset[str] = frozenset(),
        counters_known: bool = True,
        segment_coalesce_s: float = 0.0,
    ) -> None:
        self.catalog = catalog
        self.counters_known = counters_known
        self.segment_coalesce_s = segment_coalesce_s
        self._config_changed: tuple[datetime, datetime] | None = None   # (first, last) change
        self.profile = profile
        self.tz = tz
        self.missing_fields = missing_fields
        self._submit = submit
        self._minutes = MinuteBuckets()
        self._days = LocalDayBuckets(tz)
        self._months = LocalMonthBuckets(tz)
        self._seq = 0
        self._packs: dict[str, _PackUsage] = {}
        self._detach: list[Callable[[], None]] = []
        self.version = 0     # bumped whenever a capacity result or segment changes
        restored = restored or RestoredUsage()
        self.bank_persisted = _bank_counters(restored.meta.get(BANK_COUNTERS_KEY))
        self._restore(restored)
        self._segments: list[SegmentInfo] = [
            SegmentInfo(
                ConfigSegment(
                    s.segment_id, s.start_utc, s.end_utc,
                    tuple((pid, nom) for pid, nom in json.loads(s.details)["members"]),
                    s.profile,
                ),
                s.reason,
            )
            for s in restored.segments
        ]

    # -- wiring -----------------------------------------------------------------------------

    def attach(self) -> None:
        """Receive samples and catalog changes; observe the configuration now."""
        self._detach = [
            self.catalog.add_sample_sink(self.on_sample),
            self.catalog.subscribe(self.on_catalog),
        ]
        self.observe_configuration()

    def detach(self) -> None:
        for undo in self._detach:
            undo()
        self._detach = []

    def new_source(self) -> None:
        """A new MQTT session or bus connection: the next interval of every pack is a gap."""
        self._seq += 1

    def on_catalog(self, event: CatalogEvent) -> None:
        if event is CatalogEvent.FRESHNESS:
            self.flush_not_current()
            return
        if self.segment_coalesce_s <= 0:
            self.observe_configuration()
            return
        now = self.catalog.now_utc()
        first = now if self._config_changed is None else self._config_changed[0]
        self._config_changed = (first, now)

    def tick(self) -> None:
        """Once a second: apply a coalesced configuration change once it has settled."""
        if self._config_changed is None:
            return
        first, last = self._config_changed
        if (self.catalog.now_utc() - last).total_seconds() >= self.segment_coalesce_s:
            self._config_changed = None
            self.observe_configuration(at=first)

    def flush_not_current(self) -> None:
        """Write the open minute of every pack that is no longer current."""
        now = self.catalog.now_mono()
        for pu in self._packs.values():
            if pu.last_sample_utc is None or not (pu.pending or pu.pending_gaps or pu.pending_gap_s):
                continue
            if self.catalog.freshness(pu.pack_id, now) is not Freshness.CURRENT:
                self._flush(pu, boundary=None)

    # -- restore ------------------------------------------------------------------------------

    def _restore(self, restored: RestoredUsage) -> None:
        for pack_id, counter in restored.counters.items():
            pu = self._pack(pack_id)
            pu.monitoring_start_utc = counter.monitoring_start_utc
            pu.persisted = counter.totals
            pu.checkpoint_utc = counter.checkpoint_utc
        for agg in restored.minutes:
            pu = self._pack(agg.pack_id)
            pu.closed[_dt(agg.key)] = agg.totals
        for key, text in restored.meta.items():
            if not key.startswith(PACK_STATE_PREFIX):
                continue
            pu = self._pack(key.removeprefix(PACK_STATE_PREFIX))
            data = json.loads(text)
            pu.efc = [(n, float(a)) for n, a in data.get("efc", [])]
            detector = data.get("detector")
            # A detector state belongs to its profile; another profile starts afresh.
            if detector is not None and data.get("profile") == self.profile.profile_id:
                pu.restored_detector = detector_state_from_json(detector)
        for row in restored.runs:
            result = run_result_from_json(json.loads(row.details))
            self._pack(row.pack_id).runs.append(
                StoredRun(row.run_id, row.pack_id, row.segment_id, result, row.import_id is not None)
            )
        for pu in self._packs.values():
            _sort_runs(pu)

    def apply_high_water(self, marks: HighWater) -> None:
        """Raise counters that fell short of what was already published (module docstring).

        Called with the marks file at start and again after a session read the retained
        counter states. Each raise is logged and stored with a ``restore_shortfall`` gap.
        """
        if not self.counters_known:
            return
        now = self.catalog.now_utc()
        known = {p.pack_id for p in self.catalog.packs()}
        for pack_id, mark in marks.packs.items():
            if pack_id not in known:
                continue    # an identity the restored catalog lost: its number is never reused
            pu = self._pack(pack_id)
            raised = {f: v for f, v in mark.values.items()
                      if v - getattr(pu.persisted, f) > RAISE_TOLERANCE[f]}
            if not raised:
                continue
            short = {f: round(v - getattr(pu.persisted, f), 4) for f, v in sorted(raised.items())}
            before = pu.checkpoint_utc
            pu.persisted = replace(pu.persisted, **raised)
            pu.monitoring_start_utc = pu.monitoring_start_utc or mark.monitoring_start_utc or now
            end = max(t for t in (mark.checkpoint_utc or now, before) if t is not None)
            pu.checkpoint_utc = end
            logger.warning(
                "usage: %s restored counters are below what was already published (short %s); "
                "continuing from the published values, the difference is recorded as a gap",
                pack_id, short,
            )
            batch = UsageBatch(
                tz=str(self.tz.key),
                counters=(CounterRow(pack_id, pu.monitoring_start_utc, pu.persisted, end),),
                gaps=(GapRow(pack_id, before or end, end, SHORTFALL_REASON),),
            )
            self._write(_usage_job(batch))
        raised_bank = {f: v for f, v in marks.bank.items()
                       if v - getattr(self.bank_persisted, f) > RAISE_TOLERANCE[f]}
        if raised_bank:
            self.bank_persisted = replace(self.bank_persisted, **raised_bank)
            logger.warning("usage: bank counters raised to the published values %s", raised_bank)
            self._write(_meta_job(BANK_COUNTERS_KEY, dumps(asdict(self.bank_persisted))))

    def _pack(self, pack_id: str) -> _PackUsage:
        pu = self._packs.get(pack_id)
        if pu is None:
            pu = self._packs[pack_id] = _PackUsage(pack_id)
        return pu

    # -- samples ---------------------------------------------------------------------------------

    def on_sample(self, sample: PackSample) -> None:
        live = sample.live
        pack_id = sample.pack_id
        pu = self._pack(pack_id)
        nominal = self.catalog.nominal(pack_id)
        nominal_ah = None if nominal is None else nominal.capacity_ah
        nominal_kwh = None if nominal is None else nominal.energy_kwh
        if pu.integrator is None:
            pu.integrator = Integrator(pu.persisted)
            pu.detector = RunDetector(
                self.profile, nominal_ah=nominal_ah, nominal_kwh=nominal_kwh,
                state=pu.restored_detector,
            )
        integ, detector = pu.integrator, pu.detector
        assert detector is not None
        if pu.monitoring_start_utc is None:
            pu.monitoring_start_utc = sample.t_utc
        smp = Sample(
            t_utc=sample.t_utc, t_mono=sample.t_mono, voltage_v=live.total_voltage_v,
            current_a=live.total_current_a, soc_pct=live.soc_percentage, source_seq=self._seq,
        )
        first = integ.last_sample is None
        ignored = integ.ignored
        interval = integ.feed(smp, self.catalog.gap_limit_s(pack_id))
        if integ.ignored != ignored:
            return
        if first:
            self._restart_gap(pu, sample.t_utc)
        pu.last_sample_utc = sample.t_utc
        if interval is not None:
            self._account(pu, interval)
        if not pu.efc or pu.efc[-1][0] != nominal_ah:
            pu.efc.append((nominal_ah, integ.totals.discharged_ah))
        detector.set_nominal(nominal_ah, nominal_kwh)
        result = detector.feed(
            smp, interval, integ.totals, temp_c=max_probe_temp(live, self.missing_fields)
        )
        if result is not None:
            self._record_run(pu, result)
        if any(m < self._minutes.key(sample.t_utc) for m in pu.pending):
            self._flush(pu, boundary=self._minutes.key(sample.t_utc))

    def _restart_gap(self, pu: _PackUsage, first_utc: datetime) -> None:
        """The first sample of this process: the time since the checkpoint was not recorded."""
        start = pu.checkpoint_utc
        if start is None or first_utc <= start:
            return
        gap_s = (first_utc - start).total_seconds()
        pu.pending_gap_s += gap_s
        pu.pending_gaps.append(GapRow(pu.pack_id, start, first_utc, GapReason.RESTART.value))
        assert pu.integrator is not None
        pu.integrator.totals = pu.integrator.totals + EnergyTotals(gap_s=gap_s)

    def _account(self, pu: _PackUsage, interval: Interval) -> None:
        if not interval.covered:
            pu.pending_gap_s += interval.totals.gap_s
            reason = interval.gap_reason.value if interval.gap_reason else "gap"
            pu.pending_gaps.append(GapRow(pu.pack_id, interval.start_utc, interval.end_utc, reason))
            return
        for minute, part in bucketize(interval, self._minutes):
            pu.pending[minute] = pu.pending.get(minute, ZERO) + part

    def _record_run(self, pu: _PackUsage, result: RunResult) -> None:
        segment = self.current_segment()
        stored = StoredRun(None, pu.pack_id, None if segment is None else segment.index, result)
        pu.runs.append(stored)
        self.version += 1
        logger.info(
            "capacity: %s run %s → %s %d → %d %% %s%s",
            pu.pack_id, _iso_z(result.start_utc), _iso_z(result.end_utc), result.soc_start_pct,
            result.soc_end_pct, "accepted" if result.accepted else "rejected",
            "" if result.reason is None else f" ({result.reason.value})",
        )
        row = run_row(result, pack_id=pu.pack_id, segment_id=stored.segment_id)
        self._write(lambda store: store.insert_run(row))

    def add_runs(self, rows: Sequence[RunRow]) -> None:
        """Runs another writer stored (a confirmed history import): estimate with them now."""
        for row in rows:
            result = run_result_from_json(json.loads(row.details))
            self._pack(row.pack_id).runs.append(
                StoredRun(row.run_id, row.pack_id, row.segment_id, result, row.import_id is not None)
            )
        for pack_id in {row.pack_id for row in rows}:
            _sort_runs(self._packs[pack_id])
        if rows:
            self.version += 1

    # -- checkpoints ---------------------------------------------------------------------------

    def _flush(self, pu: _PackUsage, *, boundary: datetime | None) -> None:
        """Write the pack's minutes before ``boundary`` (all of them when ``None``)."""
        minutes = sorted(m for m in pu.pending if boundary is None or m < boundary)
        added = ZERO
        minute_rows: list[AggRow] = []
        days: dict[date, EnergyTotals] = {}
        months: dict[date, EnergyTotals] = {}
        for m in minutes:
            totals = pu.pending.pop(m)
            pu.closed[m] = pu.closed.get(m, ZERO) + totals
            minute_rows.append(AggRow(pu.pack_id, _minute_key(m), totals))
            added = added + totals
            day, month = self._days.key(m), self._months.key(m)
            days[day] = days.get(day, ZERO) + totals
            months[month] = months.get(month, ZERO) + totals
        gap = EnergyTotals(gap_s=pu.pending_gap_s)
        pu.persisted = pu.persisted + added + gap
        pu.pending_gap_s = 0.0
        last = pu.last_sample_utc
        assert last is not None
        gaps, pu.pending_gaps = tuple(pu.pending_gaps), []
        # Everything before the checkpoint is accounted for: energy up to the minute boundary,
        # and every recorded gap (a restart gap then starts where these end).
        checkpoint = last if boundary is None else min(boundary, last)
        pu.checkpoint_utc = max([checkpoint, *(g.end_utc for g in gaps)])
        if self.catalog.record(pu.pack_id).expected:
            self.bank_persisted = self.bank_persisted + added + gap
        if boundary is not None:
            for m in [m for m in pu.closed if m < boundary - MINUTE_RETENTION]:
                del pu.closed[m]
        assert pu.monitoring_start_utc is not None
        batch = UsageBatch(
            tz=str(self.tz.key),
            counters=(CounterRow(pu.pack_id, pu.monitoring_start_utc, pu.persisted, pu.checkpoint_utc),),
            minutes=tuple(minute_rows),
            days=tuple(AggRow(pu.pack_id, day_key(d), t) for d, t in sorted(days.items())),
            months=tuple(AggRow(pu.pack_id, month_key(d), t) for d, t in sorted(months.items())),
            gaps=gaps,
            meta={
                PACK_STATE_PREFIX + pu.pack_id: self._pack_state_json(pu),
                BANK_COUNTERS_KEY: dumps(asdict(self.bank_persisted)),
            },
            purge_minutes_before=(pu.checkpoint_utc - MINUTE_RETENTION),
        )
        self._write(lambda store: store.save_usage(batch))

    def _pack_state_json(self, pu: _PackUsage) -> str:
        detector = None if pu.detector is None else asdict(pu.detector.state)
        return dumps({"profile": self.profile.profile_id, "detector": detector, "efc": pu.efc})

    def close(self) -> None:
        """Clean stop: settle a pending configuration change, write every pack's open minute
        and state."""
        if self._config_changed is not None:
            first, self._config_changed = self._config_changed[0], None
            self.observe_configuration(at=first)
        for pu in self._packs.values():
            if pu.last_sample_utc is not None and (pu.pending or pu.pending_gaps or pu.pending_gap_s):
                self._flush(pu, boundary=None)
            elif pu.detector is not None:
                self._write(_meta_job(PACK_STATE_PREFIX + pu.pack_id, self._pack_state_json(pu)))

    def _write(self, job: Callable[[Store], object]) -> None:
        if self._submit is not None:
            self._submit(job)

    # -- configuration segments (CAP-13) -----------------------------------------------------

    def current_segment(self) -> ConfigSegment | None:
        return self._segments[-1].segment if self._segments else None

    def segments(self) -> list[ConfigSegment]:
        return [s.segment for s in self._segments]

    def observe_configuration(self, *, at: datetime | None = None) -> None:
        """Membership (expected packs), their nominal energy and the profile, as now.

        A change starts a new segment (at ``at``, the first change of a coalesced burst,
        default now). A nominal that was unknown and is now known, or the first pack of an
        empty bank, refines the current segment instead: learning the configuration is not a
        change of it.
        """
        now = at or self.catalog.now_utc()
        members = tuple(sorted(
            (p.pack_id, None if (n := self.catalog.nominal(p.pack_id)) is None else n.energy_kwh)
            for p in self.catalog.packs() if p.expected
        ))
        current = self._segments[-1] if self._segments else None
        if current is not None and current.segment.end_utc is None:
            seg = current.segment
            if seg.profile_id == self.profile.profile_id and seg.members == members:
                return
            if seg.profile_id == self.profile.profile_id and _refines(seg.members, members):
                refined = replace(seg, members=members)
                self._segments[-1] = SegmentInfo(refined, current.reason)
                self._save_segment(self._segments[-1])
                self.version += 1
                return
            reason = _segment_reason(seg, members, self.profile.profile_id)
            closed = SegmentInfo(replace(seg, end_utc=now), current.reason)
            self._segments[-1] = closed
            self._save_segment(closed)
        else:
            reason = "start"
        index = max((s.segment.index for s in self._segments), default=0) + 1
        opened = SegmentInfo(ConfigSegment(index, now, None, members, self.profile.profile_id), reason)
        self._segments.append(opened)
        self._save_segment(opened)
        self.version += 1
        logger.info("capacity: configuration segment %d (%s): %d pack(s), profile %s",
                    index, reason, len(members), self.profile.profile_id)

    def _save_segment(self, info: SegmentInfo) -> None:
        seg = info.segment
        row = SegmentRow(
            segment_id=seg.index, start_utc=seg.start_utc, end_utc=seg.end_utc,
            pack_ids=json.dumps(list(seg.pack_ids)), profile=seg.profile_id, reason=info.reason,
            details=json.dumps({"members": [list(m) for m in seg.members]}),
        )
        self._write(lambda store: store.save_segment(row))

    # -- reading: usage ------------------------------------------------------------------------

    def counters(self, pack_id: str) -> EnergyTotals | None:
        """Checkpointed lifetime counters; ``None`` before the pack's first checkpoint, and
        always when the stored usage could not be read (``counters_known``)."""
        pu = self._packs.get(pack_id)
        if not self.counters_known or pu is None or pu.checkpoint_utc is None:
            return None
        return pu.persisted

    def checkpoint_utc(self, pack_id: str) -> datetime | None:
        pu = self._packs.get(pack_id)
        return None if pu is None else pu.checkpoint_utc

    def bank_counters(self) -> EnergyTotals | None:
        """Lifetime bank counters; ``None`` when the stored usage could not be read."""
        return self.bank_persisted if self.counters_known else None

    def monitoring_since(self, pack_id: str) -> datetime | None:
        pu = self._packs.get(pack_id)
        return None if pu is None else pu.monitoring_start_utc

    def usage_24h(self, pack_id: str, now_utc: datetime) -> Usage24h:
        """The last 24 h up to the last complete minute (spec §10).

        Coverage is over the part of the window in which the pack was monitored (spec §5:
        coverage per expected pack-time interval; time before monitoring is no registration,
        not zero use). The published window says so: ``window_start_utc`` is the later of
        24 h ago and the monitoring start, so a window shorter than 24 h reads "since …".
        """
        end = self._minutes.key(now_utc)
        start = end - WINDOW_24H
        pu = self._packs.get(pack_id)
        total = ZERO
        if pu is not None:
            for source in (pu.closed, pu.pending):
                for minute, totals in source.items():
                    if start <= minute < end:
                        total = total + totals
        since = self.monitoring_since(pack_id) or self.catalog.record(pack_id).created_utc
        coverage = pack_coverage(total.covered_s, start, end, [(since, None)])
        return Usage24h(total.charged_kwh, total.discharged_kwh, total.charged_ah,
                        total.discharged_ah, coverage, min(max(start, since), end), end)

    def bank_usage_24h(self, now_utc: datetime) -> Usage24h:
        """Sum over the expected packs; coverage over expected pack-seconds."""
        parts = [self.usage_24h(p.pack_id, now_utc) for p in self.catalog.packs() if p.expected]
        end = self._minutes.key(now_utc)
        return Usage24h(
            sum(u.charged_kwh for u in parts), sum(u.discharged_kwh for u in parts),
            sum(u.charged_ah for u in parts), sum(u.discharged_ah for u in parts),
            bank_coverage(u.coverage for u in parts),
            min((u.window_start_utc for u in parts), default=end - WINDOW_24H), end,
        )

    def efc(self, pack_id: str) -> float | None:
        """``EFC since monitoring``: discharged Ah per nominal interval / nominal Ah."""
        pu = self._packs.get(pack_id)
        total = self.counters(pack_id)
        if pu is None or total is None or not pu.efc:
            return None
        bounds = [a for _, a in pu.efc[1:]] + [total.discharged_ah]
        return equivalent_full_cycles(
            EfcInterval(max(0.0, end - start), nominal)
            for (nominal, start), end in zip(pu.efc, bounds, strict=True)
        )

    # -- reading: capacity ----------------------------------------------------------------------

    def runs(self, pack_id: str) -> list[StoredRun]:
        pu = self._packs.get(pack_id)
        return [] if pu is None else list(pu.runs)

    def pack_since(self, pack_id: str) -> datetime | None:
        """Start of the pack's comparable period: the latest unbroken chain of segments in which
        it is a member with the same nominal energy and the current profile."""
        since: datetime | None = None
        reference: tuple[str, float | None] | None = None
        for info in reversed(self._segments):
            seg = info.segment
            member = next((m for m in seg.members if m[0] == pack_id), None)
            if member is None or seg.profile_id != self.profile.profile_id:
                if reference is None:
                    continue
                break
            if reference is not None and member != reference:
                break
            reference = member
            since = seg.start_utc
        return since

    def pack_estimate(self, pack_id: str) -> PackEstimate:
        """Current estimate; imported runs count while the comparable period reaches back to
        the pack's monitoring start (``capacity`` module docstring, "Imported runs")."""
        nominal = self.catalog.nominal(pack_id)
        runs = self.runs(pack_id)
        since = self.pack_since(pack_id)
        first = next((i.segment.start_utc for i in self._segments
                      if pack_id in i.segment.pack_ids), None)
        preceding = since is not None and since == first
        return current_estimate(
            [r.result for r in runs if not (preceding and r.imported)],
            nominal_kwh=None if nominal is None else nominal.energy_kwh,
            profile=self.profile,
            since_utc=since,
            preceding=[r.result for r in runs if preceding and r.imported],
        )

    def pack_capacity(self, pack_id: str) -> tuple[float | None, dict[str, Any]]:
        """``capacity_estimate`` state and attributes of one pack (contract C8)."""
        estimate = self.pack_estimate(pack_id)
        nominal = self.catalog.nominal(pack_id)
        since = self.pack_since(pack_id)
        runs = self.runs(pack_id)
        results = [r.result for r in runs]
        first = first_valid_estimate(results, profile_id=self.profile.profile_id, since_utc=since)
        change = lifetime_capacity_change(
            first, estimate.estimate_kwh, provisional=estimate.status is not EstimateStatus.ESTIMATED
        )
        segment = self._latest_segment_of(pack_id)
        points = [
            TrendPoint(r.result.end_utc, r.result.est_full_kwh or 0.0, False, r.segment_id)
            for r in runs if r.result.accepted and r.result.profile_id == self.profile.profile_id
        ]
        range_kwh = estimate.result_range_kwh
        efc = self.efc(pack_id)
        attrs: dict[str, Any] = {
            "profile": self.profile.profile_id,
            "status": estimate.status_label,
            "accepted_runs": len(estimate.runs),
            "max_runs": estimate.max_runs,
            "result_range_kwh": None if range_kwh is None else [round(v, 2) for v in range_kwh],
            "last_result_utc": _iso_z(estimate.last_result_utc),
            "nominal_kwh": None if nominal is None else nominal.energy_kwh,
            "nominal_ah": None if nominal is None else nominal.capacity_ah,
            "nominal_source": None if nominal is None else nominal.source,
            "pct_of_nominal": _round(estimate.pct_of_nominal, 1),
            "monitoring_since_utc": _iso_z(self.monitoring_since(pack_id)),
            "first_valid": None if first is None else {
                "kwh": round(first.estimate_kwh, 2), "utc": _iso_z(first.t_utc)},
            "lifetime_change_pct": None if change is None else round(change.change_pct, 2),
            "lifetime_change_provisional": None if change is None else change.provisional,
            "lifetime_accepted_runs": lifetime_accepted_runs(results),
            "efc_since_monitoring": _round(efc, 2),
            "segment": None if segment is None else {
                "id": segment.index, "start_utc": _iso_z(segment.start_utc),
                "profile": segment.profile_id},
            "runs": [_run_attrs(r) for r in reversed(runs[-RUNS_IN_ATTRIBUTES:])],
            "runs_truncated": len(runs) > RUNS_IN_ATTRIBUTES,
            "annual": _annual(points, self.tz),
        }
        state = None if estimate.estimate_kwh is None else round(estimate.estimate_kwh, 2)
        return state, bounded(attrs, "runs", "runs_truncated")

    def _latest_segment_of(self, pack_id: str) -> ConfigSegment | None:
        for info in reversed(self._segments):
            if pack_id in info.segment.pack_ids:
                return info.segment
        return None

    def bank_estimate(self) -> BankEstimate:
        expected = [p.pack_id for p in self.catalog.packs() if p.expected]
        return bank_estimate([self.pack_estimate(pid) for pid in expected],
                             profile_id=self.profile.profile_id)

    def bank_capacity(self) -> tuple[float | None, dict[str, Any]]:
        """``bank_capacity_estimate`` state and attributes (contract C8)."""
        expected = [p.pack_id for p in self.catalog.packs() if p.expected]
        est = self.bank_estimate()
        runs_by_pack = {pid: [r.result for r in self.runs(pid)]
                        for pid in {m for s in self.segments() for m in s.pack_ids}}
        trend: list[TrendPoint] = []
        for seg in self.segments():
            if seg.profile_id != self.profile.profile_id:
                continue
            trend.extend(bank_trend(runs_by_pack, seg, nominal_kwh_by_pack=dict(seg.members)))
        current = self.current_segment()
        comparable = [pt for pt in trend if current is not None and pt.segment_index == current.index]
        first = comparable[0] if comparable else None
        change = lifetime_capacity_change(
            first, est.estimate_kwh, provisional=est.status is not BankStatus.ESTIMATED
        )
        starts = [s for pid in expected if (s := self.monitoring_since(pid)) is not None]
        nominals = [self.catalog.nominal(pid) for pid in expected]
        totals = [self.counters(pid) for pid in expected]
        efc_iv = bank_efc_interval(
            EfcPackShare(0.0 if t is None else t.discharged_ah,
                         None if n is None else n.capacity_ah, None if n is None else n.voltage_v)
            for t, n in zip(totals, nominals, strict=True)
        )
        date_range = est.result_date_range
        attrs: dict[str, Any] = {
            "profile": self.profile.profile_id,
            "status": est.status.value,
            "availability": f"{est.n_available}/{est.n_expected}",
            "nominal_kwh": _round(est.nominal_kwh, 3),
            "ratio_pct": _round(est.ratio_pct, 1),
            "subtotal_kwh": _round(est.subtotal_kwh, 2),
            "subtotal_nominal_kwh": _round(est.subtotal_nominal_kwh, 3),
            "subtotal_label": est.subtotal_label,
            "result_date_range": None if date_range is None else [_iso_z(d) for d in date_range],
            "monitoring_since_utc": _iso_z(min(starts)) if starts else None,
            "first_valid": None if first is None else {
                "kwh": round(first.estimate_kwh, 2), "utc": _iso_z(first.t_utc)},
            "lifetime_change_pct": None if change is None else round(change.change_pct, 2),
            "lifetime_change_provisional": None if change is None else change.provisional,
            "lifetime_accepted_runs": sum(lifetime_accepted_runs(runs_by_pack.get(pid, ()))
                                          for pid in expected),
            "efc_since_monitoring": _round(equivalent_full_cycles([efc_iv]) if expected else None, 2),
            "segments": [_segment_attrs(s) for s in self.segments()[-SEGMENTS_IN_ATTRIBUTES:]],
            "trend": [{"utc": _iso_z(pt.t_utc), "kwh": round(pt.estimate_kwh, 2),
                       "segment": pt.segment_index} for pt in trend[-TREND_POINTS:]],
        }
        state = None if est.estimate_kwh is None else round(est.estimate_kwh, 2)
        return state, bounded(attrs, "trend", None)


# -- helpers ----------------------------------------------------------------------------------

RUNS_IN_ATTRIBUTES: Final = 50
TREND_POINTS: Final = 200
SEGMENTS_IN_ATTRIBUTES: Final = 20
MAX_ATTRIBUTES_BYTES: Final = 12_000


def bounded(attrs: dict[str, Any], key: str, flag: str | None) -> dict[str, Any]:
    """Keep the attributes JSON under ``MAX_ATTRIBUTES_BYTES`` by dropping the oldest entries
    of the list ``attrs[key]`` (newest-first for runs, oldest-first for the trend)."""
    newest_first = flag is not None
    while len(dumps(attrs)) >= MAX_ATTRIBUTES_BYTES and attrs[key]:
        attrs[key] = attrs[key][:-1] if newest_first else attrs[key][1:]
        if flag is not None:
            attrs[flag] = True
    return attrs


def _run_attrs(run: StoredRun) -> dict[str, Any]:
    r = run.result
    return {
        "start_utc": _iso_z(r.start_utc),
        "end_utc": _iso_z(r.end_utc),
        "soc_start": r.soc_start_pct,
        "soc_end": r.soc_end_pct,
        "net_kwh": round(r.net_discharged_kwh, 2),
        "est_full_kwh": _round(r.est_full_kwh, 2),
        "accepted": r.accepted,
        "reason": None if r.reason is None else r.reason.value,
        "temp_min_c": r.temp_min_c,
        "temp_max_c": r.temp_max_c,
        # Published with the bridge's sign convention: + charging, - discharging.
        "current_mean_a": None if r.current_mean_a is None else round(-r.current_mean_a, 1),
        "coverage": _round(r.coverage, 4),
        "profile": r.profile_id,
        "segment": run.segment_id,
    }


def _annual(points: Iterable[TrendPoint], tz: ZoneInfo) -> list[dict[str, Any]]:
    out = []
    for year in annual_development(points, tz):
        change = year.change_pct
        out.append({
            "year": year.year,
            "segment": year.segment_index,
            "first_kwh": round(year.first.estimate_kwh, 2),
            "last_kwh": round(year.last.estimate_kwh, 2),
            "change_pct": _round(change, 2),
            "results": year.n_results,
            "first_utc": _iso_z(year.first.t_utc),
            "last_utc": _iso_z(year.last.t_utc),
            "label": None if change is not None else year.label,
        })
    return out


def _segment_attrs(seg: ConfigSegment) -> dict[str, Any]:
    nominal = seg.nominal_kwh
    return {
        "id": seg.index,
        "start_utc": _iso_z(seg.start_utc),
        "end_utc": _iso_z(seg.end_utc),
        "members": [{"pack_id": pid, "nominal_kwh": nom} for pid, nom in seg.members],
        "nominal_kwh": _round(nominal, 3),
        "profile": seg.profile_id,
    }


def _refines(old: tuple[tuple[str, float | None], ...],
             new: tuple[tuple[str, float | None], ...]) -> bool:
    """An empty bank becoming populated, or the same packs with every difference an unknown
    nominal becoming known: learning the configuration, not changing it."""
    if not old:
        return True
    if [pid for pid, _ in old] != [pid for pid, _ in new]:
        return False
    return all(a == b or a is None for (_, a), (_, b) in zip(old, new, strict=True))


def _segment_reason(seg: ConfigSegment, members: tuple[tuple[str, float | None], ...],
                    profile_id: str) -> str:
    if seg.profile_id != profile_id:
        return "profile"
    if seg.pack_ids != tuple(pid for pid, _ in members):
        return "membership"
    return "nominal"


def _sort_runs(pu: _PackUsage) -> None:
    """Chronological (estimates take the latest runs): imported runs are older than live ones
    stored before them."""
    pu.runs.sort(key=lambda r: r.result.end_utc)


def _usage_job(batch: UsageBatch) -> Callable[[Store], None]:
    return lambda store: store.save_usage(batch)


def _meta_job(key: str, value: str) -> Callable[[Store], None]:
    return lambda store: store.set_meta(key, value)


def _bank_counters(text: str | None) -> EnergyTotals:
    return ZERO if text is None else _totals(json.loads(text))


def default_time_zone() -> ZoneInfo:  # pragma: no cover - add-on glue
    return resolve_time_zone(os.environ.get("SUPERVISOR_TOKEN"), os.environ)
