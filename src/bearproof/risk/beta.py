"""Beta of a holding against the S&P 500, from daily closes.

Beta is how much a holding has tended to move for each 1% move of the market: the covariance of
their daily returns divided by the variance of the market's returns.

* Only days that both series have a close for are used, so different holidays on different
  exchanges never line up a return of one with a different day of the other.
* A return that spans a long gap in the data (``beta_max_gap_days``) is left out, because it is
  not a daily return.
* With too few shared days, or a market that did not move at all in the period, no beta is
  given and the reason says so. A missing beta is never replaced by 1.

The closes should be adjusted for splits; an unadjusted split looks like a crash and distorts
the result. This module only reads figures.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from bearproof.settings import LiquiditySettings


@dataclass(frozen=True)
class BetaResult:
    # Beta to two decimals, or ``None`` when it cannot be worked out.
    beta: Decimal | None
    # Daily returns the figure is based on.
    returns_used: int
    # One plain sentence: what the figure means, or why there is none.
    note: str


def _usable(closes: Mapping[date, Decimal]) -> dict[date, Decimal]:
    return {day: close for day, close in closes.items() if close.is_finite() and close > 0}


def _meaning(beta: Decimal) -> str:
    if beta < 0:
        return "It has tended to move the opposite way to the market."
    if beta < Decimal("0.5"):
        return "It has tended to move much less than the market."
    if beta < Decimal("0.95"):
        return "It has tended to move less than the market."
    if beta <= Decimal("1.05"):
        return "It has tended to move about as much as the market."
    return f"It has tended to move about {abs(beta):.1f} times as much as the market."


def compute_beta(
    closes: Mapping[date, Decimal],
    market_closes: Mapping[date, Decimal],
    settings: LiquiditySettings,
) -> BetaResult:
    """Beta of ``closes`` against ``market_closes`` (both keyed by trading day)."""
    own, market = _usable(closes), _usable(market_closes)
    shared = sorted(set(own) & set(market))[-(settings.beta_days + 1) :]
    own_returns: list[Decimal] = []
    market_returns: list[Decimal] = []
    for earlier, later in zip(shared, shared[1:], strict=False):
        if (later - earlier).days > settings.beta_max_gap_days:
            continue
        own_returns.append(own[later] / own[earlier] - 1)
        market_returns.append(market[later] / market[earlier] - 1)
    count = len(own_returns)
    if count < settings.beta_min_returns:
        return BetaResult(
            None,
            count,
            f"Beta needs {settings.beta_min_returns} trading days shared with the S&P 500; "
            f"{count} are available.",
        )
    own_mean = sum(own_returns, Decimal(0)) / count
    market_mean = sum(market_returns, Decimal(0)) / count
    variance = sum(((r - market_mean) ** 2 for r in market_returns), Decimal(0))
    if variance == 0:
        return BetaResult(
            None, count, "The S&P 500 did not move in this period, so beta cannot be worked out."
        )
    covariance = sum(
        (
            (a - own_mean) * (m - market_mean)
            for a, m in zip(own_returns, market_returns, strict=True)
        ),
        Decimal(0),
    )
    beta = (covariance / variance).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return BetaResult(beta, count, f"Beta {beta} over {count} trading days. {_meaning(beta)}")
