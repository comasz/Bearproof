from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

from bearproof.risk.beta import compute_beta
from bearproof.settings import load_settings

S = load_settings(None).liquidity
START = date(2026, 1, 5)  # a Monday

# A hand-written run of market returns (percent) with ups and downs, repeated to make a year.
PATTERN = [1.0, -0.5, 0.8, -1.2, 0.4, 0.6, -0.3, -0.9, 1.4, -0.2]


def trading_days(count: int) -> list[date]:
    days: list[date] = []
    day = START
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def closes_from(returns: list[D], days: list[date], first: str = "100") -> dict[date, D]:
    out = {days[0]: D(first)}
    for before, day, r in zip(days[:-1], days[1:], returns, strict=True):
        out[day] = out[before] * (1 + r)
    return out


def market_returns(count: int) -> list[D]:
    return [D(str(PATTERN[i % len(PATTERN)])) / 100 for i in range(count)]


def test_market_against_itself_is_one() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    result = compute_beta(market, market, S)
    assert result.beta == D("1.00") and result.returns_used == 120
    assert "about as much as the market" in result.note


def test_twice_the_moves_is_two() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    double = closes_from([2 * r for r in market_returns(120)], days, "50")
    assert compute_beta(double, market, S).beta == D("2.00")


def test_opposite_moves_is_minus_one() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    inverse = closes_from([-r for r in market_returns(120)], days)
    result = compute_beta(inverse, market, S)
    assert result.beta == D("-1.00") and "opposite" in result.note


def test_a_flat_holding_has_beta_zero() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    flat = {day: D("25") for day in days}
    assert compute_beta(flat, market, S).beta == D("0.00")


def test_too_few_shared_days_gives_no_beta() -> None:
    days = trading_days(40)
    market = closes_from(market_returns(39), days)
    result = compute_beta(market, market, S)
    assert result.beta is None and result.returns_used == 39
    assert "needs 60 trading days" in result.note and "39 are available" in result.note


def test_a_market_that_never_moved_gives_no_beta() -> None:
    days = trading_days(80)
    still = {day: D("100") for day in days}
    own = closes_from(market_returns(79), days)
    result = compute_beta(own, still, S)
    assert result.beta is None and "did not move" in result.note


def test_only_shared_days_are_used() -> None:
    # The holding has no close on a day the market did: that day is skipped for both, so the
    # holding's return over the gap is matched with the market's return over the same gap.
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    own = dict(market)
    del own[days[50]]
    result = compute_beta(own, market, S)
    assert result.returns_used == 119 and result.beta is not None
    assert abs(result.beta - D("1")) < D("0.05")


def test_a_return_over_a_long_gap_is_left_out() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    # Drop two weeks of the holding's data: the return across the hole is not a daily return.
    own = {d: c for d, c in market.items() if not days[40] < d < days[52]}
    result = compute_beta(own, market, S)
    # 11 days are missing: 109 shared returns, minus the one that spans the hole.
    assert result.returns_used == 108
    assert result.beta == D("1.00")


def test_only_the_latest_days_are_used() -> None:
    days = trading_days(400)
    returns = market_returns(399)
    market = closes_from(returns, days)
    result = compute_beta(market, market, replace(S, beta_days=100))
    assert result.returns_used == 100


def test_prices_that_are_not_positive_are_ignored() -> None:
    days = trading_days(121)
    market = closes_from(market_returns(120), days)
    own = dict(market)
    own[days[10]] = D("0")
    own[days[11]] = D("-3")
    result = compute_beta(own, market, S)
    assert result.beta is not None and result.returns_used < 120
