"""Automatic capacity estimate ``soc_dc_estimate_v1`` and its aggregations (spec §5, §10).

Pure module: no I/O, no clock. Contract C7 in ``docs/bbc/CONTRACTS.md``. Every value returned
is a plain frozen dataclass a store can persist as-is.

The estimate is *not* an independent capacity test or SoH: it is measured net DC energy divided
by the BMS-reported SoC drop, and it is never clipped at 100 %.

Run detection (:class:`RunDetector`), the exact treatment per spec §10 steps 1–8:

Start (step 2)
    A candidate starts at a sample with SoC ≥ ``start_soc_min_pct``. While the candidate is clean
    and a later sample reaches the same or a higher SoC, the start moves forward, so the start is
    the *last sample of the high plateau* before the descent; charging on that plateau never
    belongs to the run. A blocked candidate (see below) is replaced by the next sample with
    SoC ≥ ``start_soc_min_pct``.

Plateaus / end point (step 3)
    The end is the *last sample of the minimum-SoC plateau before recharging*: every clean sample
    whose SoC is ≤ the current end's SoC and that is not charging (``current_a ≤
    end_max_current_a``) becomes the new end, together with a snapshot of the cumulative counters
    and run statistics. The end is confirmed once SoC rises ``end_confirm_rise_pp`` above the
    lowest SoC seen; only then a result is emitted. Energy charged after the end is not part of
    the run.

Short charge pulses and real reversals (step 4)
    Charged kWh since the start is tracked. Up to ``recharge_tolerance_frac`` × nominal kWh it is
    allowed and subtracted (net discharged = discharged − charged). Exceeding it *freezes* the
    end: later samples can no longer become the end. A reversal after the end has reached
    ≤ ``end_soc_max_pct`` therefore simply closes the run at its pre-recharge end (accepted); a
    reversal earlier leaves the end above ``end_soc_max_pct`` and the confirmed candidate is
    rejected with ``recharge_exceeded``.

Gaps, restarts, time jumps, source switches (step 5)
    Any non-covered interval (the integrator's gap rules: > 3·T, restart/source-switch marker,
    clock disagreement), and the first sample after the detector or integrator was (re)created,
    also *freeze* the end with that reason. The run is evaluated on the clean span before the
    event: an end already ≤ ``end_soc_max_pct`` is valid (the energy start→end was fully
    recorded); otherwise the candidate is rejected with the gap reason. A run never bridges a
    restart, however short the clock distance.

SoC jumps (step 5)
    At every SoC change the observed step since the previous change (the *anchor*, i.e. over the
    actual SoC-update interval) is compared with the integrated net Ah expressed in pp of nominal
    Ah. Integer quantisation makes a normal step deviate by < 1 pp, so a step is plausible while
    ``|observed − expected| ≤ soc_jump_abs_tolerance_pp + soc_jump_rel_tolerance·|expected|``.
    An implausible step (reset, calibration jump) rejects the whole candidate (``soc_jump``),
    because the SoC scale itself is then in doubt; the energy integration is unaffected. The
    anchor is reset across gaps (no evaluation over unrecorded intervals).

Imported runs (spec §5, §10 "optionele historische import")
    A run from a history import has no configuration segment (``segment_id`` None): it predates
    monitoring. It counts in the current estimate exactly when its profile id is the current one
    and the pack's comparable period (same membership, nominal and profile) still reaches back
    to the pack's monitoring start — the imported history directly precedes that period. After
    a nominal or profile change the comparable period starts later and imported runs, like the
    live runs before the change, stay visible but out of the estimate.

Result (steps 6–8)
    ``est_full_kwh = net_discharged_kwh / (drop_pp / 100)``; the measured energy is kept beside
    it. Temperature min/max and discharge current mean/max are stored, never used to correct.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Final, overload
from zoneinfo import ZoneInfo

from jkbms2mqtt.energy import EnergyTotals, Interval, Sample

# -- Profile ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SocDcEstimateV1:
    """Versioned estimator profile. Changing any tolerance requires a new ``profile_id``."""

    profile_id: str = "soc_dc_estimate_v1"
    start_soc_min_pct: int = 95
    end_soc_max_pct: int = 15
    min_drop_pp: int = 80
    end_confirm_rise_pp: int = 3
    recharge_tolerance_frac: float = 0.005     # of nominal pack energy
    max_gap_cycles: float = 3.0                # integration gap limit = max_gap_cycles · T
    soc_jump_abs_tolerance_pp: float = 1.5     # > 1 pp integer quantisation, < a real reset
    soc_jump_rel_tolerance: float = 0.1        # of the expected step (long SoC-update intervals)
    end_max_current_a: float = 0.0             # a sample charging harder is no end point
    max_runs_in_estimate: int = 3

    def max_gap_s(self, cycle_s: float) -> float:
        """Sample-distance limit to pass to ``Integrator.feed`` for a pack with cycle ``T``."""
        return self.max_gap_cycles * cycle_s


SOC_DC_ESTIMATE_V1: Final = SocDcEstimateV1()


def profile_for(start_soc_min_pct: int, end_soc_max_pct: int, min_drop_pp: int) -> SocDcEstimateV1:
    """The ``soc_dc_estimate_v1`` profile with the add-on's run criteria (``capacity_profile``).

    The defaults give ``SOC_DC_ESTIMATE_V1`` itself. Any other combination gets a profile id
    that names it, e.g. ``soc_dc_estimate_v1[s95,e40,d50]``: results of different criteria are
    never mixed in one estimate, and the change starts a new configuration segment.
    """
    base = SOC_DC_ESTIMATE_V1
    params = (start_soc_min_pct, end_soc_max_pct, min_drop_pp)
    if params == (base.start_soc_min_pct, base.end_soc_max_pct, base.min_drop_pp):
        return base
    return replace(
        base,
        profile_id=f"{base.profile_id}[s{start_soc_min_pct},e{end_soc_max_pct},d{min_drop_pp}]",
        start_soc_min_pct=start_soc_min_pct,
        end_soc_max_pct=end_soc_max_pct,
        min_drop_pp=min_drop_pp,
    )


class RejectReason(str, Enum):
    MEASUREMENT_GAP = "measurement_gap"
    TIME_JUMP = "time_jump"
    SOURCE_SWITCH = "source_switch"
    RESTART = "restart"
    RESTORE = "restore"
    RECHARGE_EXCEEDED = "recharge_exceeded"
    SOC_UNAVAILABLE = "soc_unavailable"
    SOC_JUMP = "soc_jump"
    NOMINAL_UNKNOWN = "nominal_unknown"
    CONFIGURATION_CHANGED = "configuration_changed"
    END_SOC_TOO_HIGH = "end_soc_too_high"
    DROP_TOO_SMALL = "drop_too_small"


# -- Detector state (plain, persistable) ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunPoint:
    """A moment of the run with the pack's cumulative counters at that moment."""

    t_utc: datetime
    soc_pct: int
    totals: EnergyTotals


@dataclass(frozen=True, slots=True)
class RunStats:
    """Running load/temperature context since the candidate start."""

    temp_min_c: float | None = None
    temp_max_c: float | None = None
    discharge_max_a: float = 0.0

    def add(self, current_a: float, temp_c: float | None) -> RunStats:
        tmin, tmax = self.temp_min_c, self.temp_max_c
        if temp_c is not None:
            tmin = temp_c if tmin is None else min(tmin, temp_c)
            tmax = temp_c if tmax is None else max(tmax, temp_c)
        return RunStats(tmin, tmax, max(self.discharge_max_a, -current_a))


@dataclass(frozen=True, slots=True)
class Candidate:
    start: RunPoint
    end: RunPoint
    stats: RunStats
    end_stats: RunStats
    min_soc: int
    freeze_reason: RejectReason | None = None   # end no longer moves
    fatal_reason: RejectReason | None = None    # whole candidate rejected

    @property
    def blocked(self) -> bool:
        return self.freeze_reason is not None or self.fatal_reason is not None


@dataclass(frozen=True, slots=True)
class SocAnchor:
    """Where the current SoC level was first seen: SoC and cumulative net Ah."""

    soc_pct: int
    net_ah: float


@dataclass(frozen=True, slots=True)
class DetectorState:
    candidate: Candidate | None = None
    anchor: SocAnchor | None = None
    last_t_utc: datetime | None = None
    soc_jumps: int = 0


@dataclass(frozen=True, slots=True)
class RunResult:
    """One confirmed candidate, accepted or rejected with a reason."""

    profile_id: str
    accepted: bool
    reason: RejectReason | None
    start_utc: datetime
    end_utc: datetime
    confirmed_utc: datetime
    soc_start_pct: int
    soc_end_pct: int
    discharged_kwh: float          # gross measured, start → end
    charged_kwh: float             # measured charging within the run (≤ tolerance if accepted)
    net_discharged_kwh: float
    discharged_ah: float
    charged_ah: float
    est_full_kwh: float | None     # only for accepted runs
    nominal_kwh: float | None
    temp_min_c: float | None
    temp_max_c: float | None
    current_mean_a: float | None   # mean net discharge current (A, positive = discharging)
    current_max_a: float           # largest discharge current seen (A)
    coverage: float | None         # covered seconds / span

    @property
    def soc_drop_pp(self) -> int:
        return self.soc_start_pct - self.soc_end_pct

    @property
    def pct_of_nominal(self) -> float | None:
        if self.est_full_kwh is None or not self.nominal_kwh:
            return None
        return self.est_full_kwh / self.nominal_kwh * 100


def estimate_full_kwh(net_discharged_kwh: float, soc_drop_pp: float) -> float:
    """Spec §10 step 6: ``net discharged kWh / (SoC drop / 100)``."""
    return net_discharged_kwh / (soc_drop_pp / 100)


def soc_step_plausible(
    observed_pp: float, net_ah: float, nominal_ah: float, profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1
) -> bool:
    """Whether a SoC change fits the integrated Ah over the same SoC-update interval."""
    expected_pp = net_ah / nominal_ah * 100
    limit = profile.soc_jump_abs_tolerance_pp + profile.soc_jump_rel_tolerance * abs(expected_pp)
    return abs(observed_pp - expected_pp) <= limit


class RunDetector:
    """Incremental per-pack run detector (see the module docstring for the rules).

    Feed every sample the :class:`~jkbms2mqtt.energy.Integrator` accepted, right after it, with
    the interval it returned and its cumulative ``totals``. Samples whose ``t_utc`` does not
    increase are ignored here too. After a restart pass the persisted ``state``; the first feed
    (a fresh integrator returns ``None``) then freezes any open candidate as ``restart``.
    """

    def __init__(
        self,
        profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
        *,
        nominal_ah: float | None,
        nominal_kwh: float | None,
        state: DetectorState | None = None,
    ) -> None:
        self.profile = profile
        self.nominal_ah = nominal_ah
        self.nominal_kwh = nominal_kwh
        st = state or DetectorState()
        self._cand = st.candidate
        self._anchor = st.anchor
        self._last_t = st.last_t_utc
        self.soc_jumps = st.soc_jumps

    @property
    def state(self) -> DetectorState:
        return DetectorState(self._cand, self._anchor, self._last_t, self.soc_jumps)

    def set_nominal(self, nominal_ah: float | None, nominal_kwh: float | None) -> None:
        """A changed nominal reference is a new configuration: an open candidate is rejected."""
        if (nominal_ah, nominal_kwh) == (self.nominal_ah, self.nominal_kwh):
            return
        self.nominal_ah, self.nominal_kwh = nominal_ah, nominal_kwh
        self._anchor = None
        self._cand = _block(self._cand, RejectReason.CONFIGURATION_CHANGED, fatal=True)

    def feed(
        self,
        sample: Sample,
        interval: Interval | None,
        totals: EnergyTotals,
        *,
        temp_c: float | None = None,
    ) -> RunResult | None:
        if self._last_t is not None and sample.t_utc <= self._last_t:
            return None
        self._last_t = sample.t_utc
        cand = self._cand
        p = self.profile

        if interval is None:
            self._anchor = None
            cand = _block(cand, RejectReason.RESTART, fatal=False)
        elif interval.gap_reason is not None:
            self._anchor = None
            cand = _block(cand, RejectReason(interval.gap_reason.value), fatal=False)

        soc = sample.soc_pct
        if soc is None:
            self._anchor = None
            self._cand = _block(cand, RejectReason.SOC_UNAVAILABLE, fatal=False)
            return None

        anchor = self._anchor
        if (
            anchor is not None
            and soc != anchor.soc_pct
            and self.nominal_ah
            and not soc_step_plausible(
                soc - anchor.soc_pct, totals.net_ah - anchor.net_ah, self.nominal_ah, p
            )
        ):
            self.soc_jumps += 1
            cand = _block(cand, RejectReason.SOC_JUMP, fatal=True)
        if anchor is None or soc != anchor.soc_pct:
            self._anchor = SocAnchor(soc, totals.net_ah)

        if not self.nominal_ah or not self.nominal_kwh:
            cand = _block(cand, RejectReason.NOMINAL_UNKNOWN, fatal=True)

        result: RunResult | None = None
        if cand is not None:
            stats = cand.stats.add(sample.current_a, temp_c)
            cand = replace(cand, stats=stats, min_soc=min(cand.min_soc, soc))
            charged = totals.charged_kwh - cand.start.totals.charged_kwh
            if not cand.blocked and charged > p.recharge_tolerance_frac * (self.nominal_kwh or 0.0):
                cand = _block(cand, RejectReason.RECHARGE_EXCEEDED, fatal=False)
            if cand.min_soc <= p.end_soc_max_pct and soc >= cand.min_soc + p.end_confirm_rise_pp:
                result = self._finish(cand, sample.t_utc)
                cand = None

        point = RunPoint(sample.t_utc, soc, totals)
        if soc >= p.start_soc_min_pct and (cand is None or cand.blocked or soc >= cand.start.soc_pct):
            stats = RunStats().add(sample.current_a, temp_c)
            cand = Candidate(point, point, stats, stats, soc)
        elif (
            cand is not None
            and not cand.blocked
            and soc <= cand.end.soc_pct
            and sample.current_a <= p.end_max_current_a
        ):
            cand = replace(cand, end=point, end_stats=cand.stats)
        self._cand = cand
        return result

    def _finish(self, cand: Candidate, confirmed_utc: datetime) -> RunResult:
        p = self.profile
        start, end = cand.start, cand.end
        d = end.totals - start.totals
        drop = start.soc_pct - end.soc_pct
        reason = cand.fatal_reason
        if reason is None and end.soc_pct > p.end_soc_max_pct:
            reason = cand.freeze_reason or RejectReason.END_SOC_TOO_HIGH
        if reason is None and drop < p.min_drop_pp:
            reason = RejectReason.DROP_TOO_SMALL
        net = d.discharged_kwh - d.charged_kwh
        span_s = (end.t_utc - start.t_utc).total_seconds()
        return RunResult(
            profile_id=p.profile_id,
            accepted=reason is None,
            reason=reason,
            start_utc=start.t_utc,
            end_utc=end.t_utc,
            confirmed_utc=confirmed_utc,
            soc_start_pct=start.soc_pct,
            soc_end_pct=end.soc_pct,
            discharged_kwh=d.discharged_kwh,
            charged_kwh=d.charged_kwh,
            net_discharged_kwh=net,
            discharged_ah=d.discharged_ah,
            charged_ah=d.charged_ah,
            est_full_kwh=estimate_full_kwh(net, drop) if reason is None else None,
            nominal_kwh=self.nominal_kwh,
            temp_min_c=cand.end_stats.temp_min_c,
            temp_max_c=cand.end_stats.temp_max_c,
            current_mean_a=(-d.net_ah * 3600 / d.covered_s) if d.covered_s > 0 else None,
            current_max_a=cand.end_stats.discharge_max_a,
            coverage=(d.covered_s / span_s) if span_s > 0 else None,
        )


@overload
def _block(cand: Candidate, reason: RejectReason, *, fatal: bool) -> Candidate: ...
@overload
def _block(cand: None, reason: RejectReason, *, fatal: bool) -> None: ...
@overload
def _block(cand: Candidate | None, reason: RejectReason, *, fatal: bool) -> Candidate | None: ...
def _block(cand: Candidate | None, reason: RejectReason, *, fatal: bool) -> Candidate | None:
    if cand is None:
        return None
    if fatal:
        return cand if cand.fatal_reason else replace(cand, fatal_reason=reason)
    return cand if cand.freeze_reason else replace(cand, freeze_reason=reason)


# -- Pack estimate ----------------------------------------------------------------------------


class EstimateStatus(str, Enum):
    ESTIMATED = "Estimated"
    PROVISIONAL = "Provisional"
    NO_VALID_RUN = "No valid run yet"


@dataclass(frozen=True, slots=True)
class PackEstimate:
    """Headline estimate: median of ≤ 3 latest accepted runs of one profile."""

    profile_id: str
    status: EstimateStatus
    runs: tuple[RunResult, ...]        # contributing runs, oldest first
    estimate_kwh: float | None
    nominal_kwh: float | None
    max_runs: int = 3

    @property
    def usable(self) -> bool:
        return self.estimate_kwh is not None

    @property
    def status_label(self) -> str:
        if self.status is EstimateStatus.PROVISIONAL:
            return f"Provisional · {len(self.runs)}/{self.max_runs}"
        return str(self.status.value)

    @property
    def accepted_runs_label(self) -> str:
        return f"{len(self.runs)}/{self.max_runs}"

    @property
    def result_range_kwh(self) -> tuple[float, float] | None:
        values = [r.est_full_kwh for r in self.runs if r.est_full_kwh is not None]
        return (min(values), max(values)) if values else None

    @property
    def last_result_utc(self) -> datetime | None:
        return self.runs[-1].end_utc if self.runs else None

    @property
    def first_result_utc(self) -> datetime | None:
        return self.runs[0].end_utc if self.runs else None

    @property
    def pct_of_nominal(self) -> float | None:
        if self.estimate_kwh is None or not self.nominal_kwh:
            return None
        return self.estimate_kwh / self.nominal_kwh * 100


def accepted_runs(
    runs: Iterable[RunResult],
    *,
    profile_id: str = SOC_DC_ESTIMATE_V1.profile_id,
    since_utc: datetime | None = None,
    until_utc: datetime | None = None,
) -> list[RunResult]:
    """Accepted runs of one profile, oldest first, optionally limited to a segment window.

    A run belongs to the window when it started at/after ``since_utc`` and ended at/before
    ``until_utc``.
    """
    out = [
        r for r in runs
        if r.accepted
        and r.profile_id == profile_id
        and (since_utc is None or r.start_utc >= since_utc)
        and (until_utc is None or r.end_utc <= until_utc)
    ]
    return sorted(out, key=lambda r: r.end_utc)


def current_estimate(
    runs: Iterable[RunResult],
    *,
    nominal_kwh: float | None,
    profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
    since_utc: datetime | None = None,
    as_of_utc: datetime | None = None,
    preceding: Iterable[RunResult] = (),
) -> PackEstimate:
    """Median of the ≤ ``max_runs_in_estimate`` latest accepted runs of ``profile``.

    ``preceding`` are runs from before monitoring (a history import): they carry no
    configuration segment, so ``since_utc`` does not apply to them; the profile does
    (spec §5 "mediaan van maximaal drie laatste geldige trajecten volgens het actuele
    profiel"). The caller passes them only while the pack's comparable period reaches
    back to its monitoring start (``UsagePipeline.pack_estimate``).

    No accepted run → ``estimate_kwh is None`` and status ``No valid run yet`` (never 100 %).
    """
    n = profile.max_runs_in_estimate
    used = tuple(sorted(
        [*accepted_runs(runs, profile_id=profile.profile_id, since_utc=since_utc, until_utc=as_of_utc),
         *accepted_runs(preceding, profile_id=profile.profile_id, until_utc=as_of_utc)],
        key=lambda r: r.end_utc,
    )[-n:])
    if not used:
        return PackEstimate(profile.profile_id, EstimateStatus.NO_VALID_RUN, (), None, nominal_kwh, n)
    status = EstimateStatus.ESTIMATED if len(used) >= n else EstimateStatus.PROVISIONAL
    median = statistics.median(r.est_full_kwh or 0.0 for r in used)
    return PackEstimate(profile.profile_id, status, used, median, nominal_kwh, n)


def first_valid_estimate(
    runs: Iterable[RunResult],
    *,
    profile_id: str = SOC_DC_ESTIMATE_V1.profile_id,
    since_utc: datetime | None = None,
) -> TrendPoint | None:
    """``First valid capacity estimate`` of a pack: its first accepted run of the profile."""
    points = pack_trend(runs, profile_id=profile_id, since_utc=since_utc)
    return points[0] if points else None


def lifetime_accepted_runs(runs: Iterable[RunResult], *, profile_id: str | None = None) -> int:
    """Accepted pack runs (any profile unless given). For a bank: pack runs, not bank tests."""
    return sum(1 for r in runs if r.accepted and (profile_id is None or r.profile_id == profile_id))


# -- Bank estimate ----------------------------------------------------------------------------


class BankStatus(str, Enum):
    ESTIMATED = "Estimated"
    PROVISIONAL = "Provisional"
    INCOMPLETE = "Incomplete"


@dataclass(frozen=True, slots=True)
class BankEstimate:
    status: BankStatus
    n_expected: int
    n_available: int
    estimate_kwh: float | None             # only when every expected pack is usable
    nominal_kwh: float | None              # all expected packs; None if any nominal unknown
    ratio_pct: float | None                # Σ estimate / Σ nominal, not a mean of percentages
    subtotal_kwh: float | None             # Incomplete only: the usable subset
    subtotal_nominal_kwh: float | None     # same subset as subtotal_kwh
    subtotal_ratio_pct: float | None
    result_date_range: tuple[datetime, datetime] | None

    @property
    def availability_label(self) -> str:
        return f"{self.n_available}/{self.n_expected} packs"

    @property
    def subtotal_label(self) -> str | None:
        if self.subtotal_kwh is None:
            return None
        return f"Available subtotal · {self.availability_label}"


def _sum_or_none(values: Iterable[float | None]) -> float | None:
    vals = list(values)
    if not vals or any(v is None for v in vals):
        return None
    return sum(v or 0.0 for v in vals)


def _ratio(num: float | None, den: float | None) -> float | None:
    return None if num is None or not den else num / den * 100


def _date_range(packs: Iterable[PackEstimate]) -> tuple[datetime, datetime] | None:
    ends = [r.end_utc for pe in packs for r in pe.runs]
    return (min(ends), max(ends)) if ends else None


def bank_estimate(
    expected_packs: Sequence[PackEstimate], *, profile_id: str = SOC_DC_ESTIMATE_V1.profile_id
) -> BankEstimate:
    """Spec §5 bank aggregation over the *expected* packs (offline packs included).

    Complete only when every expected pack has a usable estimate of ``profile_id``; otherwise
    ``Incomplete`` with an explicitly labelled subtotal whose numerator and denominator use the
    same subset. Status priority Incomplete → Provisional → Estimated.
    """
    usable = [pe for pe in expected_packs if pe.usable and pe.profile_id == profile_id]
    n_exp, n_av = len(expected_packs), len(usable)
    nominal = _sum_or_none(pe.nominal_kwh for pe in expected_packs)
    if n_exp == 0 or n_av < n_exp:
        sub = _sum_or_none(pe.estimate_kwh for pe in usable)
        sub_nom = _sum_or_none(pe.nominal_kwh for pe in usable)
        return BankEstimate(
            BankStatus.INCOMPLETE, n_exp, n_av, None, nominal, None,
            sub, sub_nom, _ratio(sub, sub_nom), _date_range(usable),
        )
    total = _sum_or_none(pe.estimate_kwh for pe in usable)
    provisional = any(pe.status is EstimateStatus.PROVISIONAL for pe in usable)
    status = BankStatus.PROVISIONAL if provisional else BankStatus.ESTIMATED
    return BankEstimate(
        status, n_exp, n_av, total, nominal, _ratio(total, nominal),
        None, None, None, _date_range(usable),
    )


# -- Trends, segments, periods ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrendPoint:
    """A real result moment. For bank points the contributions' date spread is kept."""

    t_utc: datetime
    estimate_kwh: float
    provisional: bool = False
    segment_index: int | None = None
    contributions_from_utc: datetime | None = None   # oldest contributing run end
    contributions_to_utc: datetime | None = None     # newest contributing run end


def pack_trend(
    runs: Iterable[RunResult],
    *,
    profile_id: str = SOC_DC_ESTIMATE_V1.profile_id,
    since_utc: datetime | None = None,
    until_utc: datetime | None = None,
    segment_index: int | None = None,
) -> list[TrendPoint]:
    """One point per accepted run at its end time (no interpolated daily points)."""
    return [
        TrendPoint(r.end_utc, r.est_full_kwh or 0.0, False, segment_index, r.end_utc, r.end_utc)
        for r in accepted_runs(runs, profile_id=profile_id, since_utc=since_utc, until_utc=until_utc)
    ]


@dataclass(frozen=True, slots=True)
class PackConfig:
    pack_id: str
    expected: bool
    nominal_kwh: float | None
    online: bool = True          # recorded for completeness; never changes the segment


@dataclass(frozen=True, slots=True)
class ConfigObservation:
    """The bank configuration as observed from ``t_utc`` on."""

    t_utc: datetime
    packs: tuple[PackConfig, ...]
    profile_id: str = SOC_DC_ESTIMATE_V1.profile_id


@dataclass(frozen=True, slots=True)
class ConfigSegment:
    """Period with comparable membership, nominal reference and estimator profile."""

    index: int
    start_utc: datetime
    end_utc: datetime | None                         # None: current segment
    members: tuple[tuple[str, float | None], ...]    # (pack_id, nominal kWh), sorted by pack_id
    profile_id: str

    @property
    def pack_ids(self) -> tuple[str, ...]:
        return tuple(pid for pid, _ in self.members)

    @property
    def nominal_kwh(self) -> float | None:
        return _sum_or_none(n for _, n in self.members)

    def contains(self, t_utc: datetime) -> bool:
        return self.start_utc <= t_utc and (self.end_utc is None or t_utc < self.end_utc)


def config_segments(observations: Iterable[ConfigObservation]) -> list[ConfigSegment]:
    """Cut observations into segments. Membership (expected set — addition, removal,
    replacement as a new pack id), a pack's nominal or the profile starts a new segment; a pack
    being offline does not."""
    segments: list[ConfigSegment] = []
    for obs in sorted(observations, key=lambda o: o.t_utc):
        members = tuple(sorted((pc.pack_id, pc.nominal_kwh) for pc in obs.packs if pc.expected))
        last = segments[-1] if segments else None
        if last is not None and (last.members, last.profile_id) == (members, obs.profile_id):
            continue
        if last is not None:
            segments[-1] = replace(last, end_utc=obs.t_utc)
        segments.append(ConfigSegment(len(segments), obs.t_utc, None, members, obs.profile_id))
    return segments


def segment_at(segments: Iterable[ConfigSegment], t_utc: datetime) -> ConfigSegment | None:
    return next((s for s in segments if s.contains(t_utc)), None)


def bank_trend(
    runs_by_pack: Mapping[str, Sequence[RunResult]],
    segment: ConfigSegment,
    *,
    nominal_kwh_by_pack: Mapping[str, float | None] | None = None,
) -> list[TrendPoint]:
    """Bank trend within one segment.

    At each accepted run end of a member pack, the bank value is the sum of every member's
    current estimate as of that moment (median of ≤ 3 latest accepted runs within the segment),
    only when *all* members have one. Each point keeps the date spread of its contributions —
    it is not a simultaneous bank test. Segments are never joined.
    """
    profile = replace(SOC_DC_ESTIMATE_V1, profile_id=segment.profile_id)
    nominals = nominal_kwh_by_pack or {}
    in_segment = {
        pid: accepted_runs(runs_by_pack.get(pid, ()), profile_id=segment.profile_id,
                           since_utc=segment.start_utc, until_utc=segment.end_utc)
        for pid in segment.pack_ids
    }
    moments = sorted({r.end_utc for rs in in_segment.values() for r in rs})
    points: list[TrendPoint] = []
    for t in moments:
        estimates = [
            current_estimate(in_segment[pid], nominal_kwh=nominals.get(pid), profile=profile, as_of_utc=t)
            for pid in segment.pack_ids
        ]
        if not all(e.usable for e in estimates):
            continue
        ends = [r.end_utc for e in estimates for r in e.runs]
        points.append(TrendPoint(
            t,
            sum(e.estimate_kwh or 0.0 for e in estimates),
            any(e.status is EstimateStatus.PROVISIONAL for e in estimates),
            segment.index,
            min(ends),
            max(ends),
        ))
    return points


@dataclass(frozen=True, slots=True)
class LifetimeChange:
    first: TrendPoint
    current_kwh: float
    change_pct: float
    provisional: bool


def lifetime_capacity_change(
    first: TrendPoint | None, current_kwh: float | None, *, provisional: bool
) -> LifetimeChange | None:
    """``(current / first comparable − 1) × 100``; ``None`` without a comparable reference."""
    if first is None or current_kwh is None or first.estimate_kwh <= 0:
        return None
    return LifetimeChange(first, current_kwh, (current_kwh / first.estimate_kwh - 1) * 100, provisional)


@dataclass(frozen=True, slots=True)
class AnnualDevelopment:
    year: int
    segment_index: int | None
    n_results: int
    first: TrendPoint
    last: TrendPoint

    @property
    def insufficient(self) -> bool:
        return self.n_results < 2

    @property
    def change_pct(self) -> float | None:
        """First → last change within the year; never annualised."""
        if self.insufficient or self.first.estimate_kwh <= 0:
            return None
        return (self.last.estimate_kwh / self.first.estimate_kwh - 1) * 100

    @property
    def label(self) -> str:
        change = self.change_pct
        return "Insufficient results" if change is None else f"{change:+.1f} %"


def annual_development(points: Iterable[TrendPoint], tz: ZoneInfo) -> list[AnnualDevelopment]:
    """First and last comparable point per local calendar year (and segment), oldest first."""
    groups: dict[tuple[int, int | None], list[TrendPoint]] = {}
    for pt in sorted(points, key=lambda x: x.t_utc):
        groups.setdefault((pt.t_utc.astimezone(tz).year, pt.segment_index), []).append(pt)
    return [
        AnnualDevelopment(year, seg, len(pts), pts[0], pts[-1])
        for (year, seg), pts in groups.items()
    ]


class Period(str, Enum):
    DAYS_30 = "30 days"
    DAYS_90 = "90 days"
    YEAR_1 = "1 year"
    LIFETIME = "Lifetime"


DEFAULT_PERIOD: Final = Period.LIFETIME
_PERIOD_DAYS: Final = {Period.DAYS_30: 30, Period.DAYS_90: 90, Period.YEAR_1: 365}
NO_RESULTS_IN_PERIOD: Final = "No capacity results in this period"


def period_start(period: Period, now_utc: datetime) -> datetime | None:
    days = _PERIOD_DAYS.get(period)
    return None if days is None else now_utc - timedelta(days=days)


def filter_period(points: Iterable[TrendPoint], period: Period, now_utc: datetime) -> list[TrendPoint]:
    """Real points inside the period; it never changes any headline estimate."""
    start = period_start(period, now_utc)
    return [pt for pt in points if (start is None or pt.t_utc >= start) and pt.t_utc <= now_utc]


@dataclass(frozen=True, slots=True)
class PackCapacityView:
    headline: PackEstimate                 # independent of the period
    period: Period
    points: tuple[TrendPoint, ...] = field(default=())

    @property
    def empty_label(self) -> str | None:
        return NO_RESULTS_IN_PERIOD if not self.points else None


def pack_capacity_view(
    runs: Sequence[RunResult],
    *,
    nominal_kwh: float | None,
    now_utc: datetime,
    period: Period = DEFAULT_PERIOD,
    profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1,
    since_utc: datetime | None = None,
) -> PackCapacityView:
    """Headline from all runs of the profile (segment), trend points filtered by ``period``."""
    headline = current_estimate(runs, nominal_kwh=nominal_kwh, profile=profile, since_utc=since_utc)
    points = pack_trend(runs, profile_id=profile.profile_id, since_utc=since_utc)
    return PackCapacityView(headline, period, tuple(filter_period(points, period, now_utc)))

