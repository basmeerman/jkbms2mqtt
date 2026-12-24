"""Measured DC usage per pack: trapezoid integration of V·I and I (spec §10 "Measured usage").

Pure module: no I/O, no clock. Contract C7 in ``ha-dashboards/CONTRACTS.md``.

Sign convention: ``current_a`` + = charging, − = discharging (``JkRealtime.total_current_a``).
Power is the backend-internal product V × I of the same sample (``POWER_SOURCE``); it is never
shown in a UI.

Rules implemented by :class:`Integrator`:

* Integration time comes from the monotonic clock (``t_mono``); placement in buckets from UTC.
* Each interval between two consecutive accepted samples is integrated with the trapezoid rule
  on I and on V·I. When the sign changes inside the interval it is split at the interpolated
  zero crossing, so charge and discharge never cancel out.
* A sample whose ``t_mono`` or ``t_utc`` does not increase is ignored (duplicates, replays,
  backwards clock steps). It is counted in ``Integrator.ignored`` and changes nothing else.
* The interval up to the next accepted sample becomes a *gap* (no energy, no extrapolation)
  when the sample distance exceeds ``max_gap_s`` (3·T, passed in per sample), when the two
  clocks disagree by more than ``clock_tolerance_s`` (a wall-clock jump), when ``source_seq``
  changes (restart / reconnect / source switch) or after :meth:`Integrator.mark_break`.
* BMS counter resets are irrelevant: we never read BMS energy counters, we integrate ourselves.

Bucketing: minute buckets in UTC (keying only; 48 h retention is the store's job) and local
calendar day / month buckets in an IANA time zone with DST (23 h / 25 h days). An interval that
straddles a bucket boundary is split proportionally to its UTC duration.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum
from typing import Final, Protocol
from zoneinfo import ZoneInfo

POWER_SOURCE: Final = "v_times_i"
"""Provenance of the power used for kWh: the product V × I of the same sample."""

DEFAULT_CLOCK_TOLERANCE_S: Final = 2.0


@dataclass(frozen=True, slots=True)
class Sample:
    """One coherent realtime reading of one pack.

    ``t_utc`` must be timezone aware. ``t_mono`` is a monotonic timestamp in seconds from the
    same acquisition. ``source_seq`` identifies the uninterrupted acquisition session: the sample
    sink changes it on every reconnect, add-on restart, topology switch or storage restore, and
    every change makes the interval across it a gap.
    """

    t_utc: datetime
    t_mono: float
    voltage_v: float
    current_a: float
    soc_pct: int | None
    source_seq: int


class GapReason(str, Enum):
    """Why an interval was not integrated."""

    GAP = "measurement_gap"          # sample distance > max_gap_s
    TIME_JUMP = "time_jump"          # monotonic and wall clock disagree
    SOURCE_SWITCH = "source_switch"  # source_seq changed between the two samples
    RESTART = "restart"              # explicit break marker (default reason)
    RESTORE = "restore"              # explicit marker after a storage restore


@dataclass(frozen=True, slots=True)
class EnergyTotals:
    """Charged / discharged Ah and kWh plus covered / gap seconds. Additive."""

    charged_ah: float = 0.0
    discharged_ah: float = 0.0
    charged_kwh: float = 0.0
    discharged_kwh: float = 0.0
    covered_s: float = 0.0
    gap_s: float = 0.0

    @property
    def net_ah(self) -> float:
        """Charged minus discharged Ah (equals ∫I dt over the covered intervals)."""
        return self.charged_ah - self.discharged_ah

    def __add__(self, other: EnergyTotals) -> EnergyTotals:
        return EnergyTotals(
            self.charged_ah + other.charged_ah,
            self.discharged_ah + other.discharged_ah,
            self.charged_kwh + other.charged_kwh,
            self.discharged_kwh + other.discharged_kwh,
            self.covered_s + other.covered_s,
            self.gap_s + other.gap_s,
        )

    def __sub__(self, other: EnergyTotals) -> EnergyTotals:
        return self + other.scaled(-1.0)

    def scaled(self, factor: float) -> EnergyTotals:
        return EnergyTotals(
            self.charged_ah * factor,
            self.discharged_ah * factor,
            self.charged_kwh * factor,
            self.discharged_kwh * factor,
            self.covered_s * factor,
            self.gap_s * factor,
        )


ZERO: Final = EnergyTotals()


@dataclass(frozen=True, slots=True)
class Interval:
    """The span between two consecutive accepted samples, integrated or marked as gap."""

    start_utc: datetime
    end_utc: datetime
    totals: EnergyTotals
    gap_reason: GapReason | None = None

    @property
    def covered(self) -> bool:
        return self.gap_reason is None

    @property
    def duration_s(self) -> float:
        return (self.end_utc - self.start_utc).total_seconds()


def split_trapezoid(a0: float, a1: float, dt: float) -> tuple[float, float]:
    """Trapezoid area of a linear signal from ``a0`` to ``a1`` over ``dt``.

    Returns ``(positive_area, negative_area_magnitude)``. A sign change is split at the
    interpolated zero crossing, so ``positive − negative == (a0 + a1) / 2 · dt`` always holds.
    """
    if a0 >= 0 and a1 >= 0:
        return (a0 + a1) / 2 * dt, 0.0
    if a0 <= 0 and a1 <= 0:
        return 0.0, -(a0 + a1) / 2 * dt
    # Clamp the crossing into [0, dt] and both areas to >= 0: with values near the
    # float limits the interpolation can land a rounding step outside the interval
    # and yield a negative "magnitude" (found by the hypothesis property test).
    t_zero = min(max(dt * a0 / (a0 - a1), 0.0), dt)
    first = a0 * t_zero / 2
    second = a1 * (dt - t_zero) / 2
    if a0 > 0:
        return max(first, 0.0), max(-second, 0.0)
    return max(second, 0.0), max(-first, 0.0)


def integrate_pair(prev: Sample, cur: Sample, dt_s: float) -> EnergyTotals:
    """Energy of one covered interval of ``dt_s`` seconds (no gap checks)."""
    charged_as, discharged_as = split_trapezoid(prev.current_a, cur.current_a, dt_s)
    charged_ws, discharged_ws = split_trapezoid(
        prev.voltage_v * prev.current_a, cur.voltage_v * cur.current_a, dt_s
    )
    return EnergyTotals(
        charged_ah=charged_as / 3600,
        discharged_ah=discharged_as / 3600,
        charged_kwh=charged_ws / 3_600_000,
        discharged_kwh=discharged_ws / 3_600_000,
        covered_s=(cur.t_utc - prev.t_utc).total_seconds(),
    )


class Integrator:
    """Incremental per-pack integrator. Feed samples in arrival order, one at a time.

    ``totals`` is cumulative since ``initial`` (pass the persisted counters after a restart; the
    first sample after construction never bridges back to before it).
    """

    def __init__(
        self,
        initial: EnergyTotals = ZERO,
        *,
        clock_tolerance_s: float = DEFAULT_CLOCK_TOLERANCE_S,
    ) -> None:
        self.totals = initial
        self.clock_tolerance_s = clock_tolerance_s
        self.ignored = 0
        self._prev: Sample | None = None
        self._break: GapReason | None = None

    @property
    def last_sample(self) -> Sample | None:
        return self._prev

    def mark_break(self, reason: GapReason = GapReason.RESTART) -> None:
        """Force the interval up to the next accepted sample to be a gap."""
        self._break = reason

    def feed(self, sample: Sample, max_gap_s: float) -> Interval | None:
        """Process one sample; returns the interval it closes, or ``None``.

        ``None`` means the sample was the first one (nothing to close) or was ignored; the two
        cases are told apart by ``ignored``.
        """
        prev = self._prev
        if prev is None:
            self._prev = sample
            return None
        same_source = sample.source_seq == prev.source_seq
        if sample.t_utc <= prev.t_utc or (same_source and sample.t_mono <= prev.t_mono):
            self.ignored += 1
            return None
        self._prev = sample
        dt_utc = (sample.t_utc - prev.t_utc).total_seconds()
        reason = self._break
        self._break = None
        if reason is None and not same_source:
            reason = GapReason.SOURCE_SWITCH
        if reason is None:
            dt_mono = sample.t_mono - prev.t_mono
            if abs(dt_utc - dt_mono) > self.clock_tolerance_s:
                reason = GapReason.TIME_JUMP
            elif dt_mono > max_gap_s:
                reason = GapReason.GAP
            else:
                totals = integrate_pair(prev, sample, dt_mono)
                self.totals = self.totals + totals
                return Interval(prev.t_utc, sample.t_utc, totals)
        totals = EnergyTotals(gap_s=dt_utc)
        self.totals = self.totals + totals
        return Interval(prev.t_utc, sample.t_utc, totals, reason)


# -- Bucketing -------------------------------------------------------------------------------

class Bucketing[K](Protocol):
    def key(self, t_utc: datetime) -> K:
        """The bucket containing ``t_utc``."""

    def bounds(self, key: K) -> tuple[datetime, datetime]:
        """UTC ``[start, end)`` of the bucket."""


class MinuteBuckets:
    """UTC minute buckets; the key is the minute's start as an aware UTC datetime."""

    def key(self, t_utc: datetime) -> datetime:
        return t_utc.astimezone(UTC).replace(second=0, microsecond=0)

    def bounds(self, key: datetime) -> tuple[datetime, datetime]:
        return key, key + timedelta(minutes=1)


def _local_midnight_utc(day: date, tz: ZoneInfo) -> datetime:
    # fold=0: a skipped midnight maps to the transition instant, a repeated one to its first
    # occurrence — both are the first instant of that local date.
    return datetime.combine(day, time(), tzinfo=tz).astimezone(UTC)


class LocalDayBuckets:
    """Local calendar days in ``tz``; the key is the local date. Days may last 23 or 25 h."""

    def __init__(self, tz: ZoneInfo) -> None:
        self.tz = tz

    def key(self, t_utc: datetime) -> date:
        return t_utc.astimezone(self.tz).date()

    def bounds(self, key: date) -> tuple[datetime, datetime]:
        return _local_midnight_utc(key, self.tz), _local_midnight_utc(key + timedelta(days=1), self.tz)


class LocalMonthBuckets:
    """Local calendar months in ``tz``; the key is the first day of the month."""

    def __init__(self, tz: ZoneInfo) -> None:
        self.tz = tz

    def key(self, t_utc: datetime) -> date:
        return t_utc.astimezone(self.tz).date().replace(day=1)

    def bounds(self, key: date) -> tuple[datetime, datetime]:
        nxt = date(key.year + key.month // 12, key.month % 12 + 1, 1)
        return _local_midnight_utc(key, self.tz), _local_midnight_utc(nxt, self.tz)


def split_span[K](
    start: datetime, end: datetime, bucketing: Bucketing[K]
) -> list[tuple[K, datetime, datetime]]:
    """``[start, end)`` cut at bucket boundaries: ``(key, piece_start, piece_end)``."""
    out: list[tuple[K, datetime, datetime]] = []
    cur = start
    while cur < end:
        key = bucketing.key(cur)
        piece_end = min(end, bucketing.bounds(key)[1])
        out.append((key, cur, piece_end))
        cur = piece_end
    return out


def bucketize[K](interval: Interval, bucketing: Bucketing[K]) -> list[tuple[K, EnergyTotals]]:
    """Distribute an interval's totals over buckets in proportion to UTC duration."""
    total_s = interval.duration_s
    return [
        (key, interval.totals.scaled((b - a).total_seconds() / total_s))
        for key, a, b in split_span(interval.start_utc, interval.end_utc, bucketing)
    ]


# -- Coverage ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Coverage:
    """Covered vs expected seconds; additive over packs (bank coverage per pack-interval)."""

    covered_s: float
    expected_s: float

    @property
    def ratio(self) -> float | None:
        """Share in ``[0, 1]``; ``None`` when nothing was expected."""
        if self.expected_s <= 0:
            return None
        return min(1.0, self.covered_s / self.expected_s)

    def __add__(self, other: Coverage) -> Coverage:
        return Coverage(self.covered_s + other.covered_s, self.expected_s + other.expected_s)


def expected_seconds(
    window_start: datetime,
    window_end: datetime,
    expected_spans: Iterable[tuple[datetime, datetime | None]],
) -> float:
    """Seconds of ``[window_start, window_end)`` during which the pack was expected.

    ``expected_spans`` are ``[start, end)`` intervals (``end=None``: still expected); overlapping
    spans are merged, so nothing is counted twice.
    """
    clipped = sorted(
        (max(s, window_start), min(e or window_end, window_end)) for s, e in expected_spans
    )
    total = 0.0
    cursor = window_start
    for s, e in clipped:
        lo = max(s, cursor)
        if e > lo:
            total += (e - lo).total_seconds()
            cursor = e
    return total


def pack_coverage(
    covered_s: float,
    window_start: datetime,
    window_end: datetime,
    expected_spans: Iterable[tuple[datetime, datetime | None]],
) -> Coverage:
    """Coverage of one pack in a window. Covered time is capped at the expected time."""
    expected = expected_seconds(window_start, window_end, expected_spans)
    return Coverage(min(covered_s, expected), expected)


def bank_coverage(packs: Iterable[Coverage]) -> Coverage:
    """Bank coverage: covered over expected seconds summed per expected pack-interval."""
    total = Coverage(0.0, 0.0)
    for c in packs:
        total = total + c
    return total


# -- Equivalent full cycles ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EfcInterval:
    """Discharged Ah within one nominal-configuration interval and that interval's nominal Ah."""

    discharged_ah: float
    nominal_ah: float | None


@dataclass(frozen=True, slots=True)
class EfcPackShare:
    """One expected pack's part of a bank EFC interval."""

    discharged_ah: float
    nominal_ah: float | None
    nominal_v: float | None


def equivalent_full_cycles(intervals: Iterable[EfcInterval]) -> float | None:
    """``EFC since monitoring`` = Σ discharged Ah / nominal Ah over configuration intervals.

    ``None`` when there is no interval or any interval lacks a positive nominal reference (never
    a silent default). Not the BMS cycle counter.
    """
    total: float | None = None
    for iv in intervals:
        if iv.nominal_ah is None or iv.nominal_ah <= 0:
            return None
        total = (total or 0.0) + iv.discharged_ah / iv.nominal_ah
    return total


def bank_efc_interval(shares: Iterable[EfcPackShare]) -> EfcInterval:
    """Bank interval: Σ discharged Ah / Σ nominal Ah of the then-expected packs.

    Only valid for a parallel bank with equal nominal voltage; otherwise (or with any unknown
    nominal) the interval's nominal is ``None`` and the bank EFC becomes ``None`` — a bank with
    mixed voltages needs a separately labelled energy-based profile (spec §5).
    """
    items = list(shares)
    discharged = sum(s.discharged_ah for s in items)
    voltages = {s.nominal_v for s in items}
    if not items or None in voltages or len(voltages) > 1 or any(s.nominal_ah is None for s in items):
        return EfcInterval(discharged, None)
    return EfcInterval(discharged, sum(s.nominal_ah or 0.0 for s in items))
