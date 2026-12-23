"""Which risk indicators come from FRED, and how a series becomes one reading.

Each entry names the indicator (it must exist in the catalogue), the FRED series that feeds
it, and how the value is worked out: the latest figure itself, how much it moved over the
last ``lookback`` published figures, how far it sits from the average of the last ``window``
figures, or how far it sits below the highest of the last ``window`` figures. The watch and
danger levels are not here; they are settings (``[risk.thresholds.<id>]``), so the owner can
change them.

The note on each reading is one plain sentence saying where the value stands against those
levels. The reading's "as of" day is the day of the newest figure used, so a figure that FRED
publishes a day late is shown with its own date.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from bearproof.connectors.fred import FredSeries, Observation, series_page_url
from bearproof.connectors.http import ConnectorError
from bearproof.risk.readings import IndicatorReading
from bearproof.risk.scoring import Threshold, score_value

Method = Literal["level", "change", "percent_change", "vs_average", "below_high"]
_WINDOW_METHODS = ("vs_average", "below_high")
SOURCE_NAME = "FRED"


@dataclass(frozen=True)
class FredIndicator:
    indicator_id: str
    series_id: str
    # Plain name used at the start of the note.
    name: str
    method: Method
    # For "change" and "percent_change": how many published figures back to compare with.
    lookback: int = 0
    # For "vs_average" and "below_high": how many published figures the average or high spans.
    window: int = 0
    decimals: int = 2
    # Text placed after a number, for example " percentage points".
    unit: str = ""

    def __post_init__(self) -> None:
        windowed = self.method in _WINDOW_METHODS
        changing = self.method in ("change", "percent_change")
        if changing != (self.lookback > 0) or (self.lookback and windowed):
            raise ValueError("Only a change needs a lookback, and every change needs one.")
        if windowed != (self.window > 0) or (self.window and not windowed):
            raise ValueError("Only an average or a high needs a window, and each needs one.")
        if windowed and self.window < 2:
            raise ValueError("A window needs at least two figures.")

    @property
    def needed(self) -> int:
        """Observations that give a value and also the previous one."""
        return (self.window if self.method in _WINDOW_METHODS else self.lookback + 1) + 1


FRED_INDICATORS: Mapping[str, FredIndicator] = {
    i.indicator_id: i
    for i in (
        FredIndicator(
            "hy_spread",
            "BAMLH0A0HYM2",
            "The high-yield bond spread",
            "level",
            unit=" percentage points",
        ),
        FredIndicator(
            "hy_spread_change_20d",
            "BAMLH0A0HYM2",
            "The high-yield bond spread's change over 20 days",
            "change",
            lookback=20,
            unit=" percentage points",
        ),
        FredIndicator(
            "yield_2y",
            "DGS2",
            "The 2-year Treasury yield",
            "level",
            unit="%",
        ),
        FredIndicator(
            "yield_curve_10y_2y",
            "T10Y2Y",
            "The yield curve (10-year minus 2-year)",
            "level",
            unit=" percentage points",
        ),
        FredIndicator(
            "jobless_claims",
            "IC4WSA",
            "Weekly jobless claims (4-week average)",
            "level",
            decimals=0,
        ),
        FredIndicator(
            "fed_balance_sheet",
            "WALCL",
            "The Federal Reserve balance sheet's change over 13 weeks",
            "percent_change",
            lookback=13,
            unit="%",
        ),
        # The Federal Reserve's broad dollar index (against a basket of trading partners), in
        # the weekly H.10 release, so the newest figure can be about a week old.
        FredIndicator(
            "us_dollar",
            "DTWEXBGS",
            "The US dollar's change over 60 trading days",
            "percent_change",
            lookback=60,
            unit="%",
        ),
        # The S&P 500 index series is licensed by S&P Dow Jones Indices; FRED carries about ten
        # years of it, which is plenty for a 200-day average. See the legal document.
        FredIndicator(
            "sp500_vs_50d",
            "SP500",
            "The S&P 500's distance from its 50-day average",
            "vs_average",
            window=50,
            unit="%",
        ),
        FredIndicator(
            "sp500_vs_200d",
            "SP500",
            "The S&P 500's distance from its 200-day average",
            "vs_average",
            window=200,
            unit="%",
        ),
        FredIndicator(
            "sp500_drawdown",
            "SP500",
            "The S&P 500's drop from its high of the past year",
            "below_high",
            window=252,
            unit="%",
        ),
    )
}


def series_needed(indicator_ids: Iterable[str]) -> dict[str, int]:
    """FRED series to fetch for the wanted indicators, with how many figures each needs."""
    needed: dict[str, int] = {}
    for indicator_id in indicator_ids:
        spec = FRED_INDICATORS.get(indicator_id)
        if spec is not None:
            needed[spec.series_id] = max(needed.get(spec.series_id, 0), spec.needed)
    return needed


def _measure(spec: FredIndicator, newest_first: tuple[Observation, ...], at: int) -> Decimal:
    """The indicator's value using figure number ``at`` (0 is the newest) as the latest one."""
    latest = newest_first[at].value
    if spec.method == "level":
        return latest
    if spec.method in _WINDOW_METHODS:
        span = [o.value for o in newest_first[at : at + spec.window]]
        reference = max(span) if spec.method == "below_high" else sum(span) / Decimal(len(span))
        if reference == 0:
            raise ConnectorError(
                f"FRED sent a zero for {spec.series_id}, so a distance cannot be worked out."
            )
        return (latest - reference) / reference * 100
    earlier = newest_first[at + spec.lookback].value
    if spec.method == "change":
        return latest - earlier
    if earlier == 0:
        raise ConnectorError(
            f"FRED sent a zero for {spec.series_id}, so a change cannot be worked out."
        )
    return (latest - earlier) / earlier * 100


def _show(spec: FredIndicator, value: Decimal | float, signed: bool = False) -> str:
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    text = f"{number:+,.{spec.decimals}f}" if signed else f"{number:,.{spec.decimals}f}"
    return text + spec.unit


def _note(spec: FredIndicator, value: Decimal, threshold: Threshold, score: int) -> str:
    signed = spec.method != "level"
    shown = _show(spec, value, signed)
    if threshold.direction == "higher_is_worse":
        phrases = {
            2: f"at or above its danger level of {_show(spec, threshold.danger, signed)}",
            1: f"at or above its watch level of {_show(spec, threshold.watch, signed)}",
            0: f"below its watch level of {_show(spec, threshold.watch, signed)}",
        }
    else:
        phrases = {
            2: f"at or below its danger level of {_show(spec, threshold.danger, signed)}",
            1: f"at or below its watch level of {_show(spec, threshold.watch, signed)}",
            0: f"above its watch level of {_show(spec, threshold.watch, signed)}",
        }
    return f"{spec.name} is {shown}, {phrases[score]}."


def reading_from_series(
    spec: FredIndicator, series: FredSeries, threshold: Threshold, group: str
) -> IndicatorReading:
    """Turn the newest figures of ``series`` into a scored reading.

    Raises ``ConnectorError`` (plain words) when the series holds too few figures.
    """
    obs = series.observations
    if len(obs) < spec.needed - 1:
        raise ConnectorError(
            f"FRED sent too little history for {spec.series_id} to work out "
            f"{spec.name[0].lower()}{spec.name[1:]}."
        )
    value = _measure(spec, obs, 0)
    previous = _measure(spec, obs, 1) if len(obs) >= spec.needed else None
    score = score_value(float(value), threshold)
    return IndicatorReading(
        indicator_id=spec.indicator_id,
        group=group,
        value=float(value),
        previous_value=None if previous is None else float(previous),
        as_of=datetime(obs[0].day.year, obs[0].day.month, obs[0].day.day, tzinfo=UTC),
        score=score,
        note=_note(spec, value, threshold, score),
        source_name=SOURCE_NAME,
        source_url=series_page_url(spec.series_id),
    )
