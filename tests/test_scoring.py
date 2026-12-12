import math

import pytest

from bearproof.risk.scoring import ScoringError, Threshold, score_indicator, score_value

HIGH = Threshold("higher_is_worse", 20.0, 30.0)
LOW = Threshold("lower_is_worse", 0.5, 0.0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(5.0, 0), (19.99, 0), (20.0, 1), (25.0, 1), (29.99, 1), (30.0, 2), (80.0, 2), (-3.0, 0)],
)
def test_higher_is_worse(value: float, expected: int) -> None:
    assert score_value(value, HIGH) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(2.0, 0), (0.51, 0), (0.5, 1), (0.25, 1), (0.01, 1), (0.0, 2), (-0.8, 2)],
)
def test_lower_is_worse(value: float, expected: int) -> None:
    assert score_value(value, LOW) == expected


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_value_that_is_not_a_number_is_never_scored(value: float) -> None:
    with pytest.raises(ScoringError, match="cannot be scored"):
        score_value(value, HIGH)


@pytest.mark.parametrize(
    ("direction", "watch", "danger", "words"),
    [
        ("higher_is_worse", 30.0, 20.0, "below the danger"),
        ("higher_is_worse", 20.0, 20.0, "below the danger"),
        ("lower_is_worse", 0.0, 0.5, "above the danger"),
        ("lower_is_worse", 1.0, 1.0, "above the danger"),
        ("higher_is_worse", math.nan, 30.0, "ordinary numbers"),
        ("higher_is_worse", 20.0, math.inf, "ordinary numbers"),
        ("up", 1.0, 2.0, "direction"),
    ],
)
def test_levels_in_the_wrong_order_are_refused(
    direction: str, watch: float, danger: float, words: str
) -> None:
    with pytest.raises(ScoringError, match=words):
        Threshold(direction, watch, danger)  # type: ignore[arg-type]


def test_score_by_indicator_name_uses_that_indicators_levels() -> None:
    levels = {"vix_level": HIGH, "yield_curve": LOW}
    assert score_indicator(levels, "vix_level", 25.0) == 1
    assert score_indicator(levels, "yield_curve", 25.0) == 0


def test_an_indicator_without_levels_is_explained_not_guessed() -> None:
    with pytest.raises(ScoringError, match=r"\[risk.thresholds.hy_spread\]"):
        score_indicator({"vix_level": HIGH}, "hy_spread", 4.0)


def test_an_invalid_indicator_name_is_refused() -> None:
    with pytest.raises(ScoringError, match="not a valid indicator name"):
        score_indicator({}, "../etc", 1.0)
