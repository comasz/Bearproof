from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.fred import FredSeries, Observation
from bearproof.connectors.fred_indicators import (
    FRED_INDICATORS,
    FredIndicator,
    reading_from_series,
    series_needed,
)
from bearproof.connectors.http import ConnectorError
from bearproof.risk.catalogue import DEFAULT_INDICATORS
from bearproof.risk.scoring import Threshold
from bearproof.settings import load_settings

HIGHER = Threshold("higher_is_worse", 4.5, 6.5)
LOWER = Threshold("lower_is_worse", 0.25, 0.0)
LAST = date(2026, 12, 16)


def series(series_id: str, *values: str) -> FredSeries:
    """Values newest first, one per consecutive day going back from ``LAST``."""
    return FredSeries(
        series_id,
        tuple(Observation(LAST - timedelta(days=i), Decimal(v)) for i, v in enumerate(values)),
    )


def test_every_fred_indicator_is_in_the_catalogue_and_has_shipped_levels() -> None:
    levels = load_settings().risk.thresholds
    for indicator_id in FRED_INDICATORS:
        assert indicator_id in DEFAULT_INDICATORS
        assert indicator_id in levels


def test_a_level_reading_carries_value_previous_day_and_source() -> None:
    reading = reading_from_series(
        FRED_INDICATORS["hy_spread"], series("BAMLH0A0HYM2", "3.12", "3.05"), HIGHER, "credit"
    )
    assert reading.value == 3.12
    assert reading.previous_value == 3.05
    assert reading.score == 0
    assert reading.group == "credit"
    assert reading.as_of == datetime(2026, 12, 16, tzinfo=UTC)
    assert reading.source_name == "FRED"
    assert reading.source_url == "https://fred.stlouisfed.org/series/BAMLH0A0HYM2"
    assert reading.note == (
        "The high-yield bond spread is 3.12 percentage points, below its watch level of "
        "4.50 percentage points."
    )


@pytest.mark.parametrize(
    ("value", "score", "phrase"),
    [
        ("4.49", 0, "below its watch level"),
        ("4.50", 1, "at or above its watch level"),
        ("6.50", 2, "at or above its danger level of 6.50"),
    ],
)
def test_levels_decide_the_score_and_the_words(value: str, score: int, phrase: str) -> None:
    reading = reading_from_series(
        FRED_INDICATORS["hy_spread"], series("BAMLH0A0HYM2", value), HIGHER, "credit"
    )
    assert reading.score == score
    assert phrase in reading.note


def test_a_lower_is_worse_indicator_reads_the_other_way() -> None:
    spec = FRED_INDICATORS["yield_curve_10y_2y"]
    inverted = reading_from_series(spec, series("T10Y2Y", "-0.30", "0.10"), LOWER, "economy")
    assert inverted.score == 2
    assert "at or below its danger level" in inverted.note
    steep = reading_from_series(spec, series("T10Y2Y", "0.80"), LOWER, "economy")
    assert steep.score == 0
    assert "above its watch level" in steep.note
    assert steep.previous_value is None


def test_a_change_compares_with_the_figure_lookback_places_back() -> None:
    spec = FRED_INDICATORS["hy_spread_change_20d"]
    values = ["4.00"] * 22
    values[0], values[1] = "5.50", "5.00"  # newest, and the day before
    values[20], values[21] = "4.00", "3.80"  # 20 back from newest / from the day before
    reading = reading_from_series(
        spec, series("BAMLH0A0HYM2", *values), Threshold("higher_is_worse", 0.75, 1.5), "credit"
    )
    assert reading.value == 1.5
    assert reading.previous_value == pytest.approx(1.2)
    assert reading.score == 2
    assert "+1.50 percentage points" in reading.note


def test_a_change_without_enough_history_is_explained() -> None:
    with pytest.raises(ConnectorError, match="too little history"):
        reading_from_series(
            FRED_INDICATORS["hy_spread_change_20d"],
            series("BAMLH0A0HYM2", *["4.0"] * 20),
            HIGHER,
            "credit",
        )


def test_a_change_without_a_previous_figure_still_gives_a_value() -> None:
    values = ["4.5"] + ["4.0"] * 19 + ["3.5"]  # exactly lookback + 1 figures
    reading = reading_from_series(
        FRED_INDICATORS["hy_spread_change_20d"],
        series("BAMLH0A0HYM2", *values),
        Threshold("higher_is_worse", 0.75, 1.5),
        "credit",
    )
    assert reading.value == 1.0
    assert reading.previous_value is None
    assert reading.score == 1


def test_an_empty_series_is_explained() -> None:
    with pytest.raises(ConnectorError, match="too little history"):
        reading_from_series(FRED_INDICATORS["hy_spread"], series("BAMLH0A0HYM2"), HIGHER, "credit")


def test_percent_change_and_a_zero_start() -> None:
    spec = FRED_INDICATORS["fed_balance_sheet"]
    fall = ["7200000"] + ["7500000"] * 12 + ["7500000"]
    reading = reading_from_series(
        spec, series("WALCL", *fall), Threshold("lower_is_worse", -2.0, -5.0), "cash_and_liquidity"
    )
    assert reading.value == pytest.approx(-4.0)
    assert reading.score == 1
    assert "-4.00%" in reading.note
    with pytest.raises(ConnectorError, match="zero"):
        reading_from_series(
            spec,
            series("WALCL", *(["1"] + ["0"] * 13)),
            Threshold("lower_is_worse", -2.0, -5.0),
            "cash_and_liquidity",
        )


def test_whole_numbers_are_shown_with_thousands_separators() -> None:
    reading = reading_from_series(
        FRED_INDICATORS["jobless_claims"],
        series("IC4WSA", "262250.0", "259000"),
        Threshold("higher_is_worse", 250000, 300000),
        "economy",
    )
    assert reading.score == 1
    assert reading.note == (
        "Weekly jobless claims (4-week average) is 262,250, at or above its watch level of 250,000."
    )


def test_series_needed_shares_one_request_between_indicators_of_the_same_series() -> None:
    wanted = series_needed(["hy_spread", "hy_spread_change_20d", "yield_2y", "vix_level"])
    assert wanted == {"BAMLH0A0HYM2": 22, "DGS2": 2}


def test_a_change_needs_a_lookback_and_a_level_does_not() -> None:
    with pytest.raises(ValueError):
        FredIndicator("x", "ABC", "X", "change")
    with pytest.raises(ValueError):
        FredIndicator("x", "ABC", "X", "level", lookback=3)
