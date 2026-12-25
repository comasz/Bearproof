"""Liquidity check for a holding: average volume, the "thin trading" tag and the daily range.

The rules are in the dashboard spec and every number is a setting (``[liquidity]``):

1. Average daily volume over the last ``average_days`` trading days. Below
   ``thin_volume_shares`` the holding is tagged "Thin trading".
2. From ``heavy_volume_shares`` a holding counts as heavily traded, which is what lets the
   stop rules suggest a stop market order.
3. The average daily range is the day's high minus its low, as a percent of the close,
   averaged over the same days.

A figure that cannot be worked out because the data is missing or too short is reported as
unknown, never guessed and never treated as zero. This module only reads figures.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from bearproof.risk.stops import StopKind
from bearproof.settings import LiquiditySettings

THIN_TAG = "Thin trading: check the price in your broker before acting"

_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class DailyBar:
    """One trading day of one listing. ``volume`` is ``None`` when the provider gave none."""

    day: date
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None = None


@dataclass(frozen=True)
class LiquidityCheck:
    # Average shares traded a day, or ``None`` when too few days have a volume.
    average_volume: int | None
    # Days that had a volume and were averaged.
    volume_days: int
    # ``True`` below the thin-trading line, ``False`` at or above it, ``None`` when unknown.
    thin: bool | None
    # True when the average volume reaches the heavy-trading line.
    heavily_traded: bool
    # Average of (high - low) / close over the window, in percent, or ``None`` when unknown.
    average_range_percent: Decimal | None
    range_days: int
    # The tag to show next to the holding, or ``None`` when there is nothing to warn about.
    tag: str | None
    # One plain sentence on what the volume figure means.
    note: str


def _window(bars: Iterable[DailyBar], days: int) -> list[DailyBar]:
    """The last ``days`` trading days, oldest first. A day given twice keeps the later entry."""
    by_day = {bar.day: bar for bar in bars}
    return [by_day[day] for day in sorted(by_day)][-days:]


def _usable_for_range(bar: DailyBar) -> bool:
    return (
        bar.high.is_finite()
        and bar.low.is_finite()
        and bar.close.is_finite()
        and bar.close > 0
        and bar.low > 0
        and bar.high >= bar.low
    )


def average_daily_range_percent(
    bars: Iterable[DailyBar], settings: LiquiditySettings
) -> tuple[Decimal | None, int]:
    """Average daily range in percent of the close, and how many days it is based on.

    A day whose prices do not make sense (a low above the high, or a price at or below zero)
    is left out rather than corrected.
    """
    usable = [bar for bar in _window(bars, settings.average_days) if _usable_for_range(bar)]
    if len(usable) < settings.min_days:
        return None, len(usable)
    total = sum(((bar.high - bar.low) / bar.close * _HUNDRED for bar in usable), Decimal(0))
    return (total / len(usable)).quantize(Decimal("0.01"), ROUND_HALF_UP), len(usable)


def average_daily_volume(
    bars: Iterable[DailyBar], settings: LiquiditySettings
) -> tuple[int | None, int]:
    """Average shares traded a day over the window, and how many days had a volume.

    A day with no volume figure is left out of the average. A day that really traded nothing
    (zero) counts. Below ``min_days`` days with a figure the average is unknown.
    """
    volumes = [
        bar.volume
        for bar in _window(bars, settings.average_days)
        if bar.volume is not None and bar.volume >= 0
    ]
    if len(volumes) < settings.min_days:
        return None, len(volumes)
    average = (Decimal(sum(volumes)) / len(volumes)).quantize(Decimal(1), ROUND_HALF_UP)
    return int(average), len(volumes)


def check_liquidity(bars: Iterable[DailyBar], settings: LiquiditySettings) -> LiquidityCheck:
    """Work out the liquidity check from a listing's recent daily bars (any order)."""
    kept = list(bars)
    average, volume_days = average_daily_volume(kept, settings)
    range_percent, range_days = average_daily_range_percent(kept, settings)
    if average is None:
        return LiquidityCheck(
            average_volume=None,
            volume_days=volume_days,
            thin=None,
            heavily_traded=False,
            average_range_percent=range_percent,
            range_days=range_days,
            tag=None,
            note=(
                f"Trading volume is not known yet: {volume_days} of the "
                f"{settings.min_days} days needed have a figure."
            ),
        )
    thin = average < settings.thin_volume_shares
    return LiquidityCheck(
        average_volume=average,
        volume_days=volume_days,
        thin=thin,
        heavily_traded=average >= settings.heavy_volume_shares,
        average_range_percent=range_percent,
        range_days=range_days,
        tag=THIN_TAG if thin else None,
        note=(
            f"About {average:,} shares a day over the last {volume_days} trading days, "
            f"{'below' if thin else 'above'} the {settings.thin_volume_shares:,} "
            f"line for thin trading."
        ),
    )


def stop_kind_for(kind: StopKind, check: LiquidityCheck) -> StopKind:
    """The stop kind to use: a thinly traded holding always gets the widest limit buffer."""
    return StopKind.SPECULATIVE if check.thin else kind
