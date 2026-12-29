"""The overview built from stored data: nothing is invented, and gaps are explained."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.fx import NbpRate
from bearproof.connectors.prices import Quote
from bearproof.db import connect, migrate
from bearproof.db.bars import BarStore
from bearproof.db.fx import FxStore
from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from bearproof.manual_prices import MANUAL_SOURCE
from bearproof.risk.catalogue import DEFAULT_INDICATORS
from bearproof.risk.history import DailyScore, GroupDay
from bearproof.risk.liquidity import DailyBar
from bearproof.risk.profile import Profile, ProfileError, parse_profile
from bearproof.risk.readings import IndicatorReading, Score
from bearproof.settings import Settings, load_settings
from bearproof.web import overview_view
from bearproof.web.overview_data import build_overview

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # a Monday
TODAY = NOW.date()
D = Decimal


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


@pytest.fixture
def settings() -> Settings:
    base = load_settings(None)
    return replace(base, general=replace(base.general, base_currency="PLN"))


def day(
    when: date,
    total: int | None,
    band: str | None = "Watch",
    groups: tuple[tuple[str, int], ...] = (("volatility", 0),),
    computed: datetime = NOW,
) -> DailyScore:
    made = tuple(GroupDay(g, 10.0, float(p), p, 1.0, 1, 1) for g, p in groups)
    if total is None:
        return DailyScore(when, None, None, None, 3, 10, 40.0, "Too little data.", computed, ())
    # Put whatever the groups do not add up to on one extra group so the day stays consistent.
    rest = total - sum(p for _, p in groups)
    if rest:
        made += (GroupDay("filler", 10.0, float(rest), rest, 1.0, 1, 1),)
    return DailyScore(when, float(total), total, band, 8, 10, 100.0, None, computed, made)


def reading(
    name: str, group: str, score: Score, as_of: datetime = NOW, note: str = "A made-up note."
) -> IndicatorReading:
    return IndicatorReading(
        indicator_id=name,
        group=group,
        value=1.0,
        previous_value=None,
        as_of=as_of,
        score=score,
        note=note,
        source_name="Example source",
        source_url="https://example.com/data",
    )


def quote(
    ticker: str,
    exchange: str,
    price: str,
    previous: str | None = None,
    as_of: datetime = NOW - timedelta(hours=20),
    source: str = "Example",
) -> Quote:
    return Quote(
        ticker,
        exchange,
        D(price),
        None if previous is None else D(previous),
        None,
        as_of,
        True,
        source,
    )


def own(
    conn: sqlite3.Connection, ticker: str, exchange: str, currency: str, qty: str | None
) -> None:
    HoldingsRepository(conn).add(
        Holding(ticker, exchange, currency, None if qty is None else D(qty))
    )


def rates(conn: sqlite3.Connection, **pln: str) -> None:
    published = date(2026, 12, 19)
    FxStore(conn).save_rates(
        [NbpRate(c, published, D(v), "245/A/NBP/2026") for c, v in pln.items()], NOW
    )


# --- the banner -------------------------------------------------------------------------


def test_an_empty_database_gives_a_plain_overview_not_made_up_figures(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    data = build_overview(conn, settings, NOW)
    assert not data.is_sample
    assert data.banner is None and data.holdings == () and data.actions == ()
    assert "No risk score has been worked out yet" in data.no_score_reason
    assert [t.word for t in data.tiles] == [
        "No data",
        "No data",
        "No data",
        "No data",
        "Off",
        "No data",
    ]
    html = overview_view.render_overview(data, NOW, "Europe/Warsaw")
    assert "Sample data." not in html and "No holdings yet." in html


def test_the_banner_comes_from_the_latest_stored_day(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    store = RiskHistoryStore(conn)
    store.save(day(TODAY - timedelta(days=1), 40, "Watch"))
    store.save(day(TODAY, 47, "Elevated", (("credit", 20), ("volatility", 15), ("economy", 5))))
    banner = build_overview(conn, settings, NOW).banner
    assert banner is not None
    assert (banner.score, banner.band, banner.change) == (47, "Elevated", 7)
    assert (banner.indicators_available, banner.indicators_total) == (8, 10)
    assert banner.change_since == TODAY - timedelta(days=1)
    assert banner.as_of == NOW
    assert "credit markets and volatility" in banner.reason


def test_the_comparison_day_is_named_when_days_are_missing(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    store = RiskHistoryStore(conn)
    store.save(day(TODAY - timedelta(days=4), 50, "Elevated"))
    store.save(day(TODAY - timedelta(days=1), None))
    store.save(day(TODAY, 44, "Watch"))
    text = overview_view.render_overview(build_overview(conn, settings, NOW), NOW, "UTC")
    assert "down 6 since Thu 17 Dec" in text


def test_a_first_score_has_nothing_to_compare_with(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    RiskHistoryStore(conn).save(day(TODAY, 30, "Watch"))
    banner = build_overview(conn, settings, NOW).banner
    assert banner is not None and banner.change is None and banner.change_since is None


def test_a_latest_day_without_a_total_shows_its_reason_not_an_old_score(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    store = RiskHistoryStore(conn)
    store.save(day(TODAY - timedelta(days=1), 40, "Watch"))
    store.save(day(TODAY, None))
    data = build_overview(conn, settings, NOW)
    assert data.banner is None
    assert data.no_score_reason == "Too little data. (21 Dec 2026)"


def test_a_score_that_is_not_from_today_is_marked_stale(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    old = NOW - timedelta(days=3)
    RiskHistoryStore(conn).save(day(old.date(), 30, "Watch", computed=old))
    html = overview_view.render_overview(build_overview(conn, settings, NOW), NOW, "UTC")
    assert "(stale)" in html[html.index('id="h-risk"') : html.index('id="h-todo"')]


def test_a_quiet_score_names_no_driver(conn: sqlite3.Connection, settings: Settings) -> None:
    RiskHistoryStore(conn).save(day(TODAY, 0, "Calm"))
    banner = build_overview(conn, settings, NOW).banner
    assert banner is not None and "No group" in banner.reason


def test_a_high_band_adds_an_action(conn: sqlite3.Connection, settings: Settings) -> None:
    store = RiskHistoryStore(conn)
    store.save(day(TODAY, 30, "Watch"))
    assert build_overview(conn, settings, NOW).actions == ()
    store.save(day(TODAY, 50, "Elevated", (("credit", 50),)))
    actions = build_overview(conn, settings, NOW).actions
    assert actions == ("Risk band is Elevated: look over your holdings and your stop plans today.",)


def test_a_high_risk_holding_is_named_when_the_band_is_elevated(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "100")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "50"), NOW)
    prices.save_quote(quote("DEF", "NYSE", "50"), NOW)
    tag(conn, "ABC", "NYSE", "crypto-linked")
    tag(conn, "DEF", "NYSE", "broad index")
    RiskHistoryStore(conn).save(day(TODAY, 50, "Elevated", (("credit", 50),)))
    assert build_overview(conn, settings, NOW).actions == (
        "Risk band is Elevated: check that ABC (High risk) has a stop in place.",
    )


def record_stop(
    conn: sqlite3.Connection, ticker: str, exchange: str, trigger: str, limit: str | None = None
) -> None:
    held = next(
        h
        for h in HoldingsRepository(conn).list_all()
        if (h.ticker, h.exchange) == (ticker, exchange)
    )
    assert held.id is not None
    StopStore(conn).record(held.id, D(trigger), None if limit is None else D(limit), TODAY, NOW)


def test_a_recorded_stop_shows_as_set_with_its_prices(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "10")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "40.55"), NOW)
    prices.save_quote(quote("DEF", "NYSE", "40.55"), NOW)
    record_stop(conn, "ABC", "NYSE", "38.10", "36.00")
    abc, dee = sorted(build_overview(conn, settings, NOW).holdings, key=lambda r: r.ticker)
    assert (abc.stop_is_set, abc.set_trigger, abc.set_limit, abc.set_on) == (
        True,
        D("38.10"),
        D("36.00"),
        TODAY,
    )
    assert (dee.stop_is_set, dee.set_trigger) == (False, None)


def test_a_higher_stop_of_the_owner_is_kept_not_lowered(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(quote("ABC", "NYSE", "40.55"), NOW)
    record_stop(conn, "ABC", "NYSE", "39.90", "38.00")
    row = build_overview(conn, settings, NOW).holdings[0]
    # The new suggestion would be 39.74 (2% below 40.55); the owner's 39.90 is higher.
    assert (row.stop_trigger, row.stop_limit, row.stop_kept) == (D("39.90"), D("38.00"), True)
    # A lower recorded stop is not kept: the higher suggestion is shown as a raise.
    record_stop(conn, "ABC", "NYSE", "30.00")
    row = build_overview(conn, settings, NOW).holdings[0]
    assert (row.stop_trigger, row.stop_kept) == (D("39.74"), False)


def test_a_stop_in_place_is_not_asked_for_again_when_the_band_is_elevated(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "10")
    own(conn, "GHI", "NYSE", "USD", "1000")
    prices = PriceStore(conn)
    for ticker in ("ABC", "DEF", "GHI"):
        prices.save_quote(quote(ticker, "NYSE", "50"), NOW)
    tag(conn, "ABC", "NYSE", "crypto-linked")
    tag(conn, "DEF", "NYSE", "crypto-linked")
    tag(conn, "GHI", "NYSE", "broad index")
    RiskHistoryStore(conn).save(day(TODAY, 50, "Elevated", (("credit", 50),)))
    record_stop(conn, "ABC", "NYSE", "48")
    assert build_overview(conn, settings, NOW).actions == (
        "Risk band is Elevated: check that DEF (High risk) has a stop in place.",
    )
    record_stop(conn, "DEF", "NYSE", "47")
    (action,) = build_overview(conn, settings, NOW).actions
    assert "every High-risk holding has a stop recorded" in action


# --- the signal tiles -------------------------------------------------------------------


def tile(conn: sqlite3.Connection, settings: Settings, name: str):  # type: ignore[no-untyped-def]
    return next(t for t in build_overview(conn, settings, NOW).tiles if t.name == name)


def test_the_worst_reading_speaks_for_its_tile(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    store = ReadingStore(conn)
    store.record(reading("vix_level", "volatility", 1, note="VIX is 22."), NOW)
    store.record(reading("put_call_ratio", "options", 2, note="Puts are in demand."), NOW)
    store.record(reading("hy_spread", "credit", 0, note="Spreads are tight."), NOW)
    vol = tile(conn, settings, "Volatility")
    assert (vol.word, vol.line, vol.as_of) == ("Danger", "Puts are in demand.", NOW)
    assert tile(conn, settings, "Credit").word == "Calm"


def test_a_tie_goes_to_the_newer_reading(conn: sqlite3.Connection, settings: Settings) -> None:
    store = ReadingStore(conn)
    store.record(reading("vix_level", "volatility", 1, NOW - timedelta(hours=5), "Older."), NOW)
    store.record(reading("vix_vs_vix3m", "volatility", 1, NOW, "Newer."), NOW)
    assert tile(conn, settings, "Volatility").line == "Newer."


def test_only_current_readings_count_and_old_ones_are_said_to_be_old(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    old = NOW - timedelta(days=settings.risk.stale_after_days + 1)
    store = ReadingStore(conn)
    store.record(reading("hy_spread", "credit", 2, old), NOW)
    credit = tile(conn, settings, "Credit")
    assert (credit.word, credit.line) == ("No data", "The latest readings are out of date.")
    store.record(reading("hy_spread_change_20d", "credit", 0), NOW)
    assert tile(conn, settings, "Credit").word == "Calm"


def test_a_reading_dated_in_the_future_is_not_used(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    ReadingStore(conn).record(reading("hy_spread", "credit", 2, NOW + timedelta(days=2)), NOW)
    assert tile(conn, settings, "Credit").word == "No data"


def test_a_slow_group_gets_its_own_age_limit(conn: sqlite3.Connection, settings: Settings) -> None:
    limit = settings.risk.stale_after_days_by_group["safe_havens"]
    assert limit > settings.risk.stale_after_days
    # Safe havens have no tile; use the weekly group limit through breadth by overriding it.
    custom = replace(
        settings,
        risk=replace(
            settings.risk,
            stale_after_days_by_group={**settings.risk.stale_after_days_by_group, "breadth": 20},
        ),
    )
    ReadingStore(conn).record(
        reading("pct_above_200d", "breadth", 1, NOW - timedelta(days=15)), NOW
    )
    assert tile(conn, settings, "Market breadth").word == "No data"
    breadth = tile(conn, custom, "Market breadth")
    assert breadth.word == "Watch" and breadth.max_age == timedelta(days=20)


def test_the_congress_tile_is_off_unless_switched_on(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    ReadingStore(conn).record(reading("congress_net_buying", "congress", 2), NOW)
    assert tile(conn, settings, "Congress").word == "Off"
    on = replace(settings, congress=replace(settings.congress, enabled=True))
    data = build_overview(conn, on, NOW)
    assert next(t for t in data.tiles if t.name == "Congress").word == "Danger"
    assert data.congress_enabled


# --- the holdings -----------------------------------------------------------------------


def test_holdings_are_valued_in_the_base_currency_from_stored_prices(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "GPW", "PLN", "100")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "50.00", "48.00"), NOW)
    prices.save_quote(quote("DEF", "GPW", "30.00", source=MANUAL_SOURCE), NOW)
    data = build_overview(conn, settings, NOW)
    abc, dee = data.holdings
    assert (abc.ticker, abc.value) == ("ABC", D("2000.00"))
    assert (dee.ticker, dee.value) == ("DEF", D("3000.00"))
    assert abc.share_percent + dee.share_percent == 100
    assert round(abc.day_change_percent or 0, 2) == D("4.17")
    assert dee.day_change_percent is None
    assert (abc.price, abc.price_currency, abc.entered_by_hand) == (D("50.00"), "USD", False)
    assert dee.entered_by_hand
    assert abc.stop_is_set is False
    assert abc.risk_label == "High"  # 40% of the portfolio, above the 15% size limit
    assert dee.risk_label == "High"
    assert data.rates_as_of == datetime(2026, 12, 19, tzinfo=UTC)
    assert data.unvalued == ()


def tag(conn: sqlite3.Connection, ticker: str, exchange: str, *tags: str) -> None:
    holding = next(
        h
        for h in HoldingsRepository(conn).list_all()
        if (h.ticker, h.exchange) == (ticker, exchange)
    )
    assert holding.id is not None
    ThemeStore(conn).set_tags(holding.id, list(tags), 6)


def test_theme_concentration_is_worked_out_from_the_valued_holdings_and_tags(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "10")
    own(conn, "GHI", "NYSE", "USD", "10")
    prices = PriceStore(conn)
    for ticker, price in (("ABC", "60"), ("DEF", "20"), ("GHI", "20")):
        prices.save_quote(quote(ticker, "NYSE", price), NOW)
    tag(conn, "ABC", "NYSE", "Semiconductors")
    tag(conn, "DEF", "NYSE", "broad index")
    data = build_overview(conn, settings, NOW)
    assert data.concentration is not None
    shares = {s.theme: s.share_percent for s in data.concentration.themes}
    assert shares == {"semiconductors": D("60"), "broad index": D("20")}
    assert data.concentration.untagged == ("GHI",)
    # A theme over the warning level is named in what to do today.
    assert any("Semiconductors makes up 60%" in action for action in data.actions)


def test_no_warning_action_without_a_large_theme(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(quote("ABC", "NYSE", "50"), NOW)
    tag(conn, "ABC", "NYSE", "broad index")  # a broad fund is never a concentration
    data = build_overview(conn, settings, NOW)
    assert data.actions == ()
    assert data.concentration is not None and data.concentration.warnings == ()


def test_each_row_gets_a_risk_label_and_reason_from_tags_and_size(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "10")
    own(conn, "GHI", "NYSE", "USD", "10")
    own(conn, "JKL", "NYSE", "USD", "1")
    prices = PriceStore(conn)
    for ticker in ("ABC", "DEF", "GHI", "JKL"):
        prices.save_quote(quote(ticker, "NYSE", "50"), NOW)
    tag(conn, "ABC", "NYSE", "crypto-linked")
    tag(conn, "DEF", "NYSE", "semiconductors")
    tag(conn, "GHI", "NYSE", "broad index")
    rows = {r.ticker: r for r in build_overview(conn, settings, NOW).holdings}
    assert rows["ABC"].risk_label == "High" and "crypto-linked" in rows["ABC"].risk_reason
    # Over 15% of the portfolio, so also High; the reason names the size.
    assert rows["DEF"].risk_label == "High" and "of your portfolio" in rows["DEF"].risk_reason
    # No history yet, so no beta: a broad fund cannot be confirmed as Lower.
    assert rows["GHI"].risk_label == "Medium" and "not known yet" in rows["GHI"].risk_reason
    assert rows["JKL"].risk_label == "Medium" and "no theme tags" in rows["JKL"].risk_reason.lower()


def test_a_broad_fund_with_a_beta_near_one_is_lower_risk(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "1")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "50"), NOW)
    prices.save_quote(quote("DEF", "NYSE", "50"), NOW)
    tag(conn, "ABC", "NYSE", "broad index")
    # The fund tracks the market exactly (the same returns), so its beta is 1.
    start = date(2026, 9, 1)
    closes = [D(100) + D(i % 7) for i in range(90)]
    market = {start + timedelta(days=i): c * 40 for i, c in enumerate(closes)}
    BarStore(conn).save_closes("SP500", market, "Example", NOW)
    BarStore(conn).save_bars(
        "ABC",
        "NYSE",
        [DailyBar(d, c + 1, c - 1, c, 500_000) for d, c in market.items()],
        "Example",
        NOW,
    )
    rows = {r.ticker: r for r in build_overview(conn, settings, NOW).holdings}
    assert rows["ABC"].risk_label == "Lower"
    assert rows["DEF"].risk_label == "Medium"


def test_tags_decide_the_stop_buffer_on_the_overview_rows(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(quote("ABC", "NYSE", "50"), NOW)
    plain = build_overview(conn, settings, NOW).holdings[0]
    tag(conn, "ABC", "NYSE", "crypto-linked")
    wide = build_overview(conn, settings, NOW).holdings[0]
    assert plain.stop_limit is not None and wide.stop_limit is not None
    assert wide.stop_limit < plain.stop_limit  # 10% below the trigger instead of 7%


def test_london_pence_are_shown_as_pounds(conn: sqlite3.Connection, settings: Settings) -> None:
    rates(conn, GBP="5.00")
    own(conn, "ABC", "LSE", "GBP", "10")
    PriceStore(conn).save_quote(quote("ABC", "LSE", "250.0"), NOW)
    row = build_overview(conn, settings, NOW).holdings[0]
    assert (row.price, row.value) == (D("2.5"), D("125.0"))


def test_a_suggested_stop_is_worked_out_from_the_stored_price_and_low(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(replace(quote("ABC", "NYSE", "40.55"), day_low=D("39.50")), NOW)
    row = build_overview(conn, settings, NOW).holdings[0]
    # No kind is stored for the holding yet, so the 7% buffer applies: 39.30 less 7%.
    assert (row.stop_trigger, row.stop_limit, row.stop_note) == (D("39.30"), D("36.55"), "")
    assert round(row.stop_distance_percent or 0, 1) == D("3.1")
    assert row.stop_is_set is False  # the owner has not recorded one


def test_a_price_that_is_out_of_date_gets_no_stop_and_the_reason(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    old = quote("ABC", "NYSE", "50.00", as_of=NOW - timedelta(days=9))
    PriceStore(conn).save_quote(old, NOW)
    row = build_overview(conn, settings, NOW).holdings[0]
    assert row.stop_trigger is None
    assert "out of date" in row.stop_note
    assert "No suggestion yet" not in overview_view.render_overview(
        build_overview(conn, settings, NOW), NOW, "UTC"
    )


def test_london_stops_are_in_pounds_like_the_price(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, GBP="5.00")
    own(conn, "ABC", "LSE", "GBP", "10")
    PriceStore(conn).save_quote(quote("ABC", "LSE", "250.0"), NOW)
    row = build_overview(conn, settings, NOW).holdings[0]
    assert (row.price, row.stop_trigger) == (D("2.5"), D("2.45"))


def test_thin_trading_comes_from_the_stored_daily_bars(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    own(conn, "DEF", "NYSE", "USD", "10")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "50.00"), NOW)
    prices.save_quote(quote("DEF", "NYSE", "50.00"), NOW)
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(10)]
    BarStore(conn).save_bars(
        "ABC", "NYSE", [DailyBar(d, D(51), D(49), D(50), 1_000) for d in days], "Example", NOW
    )
    BarStore(conn).save_bars(
        "DEF", "NYSE", [DailyBar(d, D(51), D(49), D(50), 900_000) for d in days], "Example", NOW
    )
    thin, busy = build_overview(conn, settings, NOW).holdings
    assert (thin.ticker, thin.thin_trading) == ("ABC", True)
    assert (busy.ticker, busy.thin_trading) == ("DEF", False)
    # A thinly traded holding gets the widest buffer: 10% below the trigger of 49.00.
    assert thin.stop_limit == D("44.10")
    assert busy.stop_limit == D("45.57")


def test_a_holding_with_no_bars_is_not_called_thin(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(quote("ABC", "NYSE", "50.00"), NOW)
    assert build_overview(conn, settings, NOW).holdings[0].thin_trading is False


def test_a_holding_without_a_price_or_a_rate_is_listed_with_the_reason_and_left_out_of_totals(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    own(conn, "ABC", "NYSE", "USD", "10")  # price but no rate
    own(conn, "DEF", "GPW", "PLN", "100")  # no price
    own(conn, "GHI", "GPW", "PLN", "5")  # fine
    own(conn, "JKL", "GPW", "PLN", None)  # watch only
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "50"), NOW)
    prices.save_quote(quote("GHI", "GPW", "10"), NOW)
    data = build_overview(conn, settings, NOW)
    assert [r.ticker for r in data.holdings] == ["GHI"]
    assert data.holdings[0].share_percent == 100
    assert sorted(data.unvalued) == [
        "No recent price for DEF, so it is not valued.",
        "We have no exchange rate for USD to PLN yet.",
    ]
    assert data.rates_as_of is None
    assert "2 holdings are not valued: see the note under your holdings." in data.actions


def test_a_base_currency_missing_from_the_rate_table_values_only_that_currency(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "1")
    own(conn, "DEF", "XETRA", "EUR", "1")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "NYSE", "10"), NOW)
    prices.save_quote(quote("DEF", "XETRA", "10"), NOW)
    eur = replace(settings, general=replace(settings.general, base_currency="eur"))
    data = build_overview(conn, eur, NOW)
    assert data.base_currency == "EUR"
    # The euro holding is in the base currency, so it needs no rate; the dollar one does.
    assert [r.ticker for r in data.holdings] == ["DEF"]
    assert data.unvalued == ("We have no exchange rate for USD to EUR yet.",)


def test_an_old_price_is_flagged_by_the_setting_and_named_in_the_actions(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    own(conn, "ABC", "GPW", "PLN", "1")
    own(conn, "DEF", "GPW", "PLN", "1")
    prices = PriceStore(conn)
    prices.save_quote(quote("ABC", "GPW", "10", as_of=NOW - timedelta(hours=95)), NOW)
    prices.save_quote(quote("DEF", "GPW", "10", as_of=NOW - timedelta(hours=97)), NOW)
    data = build_overview(conn, settings, NOW)
    assert data.actions == ("The price of DEF is out of date. Check it in your broker.",)
    shorter = replace(settings, web=replace(settings.web, price_max_age_hours=24))
    assert "ABC, DEF" in build_overview(conn, shorter, NOW).actions[0]


def test_the_page_built_from_stored_data_is_complete_and_has_no_sample_text(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    rates(conn, USD="4.00")
    own(conn, "ABC", "NYSE", "USD", "10")
    PriceStore(conn).save_quote(quote("ABC", "NYSE", "50", "50"), NOW)
    RiskHistoryStore(conn).save(day(TODAY, 30, "Watch"))
    ReadingStore(conn).record(reading("vix_level", "volatility", 1, note="VIX is 22."), NOW)
    html = overview_view.render_overview(build_overview(conn, settings, NOW), NOW, "Europe/Warsaw")
    text = re.sub(r"<[^>]+>", "", html)
    for expected in ("30", "Watch", "ABC", "2,000", "is 22.", "Exchange rates as of"):
        assert expected in text
    assert "Not rated yet" not in text
    assert "High" in text and "of your portfolio" in text
    assert "(sample)" not in html and "Sample data." not in html


def test_building_the_overview_changes_nothing(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    own(conn, "ABC", "GPW", "PLN", "1")
    PriceStore(conn).save_quote(quote("ABC", "GPW", "10"), NOW)
    before = conn.total_changes
    build_overview(conn, settings, NOW)
    assert conn.total_changes == before


# --- the table of every indicator --------------------------------------------------------


def test_the_table_lists_every_builtin_indicator_and_shows_stored_readings(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    ReadingStore(conn).record(reading("vix_level", "volatility", 1, note="VIX is 22."), NOW)
    table = build_overview(conn, settings, NOW).indicators
    assert table is not None
    rows = {r.label: r for g in table.groups for r in g.rows}
    assert len(rows) == len(DEFAULT_INDICATORS)
    assert (rows["VIX level"].word, rows["VIX level"].note) == ("Watch", "VIX is 22.")
    assert rows["High-yield bond spread"].word == "No data"


def test_the_table_follows_the_owners_profile(conn: sqlite3.Connection, settings: Settings) -> None:
    profile = parse_profile(
        'remove_indicators = ["us_dollar"]\n[indicators.my_gauge]\ngroup = "volatility"\n'
        'label = "My gauge"\n'
    )
    ReadingStore(conn).record(reading("my_gauge", "volatility", 2), NOW)
    table = build_overview(conn, settings, NOW, lambda: profile).indicators
    assert table is not None
    rows = {r.label: r for g in table.groups for r in g.rows}
    assert rows["My gauge"].word == "Danger"
    assert "US dollar" not in rows


def test_a_profile_that_cannot_be_used_is_explained_and_the_rest_of_the_page_still_builds(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    def broken() -> Profile | None:
        raise ProfileError("The profile file 'x.toml' was not found.")

    data = build_overview(conn, settings, NOW, broken)
    assert data.indicators is None
    assert data.indicators_problem == (
        "Your indicator profile could not be used: The profile file 'x.toml' was not found."
    )
    assert "could not be used" in overview_view.render_overview(data, NOW, "Europe/Warsaw")


def test_the_overview_still_only_reads(conn: sqlite3.Connection, settings: Settings) -> None:
    ReadingStore(conn).record(reading("vix_level", "volatility", 1), NOW)
    before = conn.total_changes
    build_overview(conn, settings, NOW)
    assert conn.total_changes == before
