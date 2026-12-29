from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.prices import Quote
from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.prices import PriceStore
from bearproof.db.stops import SetStop, StopStore
from bearproof.stops_import import StopEntry, build_stop_entry, import_stops, parse_stops_csv

TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 22, 0, tzinfo=UTC)
D = Decimal


def entry(trigger: str = "39.30", **kwargs: str) -> StopEntry:
    return build_stop_entry(
        kwargs.pop("ticker", "ABC"),
        kwargs.pop("exchange", "NYSE"),
        trigger,
        **kwargs,
        today=TODAY,
    )


def test_a_full_row_becomes_an_entry() -> None:
    e = entry("39.30", limit="37.34", set_date="2026-12-20")
    assert (e.ticker, e.exchange, e.trigger, e.limit, e.set_on) == (
        "ABC",
        "NYSE",
        D("39.30"),
        D("37.34"),
        date(2026, 12, 20),
    )
    assert not e.clear


def test_blank_limit_is_a_stop_market_order_and_blank_date_is_today() -> None:
    e = entry("12")
    assert e.limit is None and e.set_on == TODAY


def test_the_exchange_can_come_from_the_ticker_suffix() -> None:
    e = build_stop_entry("ABC.TO", "", "5", today=TODAY)
    assert e.exchange == "TSX"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"trigger": ""}, "Enter the stop trigger for ABC"),
        ({"trigger": "abc"}, "not a number"),
        ({"trigger": "0"}, "above zero"),
        ({"trigger": "-1"}, "above zero"),
        ({"trigger": "NaN"}, "above zero"),
        ({"trigger": "10", "limit": "x"}, "stop limit for ABC"),
        ({"trigger": "10", "limit": "11"}, "limit is above the trigger"),
        ({"trigger": "10", "set_date": "yesterday"}, "year-month-day"),
        ({"trigger": "10", "set_date": "2026-12-30"}, "in the future"),
        ({"trigger": "10", "set_flag": "maybe"}, "Write yes"),
        ({"trigger": "10", "exchange": ""}, "Pick the exchange"),
    ],
)
def test_bad_rows_are_explained(kwargs: dict[str, str], message: str) -> None:
    args = {"ticker": "ABC", "exchange": "NYSE", "trigger": "", **kwargs}
    with pytest.raises(ValueError, match=message):
        build_stop_entry(
            args.pop("ticker"),
            args.pop("exchange"),
            args.pop("trigger"),
            args.pop("limit", ""),
            args.pop("set_date", ""),
            args.pop("set_flag", ""),
            today=TODAY,
        )


def test_a_no_row_clears_without_prices() -> None:
    e = build_stop_entry("ABC", "NYSE", "", set_flag="No", today=TODAY)
    assert e.clear and e.trigger is None


def test_csv_lists_good_rows_and_explains_the_rest_by_line() -> None:
    text = (
        "Ticker,Exchange,Trigger,Limit,Date,Notes\n"
        "ABC,NYSE,39.30,37.34,2026-12-20,x\n"
        "\n"
        "DEF,NYSE,oops,,,\n"
        "ABC,NYSE,40,,,\n"
        "GHI.TO,,5.5,,,\n"
    )
    preview = parse_stops_csv(text, today=TODAY)
    assert [(e.ticker, e.exchange) for e in preview.entries] == [("ABC", "NYSE"), ("GHI", "TSX")]
    assert [p.line for p in preview.problems] == [4, 5]
    assert "not a number" in preview.problems[0].message
    assert "already on line 2" in preview.problems[1].message


def test_csv_without_the_needed_column_or_content_is_explained() -> None:
    with pytest.raises(ValueError, match="no trigger column"):
        parse_stops_csv("ticker,price\nABC,1\n", today=TODAY)
    with pytest.raises(ValueError, match="empty"):
        parse_stops_csv("", today=TODAY)


@pytest.fixture
def world() -> tuple[HoldingsRepository, StopStore, PriceStore]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return HoldingsRepository(conn), StopStore(conn), PriceStore(conn)


def hold(repo: HoldingsRepository, ticker: str, exchange: str, currency: str) -> int:
    saved = repo.add(Holding(ticker=ticker, exchange=exchange, currency=currency))
    assert saved.id is not None
    return saved.id


def price(prices: PriceStore, ticker: str, exchange: str, value: str) -> None:
    prices.save_quote(
        Quote(ticker, exchange, D(value), None, None, NOW, True, "Example"),
        NOW,
    )


def test_import_records_and_replaces_stops(
    world: tuple[HoldingsRepository, StopStore, PriceStore],
) -> None:
    repo, stops, prices = world
    hid = hold(repo, "ABC", "NYSE", "USD")
    price(prices, "ABC", "NYSE", "40.55")
    first = import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger,limit\nABC,NYSE,39.30,37.34\n", today=TODAY),
        NOW,
    )
    assert len(first.recorded) == 1 and not first.skipped
    assert stops.get(hid) == SetStop(D("39.30"), D("37.34"), TODAY)
    import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger\nABC,NYSE,39.80\n", today=TODAY),
        NOW,
    )
    assert stops.get(hid) == SetStop(D("39.80"), None, TODAY)


def test_import_clears_a_stop_with_a_no_row(
    world: tuple[HoldingsRepository, StopStore, PriceStore],
) -> None:
    repo, stops, prices = world
    hid = hold(repo, "ABC", "NYSE", "USD")
    stops.record(hid, D("10"), None, TODAY, NOW)
    result = import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger,set\nABC,NYSE,,no\n", today=TODAY),
        NOW,
    )
    assert len(result.cleared) == 1
    assert stops.get(hid) is None


def test_a_stop_for_an_unknown_holding_is_skipped_and_explained(
    world: tuple[HoldingsRepository, StopStore, PriceStore],
) -> None:
    repo, stops, prices = world
    result = import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger\nZZZ,NYSE,5\n", today=TODAY),
        NOW,
    )
    assert not result.recorded and stops.all_stops() == {}
    assert "not in your holdings list" in result.skipped[0].message


def test_a_london_trigger_typed_in_pence_is_refused(
    world: tuple[HoldingsRepository, StopStore, PriceStore],
) -> None:
    repo, stops, prices = world
    hid = hold(repo, "DEF", "LSE", "GBP")
    # Stored London prices are in pence; the overview and stops use pounds.
    price(prices, "DEF", "LSE", "1250")
    result = import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger\nDEF,LSE,1200\n", today=TODAY),
        NOW,
    )
    assert stops.get(hid) is None
    assert "pounds" in result.skipped[0].message
    ok = import_stops(
        repo,
        stops,
        prices,
        parse_stops_csv("ticker,exchange,trigger\nDEF,LSE,12.00\n", today=TODAY),
        NOW,
    )
    assert len(ok.recorded) == 1 and stops.get(hid) == SetStop(D("12.00"), None, TODAY)
