from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from bearproof.risk.bands import BandLevels
from bearproof.risk.readings import IndicatorReading, Score
from bearproof.risk.weighting import WeightingError, compute_score
from bearproof.settings import RiskSettings

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

SETTINGS = RiskSettings(
    thresholds={},
    weights={"trend": 40.0, "credit": 30.0, "mood": 20.0, "off": 0.0, "extra": 10.0},
    stale_after_days=5,
    stale_after_days_by_group={"mood": 20},
    min_available_weight_percent=50.0,
    bands=BandLevels(25, 45, 65, 80),
)

EXPECTED = {
    "trend_a": "trend",
    "trend_b": "trend",
    "credit_a": "credit",
    "mood_a": "mood",
    "mood_b": "mood",
    "extra_a": "extra",
    "off_a": "off",
}


def reading(
    indicator_id: str, score: Score, age_days: float = 0.0, group: str = "trend"
) -> IndicatorReading:
    return IndicatorReading(
        indicator_id=indicator_id,
        group=group,
        value=1.0,
        previous_value=None,
        as_of=NOW - timedelta(days=age_days),
        score=score,
        note="A made-up reading.",
        source_name="Example source",
        source_url="https://example.com/data",
    )


def everything(score: Score) -> list[IndicatorReading]:
    return [reading(i, score) for i in EXPECTED]


def group(result_groups: tuple, name: str):  # type: ignore[no-untyped-def]
    return next(g for g in result_groups if g.group == name)


def test_all_calm_is_zero_and_all_danger_is_one_hundred() -> None:
    calm = compute_score(EXPECTED, everything(0), SETTINGS, NOW)
    danger = compute_score(EXPECTED, everything(2), SETTINGS, NOW)
    assert calm.total == 0.0
    assert danger.total == 100.0
    assert calm.unavailable_reason is None


def test_all_watch_is_half_of_every_weight() -> None:
    result = compute_score(EXPECTED, everything(1), SETTINGS, NOW)
    assert result.total == pytest.approx(50.0)
    assert group(result.groups, "trend").points == pytest.approx(20.0)
    assert group(result.groups, "credit").points == pytest.approx(15.0)


def test_group_average_times_weight() -> None:
    readings = [
        reading("trend_a", 2),
        reading("trend_b", 0),  # average 1, half of 40 points
        reading("credit_a", 2),  # 30 points
        reading("mood_a", 0),
        reading("mood_b", 0),
        reading("extra_a", 1),  # 5 points
    ]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    assert group(result.groups, "trend").average == 1.0
    assert group(result.groups, "trend").points == pytest.approx(20.0)
    assert result.total == pytest.approx(20.0 + 30.0 + 0.0 + 5.0)


def test_the_group_points_add_up_to_the_total() -> None:
    readings = [reading("trend_a", 2), reading("trend_b", 1), reading("credit_a", 1)]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    assert result.total is not None
    assert sum(g.points for g in result.groups) == pytest.approx(result.total)


def test_a_missing_indicator_is_left_out_and_the_others_carry_the_group() -> None:
    readings = [r for r in everything(2) if r.indicator_id != "trend_b"]
    readings = [replace(r, score=0) if r.indicator_id == "trend_a" else r for r in readings]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    trend = group(result.groups, "trend")
    assert (trend.expected, trend.available) == (2, 1)
    assert trend.average == 0.0  # only trend_a (calm) is left, not diluted by a zero for trend_b
    assert [(x.indicator_id, x.reason) for x in trend.left_out] == [("trend_b", "no reading yet")]


def test_a_missing_indicator_does_not_count_as_calm() -> None:
    with_both = compute_score(EXPECTED, everything(2), SETTINGS, NOW)
    readings = [r for r in everything(2) if r.indicator_id != "trend_b"]
    without = compute_score(EXPECTED, readings, SETTINGS, NOW)
    assert without.total == with_both.total == 100.0


def test_a_stale_reading_is_left_out_with_a_plain_reason() -> None:
    readings = [reading(i, 2) for i in EXPECTED]
    readings = [reading("credit_a", 2, age_days=6)] + [
        r for r in readings if r.indicator_id != "credit_a"
    ]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    credit = group(result.groups, "credit")
    assert credit.available == 0
    assert credit.left_out[0].reason == (
        "its latest reading is 6 days old, and the limit is 5 days"
    )


def test_a_reading_exactly_at_the_limit_is_still_current() -> None:
    result = compute_score({"trend_a": "trend"}, [reading("trend_a", 2, age_days=5)], SETTINGS, NOW)
    assert group(result.groups, "trend").available == 1


def test_a_group_can_have_its_own_staleness_limit() -> None:
    old = [reading("mood_a", 2, age_days=15, group="mood")]
    result = compute_score({"mood_a": "mood"}, old, SETTINGS, NOW)
    assert group(result.groups, "mood").available == 1
    older = [reading("mood_a", 2, age_days=21, group="mood")]
    result = compute_score({"mood_a": "mood"}, older, SETTINGS, NOW)
    assert group(result.groups, "mood").available == 0


def test_a_reading_dated_in_the_future_is_not_trusted() -> None:
    future = [reading("trend_a", 2, age_days=-3)]
    result = compute_score({"trend_a": "trend"}, future, SETTINGS, NOW)
    assert group(result.groups, "trend").left_out[0].reason == (
        "its latest reading is dated in the future"
    )
    nearly = [reading("trend_a", 2, age_days=-0.5)]
    result = compute_score({"trend_a": "trend"}, nearly, SETTINGS, NOW)
    assert group(result.groups, "trend").has_data


def test_only_the_newest_reading_of_an_indicator_counts() -> None:
    others = [r for r in everything(0) if r.indicator_id != "credit_a"]
    readings = others + [reading("credit_a", 2, age_days=3), reading("credit_a", 1, age_days=1)]
    for order in (readings, readings[::-1]):
        result = compute_score(EXPECTED, order, SETTINGS, NOW)
        assert group(result.groups, "credit").average == 1.0  # the newer one, whatever the order


def test_readings_for_indicators_that_are_not_configured_are_ignored() -> None:
    result = compute_score(EXPECTED, everything(0) + [reading("surprise", 2)], SETTINGS, NOW)
    assert result.total == 0.0
    assert result.available == 6


def test_a_group_without_data_hands_its_weight_to_the_groups_with_data() -> None:
    # Credit (30) has no data. Trend (40) and extra (10) and mood (20) share the full scale.
    readings = [r for r in everything(1) if r.indicator_id != "credit_a"]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    credit = group(result.groups, "credit")
    assert credit.average is None
    assert credit.points == 0.0
    assert result.covered_weight_percent == pytest.approx(70.0)
    assert result.total == pytest.approx(50.0)  # everything is "watch", so half the scale
    assert group(result.groups, "trend").points == pytest.approx(40 / 70 * 100 / 2)
    assert sum(g.points for g in result.groups) == pytest.approx(50.0)


def test_no_total_when_too_little_of_the_weight_has_data() -> None:
    readings = [reading("trend_a", 2)]  # 40% of the weight
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    assert result.total is None
    assert result.unavailable_reason is not None
    assert "only 40%" in result.unavailable_reason
    assert "at least 50%" in result.unavailable_reason
    assert result.whole_points() == {}


def test_exactly_the_minimum_share_is_enough() -> None:
    readings = [reading("trend_a", 2), reading("mood_a", 2, group="mood")]  # 40 + 20 = 60
    assert compute_score(EXPECTED, readings, SETTINGS, NOW).total == 100.0
    readings = [reading("trend_a", 2), reading("extra_a", 2)]  # 50
    assert compute_score(EXPECTED, readings, SETTINGS, NOW).total == 100.0


def test_no_readings_at_all_gives_no_total() -> None:
    result = compute_score(EXPECTED, [], SETTINGS, NOW)
    assert result.total is None
    assert result.available == 0
    assert result.covered_weight_percent == 0.0


def test_availability_label_counts_only_switched_on_groups() -> None:
    readings = [r for r in everything(1) if r.indicator_id not in ("trend_b", "mood_a")]
    result = compute_score(EXPECTED, readings, SETTINGS, NOW)
    assert result.expected == 6  # off_a belongs to a group with weight 0
    assert result.available == 4
    assert result.availability_label == "4 of 6 indicators available"
    assert "off" not in [g.group for g in result.groups]


def test_an_indicator_in_a_group_without_a_weight_is_refused() -> None:
    with pytest.raises(WeightingError, match="'mystery', which has no weight"):
        compute_score({"x": "mystery"}, [], SETTINGS, NOW)


def test_the_clock_must_carry_a_timezone() -> None:
    with pytest.raises(WeightingError, match="timezone"):
        compute_score(EXPECTED, [], SETTINGS, NOW.replace(tzinfo=None))


def test_a_group_with_no_indicators_yet_counts_as_no_data() -> None:
    # "extra" has weight but nothing is configured for it: its weight goes to the others.
    expected = {"trend_a": "trend", "credit_a": "credit", "mood_a": "mood"}
    readings = [reading("trend_a", 2), reading("credit_a", 2), reading("mood_a", 2, group="mood")]
    result = compute_score(expected, readings, SETTINGS, NOW)
    assert group(result.groups, "extra").expected == 0
    assert result.total == 100.0


def test_whole_points_add_up_to_the_whole_total() -> None:
    settings = replace(
        SETTINGS,
        weights={"a": 33.3, "b": 33.3, "c": 33.4},
    )
    expected = {"a1": "a", "b1": "b", "c1": "c"}
    readings = [reading(f"{n}1", 1, group=n) for n in "abc"]
    result = compute_score(expected, readings, settings, NOW)
    whole = result.whole_points()
    assert result.total is not None
    assert sum(whole.values()) == round(result.total) == 50
    assert whole == {"a": 17, "b": 16, "c": 17}


@pytest.mark.parametrize("score", [0, 1, 2])
def test_whole_points_never_leave_their_group_weight_by_more_than_one(score: Score) -> None:
    result = compute_score(EXPECTED, everything(score), SETTINGS, NOW)
    whole = result.whole_points()
    assert sum(whole.values()) == round(result.total or 0)
    for g in result.groups:
        assert abs(whole[g.group] - g.points) < 1.0


def test_whole_total_is_the_shown_number_and_missing_without_a_total() -> None:
    full = compute_score(EXPECTED, everything(2), SETTINGS, NOW)
    assert full.whole_total == 100
    none = compute_score(EXPECTED, [], SETTINGS, NOW)
    assert none.total is None and none.whole_total is None
    assert none.whole_points() == {}
