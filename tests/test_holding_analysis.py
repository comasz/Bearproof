"""The holding analysis joins liquidity, beta and the stop rules on made-up figures."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest

from bearproof.connectors.fred_service import MARKET_CLOSE_SERIES
from bearproof.connectors.prices import Quote
from bearproof.db import connect, migrate
from bearproof.db.bars import BarStore
from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.themes import ThemeStore
from bearproof.risk.holding_analysis import (
    BETA_MARKET_SERIES,
    HoldingAnalysis,
    analyse_holding,
    build_holding_analysis,
)
from bearproof.risk.liquidity import THIN_TAG, DailyBar
from bearproof.risk.stops import ExistingStop, StopKind
from bearproof.settings import Settings, load_settings

NOW = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)  # a Monday evening
SETTINGS: Settings = load_settings(None)
START = date(2026, 1, 5)  # a Monday
PATTERN = [1.0, -0.5, 0.8, -1.2, 0.4, 0.6, -0.3, -0.9, 1.4, -0.2]


def trading_days(count: int) -> list[date]:
    days: list[date] = []
    day = START
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def market(count: int = 70) -> dict[date, D]:
    days = trading_days(count)
    closes = {days[0]: D(100)}
    for before, day, i in zip(days, days[1:], range(count), strict=False):
        closes[day] = closes[before] * (1 + D(str(PATTERN[i % len(PATTERN)])) / 100)
    return closes


def bars(volume: int | None = 1_000_000, count: int = 70) -> list[DailyBar]:
    """Bars that follow the made-up market exactly, so beta is 1."""
    return [
        DailyBar(day, close * D("1.01"), close * D("0.99"), close, volume)
        for day, close in market(count).items()
    ]


def quote(
    price: str = "40.55",
    low: str | None = "39.50",
    *,
    exchange: str = "NYSE",
    as_of: datetime = NOW - timedelta(hours=22),
    end_of_day: bool = True,
) -> Quote:
    return Quote(
        "ABC",
        exchange,
        D(price),
        None,
        None,
        as_of,
        end_of_day,
        "Example",
        None if low is None else D(low),
    )


def analyse(
    q: Quote | None = None,
    data: list[DailyBar] | None = None,
    kind: StopKind | None = StopKind.BROAD,
    existing: ExistingStop | None = None,
    exchange: str = "NYSE",
) -> HoldingAnalysis:
    return analyse_holding(
        "ABC",
        exchange,
        quote(exchange=exchange) if q is None else q,
        bars() if data is None else data,
        market(),
        SETTINGS,
        NOW,
        kind=kind,
        existing=existing,
    )


def test_the_known_example_gives_the_documented_stop() -> None:
    result = analyse()
    assert result.stop is not None
    assert (result.stop.trigger, result.stop.limit) == (D("39.30"), D("37.34"))
    assert result.stop_problem == ""
    assert result.stop_kind is StopKind.BROAD
    assert not result.kind_assumed
    assert result.notes == ()


def test_liquidity_and_beta_come_from_the_given_history() -> None:
    result = analyse()
    assert result.liquidity.average_volume == 1_000_000
    assert result.liquidity.thin is False
    assert result.beta.beta == D("1.00")
    assert result.bars_through == trading_days(70)[-1]
    assert result.price == D("40.55")


def test_an_unknown_kind_uses_the_middle_buffer_and_says_so() -> None:
    result = analyse(kind=None)
    assert result.stop is not None
    assert result.stop.limit == D("36.55")  # 7% below the trigger of 39.30
    assert result.kind_assumed
    assert result.stop_kind is StopKind.SECTOR
    assert "no theme tags" in result.notes[0]


def test_thin_trading_is_tagged_and_gets_the_widest_buffer() -> None:
    result = analyse(data=bars(volume=10_000), kind=StopKind.BROAD)
    assert result.liquidity.thin is True
    assert result.liquidity.tag == THIN_TAG
    assert result.stop_kind is StopKind.SPECULATIVE
    assert result.stop is not None
    assert result.stop.limit == D("35.37")  # 10% below 39.30


def test_heavy_trading_gets_a_stop_market_order() -> None:
    result = analyse(data=bars(volume=50_000_000))
    assert result.liquidity.heavily_traded
    assert result.stop is not None
    assert result.stop.limit is None
    assert result.stop.is_market_order


def test_no_history_leaves_liquidity_and_beta_unknown_but_still_suggests_a_stop() -> None:
    result = analyse(data=[])
    assert result.liquidity.thin is None
    assert result.liquidity.tag is None
    assert result.beta.beta is None
    assert result.bars_through is None
    assert result.stop is not None
    assert result.stop.trigger == D("39.30")


def test_a_missing_price_gives_no_stop_and_the_reason() -> None:
    result = analyse_holding("ABC", "NYSE", None, bars(), market(), SETTINGS, NOW)
    assert result.stop is None
    assert result.price is None and result.price_as_of is None
    assert "No recent price" in result.stop_problem
    assert result.liquidity.average_volume == 1_000_000  # the history is still used


def test_an_out_of_date_price_gives_no_stop() -> None:
    old = quote(as_of=NOW - timedelta(days=10))
    result = analyse(old)
    assert result.stop is None
    assert "out of date" in result.stop_problem
    assert "11 Dec 2026" in result.stop_problem
    assert result.price == D("40.55")


def test_a_price_dated_in_the_future_gives_no_stop() -> None:
    result = analyse(quote(as_of=NOW + timedelta(days=2)))
    assert result.stop is None
    assert "future" in result.stop_problem


def test_a_price_a_few_minutes_ahead_is_clock_skew_not_an_error() -> None:
    result = analyse(quote(as_of=NOW + timedelta(minutes=5)))
    assert result.stop is not None


def test_an_intraday_low_is_not_used_and_the_note_says_why() -> None:
    result = analyse(quote(price="40.55", low="30.00", end_of_day=False))
    assert result.stop is not None
    assert result.stop.trigger == D("39.74")  # 2% below 40.55; the intraday 30.00 is ignored
    assert not result.stop.used_low
    assert any("can still fall" in note for note in result.notes)


def test_an_intraday_price_without_a_low_has_no_extra_note() -> None:
    result = analyse(quote(low=None, end_of_day=False))
    assert result.notes == ()


def test_a_low_above_the_close_is_refused_with_the_stop_rules_words() -> None:
    result = analyse(quote(price="40.55", low="41.00"))
    assert result.stop is None
    assert result.stop_problem.startswith("No stop is suggested: Today's low is above")


def test_a_price_that_is_not_positive_gives_no_stop() -> None:
    result = analyse(quote(price="0", low=None))
    assert result.stop is None
    assert "above zero" in result.stop_problem


def test_london_pence_are_turned_into_pounds_before_the_stop_is_worked_out() -> None:
    result = analyse(quote("4055", "3950", exchange="LSE"), exchange="LSE")
    assert result.price == D("40.55")
    assert result.stop is not None
    assert (result.stop.trigger, result.stop.limit) == (D("39.30"), D("37.34"))


def test_a_higher_existing_stop_is_kept() -> None:
    result = analyse(existing=ExistingStop(D("40.00"), D("38.00")))
    assert result.stop is not None
    assert result.stop.kept_existing
    assert (result.stop.trigger, result.stop.limit) == (D("40.00"), D("38.00"))


def test_too_few_days_do_not_make_a_beta_or_a_thin_tag() -> None:
    result = analyse(data=bars(volume=10, count=3))
    assert result.beta.beta is None
    assert result.liquidity.thin is None


def test_the_inputs_are_not_changed() -> None:
    history = bars()
    market_closes = market()
    before = (list(history), dict(market_closes))
    analyse_holding("ABC", "NYSE", quote(), history, market_closes, SETTINGS, NOW)
    assert (history, market_closes) == before


# --- reading what is stored -------------------------------------------------------------


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


def store_everything(conn: sqlite3.Connection, volume: int = 1_000_000) -> Holding:
    holding = Holding("ABC", "NYSE", "USD", D(10))
    BarStore(conn).save_bars("ABC", "NYSE", bars(volume), "Example", NOW)
    BarStore(conn).save_closes(BETA_MARKET_SERIES, market(), "Example", NOW)
    PriceStore(conn).save_quote(quote(), NOW)
    return holding


def test_the_stored_history_price_and_index_are_read(conn: sqlite3.Connection) -> None:
    holding = store_everything(conn)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW, kind=StopKind.BROAD)
    assert result.liquidity.average_volume == 1_000_000
    assert result.beta.beta == D("1.00")
    assert result.stop is not None
    assert (result.stop.trigger, result.stop.limit) == (D("39.30"), D("37.34"))


def test_a_database_with_nothing_stored_explains_each_gap(conn: sqlite3.Connection) -> None:
    result = build_holding_analysis(conn, SETTINGS, Holding("ABC", "NYSE", "USD", D(1)), NOW)
    assert result.stop is None
    assert "No recent price" in result.stop_problem
    assert result.liquidity.thin is None
    assert result.beta.beta is None
    assert result.bars_through is None


def test_only_the_listing_asked_for_is_read(conn: sqlite3.Connection) -> None:
    store_everything(conn)
    other = Holding("DEF", "NYSE", "USD", D(1))
    result = build_holding_analysis(conn, SETTINGS, other, NOW)
    assert result.liquidity.average_volume is None
    assert result.stop is None


def test_more_stored_days_than_needed_use_only_the_newest(conn: sqlite3.Connection) -> None:
    holding = store_everything(conn)
    settings = replace(SETTINGS, liquidity=replace(SETTINGS.liquidity, average_days=5, min_days=5))
    # Five newer days with a different volume replace the old average completely.
    newest = trading_days(70)[-1]
    extra = [DailyBar(newest + timedelta(days=i), D(11), D(9), D(10), 200) for i in range(1, 6)]
    BarStore(conn).save_bars("ABC", "NYSE", extra, "Example", NOW)
    result = build_holding_analysis(conn, settings, holding, NOW)
    assert result.liquidity.average_volume == 200
    assert result.liquidity.thin is True


def test_building_the_analysis_changes_nothing(conn: sqlite3.Connection) -> None:
    holding = store_everything(conn)
    tables = ("daily_bars", "market_closes", "latest_prices", "raw_responses")
    before = [conn.execute(f"SELECT * FROM {t}").fetchall() for t in tables]
    changes = conn.total_changes
    build_holding_analysis(conn, SETTINGS, holding, NOW)
    assert conn.total_changes == changes
    assert [conn.execute(f"SELECT * FROM {t}").fetchall() for t in tables] == before


def test_the_beta_series_is_one_the_fred_refresh_keeps() -> None:
    assert BETA_MARKET_SERIES in MARKET_CLOSE_SERIES


# --- the kind of holding from its theme tags ---------------------------------------------


def saved_holding(conn: sqlite3.Connection) -> Holding:
    saved = HoldingsRepository(conn).add(store_everything(conn))
    return saved


def test_a_broad_index_tag_gives_the_narrow_buffer(conn: sqlite3.Connection) -> None:
    holding = saved_holding(conn)
    assert holding.id is not None
    ThemeStore(conn).set_tags(holding.id, ["Broad Index"], 6)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW)
    assert result.stop_kind is StopKind.BROAD
    assert result.kind_assumed is False
    assert result.stop is not None
    assert (result.stop.trigger, result.stop.limit) == (D("39.30"), D("37.34"))  # 5% buffer


def test_a_crypto_linked_tag_gives_the_widest_buffer(conn: sqlite3.Connection) -> None:
    holding = saved_holding(conn)
    assert holding.id is not None
    ThemeStore(conn).set_tags(holding.id, ["crypto-linked"], 6)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW)
    assert result.stop_kind is StopKind.SPECULATIVE
    assert result.stop is not None and result.stop.limit == D("35.37")  # 10% buffer


def test_any_other_tag_is_a_sector_holding_and_not_assumed(conn: sqlite3.Connection) -> None:
    holding = saved_holding(conn)
    assert holding.id is not None
    ThemeStore(conn).set_tags(holding.id, ["semiconductors"], 6)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW)
    assert result.stop_kind is StopKind.SECTOR
    assert result.kind_assumed is False
    assert result.notes == ()


def test_no_tags_still_assumes_the_middle_buffer_and_says_so(conn: sqlite3.Connection) -> None:
    holding = saved_holding(conn)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW)
    assert result.stop_kind is StopKind.SECTOR
    assert result.kind_assumed is True
    assert "no theme tags" in result.notes[0]


def test_an_explicit_kind_beats_the_tags(conn: sqlite3.Connection) -> None:
    holding = saved_holding(conn)
    assert holding.id is not None
    ThemeStore(conn).set_tags(holding.id, ["crypto-linked"], 6)
    result = build_holding_analysis(conn, SETTINGS, holding, NOW, kind=StopKind.BROAD)
    assert result.stop_kind is StopKind.BROAD


def test_a_thin_holding_stays_speculative_whatever_its_tags(conn: sqlite3.Connection) -> None:
    saved = HoldingsRepository(conn).add(store_everything(conn, volume=1000))
    assert saved.id is not None
    ThemeStore(conn).set_tags(saved.id, ["broad index"], 6)
    assert build_holding_analysis(conn, SETTINGS, saved, NOW).stop_kind is StopKind.SPECULATIVE
