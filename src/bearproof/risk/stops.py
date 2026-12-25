"""Suggested stops: a trigger price, a limit price below it, and a plain-language summary.

The rules are in the dashboard spec and every number is a setting (``[stops]``):

1. The trigger is the lower of two prices, 2% below the last close or 0.5% below today's low,
   which keeps it out of the normal daily swing.
2. The limit sits a buffer below the trigger, by kind of holding.
3. The most heavily traded large companies get a stop market order instead (no limit).
4. An existing stop is never moved lower. Stops only go up as the price rises, unless the
   owner changes them by hand.

This module only works out a suggestion. It never places or changes an order.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from enum import Enum

from bearproof.settings import StopSettings

ENTRY_NOTE = (
    "Enter during market hours, at least 15 minutes after the open. Before the open or after "
    "the close the broker's bid is unreliable and the order may be rejected."
)

_HUNDRED = Decimal(100)


class StopError(ValueError):
    """Raised with a plain-language message when a stop cannot be suggested."""


class StopKind(Enum):
    """How wide a gap the limit needs, which depends on what is held."""

    # Broad index and country funds.
    BROAD = "broad"
    # Sector funds and large single stocks.
    SECTOR = "sector"
    # Crypto-linked and thinly traded names.
    SPECULATIVE = "speculative"


@dataclass(frozen=True)
class ExistingStop:
    """A stop the owner has already set at the broker."""

    trigger: Decimal
    limit: Decimal | None = None


@dataclass(frozen=True)
class StopSuggestion:
    trigger: Decimal
    # ``None`` for a stop market order, which has no limit.
    limit: Decimal | None
    # Percent the trigger is below the last close; zero or negative when it is not below.
    percent_below_close: Decimal
    decimals: int
    # True when the existing stop is higher than the new suggestion and so stays as it is.
    kept_existing: bool
    # True when today's low was used; False when it was not known.
    used_low: bool
    notes: tuple[str, ...]

    @property
    def is_market_order(self) -> bool:
        return self.limit is None

    def _price(self, value: Decimal) -> str:
        return f"{value:.{self.decimals}f}"

    def summary(self) -> str:
        """The one line shown to the owner, for example ``Trigger 39.30, Limit 37.34, ...``."""
        if self.percent_below_close > 0:
            where = f"{self.percent_below_close.quantize(Decimal('0.1'), ROUND_HALF_UP)}% below"
        else:
            where = "at or above"
        second = (
            "stop market order (no limit)"
            if self.limit is None
            else f"Limit {self._price(self.limit)}"
        )
        return f"Trigger {self._price(self.trigger)}, {second}, {where} today's close"


def _round(value: Decimal, decimals: int, mode: str = ROUND_HALF_UP) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-decimals), mode)


def _decimals_for(price: Decimal, settings: StopSettings) -> int:
    if price < Decimal(str(settings.small_price_below)):
        return settings.small_price_decimals
    return settings.price_decimals


def _positive(name: str, value: Decimal) -> None:
    if not value.is_finite() or value <= 0:
        raise StopError(f"The {name} must be a number above zero to suggest a stop.")


def _limit_below(
    trigger: Decimal, kind: StopKind, settings: StopSettings, decimals: int
) -> Decimal:
    percent = {
        StopKind.BROAD: settings.limit_buffer_broad_percent,
        StopKind.SECTOR: settings.limit_buffer_sector_percent,
        StopKind.SPECULATIVE: settings.limit_buffer_speculative_percent,
    }[kind]
    exact = trigger * (1 - Decimal(str(percent)) / _HUNDRED)
    limit = _round(exact, decimals)
    if limit >= trigger:
        limit = _round(exact, decimals, ROUND_FLOOR)
    if limit <= 0:
        raise StopError("The price is too small to suggest a limit at the usual rounding.")
    return limit


def _places(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def suggest_stop(
    last_close: Decimal,
    day_low: Decimal | None,
    kind: StopKind,
    settings: StopSettings,
    *,
    stop_market: bool = False,
    existing: ExistingStop | None = None,
) -> StopSuggestion:
    """Work out the suggested stop for one holding after the close.

    ``day_low`` may be ``None`` when it is not known; the 2% rule alone is then used and the
    suggestion says so. With ``stop_market`` there is no limit. An ``existing`` stop that is
    higher than the new suggestion is kept, because stops are never moved down.
    """
    _positive("last close", last_close)
    if day_low is not None:
        _positive("day's low", day_low)
        if day_low > last_close:
            raise StopError(
                "Today's low is above the last close, so one of the two prices is wrong. "
                "Check the price data before using a stop suggestion."
            )
    if existing is not None:
        _positive("existing stop", existing.trigger)

    decimals = _decimals_for(last_close, settings)
    by_close = last_close * (1 - Decimal(str(settings.below_close_percent)) / _HUNDRED)
    candidate = by_close
    if day_low is not None:
        by_low = day_low * (1 - Decimal(str(settings.below_low_percent)) / _HUNDRED)
        candidate = min(by_close, by_low)

    trigger = _round(candidate, decimals)
    if trigger >= last_close:
        # A very small price can round up to the close; the trigger must stay below it.
        trigger = _round(candidate, decimals, ROUND_FLOOR)
    if trigger <= 0:
        raise StopError("The price is too small to suggest a stop at the usual rounding.")

    notes: list[str] = []
    if day_low is None:
        notes.append("Today's low is not known, so only the rule based on the last close was used.")

    limit: Decimal | None = None
    if not stop_market:
        limit = _limit_below(trigger, kind, settings, decimals)

    kept = False
    if existing is not None and existing.trigger > trigger:
        kept = True
        trigger = existing.trigger
        limit = None if stop_market else existing.limit
        if limit is None and not stop_market:
            notes.append("Your existing stop has no limit price set.")
        notes.append(
            "Your existing stop is already higher than the new suggestion. Keep it: a stop "
            "is never moved down."
        )
        decimals = max(decimals, _places(existing.trigger))
        if existing.limit is not None:
            decimals = max(decimals, _places(existing.limit))

    notes.append(ENTRY_NOTE)
    below = (last_close - trigger) / last_close * _HUNDRED
    return StopSuggestion(
        trigger=trigger,
        limit=limit,
        percent_below_close=below,
        decimals=decimals,
        kept_existing=kept,
        used_low=day_low is not None,
        notes=tuple(notes),
    )
