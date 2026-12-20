"""Which risk indicators come from Cboe, and how daily closes become one reading.

Two indicators: the VIX itself, and the VIX compared with the 3-month VIX (VIX3M). The ratio
is the VIX divided by the VIX3M for the same day. Below 1 is the normal state, with calm
near-term fear and more worry priced further out. Above 1 means traders fear the next few days
more than the next three months, which is what happens in a sell-off. The watch and danger
levels are settings (``[risk.thresholds.<id>]``), not constants here.

A ratio needs both indexes for the same day; if the two files differ in their newest day, the
newest day present in both is used and the reading carries that day.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from bearproof.connectors.cboe import SOURCE, SOURCE_PAGE_URL, CboeSeries
from bearproof.connectors.http import ConnectorError
from bearproof.risk.readings import IndicatorReading
from bearproof.risk.scoring import Threshold, score_value

Method = Literal["level", "ratio"]
DECIMALS = 2


@dataclass(frozen=True)
class CboeIndicator:
    indicator_id: str
    # The index the value comes from; for a ratio, the top of the fraction first.
    symbols: tuple[str, ...]
    # Plain name used at the start of the note.
    name: str
    method: Method

    def __post_init__(self) -> None:
        if len(self.symbols) != (1 if self.method == "level" else 2):
            raise ValueError("A level uses one index and a ratio uses two.")

    @property
    def needed(self) -> int:
        """Closes of each index that give a value and also the previous one, with a few
        spare so a day missing from one file does not leave a ratio without a partner."""
        return 2 if self.method == "level" else 10


CBOE_INDICATORS: Mapping[str, CboeIndicator] = {
    i.indicator_id: i
    for i in (
        CboeIndicator("vix_level", ("VIX",), "The VIX", "level"),
        CboeIndicator(
            "vix_vs_vix3m", ("VIX", "VIX3M"), "The VIX compared with the 3-month VIX", "ratio"
        ),
    )
}


def symbols_needed(indicator_ids: Iterable[str]) -> dict[str, int]:
    """Cboe files to fetch for the wanted indicators, with how many closes each needs."""
    needed: dict[str, int] = {}
    for indicator_id in indicator_ids:
        spec = CBOE_INDICATORS.get(indicator_id)
        if spec is not None:
            for symbol in spec.symbols:
                needed[symbol] = max(needed.get(symbol, 0), spec.needed)
    return needed


def _values(spec: CboeIndicator, series: Mapping[str, CboeSeries]) -> list[tuple[date, Decimal]]:
    """The indicator's value for each day it can be worked out, newest first."""
    for symbol in spec.symbols:
        if symbol not in series:
            raise ConnectorError(f"Cboe's {symbol} figures were not fetched.")
    first = {c.day: c.value for c in series[spec.symbols[0]].closes}
    if spec.method == "level":
        return sorted(first.items(), reverse=True)
    second = {c.day: c.value for c in series[spec.symbols[1]].closes}
    return [
        (day, first[day] / second[day])
        for day in sorted(first.keys() & second.keys(), reverse=True)
    ]


def _show(value: Decimal | float) -> str:
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    return f"{number:,.{DECIMALS}f}"


def _note(spec: CboeIndicator, value: Decimal, threshold: Threshold, score: int) -> str:
    if threshold.direction == "higher_is_worse":
        phrases = {
            2: f"at or above its danger level of {_show(threshold.danger)}",
            1: f"at or above its watch level of {_show(threshold.watch)}",
            0: f"below its watch level of {_show(threshold.watch)}",
        }
    else:
        phrases = {
            2: f"at or below its danger level of {_show(threshold.danger)}",
            1: f"at or below its watch level of {_show(threshold.watch)}",
            0: f"above its watch level of {_show(threshold.watch)}",
        }
    return f"{spec.name} is {_show(value)}, {phrases[score]}."


def reading_from_closes(
    spec: CboeIndicator, series: Mapping[str, CboeSeries], threshold: Threshold, group: str
) -> IndicatorReading:
    """Turn the newest closes into a scored reading.

    ``series`` maps each index symbol to its closes. Raises ``ConnectorError`` (plain words)
    when there is nothing to work from.
    """
    values = _values(spec, series)
    if not values:
        shared = " on a day both files share" if spec.method == "ratio" else ""
        raise ConnectorError(
            f"Cboe sent no usable figures{shared}, so {spec.name[0].lower()}{spec.name[1:]} "
            "could not be worked out."
        )
    day, value = values[0]
    previous = values[1][1] if len(values) > 1 else None
    score = score_value(float(value), threshold)
    return IndicatorReading(
        indicator_id=spec.indicator_id,
        group=group,
        value=float(value),
        previous_value=None if previous is None else float(previous),
        as_of=datetime(day.year, day.month, day.day, tzinfo=UTC),
        score=score,
        note=_note(spec, value, threshold, score),
        source_name=SOURCE,
        source_url=SOURCE_PAGE_URL,
    )
