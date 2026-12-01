"""Capacity aggregation: pack median, bank totals, segments, periods (spec §5; CAP-04/08/09/11/12/13)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.capacity import (
    DEFAULT_PERIOD,
    NO_RESULTS_IN_PERIOD,
    SOC_DC_ESTIMATE_V1,
    BankStatus,
    ConfigObservation,
    EstimateStatus,
    PackConfig,
    Period,
    RejectReason,
    RunResult,
    TrendPoint,
    accepted_runs,
    annual_development,
    bank_estimate,
    bank_trend,
    config_segments,
    current_estimate,
    filter_period,
    first_valid_estimate,
    lifetime_accepted_runs,
    lifetime_capacity_change,
    pack_capacity_view,
    pack_trend,
    period_start,
    segment_at,
)

T0 = datetime(2026, 1, 10, tzinfo=UTC)
NOM = 16.0768
AMS = ZoneInfo("Europe/Amsterdam")


def run(day: float, est: float | None = 15.0, *, accepted: bool = True, profile: str = "soc_dc_estimate_v1",
        hours: float = 10.0) -> RunResult:
    end = T0 + timedelta(days=day)
    return RunResult(
        profile_id=profile, accepted=accepted,
        reason=None if accepted else RejectReason.RECHARGE_EXCEEDED,
        start_utc=end - timedelta(hours=hours), end_utc=end, confirmed_utc=end + timedelta(hours=1),
        soc_start_pct=100, soc_end_pct=10, discharged_kwh=14.0, charged_kwh=0.0, net_discharged_kwh=14.0,
        discharged_ah=270.0, charged_ah=0.0, est_full_kwh=est if accepted else None, nominal_kwh=NOM,
        temp_min_c=18.0, temp_max_c=22.0, current_mean_a=27.0, current_max_a=60.0, coverage=1.0,
    )


class TestPackEstimate:
    def test_no_valid_run(self) -> None:
        """CAP-04: no accepted run → no number, no 100 %, status text."""
        pe = current_estimate([run(1, accepted=False)], nominal_kwh=NOM)
        assert pe.status is EstimateStatus.NO_VALID_RUN and pe.status_label == "No valid run yet"
        assert pe.estimate_kwh is None and pe.pct_of_nominal is None and not pe.usable
        assert pe.result_range_kwh is None and pe.last_result_utc is None and pe.first_result_utc is None
        assert pe.accepted_runs_label == "0/3"

    @pytest.mark.parametrize(("n", "label"), [(1, "Provisional · 1/3"), (2, "Provisional · 2/3"), (3, "Estimated")])
    def test_status_labels(self, n: int, label: str) -> None:
        pe = current_estimate([run(d, 15.0 + d) for d in range(n)], nominal_kwh=NOM)
        assert pe.status_label == label
        assert pe.accepted_runs_label == f"{n}/3"

    def test_median_of_latest_three_same_profile(self) -> None:
        runs = [run(1, 10.0), run(2, 16.0), run(3, 15.0), run(4, 15.5),
                run(5, 99.0, profile="other_profile"), run(6, accepted=False)]
        pe = current_estimate(runs, nominal_kwh=NOM)
        assert pe.status is EstimateStatus.ESTIMATED
        assert pe.estimate_kwh == 15.5
        assert [r.est_full_kwh for r in pe.runs] == [16.0, 15.0, 15.5]
        assert pe.result_range_kwh == (15.0, 16.0)
        assert pe.last_result_utc == T0 + timedelta(days=4)
        assert pe.first_result_utc == T0 + timedelta(days=2)
        assert pe.pct_of_nominal == pytest.approx(15.5 / NOM * 100)

    def test_estimate_above_nominal_is_not_clipped(self) -> None:
        pe = current_estimate([run(1, 17.0)], nominal_kwh=NOM)
        assert pe.pct_of_nominal is not None and pe.pct_of_nominal > 100

    def test_unknown_nominal_gives_no_percentage(self) -> None:
        assert current_estimate([run(1)], nominal_kwh=None).pct_of_nominal is None

    def test_segment_window(self) -> None:
        runs = [run(1, 10.0), run(5, 15.0), run(9, 20.0)]
        pe = current_estimate(runs, nominal_kwh=NOM, since_utc=T0 + timedelta(days=2),
                              as_of_utc=T0 + timedelta(days=6))
        assert pe.estimate_kwh == 15.0
        assert len(accepted_runs(runs, until_utc=T0 + timedelta(days=5))) == 2

    def test_first_estimate_and_counts(self) -> None:
        runs = [run(3, 14.0), run(1, 15.0), run(2, accepted=False), run(4, 1.0, profile="x")]
        first = first_valid_estimate(runs)
        assert first is not None and first.estimate_kwh == 15.0 and first.t_utc == T0 + timedelta(days=1)
        assert first_valid_estimate([]) is None
        assert lifetime_accepted_runs(runs) == 3
        assert lifetime_accepted_runs(runs, profile_id="soc_dc_estimate_v1") == 2


def _packs(n_runs: list[int], nominal: float | None = NOM) -> list:
    return [current_estimate([run(d + 10 * i, 15.0) for d in range(k)], nominal_kwh=nominal)
            for i, k in enumerate(n_runs)]


class TestBankEstimate:
    def test_complete_bank(self) -> None:
        """CAP-08: sum of estimates, Σ nominal, ratio of sums, availability, date range."""
        packs = _packs([3] * 6)
        be = bank_estimate(packs)
        assert be.status is BankStatus.ESTIMATED
        assert be.estimate_kwh == pytest.approx(90.0)
        assert be.nominal_kwh == pytest.approx(6 * NOM)
        assert be.ratio_pct == pytest.approx(90.0 / (6 * NOM) * 100)
        assert be.availability_label == "6/6 packs"
        assert be.subtotal_kwh is None and be.subtotal_label is None
        assert be.result_date_range == (T0, T0 + timedelta(days=52))

    def test_provisional_when_a_pack_has_fewer_than_three_runs(self) -> None:
        be = bank_estimate(_packs([3, 3, 1]))
        assert be.status is BankStatus.PROVISIONAL and be.estimate_kwh == pytest.approx(45.0)

    def test_incomplete_has_no_total_and_an_explicit_subtotal(self) -> None:
        """CAP-09: one missing estimate → Incomplete, no bank total; the subtotal's percentage
        uses the nominal of the same five packs."""
        packs = _packs([3, 3, 3, 1, 2, 0])
        be = bank_estimate(packs)
        assert be.status is BankStatus.INCOMPLETE   # Incomplete wins over Provisional
        assert be.estimate_kwh is None and be.ratio_pct is None
        assert be.nominal_kwh == pytest.approx(6 * NOM)   # offline/missing pack stays in the denominator
        assert be.subtotal_kwh == pytest.approx(75.0)
        assert be.subtotal_nominal_kwh == pytest.approx(5 * NOM)
        assert be.subtotal_ratio_pct == pytest.approx(75.0 / (5 * NOM) * 100)
        assert be.subtotal_label == "Available subtotal · 5/6 packs"
        assert be.result_date_range == (T0, T0 + timedelta(days=41))

    def test_incomplete_without_any_estimate(self) -> None:
        be = bank_estimate(_packs([0, 0]))
        assert be.status is BankStatus.INCOMPLETE
        assert be.subtotal_kwh is None and be.subtotal_label is None and be.result_date_range is None
        assert be.availability_label == "0/2 packs"

    def test_no_expected_packs(self) -> None:
        be = bank_estimate([])
        assert be.status is BankStatus.INCOMPLETE and be.nominal_kwh is None

    def test_unknown_nominal_in_subset(self) -> None:
        packs = [*_packs([3], nominal=None), *_packs([0])]
        be = bank_estimate(packs)
        assert be.subtotal_kwh == 15.0 and be.subtotal_nominal_kwh is None and be.subtotal_ratio_pct is None

    def test_complete_with_unknown_nominal(self) -> None:
        be = bank_estimate(_packs([3, 3], nominal=None))
        assert be.estimate_kwh == 30.0 and be.nominal_kwh is None and be.ratio_pct is None

    def test_other_profile_is_not_usable(self) -> None:
        packs = _packs([3, 3])
        be = bank_estimate(packs, profile_id="soc_dc_estimate_v2")
        assert be.status is BankStatus.INCOMPLETE and be.n_available == 0


def _obs(day: float, packs: list[PackConfig], profile: str = "soc_dc_estimate_v1") -> ConfigObservation:
    return ConfigObservation(T0 + timedelta(days=day), tuple(packs), profile)


A, B, C = (PackConfig("p001", True, NOM), PackConfig("p002", True, NOM), PackConfig("p003", True, NOM))


class TestSegments:
    def test_changes_that_start_a_segment(self) -> None:
        """CAP-13: addition, replacement, removal, nominal change and profile change segment the
        trend; a pack being offline does not."""
        obs = [
            _obs(0, [A, B]),
            _obs(1, [A, PackConfig("p002", True, NOM, online=False)]),   # offline only
            _obs(2, [A, B, C]),                                           # addition
            _obs(3, [A, PackConfig("p004", True, NOM), C]),               # replacement (new pack id)
            _obs(4, [A, PackConfig("p004", False, NOM), C]),              # archived / removed
            _obs(5, [PackConfig("p001", True, 14.0), C]),                 # nominal change
            _obs(6, [PackConfig("p001", True, 14.0), C], "soc_dc_estimate_v2"),  # profile
            _obs(7, [PackConfig("p001", True, 14.0), PackConfig("p003", True, NOM, online=False)],
                 "soc_dc_estimate_v2"),                                   # offline only
        ]
        segs = config_segments(reversed(obs))
        assert [s.start_utc for s in segs] == [T0 + timedelta(days=d) for d in (0, 2, 3, 4, 5, 6)]
        assert [s.index for s in segs] == list(range(6))
        assert segs[0].end_utc == T0 + timedelta(days=2) and segs[-1].end_utc is None
        assert segs[0].pack_ids == ("p001", "p002")
        assert segs[2].pack_ids == ("p001", "p003", "p004")
        assert segs[3].pack_ids == ("p001", "p003")
        assert segs[4].nominal_kwh == pytest.approx(14.0 + NOM)
        assert segs[5].profile_id == "soc_dc_estimate_v2"
        assert segment_at(segs, T0 + timedelta(days=1, hours=5)) is segs[0]
        assert segment_at(segs, T0 + timedelta(days=30)) is segs[-1]
        assert segment_at(segs, T0 - timedelta(days=1)) is None

    def test_unknown_nominal_segment(self) -> None:
        segs = config_segments([_obs(0, [PackConfig("p001", True, None)])])
        assert segs[0].nominal_kwh is None

    def test_bank_trend_within_a_segment(self) -> None:
        """Bank points only when every member has an estimate; contributions' spread kept."""
        seg = config_segments([_obs(0, [A, B])])[0]
        runs = {
            "p001": [run(1, 15.0), run(5, 16.0), run(9, 17.0)],
            "p002": [run(3, 14.0), run(-5, 99.0)],   # second run predates the segment
            "p003": [run(4, 1.0)],                   # not a member
        }
        pts = bank_trend(runs, seg, nominal_kwh_by_pack={"p001": NOM})
        assert [p.t_utc for p in pts] == [T0 + timedelta(days=d) for d in (3, 5, 9)]
        assert [p.estimate_kwh for p in pts] == [29.0, 29.5, 30.0]
        assert all(p.provisional for p in pts) and all(p.segment_index == 0 for p in pts)
        assert pts[0].contributions_from_utc == T0 + timedelta(days=1)
        assert pts[0].contributions_to_utc == T0 + timedelta(days=3)

    def test_bank_trend_does_not_join_segments(self) -> None:
        segs = config_segments([_obs(0, [A]), _obs(4, [A, B])])
        runs = {"p001": [run(1, 15.0), run(6, 15.0)], "p002": [run(7, 14.0)]}
        first = bank_trend(runs, segs[0])
        second = bank_trend(runs, segs[1])
        assert [p.estimate_kwh for p in first] == [15.0]
        assert [p.estimate_kwh for p in second] == [29.0]
        assert second[0].segment_index == 1


class TestPeriodsAndLifetime:
    NOW = T0 + timedelta(days=400)

    def test_default_period_is_lifetime(self) -> None:
        assert DEFAULT_PERIOD is Period.LIFETIME
        assert period_start(Period.LIFETIME, self.NOW) is None
        assert period_start(Period.DAYS_30, self.NOW) == self.NOW - timedelta(days=30)

    def test_period_filters_points_not_the_headline(self) -> None:
        """CAP-11: 30 days / 90 days / 1 year filter real points; the headline is unchanged."""
        runs = [run(d, 14.0 + d / 100) for d in (10, 200, 320, 380, 395)]
        views = {p: pack_capacity_view(runs, nominal_kwh=NOM, now_utc=self.NOW, period=p) for p in Period}
        assert {len(v.points) for v in views.values()} == {2, 3, 4, 5}
        assert len(views[Period.DAYS_30].points) == 2
        assert len(views[Period.LIFETIME].points) == 5
        headlines = {v.headline for v in views.values()}
        assert len(headlines) == 1
        assert headlines.pop().estimate_kwh == pytest.approx(14.0 + 3.80)
        assert views[Period.LIFETIME].empty_label is None

    def test_empty_period(self) -> None:
        view = pack_capacity_view([run(10)], nominal_kwh=NOM, now_utc=self.NOW, period=Period.DAYS_90)
        assert view.points == () and view.empty_label == NO_RESULTS_IN_PERIOD
        assert view.headline.estimate_kwh == 15.0

    def test_filter_excludes_future_points(self) -> None:
        pts = pack_trend([run(10), run(500)])
        assert len(filter_period(pts, Period.LIFETIME, self.NOW)) == 1

    def test_pack_trend_is_real_points_only(self) -> None:
        pts = pack_trend([run(1, 15.0), run(2, accepted=False), run(30, 14.0)], segment_index=2)
        assert [(p.t_utc, p.estimate_kwh, p.segment_index) for p in pts] == [
            (T0 + timedelta(days=1), 15.0, 2), (T0 + timedelta(days=30), 14.0, 2)]

    def test_lifetime_change(self) -> None:
        first = TrendPoint(T0, 16.0)
        lc = lifetime_capacity_change(first, 15.2, provisional=True)
        assert lc is not None and lc.change_pct == pytest.approx(-5.0) and lc.provisional
        assert lifetime_capacity_change(None, 15.0, provisional=False) is None
        assert lifetime_capacity_change(first, None, provisional=False) is None
        assert lifetime_capacity_change(TrendPoint(T0, 0.0), 15.0, provisional=False) is None

    def test_annual_development(self) -> None:
        """Per local calendar year: first and last comparable estimate, change, run count;
        a single result is 'Insufficient results' (no annualisation)."""
        pts = [
            TrendPoint(datetime(2026, 2, 1, tzinfo=UTC), 16.0),
            TrendPoint(datetime(2026, 11, 1, tzinfo=UTC), 15.2),
            TrendPoint(datetime(2026, 6, 1, tzinfo=UTC), 15.6),
            TrendPoint(datetime(2026, 12, 31, 23, 30, tzinfo=UTC), 15.0),  # 2027 in Amsterdam
        ]
        rows = annual_development(pts, AMS)
        assert [(r.year, r.n_results) for r in rows] == [(2026, 3), (2027, 1)]
        assert rows[0].first.estimate_kwh == 16.0 and rows[0].last.estimate_kwh == 15.2
        assert rows[0].change_pct == pytest.approx(-5.0) and rows[0].label == "-5.0 %"
        assert rows[1].insufficient and rows[1].change_pct is None
        assert rows[1].label == "Insufficient results"

    def test_annual_development_separates_segments(self) -> None:
        pts = [TrendPoint(datetime(2026, 2, 1, tzinfo=UTC), 16.0, segment_index=0),
               TrendPoint(datetime(2026, 3, 1, tzinfo=UTC), 32.0, segment_index=1),
               TrendPoint(datetime(2026, 4, 1, tzinfo=UTC), 0.0, segment_index=2),
               TrendPoint(datetime(2026, 5, 1, tzinfo=UTC), 1.0, segment_index=2)]
        rows = annual_development(pts, AMS)
        assert [(r.segment_index, r.n_results) for r in rows] == [(0, 1), (1, 1), (2, 2)]
        assert rows[2].change_pct is None  # zero reference: no percentage

    def test_profile_constant(self) -> None:
        assert SOC_DC_ESTIMATE_V1.profile_id == "soc_dc_estimate_v1"
