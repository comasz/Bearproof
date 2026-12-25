from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

from bearproof.risk.liquidity import (
    THIN_TAG,
    DailyBar,
    average_daily_range_percent,
    average_daily_volume,
    check_liquidity,
    stop_kind_for,
)
from bearproof.risk.stops import StopKind
from bearproof.settings import load_settings

S = load_settings(None).liquidity
START = date(2026, 3, 2)


def bars(volumes: list[int | None], high: str = "10.50", low: str = "9.50") -> list[DailyBar]:
    return [
        DailyBar(START + timedelta(days=i), D(high), D(low), D("10"), volume)
        for i, volume in enumerate(volumes)
    ]


def test_average_volume_uses_only_the_latest_days() -> None:
    # 30 days: the oldest 10 are huge and must fall outside the 20-day window.
    data = bars([9_000_000] * 10 + [100_000] * 20)
    assert average_daily_volume(data, S) == (100_000, 20)


def test_thin_trading_is_below_the_line_and_not_at_it() -> None:
    thin = check_liquidity(bars([49_999] * 20), S)
    assert thin.thin is True and thin.tag == THIN_TAG
    on_line = check_liquidity(bars([50_000] * 20), S)
    assert on_line.thin is False and on_line.tag is None


def test_heavily_traded_starts_at_the_heavy_line() -> None:
    assert check_liquidity(bars([S.heavy_volume_shares] * 20), S).heavily_traded
    assert not check_liquidity(bars([S.heavy_volume_shares - 1] * 20), S).heavily_traded


def test_days_without_a_volume_are_left_out_but_zero_days_count() -> None:
    assert average_daily_volume(bars([None, None, 100, 100, 100, 100, 100]), S) == (100, 5)
    # A day that traded nothing is real and pulls the average down.
    assert average_daily_volume(bars([0, 100, 100, 100, 100]), S) == (80, 5)


def test_too_few_days_gives_unknown_not_thin() -> None:
    check = check_liquidity(bars([10, 10, 10, 10]), S)
    assert check.average_volume is None and check.thin is None and check.tag is None
    assert not check.heavily_traded
    assert "4 of the 5 days" in check.note


def test_no_bars_at_all_is_unknown() -> None:
    check = check_liquidity([], S)
    assert check.thin is None and check.average_range_percent is None


def test_bars_may_arrive_in_any_order_and_a_repeated_day_keeps_the_later_entry() -> None:
    data = bars([100] * 6)
    shuffled = list(reversed(data)) + [replace(data[0], volume=999_999_999)]
    # The repeated day replaces the first one: (5 * 100 + 999_999_999) / 6, rounded.
    assert average_daily_volume(shuffled, S) == (166_666_750, 6)
    assert average_daily_volume(list(reversed(data)), S) == (100, 6)


def test_negative_volume_is_ignored() -> None:
    assert average_daily_volume(bars([-5, 100, 100, 100, 100, 100]), S) == (100, 5)


def test_average_range_is_percent_of_the_close() -> None:
    # High 10.50, low 9.50, close 10: a range of 1.00 is 10% of the close.
    assert average_daily_range_percent(bars([1] * 20), S) == (D("10.00"), 20)


def test_range_skips_days_whose_prices_make_no_sense() -> None:
    data = bars([1] * 8)
    broken = [
        replace(data[0], high=D("9"), low=D("9.50")),  # low above high
        replace(data[1], low=D("0")),  # price of zero
        replace(data[2], close=D("-1")),
        *data[3:],
    ]
    # The three bad days are left out; the other five still give the average.
    assert average_daily_range_percent(broken, S) == (D("10.00"), 5)
    # With one more bad day only four are left, below the five needed.
    assert average_daily_range_percent([*broken[:7], replace(data[7], low=D("0"))], S) == (None, 4)


def test_range_is_unknown_with_too_few_days() -> None:
    assert average_daily_range_percent(bars([1] * 4), S) == (None, 4)


def test_settings_change_the_line() -> None:
    strict = replace(S, thin_volume_shares=200_000)
    assert check_liquidity(bars([100_000] * 20), strict).thin is True
    assert check_liquidity(bars([100_000] * 20), S).thin is False


def test_a_thin_holding_gets_the_widest_limit_buffer() -> None:
    thin = check_liquidity(bars([1_000] * 20), S)
    liquid = check_liquidity(bars([5_000_000] * 20), S)
    unknown = check_liquidity([], S)
    assert stop_kind_for(StopKind.BROAD, thin) is StopKind.SPECULATIVE
    assert stop_kind_for(StopKind.BROAD, liquid) is StopKind.BROAD
    assert stop_kind_for(StopKind.SECTOR, unknown) is StopKind.SECTOR
