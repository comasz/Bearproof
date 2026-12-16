import math

import pytest

from bearproof.risk.bands import (
    BAND_MEANINGS,
    BAND_NAMES,
    BandError,
    BandLevels,
    band_for,
    whole_score,
)

LEVELS = BandLevels(watch=25, elevated=45, high=65, extreme=80)


@pytest.mark.parametrize(
    ("score", "band"),
    [
        (0, "Calm"),
        (24, "Calm"),
        (25, "Watch"),
        (44, "Watch"),
        (45, "Elevated"),
        (64, "Elevated"),
        (65, "High"),
        (79, "High"),
        (80, "Extreme"),
        (100, "Extreme"),
    ],
)
def test_band_edges_follow_the_spec(score: float, band: str) -> None:
    assert band_for(score, LEVELS) == band


def test_band_is_decided_from_the_score_as_shown() -> None:
    # 24.6 is shown as 25, so it is a Watch and the number and the word agree.
    assert whole_score(24.6) == 25
    assert band_for(24.6, LEVELS) == "Watch"
    assert band_for(24.4, LEVELS) == "Calm"


def test_halves_round_up_not_to_the_even_number() -> None:
    assert whole_score(24.5) == 25
    assert whole_score(25.5) == 26
    assert whole_score(0.5) == 1
    assert whole_score(99.5) == 100


def test_float_dust_above_100_is_tolerated_but_real_overshoot_is_not() -> None:
    assert whole_score(100.0000000001) == 100
    with pytest.raises(BandError, match="between 0 and 100"):
        whole_score(101)


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, -math.inf])
def test_unusable_scores_are_refused(bad: float) -> None:
    with pytest.raises(BandError, match="between 0 and 100"):
        band_for(bad, LEVELS)


def test_every_band_has_a_plain_meaning() -> None:
    assert set(BAND_MEANINGS) == set(BAND_NAMES)
    assert all(text.endswith(".") for text in BAND_MEANINGS.values())


def test_range_of_each_band() -> None:
    assert LEVELS.range_of("Calm") == (0, 24)
    assert LEVELS.range_of("Watch") == (25, 44)
    assert LEVELS.range_of("Elevated") == (45, 64)
    assert LEVELS.range_of("High") == (65, 79)
    assert LEVELS.range_of("Extreme") == (80, 100)
    with pytest.raises(BandError, match="not one of the bands"):
        LEVELS.range_of("Panic")


def test_custom_levels_move_the_edges() -> None:
    tight = BandLevels(watch=10, elevated=20, high=30, extreme=40)
    assert band_for(9, tight) == "Calm"
    assert band_for(35, tight) == "High"
    assert band_for(40, tight) == "Extreme"


@pytest.mark.parametrize(
    ("levels", "words"),
    [
        ((25, 25, 65, 80), "Elevated band must start above the Watch band"),
        ((25, 45, 45, 80), "High band must start above the Elevated band"),
        ((25, 45, 65, 60), "Extreme band must start above the High band"),
        ((0, 45, 65, 80), "between 1 and 100"),
        ((25, 45, 65, 101), "between 1 and 100"),
        ((25, 45, 65, 80.5), "whole number"),
    ],
)
def test_levels_out_of_order_or_range_are_refused(levels: tuple[float, ...], words: str) -> None:
    with pytest.raises(BandError, match=words):
        BandLevels(*levels)  # type: ignore[arg-type]
