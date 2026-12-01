"""Property tests for the integrator and the SoC-jump detector (CAP-01, CAP-02, CAP-05)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from jkbms2mqtt.capacity import RunDetector
from jkbms2mqtt.energy import EnergyTotals, Integrator, Interval, MinuteBuckets, Sample, bucketize

T0 = datetime(2026, 12, 1, tzinfo=UTC)
MAX_GAP = 15.0

steps = st.lists(
    st.tuples(
        st.floats(min_value=0.05, max_value=30.0),     # dt to the next sample (may exceed max gap)
        st.floats(min_value=-300.0, max_value=300.0),  # current A
        st.floats(min_value=40.0, max_value=60.0),     # voltage V
        st.booleans(),                                 # feed this sample twice
    ),
    min_size=1,
    max_size=60,
)


def _samples(spec: list[tuple[float, float, float, bool]]) -> list[Sample]:
    out, t = [], 0.0
    for dt, i, v, _ in spec:
        t += dt
        out.append(Sample(T0 + timedelta(seconds=t), t, v, i, None, 0))
    return out


@given(steps)
def test_net_ah_equals_integral_of_current_over_covered_intervals(spec: list[tuple[float, float, float, bool]]) -> None:
    """CAP-01/02: charged − discharged Ah = ∫I dt over covered intervals; duplicates change nothing."""
    samples = _samples(spec)
    integ = Integrator()
    expected_as = 0.0
    covered = gap = 0.0
    for smp, (_, _, _, dup) in zip(samples, spec, strict=True):
        prev = integ.last_sample
        iv = integ.feed(smp, MAX_GAP)
        if dup:
            assert integ.feed(smp, MAX_GAP) is None
        if prev is None:
            continue
        assert iv is not None
        dt = smp.t_mono - prev.t_mono
        span = (smp.t_utc - prev.t_utc).total_seconds()  # coverage is booked in UTC
        if dt <= MAX_GAP:
            expected_as += (prev.current_a + smp.current_a) / 2 * dt
            covered += span
        else:
            gap += span
    tot = integ.totals
    assert math.isclose(tot.net_ah * 3600, expected_as, rel_tol=1e-9, abs_tol=1e-6)
    assert tot.charged_ah >= 0 and tot.discharged_ah >= 0
    assert tot.charged_kwh >= 0 and tot.discharged_kwh >= 0
    assert math.isclose(tot.covered_s, covered, abs_tol=1e-6)
    assert math.isclose(tot.gap_s, gap, abs_tol=1e-6)
    assert integ.ignored == sum(1 for *_, dup in spec if dup)


@given(st.floats(min_value=0, max_value=600), st.floats(min_value=0.001, max_value=600))
def test_bucketize_conserves_totals(offset: float, length: float) -> None:
    start = T0 + timedelta(seconds=offset)
    iv = Interval(start, start + timedelta(seconds=length), EnergyTotals(1.0, 2.0, 3.0, 4.0, length, 0.0))
    parts = bucketize(iv, MinuteBuckets())
    assert math.isclose(sum(p.discharged_ah for _, p in parts), 2.0, rel_tol=1e-9)
    assert math.isclose(sum(p.covered_s for _, p in parts), length, rel_tol=1e-9)
    assert len({k for k, _ in parts}) == len(parts)


@settings(max_examples=60, deadline=None)
@given(
    st.lists(st.floats(min_value=-150.0, max_value=150.0), min_size=5, max_size=40),
    st.floats(min_value=20.0, max_value=80.0),
)
def test_integer_soc_steps_are_never_flagged_as_jumps(currents: list[float], soc0: float) -> None:
    """CAP-05: a BMS SoC that is the rounded true SoC never trips the jump detector."""
    nominal_ah = 314.0
    integ = Integrator()
    det = RunDetector(nominal_ah=nominal_ah, nominal_kwh=16.0768)
    t, true_soc = 0.0, soc0
    for current in currents:
        for _ in range(120):  # 10 min per current level at T = 5 s
            t += 5.0
            true_soc = min(100.0, max(0.0, true_soc + current * 5 / 3600 / nominal_ah * 100))
            if true_soc in (0.0, 100.0):
                current = 0.0
            smp = Sample(T0 + timedelta(seconds=t), t, 51.2, current, math.floor(true_soc + 0.5), 0)
            iv = integ.feed(smp, MAX_GAP)
            det.feed(smp, iv, integ.totals)
    assert det.soc_jumps == 0
