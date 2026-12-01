"""Run detection of ``soc_dc_estimate_v1`` (spec §10 steps 1–8; CAP-03, CAP-04, CAP-05).

The simulator drives a pack with a known true SoC (Ah / 314 Ah) at T = 5 s and reports the SoC
as the BMS does: an integer (rounded). Voltage is a constant 51.2 V, so a full 100 % is exactly
the nominal 16.0768 kWh and every estimate can be checked against physics.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from jkbms2mqtt.capacity import (
    SOC_DC_ESTIMATE_V1,
    DetectorState,
    RejectReason,
    RunDetector,
    RunResult,
    SocDcEstimateV1,
    estimate_full_kwh,
    soc_step_plausible,
)
from jkbms2mqtt.energy import EnergyTotals, GapReason, Integrator, Interval, Sample

T0 = datetime(2026, 12, 1, tzinfo=UTC)
NOMINAL_AH = 314.0
NOMINAL_V = 51.2
NOMINAL_KWH = NOMINAL_AH * NOMINAL_V / 1000  # 16.0768
DT = 5.0
MAX_GAP = 3 * DT


@dataclass
class Sim:
    soc: float = 100.0
    t: float = 0.0
    seq: int = 0
    soc_offset: int = 0
    temp_c: float | None = 20.0
    nominal_ah: float | None = NOMINAL_AH
    nominal_kwh: float | None = NOMINAL_KWH
    profile: SocDcEstimateV1 = SOC_DC_ESTIMATE_V1
    integ: Integrator = field(default_factory=Integrator)
    det: RunDetector = field(init=False)
    results: list[RunResult] = field(default_factory=list)
    log: list[Sample] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.det = RunDetector(self.profile, nominal_ah=self.nominal_ah, nominal_kwh=self.nominal_kwh)

    @property
    def reported(self) -> int:
        return max(0, min(100, math.floor(self.soc + 0.5) + self.soc_offset))

    def emit(self, current: float, *, missing_soc: bool = False) -> Sample:
        smp = Sample(T0 + timedelta(seconds=self.t), self.t, NOMINAL_V, current,
                     None if missing_soc else self.reported, self.seq)
        iv = self.integ.feed(smp, MAX_GAP)
        res = self.det.feed(smp, iv, self.integ.totals, temp_c=self.temp_c)
        if res is not None:
            self.results.append(res)
        self.log.append(smp)
        return smp

    def run(self, seconds: float, current: float) -> None:
        for _ in range(round(seconds / DT)):
            self.t += DT
            self.soc += current * DT / 3600 / NOMINAL_AH * 100
            self.emit(current)

    def to_soc(self, target: float, current: float) -> None:
        """Run at ``current`` until the true SoC passes ``target``."""
        while (current < 0 and self.soc > target) or (current > 0 and self.soc < target):
            self.run(DT, current)

    def gap(self, seconds: float, current: float = 0.0) -> None:
        """Time passes without samples (energy flows but is not recorded)."""
        self.t += seconds
        self.soc += current * seconds / 3600 / NOMINAL_AH * 100

    def restart(self) -> None:
        """Add-on restart: new integrator from persisted totals, detector from persisted state."""
        state = self.det.state
        self.integ = Integrator(self.integ.totals)
        self.det = RunDetector(self.profile, nominal_ah=self.nominal_ah, nominal_kwh=self.nominal_kwh, state=state)
        self.seq += 1


def full_cycle(sim: Sim, low: float = 10.0, current: float = -50.0) -> None:
    sim.run(600, 0.0)
    sim.to_soc(low, current)
    sim.to_soc(low + 10, 50.0)


def only(sim: Sim) -> RunResult:
    assert len(sim.results) == 1, sim.results
    return sim.results[0]


class TestExampleCap03:
    def test_formula(self) -> None:
        """CAP-03: 12.60 kWh over 95 → 15 % gives 15.75 kWh, 98.0 % of 16.0768 kWh."""
        est = estimate_full_kwh(12.60, 95 - 15)
        assert est == pytest.approx(15.75)
        assert round(est / NOMINAL_KWH * 100, 1) == 98.0

    def test_example_through_the_detector(self) -> None:
        """CAP-03 end to end: synthetic counters reproduce the spec's example exactly."""
        det = RunDetector(nominal_ah=NOMINAL_AH, nominal_kwh=NOMINAL_KWH)
        d_ah = 0.80 * NOMINAL_AH  # SoC drop consistent with the integrated Ah (no jump)

        def feed(t: float, soc: int, totals: EnergyTotals, current: float, first: bool = False) -> RunResult | None:
            smp = Sample(T0 + timedelta(seconds=t), t, 50.0, current, soc, 0)
            iv = None if first else Interval(T0, smp.t_utc, EnergyTotals())
            return det.feed(smp, iv, totals)

        assert feed(0, 95, EnergyTotals(), -40.0, first=True) is None
        end = EnergyTotals(discharged_ah=d_ah, discharged_kwh=12.60, covered_s=36000)
        assert feed(36000, 15, end, -40.0) is None
        back = EnergyTotals(charged_ah=0.03 * NOMINAL_AH, discharged_ah=d_ah, discharged_kwh=12.60, covered_s=36600)
        res = feed(36600, 18, back, 40.0)
        assert res is not None and res.accepted and res.reason is None
        assert (res.soc_start_pct, res.soc_end_pct, res.soc_drop_pp) == (95, 15, 80)
        assert res.net_discharged_kwh == pytest.approx(12.60)
        assert res.est_full_kwh == pytest.approx(15.75)
        assert res.pct_of_nominal is not None and round(res.pct_of_nominal, 1) == 98.0
        assert res.profile_id == "soc_dc_estimate_v1"


class TestAcceptedRun:
    def test_full_discharge_estimates_nominal(self) -> None:
        """A clean 100 → ~10 % discharge estimates the physical capacity within quantisation."""
        sim = Sim()
        full_cycle(sim)
        res = only(sim)
        assert res.accepted
        assert res.soc_start_pct == 100 and res.soc_end_pct == 10
        # Integer SoC: ± ~1 pp over a 90 pp drop.
        assert res.est_full_kwh == pytest.approx(NOMINAL_KWH, rel=0.015)
        assert res.charged_kwh == 0
        assert res.coverage == pytest.approx(1.0)
        assert res.current_mean_a == pytest.approx(50.0, rel=1e-6)
        assert res.current_max_a == 50.0
        assert (res.temp_min_c, res.temp_max_c) == (20.0, 20.0)
        assert res.nominal_kwh == NOMINAL_KWH
        assert sim.det.soc_jumps == 0  # CAP-05: normal 1 pp steps are accepted

    def test_start_is_last_sample_of_high_plateau(self) -> None:
        """Float charging on the 100 % plateau is not part of the run; the start is the last
        sample that still reads 100 %."""
        sim = Sim(soc=99.6)
        sim.run(1200, 2.0)          # absorption / float at 100 %
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        last_100 = max(s.t_utc for s in sim.log if s.soc_pct == 100)
        assert res.start_utc == last_100 and res.accepted
        assert res.charged_kwh == 0

    def test_end_is_last_sample_of_minimum_plateau(self) -> None:
        """CAP-05 plateau: idling at the minimum moves the end to the plateau's last sample."""
        sim = Sim()
        sim.to_soc(10, -50)
        sim.run(3600, 0.0)           # one hour idle at the minimum
        sim.to_soc(20, 50)
        res = only(sim)
        last_idle = max(s.t_utc for s in sim.log if s.current_a == 0.0)
        assert res.end_utc == last_idle
        assert res.soc_end_pct == 10 and res.accepted
        # The confirmation (+3 pp) comes later than the end.
        assert res.confirmed_utc > res.end_utc
        assert sim.reported >= res.soc_end_pct + 3

    def test_charging_sample_on_the_minimum_is_not_the_end(self) -> None:
        sim = Sim()
        sim.to_soc(10, -50)
        last_discharge = sim.log[-1].t_utc
        sim.to_soc(20, 5)            # slow recharge stays on the 10 % plateau for a while
        res = only(sim)
        assert res.end_utc == last_discharge
        assert res.charged_kwh == 0

    def test_short_charge_pulse_within_tolerance_is_subtracted(self) -> None:
        """CAP-05: a pulse ≤ 0.5 % of nominal energy is allowed and subtracted."""
        sim = Sim()
        sim.to_soc(50, -50)
        sim.run(60, 20.0)            # 0.333 Ah ≈ 0.017 kWh < 0.080 kWh
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.accepted
        assert res.charged_kwh == pytest.approx(20 * 60 / 3600 * NOMINAL_V / 1000, rel=0.1)
        assert res.net_discharged_kwh == pytest.approx(res.discharged_kwh - res.charged_kwh)
        assert res.est_full_kwh == pytest.approx(NOMINAL_KWH, rel=0.015)

    def test_reversal_after_reaching_the_end_zone_closes_the_run(self) -> None:
        """CAP-05 real reversal: a recharge > tolerance after ≤ 15 % fixes the end before it,
        even if SoC later drops lower without first rising 3 pp."""
        sim = Sim()
        sim.to_soc(12, -50)
        end_before = sim.log[-1].t_utc
        sim.to_soc(14, 50)           # ~2 pp: > 0.5 % tolerance, < 3 pp confirmation
        sim.to_soc(8, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.accepted and res.soc_end_pct == 12
        assert res.end_utc == end_before

    def test_gap_after_the_end_zone_keeps_the_clean_span(self) -> None:
        """A gap after the end reached ≤ 15 % does not invalidate the recorded start → end."""
        sim = Sim()
        sim.to_soc(10, -50)
        end_before = sim.log[-1].t_utc
        sim.gap(600)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.accepted and res.end_utc == end_before

    def test_upward_calibration_jump_restarts_the_candidate(self) -> None:
        """A jump at the top (97 → 100 % without charge) is a jump; the next clean high
        plateau starts a new candidate, which is accepted."""
        sim = Sim(soc=97.0)
        sim.run(60, 0.0)
        sim.soc_offset = 3           # BMS calibrates to 100 %
        sim.run(60, 0.0)
        assert sim.det.soc_jumps == 1
        sim.to_soc(7, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.accepted and res.soc_start_pct == 100


class TestRejectedRun:
    def test_larger_recharge_rejects(self) -> None:
        """CAP-05: an intermediate charge above 0.5 % of nominal makes the candidate unusable."""
        sim = Sim()
        sim.to_soc(50, -50)
        sim.run(600, 50.0)           # 8.3 Ah ≈ 0.43 kWh
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert not res.accepted and res.reason is RejectReason.RECHARGE_EXCEEDED
        assert res.est_full_kwh is None and res.pct_of_nominal is None
        assert res.soc_end_pct > 15

    def test_soc_reset_rejects(self) -> None:
        """CAP-05: an unexplained SoC jump rejects the candidate; energy is still integrated."""
        sim = Sim()
        sim.to_soc(50, -50)
        sim.soc_offset = -8
        sim.to_soc(15, -50)
        sim.to_soc(30, 50)
        res = only(sim)
        assert res.reason is RejectReason.SOC_JUMP and not res.accepted
        assert sim.det.soc_jumps == 1
        assert sim.integ.totals.discharged_ah == pytest.approx(0.85 * NOMINAL_AH, rel=0.01)

    def test_measurement_gap_mid_run_rejects(self) -> None:
        sim = Sim()
        sim.to_soc(50, -50)
        sim.gap(60, -50)
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.reason is RejectReason.MEASUREMENT_GAP
        assert res.soc_end_pct == 50 and res.coverage == pytest.approx(1.0)

    def test_restart_mid_run_rejects_even_below_max_gap(self) -> None:
        """Spec §10: a short restart (< 3·T) still makes the run incomplete."""
        sim = Sim()
        sim.to_soc(50, -50)
        sim.restart()
        sim.run(DT, -50)             # next sample 5 s later, well below 3·T
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.reason is RejectReason.RESTART

    def test_source_switch_and_time_jump_reasons(self) -> None:
        sim = Sim()
        sim.to_soc(50, -50)
        sim.seq += 1
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        assert only(sim).reason is RejectReason.SOURCE_SWITCH

        sim = Sim()
        sim.to_soc(50, -50)
        sim.integ.mark_break(GapReason.RESTORE)
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        assert only(sim).reason is RejectReason.RESTORE

    def test_soc_unavailable_freezes(self) -> None:
        sim = Sim()
        sim.to_soc(50, -50)
        sim.t += DT
        sim.emit(-50, missing_soc=True)
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        assert only(sim).reason is RejectReason.SOC_UNAVAILABLE

    def test_nominal_unknown(self) -> None:
        sim = Sim(nominal_ah=None, nominal_kwh=None)
        full_cycle(sim)
        res = only(sim)
        assert res.reason is RejectReason.NOMINAL_UNKNOWN and res.nominal_kwh is None
        assert sim.det.soc_jumps == 0  # jump check needs a nominal; skipped

    def test_configuration_change_mid_run(self) -> None:
        sim = Sim()
        sim.to_soc(50, -50)
        sim.det.set_nominal(NOMINAL_AH, NOMINAL_KWH)   # unchanged: no effect
        sim.det.set_nominal(280.0, 14.336)
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        assert only(sim).reason is RejectReason.CONFIGURATION_CHANGED

    def test_drop_too_small_with_a_stricter_profile(self) -> None:
        strict = SocDcEstimateV1(profile_id="test_strict", start_soc_min_pct=50, end_soc_max_pct=15, min_drop_pp=80)
        sim = Sim(soc=60.0, profile=strict)
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.reason is RejectReason.DROP_TOO_SMALL and res.profile_id == "test_strict"

    def test_end_soc_too_high_when_minimum_only_seen_while_charging(self) -> None:
        det = RunDetector(nominal_ah=100.0, nominal_kwh=100.0)
        pts = [(100, -10.0), (50, -10.0), (16, -10.0), (15, 5.0), (18, 5.0)]
        res = None
        for k, (soc, cur) in enumerate(pts):
            net_ah = soc - 100.0  # 1 pp = 1 Ah: SoC always fits the counters
            smp = Sample(T0 + timedelta(seconds=k), float(k), 50.0, cur, soc, 0)
            iv = None if k == 0 else Interval(T0, smp.t_utc, EnergyTotals())
            res = det.feed(smp, iv, EnergyTotals(discharged_ah=-net_ah, covered_s=k)) or res
        assert res is not None and res.reason is RejectReason.END_SOC_TOO_HIGH
        assert res.soc_end_pct == 16

    def test_frozen_at_start_has_no_coverage_or_mean_current(self) -> None:
        """A candidate frozen at its first sample keeps end == start (span 0)."""
        sim = Sim()
        sim.run(DT, -50)
        sim.gap(3600, -50)            # resumes at ~84 %: no new candidate
        sim.to_soc(10, -50)
        sim.to_soc(20, 50)
        res = only(sim)
        assert res.reason is RejectReason.MEASUREMENT_GAP
        assert res.coverage is None and res.current_mean_a is None and res.soc_end_pct == 100


class TestNoRun:
    def test_shallow_cycles_produce_nothing(self) -> None:
        """CAP-04: daily shallow cycles never yield a (fictitious) result."""
        sim = Sim()
        for _ in range(3):
            sim.to_soc(40, -50)
            sim.to_soc(99.6, 50)
        assert sim.results == []

    def test_low_start_produces_nothing(self) -> None:
        sim = Sim(soc=90.0)
        sim.to_soc(5, -50)
        sim.to_soc(20, 50)
        assert sim.results == []

    def test_samples_without_increasing_time_are_ignored(self) -> None:
        det = RunDetector(nominal_ah=NOMINAL_AH, nominal_kwh=NOMINAL_KWH)
        smp = Sample(T0, 0.0, 51.2, -1.0, 100, 0)
        det.feed(smp, None, EnergyTotals())
        before = det.state
        assert det.feed(smp, None, EnergyTotals()) is None
        assert det.state == before


class TestStateAndHelpers:
    def test_state_roundtrip(self) -> None:
        sim = Sim()
        sim.to_soc(60, -50)
        state = sim.det.state
        assert isinstance(state, DetectorState) and state.candidate is not None
        clone = RunDetector(nominal_ah=NOMINAL_AH, nominal_kwh=NOMINAL_KWH, state=state)
        assert clone.state == state and clone.soc_jumps == 0

    def test_block_keeps_the_first_reason(self) -> None:
        sim = Sim()
        sim.to_soc(50, -50)
        sim.gap(60)
        sim.run(DT, -50)
        sim.gap(60)                   # second freeze reason ignored
        sim.soc_offset = -10          # fatal
        sim.run(DT, -50)
        sim.soc_offset = -20          # second fatal ignored
        sim.run(DT, -50)
        cand = sim.det.state.candidate
        assert cand is not None
        assert cand.freeze_reason is RejectReason.MEASUREMENT_GAP
        assert cand.fatal_reason is RejectReason.SOC_JUMP

    @pytest.mark.parametrize(("observed", "net_ah", "ok"), [
        (-1, -0.01 * NOMINAL_AH * 0.01, True),   # first step after an arbitrary anchor
        (-1, -0.01 * NOMINAL_AH, True),          # normal step at the edge
        (1, -0.0001, True),                      # 99 ↔ 100 rounding jitter
        (-2, -0.01 * NOMINAL_AH, True),          # double step, still within quantisation
        (-3, 0.0, False),                        # reset without energy
        (-10, -0.01 * NOMINAL_AH, False),
        (-11, -0.10 * NOMINAL_AH, True),         # rare SoC updates: relative tolerance
        (8, 0.0, False),
    ])
    def test_soc_step_plausibility(self, observed: int, net_ah: float, ok: bool) -> None:
        assert soc_step_plausible(observed, net_ah, NOMINAL_AH) is ok

    def test_profile_is_frozen_and_versioned(self) -> None:
        p = SOC_DC_ESTIMATE_V1
        assert (p.profile_id, p.start_soc_min_pct, p.end_soc_max_pct, p.min_drop_pp) == (
            "soc_dc_estimate_v1", 95, 15, 80)
        assert (p.end_confirm_rise_pp, p.recharge_tolerance_frac, p.max_runs_in_estimate) == (3, 0.005, 3)
        assert p.max_gap_s(4.84) == pytest.approx(14.52)
        with pytest.raises(AttributeError):
            p.min_drop_pp = 70  # type: ignore[misc]


# -- Configurable run criteria (add-on option group capacity_profile) -----------------------


def test_default_criteria_give_the_spec_profile() -> None:
    from jkbms2mqtt.capacity import profile_for

    assert profile_for(95, 15, 80) is SOC_DC_ESTIMATE_V1


def test_other_criteria_get_their_own_profile_id() -> None:
    """Results of different criteria are never mixed: the id names the parameters."""
    from jkbms2mqtt.capacity import profile_for

    p = profile_for(95, 40, 50)
    assert p.profile_id == "soc_dc_estimate_v1[s95,e40,d50]"
    assert (p.start_soc_min_pct, p.end_soc_max_pct, p.min_drop_pp) == (95, 40, 50)
    # Every other tolerance stays the versioned v1 value.
    assert p.recharge_tolerance_frac == SOC_DC_ESTIMATE_V1.recharge_tolerance_frac
    assert profile_for(90, 15, 75).profile_id == "soc_dc_estimate_v1[s90,e15,d75]"
