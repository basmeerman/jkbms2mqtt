"""Energy integration, bucketing, coverage and EFC (spec §10 "Gemeten gebruik", CAP-01/02/07)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.energy import (
    POWER_SOURCE,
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
    expected_seconds,
    pack_coverage,
    split_span,
    split_trapezoid,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
AMS = ZoneInfo("Europe/Amsterdam")
MAX_GAP = 3 * 4.84


def s(t: float, current: float, voltage: float = 50.0, *, seq: int = 0, mono: float | None = None,
      soc: int | None = 50) -> Sample:
    return Sample(T0 + timedelta(seconds=t), t if mono is None else mono, voltage, current, soc, seq)


def run(samples: list[Sample], max_gap: float = MAX_GAP) -> tuple[Integrator, list[Interval]]:
    integ = Integrator()
    out = [iv for smp in samples if (iv := integ.feed(smp, max_gap)) is not None]
    return integ, out


class TestTrapezoid:
    def test_same_sign_and_zero_endpoints(self) -> None:
        assert split_trapezoid(2, 4, 10) == (30, 0)
        assert split_trapezoid(-2, -4, 10) == (0, 30)
        assert split_trapezoid(0, 4, 10) == (20, 0)
        assert split_trapezoid(-4, 0, 10) == (0, 20)
        assert split_trapezoid(0, 0, 10) == (0, 0)

    def test_sign_change_is_split_at_the_zero_crossing(self) -> None:
        """CAP-01: charge and discharge in one interval never cancel out."""
        # +10 → −10 over 10 s crosses at 5 s: two triangles of 25.
        assert split_trapezoid(10, -10, 10) == pytest.approx((25, 25))
        # −30 → +10 over 8 s crosses at 6 s: discharge 90, charge 10.
        assert split_trapezoid(-30, 10, 8) == pytest.approx((10, 90))

    def test_areas_are_never_negative_near_float_limits(self) -> None:
        """Regression (hypothesis): a crossing interpolated a rounding step outside
        [0, dt] produced a discharged area of -4e-211."""
        for a0, a1 in ((1e-300, -1e-300), (-1e-300, 1e-300), (5e-324, -1.0), (-1.0, 5e-324),
                       (1.0, -5e-324), (-5e-324, 1.0)):
            pos, neg = split_trapezoid(a0, a1, 4.84)
            assert pos >= 0 and neg >= 0, (a0, a1)


class TestIntegratorCap01:
    def test_constant_charge_one_hour(self) -> None:
        """CAP-01: 10 A at 50 V for 1 h = 10 Ah / 0.5 kWh charged."""
        integ, ivs = run([s(t, 10.0) for t in range(0, 3601, 5)], max_gap=10)
        assert integ.totals.charged_ah == pytest.approx(10.0)
        assert integ.totals.charged_kwh == pytest.approx(0.5)
        assert integ.totals.discharged_ah == 0 and integ.totals.discharged_kwh == 0
        assert integ.totals.covered_s == pytest.approx(3600)
        assert integ.totals.gap_s == 0
        assert all(iv.covered for iv in ivs)

    def test_discharge_with_varying_voltage(self) -> None:
        """CAP-01: −20 A, V ramping 52 → 48 V over 1 h; P linear −1040 → −960 W."""
        n = 720
        samples = [s(i * 5, -20.0, 52 - 4 * i / n) for i in range(n + 1)]
        integ, _ = run(samples)
        assert integ.totals.discharged_ah == pytest.approx(20.0)
        assert integ.totals.discharged_kwh == pytest.approx(1.0)  # mean 1000 W × 1 h
        assert integ.totals.charged_kwh == 0

    def test_ramp_through_zero(self) -> None:
        """CAP-01: −10 → +10 A linearly over 200 s at 50 V: two triangles of 500 As."""
        samples = [s(t, -10 + t / 10) for t in range(0, 201, 4)]
        integ, _ = run(samples)
        assert integ.totals.charged_ah == pytest.approx(500 / 3600)
        assert integ.totals.discharged_ah == pytest.approx(500 / 3600)
        assert integ.totals.charged_kwh == pytest.approx(50 * 500 / 3.6e6)
        assert integ.totals.discharged_kwh == pytest.approx(50 * 500 / 3.6e6)
        assert integ.totals.net_ah == pytest.approx(0)

    def test_alternating_sign_samples(self) -> None:
        """CAP-01: +10/−10 each 2 s: every interval is split, nothing cancels."""
        samples = [s(t, 10.0 if t % 4 == 0 else -10.0) for t in range(0, 401, 2)]
        integ, _ = run(samples)
        assert integ.totals.charged_ah == pytest.approx(integ.totals.discharged_ah)
        assert integ.totals.charged_ah == pytest.approx(10 * 200 / 2 / 3600)

    def test_power_source_is_documented(self) -> None:
        assert POWER_SOURCE == "v_times_i"


class TestIntegratorCap02:
    def test_first_sample_closes_nothing(self) -> None:
        integ = Integrator()
        assert integ.last_sample is None
        assert integ.feed(s(0, 1), MAX_GAP) is None
        assert integ.last_sample == s(0, 1)
        assert integ.ignored == 0

    def test_duplicates_and_non_increasing_times_are_ignored(self) -> None:
        """CAP-02: a duplicate or older sample changes nothing and is counted."""
        integ = Integrator()
        integ.feed(s(0, -10), MAX_GAP)
        integ.feed(s(5, -10), MAX_GAP)
        before = integ.totals
        assert integ.feed(s(5, -10), MAX_GAP) is None            # exact duplicate
        assert integ.feed(s(3, -10), MAX_GAP) is None            # older
        assert integ.feed(s(6, -10, mono=4.0), MAX_GAP) is None  # monotonic went back
        assert integ.ignored == 3
        assert integ.totals == before
        iv = integ.feed(s(10, -10), MAX_GAP)
        assert iv is not None and iv.covered and iv.start_utc == T0 + timedelta(seconds=5)
        assert integ.totals.discharged_ah == pytest.approx(10 * 10 / 3600)

    def test_gap_over_limit_is_not_extrapolated(self) -> None:
        """CAP-02: a gap > 3·T integrates nothing and is booked as gap seconds."""
        integ, ivs = run([s(0, -10), s(5, -10), s(65, -10), s(70, -10)])
        assert [iv.gap_reason for iv in ivs] == [None, GapReason.GAP, None]
        assert ivs[1].totals == EnergyTotals(gap_s=60)
        assert integ.totals.discharged_ah == pytest.approx(10 * 10 / 3600)
        assert integ.totals.covered_s == 10 and integ.totals.gap_s == 60

    def test_gap_at_exactly_the_limit_is_covered(self) -> None:
        _, ivs = run([s(0, -10), s(MAX_GAP, -10)])
        assert ivs[0].covered

    def test_source_switch_is_a_gap_even_when_short(self) -> None:
        """CAP-02: a restart/source switch below 3·T is still never bridged."""
        integ, ivs = run([s(0, -10), s(2, -10, seq=1, mono=0.5), s(4, -10, seq=1, mono=2.5)])
        assert ivs[0].gap_reason is GapReason.SOURCE_SWITCH and ivs[0].totals.gap_s == 2
        assert ivs[1].covered
        assert integ.totals.discharged_ah == pytest.approx(10 * 2 / 3600)

    def test_new_source_with_older_wall_clock_is_ignored(self) -> None:
        integ, ivs = run([s(10, -10), s(5, -10, seq=1)])
        assert ivs == [] and integ.ignored == 1

    @pytest.mark.parametrize("reason", [GapReason.RESTART, GapReason.RESTORE])
    def test_break_marker(self, reason: GapReason) -> None:
        integ = Integrator()
        integ.feed(s(0, -10), MAX_GAP)
        integ.mark_break(reason)
        iv = integ.feed(s(1, -10), MAX_GAP)
        assert iv is not None and iv.gap_reason is reason and not iv.covered
        iv = integ.feed(s(2, -10), MAX_GAP)
        assert iv is not None and iv.covered

    def test_break_marker_defaults_to_restart(self) -> None:
        integ = Integrator()
        integ.feed(s(0, -10), MAX_GAP)
        integ.mark_break()
        iv = integ.feed(s(1, -10), MAX_GAP)
        assert iv is not None and iv.gap_reason is GapReason.RESTART

    def test_wall_clock_jump_is_a_gap(self) -> None:
        """CAP-02: a wall-clock step (UTC 1 h ahead, monotonic 5 s) is not counted as energy."""
        integ, ivs = run([s(0, -10), s(3605, -10, mono=5)])
        assert ivs[0].gap_reason is GapReason.TIME_JUMP
        assert integ.totals.discharged_ah == 0 and integ.totals.gap_s == 3605

    def test_small_clock_disagreement_is_tolerated(self) -> None:
        integ, ivs = run([s(0, -10), s(5, -10, mono=4)])
        assert ivs[0].covered
        # Energy follows the monotonic dt (4 s), coverage the UTC span (5 s).
        assert integ.totals.discharged_ah == pytest.approx(40 / 3600)
        assert integ.totals.covered_s == 5

    def test_restart_resumes_persisted_counters_without_bridging(self) -> None:
        """CAP-02: after a restart the stored totals continue; nothing spans the restart and no
        BMS counter (which may have been reset) is ever read."""
        first, _ = run([s(t, -10) for t in range(0, 101, 5)])
        second = Integrator(first.totals)
        for t in range(200, 301, 5):
            second.feed(s(t, -10, seq=1), MAX_GAP)
        assert second.totals.discharged_ah == pytest.approx(10 * 200 / 3600)
        assert second.totals.covered_s == 200


class TestTotals:
    def test_arithmetic(self) -> None:
        a = EnergyTotals(1, 2, 3, 4, 5, 6)
        assert a + ZERO == a
        assert a - a == ZERO
        assert a.scaled(2) == EnergyTotals(2, 4, 6, 8, 10, 12)
        assert a.net_ah == -1

    def test_interval_properties(self) -> None:
        iv = Interval(T0, T0 + timedelta(seconds=90), ZERO, GapReason.GAP)
        assert iv.duration_s == 90 and not iv.covered


class TestBuckets:
    def test_minute_keys_are_utc(self) -> None:
        b = MinuteBuckets()
        local = datetime(2026, 12, 1, 13, 0, 59, 900, tzinfo=AMS)
        assert b.key(local) == datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        assert b.bounds(T0) == (T0, T0 + timedelta(minutes=1))

    def test_interval_straddling_a_minute_is_split_proportionally(self) -> None:
        iv = Interval(T0 + timedelta(seconds=50), T0 + timedelta(seconds=70),
                      EnergyTotals(discharged_ah=2.0, discharged_kwh=0.1, covered_s=20))
        parts = bucketize(iv, MinuteBuckets())
        assert [k for k, _ in parts] == [T0, T0 + timedelta(minutes=1)]
        assert parts[0][1].discharged_ah == pytest.approx(1.0)
        assert parts[1][1].covered_s == pytest.approx(10)

    @pytest.mark.parametrize(("day", "hours"), [
        (date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 12, 1), 24),
    ])
    def test_local_days_have_23_24_25_hours(self, day: date, hours: int) -> None:
        """DST: calendar-day totals use 23 h / 25 h days in the HA time zone."""
        start, end = LocalDayBuckets(AMS).bounds(day)
        assert (end - start) == timedelta(hours=hours)
        assert start.astimezone(AMS).hour == 0

    def test_dst_day_bucketize_covers_whole_day(self) -> None:
        b = LocalDayBuckets(AMS)
        start, end = b.bounds(date(2026, 10, 25))
        iv = Interval(start - timedelta(hours=1), end + timedelta(hours=1),
                      EnergyTotals(charged_kwh=27.0, covered_s=27 * 3600))
        parts = dict(bucketize(iv, b))
        assert set(parts) == {date(2026, 10, 24), date(2026, 10, 25), date(2026, 10, 26)}
        assert parts[date(2026, 10, 25)].charged_kwh == pytest.approx(25.0)
        assert parts[date(2026, 10, 24)].charged_kwh == pytest.approx(1.0)

    def test_local_day_key_uses_local_date(self) -> None:
        # 23:30 UTC on 1 Dec is 00:30 on 2 Dec in Amsterdam.
        assert LocalDayBuckets(AMS).key(datetime(2026, 12, 1, 23, 30, tzinfo=UTC)) == date(2026, 12, 2)

    def test_months_roll_over_the_year(self) -> None:
        b = LocalMonthBuckets(AMS)
        assert b.key(datetime(2026, 12, 31, 23, 30, tzinfo=UTC)) == date(2027, 1, 1)
        start, end = b.bounds(date(2026, 12, 1))
        assert start == datetime(2026, 11, 30, 23, 0, tzinfo=UTC)
        assert end == datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
        s_mar, e_mar = b.bounds(date(2026, 3, 1))
        assert e_mar - s_mar == timedelta(days=31, hours=-1)

    def test_split_span_empty_and_single(self) -> None:
        assert split_span(T0, T0, MinuteBuckets()) == []
        assert split_span(T0, T0 + timedelta(seconds=30), MinuteBuckets()) == [
            (T0, T0, T0 + timedelta(seconds=30))
        ]


class TestCoverage:
    W0, W1 = T0, T0 + timedelta(hours=10)

    def test_expected_seconds_merges_and_clips(self) -> None:
        spans = [
            (T0 - timedelta(hours=5), T0 + timedelta(hours=2)),   # clipped at window start
            (T0 + timedelta(hours=1), T0 + timedelta(hours=3)),   # overlaps the first
            (T0 + timedelta(hours=8), None),                      # still expected
            (T0 + timedelta(hours=11), None),                     # after the window
        ]
        assert expected_seconds(self.W0, self.W1, spans) == 5 * 3600

    def test_pack_coverage_caps_and_ratio(self) -> None:
        c = pack_coverage(9000.0, self.W0, self.W1, [(T0, T0 + timedelta(hours=2))])
        assert c == Coverage(7200.0, 7200.0) and c.ratio == 1.0
        half = pack_coverage(1800.0, self.W0, self.W1, [(T0, T0 + timedelta(hours=1))])
        assert half.ratio == 0.5

    def test_nothing_expected_has_no_ratio(self) -> None:
        assert pack_coverage(0.0, self.W0, self.W1, []).ratio is None

    def test_bank_coverage_is_per_pack_interval(self) -> None:
        """A missing pack lowers coverage; missing registration is not zero usage."""
        a = Coverage(3600, 3600)
        b = Coverage(0, 3600)
        assert bank_coverage([a, b]).ratio == 0.5
        assert bank_coverage([]).ratio is None


class TestEfc:
    def test_efc_accumulates_over_configuration_intervals(self) -> None:
        """EFC since monitoring = Σ discharged Ah / nominal Ah of each interval."""
        assert equivalent_full_cycles([EfcInterval(314, 314), EfcInterval(140, 280)]) == pytest.approx(1.5)

    @pytest.mark.parametrize("ivs", [[], [EfcInterval(10, None)], [EfcInterval(10, 314), EfcInterval(1, 0)]])
    def test_no_silent_default(self, ivs: list[EfcInterval]) -> None:
        assert equivalent_full_cycles(ivs) is None

    def test_bank_interval_sums_ah(self) -> None:
        iv = bank_efc_interval([EfcPackShare(100, 314, 51.2), EfcPackShare(214, 314, 51.2)])
        assert iv == EfcInterval(314, 628)
        assert equivalent_full_cycles([iv]) == pytest.approx(0.5)

    @pytest.mark.parametrize("shares", [
        [EfcPackShare(1, 314, 51.2), EfcPackShare(1, 314, 25.6)],   # mixed voltage
        [EfcPackShare(1, 314, 51.2), EfcPackShare(1, None, 51.2)],  # unknown nominal Ah
        [EfcPackShare(1, 314, None)],                               # unknown voltage
        [],
    ])
    def test_bank_interval_without_comparable_nominal(self, shares: list[EfcPackShare]) -> None:
        assert bank_efc_interval(shares).nominal_ah is None
