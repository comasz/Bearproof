from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.cboe import CboeSeries, Close
from bearproof.connectors.cboe_indicators import (
    CBOE_INDICATORS,
    CboeIndicator,
    reading_from_closes,
    symbols_needed,
)
from bearproof.connectors.http import ConnectorError
from bearproof.risk.catalogue import DEFAULT_INDICATORS
from bearproof.risk.scoring import Threshold
from bearproof.settings import load_settings

HIGHER = Threshold("higher_is_worse", 20.0, 30.0)
RATIO = Threshold("higher_is_worse", 0.95, 1.05)
LAST = date(2026, 12, 18)


def closes(symbol: str, *values: str, last: date = LAST) -> CboeSeries:
    """Values newest first, one per consecutive day going back from ``last``."""
    return CboeSeries(
        symbol,
        tuple(Close(last - timedelta(days=i), Decimal(v)) for i, v in enumerate(values)),
    )


def test_every_cboe_indicator_is_in_the_catalogue_and_has_shipped_levels() -> None:
    levels = load_settings().risk.thresholds
    for indicator_id in CBOE_INDICATORS:
        assert DEFAULT_INDICATORS[indicator_id].group in {"volatility"}
        assert indicator_id in levels


def test_a_level_reading_carries_value_previous_day_and_source() -> None:
    spec = CBOE_INDICATORS["vix_level"]
    reading = reading_from_closes(
        spec, {"VIX": closes("VIX", "17.39", "20.38")}, HIGHER, "volatility"
    )
    assert reading.value == 17.39 and reading.previous_value == 20.38
    assert reading.score == 0 and reading.group == "volatility"
    assert reading.as_of == datetime(2026, 12, 18, tzinfo=UTC)
    assert reading.source_name == "Cboe"
    assert reading.source_url.startswith("https://www.cboe.com/")
    assert reading.note == "The VIX is 17.39, below its watch level of 20.00."


@pytest.mark.parametrize(
    ("value", "score", "phrase"),
    [
        ("19.99", 0, "below its watch level"),
        ("20", 1, "at or above its watch level of 20.00"),
        ("30", 2, "at or above its danger level of 30.00"),
    ],
)
def test_levels_decide_the_score_and_the_note(value: str, score: int, phrase: str) -> None:
    spec = CBOE_INDICATORS["vix_level"]
    reading = reading_from_closes(spec, {"VIX": closes("VIX", value, "15")}, HIGHER, "volatility")
    assert reading.score == score and phrase in reading.note


def test_a_single_close_gives_no_previous_value() -> None:
    spec = CBOE_INDICATORS["vix_level"]
    reading = reading_from_closes(spec, {"VIX": closes("VIX", "18")}, HIGHER, "volatility")
    assert reading.previous_value is None


def test_the_ratio_divides_the_vix_by_the_vix3m_of_the_same_day() -> None:
    spec = CBOE_INDICATORS["vix_vs_vix3m"]
    series = {"VIX": closes("VIX", "22", "20"), "VIX3M": closes("VIX3M", "20", "20")}
    reading = reading_from_closes(spec, series, RATIO, "volatility")
    assert reading.value == pytest.approx(1.1) and reading.previous_value == 1.0
    assert reading.score == 2
    assert reading.note == (
        "The VIX compared with the 3-month VIX is 1.10, at or above its danger level of 1.05."
    )


def test_the_ratio_uses_the_newest_day_both_files_share() -> None:
    spec = CBOE_INDICATORS["vix_vs_vix3m"]
    # The VIX file already has Dec 18; the VIX3M file stops at Dec 17.
    series = {
        "VIX": closes("VIX", "40", "20", "21"),
        "VIX3M": closes("VIX3M", "25", "24", last=LAST - timedelta(days=1)),
    }
    reading = reading_from_closes(spec, series, RATIO, "volatility")
    assert reading.as_of == datetime(2026, 12, 17, tzinfo=UTC)
    assert reading.value == pytest.approx(20 / 25)
    assert reading.previous_value == pytest.approx(21 / 24)


def test_a_ratio_with_no_shared_day_is_reported() -> None:
    spec = CBOE_INDICATORS["vix_vs_vix3m"]
    series = {"VIX": closes("VIX", "20"), "VIX3M": closes("VIX3M", "22", last=date(2026, 6, 1))}
    with pytest.raises(ConnectorError) as caught:
        reading_from_closes(spec, series, RATIO, "volatility")
    assert "both files share" in caught.value.plain


def test_no_closes_at_all_is_reported() -> None:
    spec = CBOE_INDICATORS["vix_level"]
    with pytest.raises(ConnectorError):
        reading_from_closes(spec, {"VIX": CboeSeries("VIX", ())}, HIGHER, "volatility")


def test_a_file_that_was_not_fetched_is_reported() -> None:
    spec = CBOE_INDICATORS["vix_vs_vix3m"]
    with pytest.raises(ConnectorError) as caught:
        reading_from_closes(spec, {"VIX": closes("VIX", "20")}, RATIO, "volatility")
    assert "VIX3M" in caught.value.plain


def test_each_file_is_asked_for_once_with_the_larger_need() -> None:
    assert symbols_needed(["vix_level"]) == {"VIX": 2}
    assert symbols_needed(["vix_level", "vix_vs_vix3m", "hy_spread"]) == {"VIX": 10, "VIX3M": 10}
    assert symbols_needed(["hy_spread"]) == {}


def test_an_indicator_needs_the_right_number_of_indexes() -> None:
    with pytest.raises(ValueError):
        CboeIndicator("x", ("VIX", "VIX3M"), "X", "level")
    with pytest.raises(ValueError):
        CboeIndicator("x", ("VIX",), "X", "ratio")
