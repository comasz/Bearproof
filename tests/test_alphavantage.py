import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.alphavantage import AlphaVantageClient, alphavantage_symbol
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from bearproof.connectors.prices import Quote
from bearproof.tickers import Listing
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
KEY = "dummy-alphavantage-value"
ABC = Listing("ABC", "Abc Corp", "LSE")


def http(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def make(transport: FakeTransport, key: str = KEY, sink: list | None = None, **kwargs):
    def record(*args: object) -> None:
        assert sink is not None
        sink.append(args)

    return AlphaVantageClient(http(transport), key, record if sink is not None else None, **kwargs)


def series(*bars: tuple[str, str, str]) -> str:
    """A made-up answer. Each bar is (day, close, volume); the order is as given."""
    return json.dumps(
        {
            "Meta Data": {"2. Symbol": "ABC.LON"},
            "Time Series (Daily)": {
                day: {
                    "1. open": "1.0",
                    "2. high": "9.0",
                    "3. low": "0.5",
                    "4. close": close,
                    "5. volume": volume,
                }
                for day, close, volume in bars
            },
        }
    )


GOOD = series(
    ("2026-12-07", "112.5000", "2500"),
    ("2026-12-04", "100.0000", "1800"),
    ("2026-12-03", "99.0000", "1700"),
)


def test_the_two_newest_bars_give_price_and_change_whatever_the_order() -> None:
    oldest_first = series(
        ("2026-12-03", "99.0000", "1700"),
        ("2026-12-04", "100.0000", "1800"),
        ("2026-12-07", "112.5000", "2500"),
    )
    for body in (GOOD, oldest_first):
        quote = make(FakeTransport([ok(body)])).fetch(ABC, NOW)
        assert quote.price == Decimal("112.5")
        assert quote.previous_close == Decimal("100")
        assert quote.volume == 2500
        assert quote.end_of_day and quote.source == "Alpha Vantage"
        assert quote.as_of == datetime(2026, 12, 7, tzinfo=UTC)
        assert quote.change_percent == Decimal("12.5")


def test_the_request_asks_for_the_compact_daily_series_with_the_exchange_suffix() -> None:
    transport = FakeTransport([ok(GOOD)])
    make(transport).fetch(ABC, NOW)
    call = transport.calls[0]
    assert call.url == "https://www.alphavantage.co/query"
    assert call.params == {
        "function": "TIME_SERIES_DAILY",
        "symbol": "ABC.LON",
        "outputsize": "compact",
        "apikey": KEY,
    }
    assert call.headers == {}


def test_a_single_bar_has_no_change() -> None:
    quote = make(FakeTransport([ok(series(("2026-12-07", "5.5", "")))])).fetch(ABC, NOW)
    assert quote.previous_close is None and quote.volume is None


def test_symbols_for_each_supported_exchange() -> None:
    assert alphavantage_symbol(Listing("abc", "x", "LSE")) == "ABC.LON"
    assert alphavantage_symbol(Listing("DEF", "x", "TSX")) == "DEF.TRT"
    assert alphavantage_symbol(Listing("GHI", "x", "XETRA")) == "GHI.DEX"


def test_support_needs_a_key_and_one_of_the_three_exchanges() -> None:
    client = make(FakeTransport())
    for exchange in ("LSE", "TSX", "XETRA"):
        assert client.supports(Listing("ABC", "x", exchange))
    for exchange in ("NASDAQ", "NYSE", "GPW"):
        assert not client.supports(Listing("ABC", "x", exchange))
    assert not make(FakeTransport(), key="").supports(ABC)


def test_without_a_key_nothing_is_requested() -> None:
    transport = FakeTransport()
    with pytest.raises(ConnectorError, match="key is not set") as info:
        make(transport, key="").fetch(ABC, NOW)
    assert info.value.systemic and transport.calls == []


def test_the_raw_copy_is_kept_without_the_key() -> None:
    raw: list = []
    echoing = GOOD[:-1] + f', "echo": "{KEY}"' + "}"
    make(FakeTransport([ok(echoing)]), sink=raw).fetch(ABC, NOW)
    source, request, status, body, when = raw[0]
    assert (source, request, status, when) == ("Alpha Vantage", "daily ABC.LON", 200, NOW)
    assert KEY not in body and "***" in body and "112.5000" in body


def test_a_listing_that_is_already_current_costs_no_request() -> None:
    saved = Quote("ABC", "LSE", Decimal("7"), None, None, NOW, True, "Alpha Vantage")
    transport = FakeTransport()
    client = make(transport, current=lambda listing, now: saved)
    assert client.fetch(ABC, NOW) is saved
    assert transport.calls == []


def test_a_listing_that_is_not_current_is_requested() -> None:
    transport = FakeTransport([ok(GOOD)])
    make(transport, current=lambda listing, now: None).fetch(ABC, NOW)
    assert len(transport.calls) == 1


def test_an_used_up_allowance_stops_before_any_request() -> None:
    transport = FakeTransport()
    client = make(transport, requests_left=lambda now: 0)
    with pytest.raises(ConnectorError, match="allowance") as info:
        client.fetch(ABC, NOW)
    assert info.value.systemic and transport.calls == []


def test_the_allowance_is_asked_with_the_time_of_the_request() -> None:
    asked: list[datetime] = []

    def left(now: datetime) -> int:
        asked.append(now)
        return 1

    make(FakeTransport([ok(GOOD)]), requests_left=left).fetch(ABC, NOW)
    assert asked == [NOW]


def message(key: str, text: str) -> str:
    return json.dumps({key: text})


@pytest.mark.parametrize(
    "body, words, systemic",
    [
        (
            message(
                "Information",
                "Thank you for using Alpha Vantage! Our standard API rate limit is 25 "
                "requests per day. Please subscribe to any of the premium plans.",
            ),
            "limiting requests",
            True,
        ),
        (
            message("Note", "Thank you! Our standard API call frequency is 5 calls per minute."),
            "limiting requests",
            True,
        ),
        (
            message("Error Message", "the parameter apikey is invalid or missing."),
            "did not accept the key",
            True,
        ),
        (
            message("Information", "This is a premium endpoint."),
            "plan does not include",
            True,
        ),
        (
            message("Error Message", "Invalid API call. Please retry or visit the docs."),
            "no daily prices for ABC",
            False,
        ),
        (message("Information", "Something new we have never seen."), "notice instead", True),
    ],
)
def test_messages_instead_of_prices_are_explained(body: str, words: str, systemic: bool) -> None:
    with pytest.raises(ConnectorError, match=words) as info:
        make(FakeTransport([ok(body)])).fetch(ABC, NOW)
    assert info.value.systemic is systemic
    # Nothing the service said is repeated back, and there is never a web address.
    assert "http" not in info.value.plain and KEY not in info.value.plain


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not json",
        "[1, 2]",
        "{}",
        json.dumps({"Time Series (Daily)": []}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": "x"}}),
        json.dumps({"Time Series (Daily)": {"yesterday": {"4. close": "5"}}}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": {"4. close": 5}}}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": {"4. close": "abc"}}}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": {"4. close": "-4"}}}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": {"4. close": "NaN"}}}),
        json.dumps({"Time Series (Daily)": {"2026-12-07": {"1. open": "5"}}}),
    ],
)
def test_garbage_is_rejected_in_plain_words(body: str) -> None:
    with pytest.raises(ConnectorError):
        make(FakeTransport([ok(body)])).fetch(ABC, NOW)


def test_an_empty_series_and_a_zero_close_mean_no_price() -> None:
    with pytest.raises(ConnectorError, match="no price for ABC"):
        make(FakeTransport([ok(json.dumps({"Time Series (Daily)": {}}))])).fetch(ABC, NOW)
    with pytest.raises(ConnectorError, match="no price for ABC"):
        make(FakeTransport([ok(series(("2026-12-07", "0.0000", "1")))])).fetch(ABC, NOW)


def test_a_server_error_can_be_retried_later() -> None:
    with pytest.raises(ConnectorError, match="error 503") as info:
        make(FakeTransport([ok("", 503)])).fetch(ABC, NOW)
    assert info.value.retryable and not info.value.systemic


def test_a_network_failure_propagates() -> None:
    transport = FakeTransport([ConnectorError("The data provider could not be reached.")])
    with pytest.raises(ConnectorError, match="could not be reached"):
        make(transport).fetch(ABC, NOW)


def test_the_days_low_comes_from_the_newest_bar() -> None:
    quote = make(FakeTransport([ok(GOOD)])).fetch(ABC, NOW)
    assert quote.day_low == Decimal("0.5")


def test_a_bar_without_a_low_still_gives_the_price() -> None:
    data = json.loads(GOOD)
    del data["Time Series (Daily)"]["2026-12-07"]["3. low"]
    quote = make(FakeTransport([ok(json.dumps(data))])).fetch(ABC, NOW)
    assert quote.price == Decimal("112.5000") and quote.day_low is None


def test_the_days_sent_are_kept_as_history_oldest_first() -> None:
    quote = make(FakeTransport([ok(GOOD)])).fetch(ABC, NOW)
    assert [b.day.day for b in quote.history] == [3, 4, 7]
    last = quote.history[-1]
    assert (last.high, last.low, last.close, last.volume) == (
        Decimal("9.0"),
        Decimal("0.5"),
        Decimal("112.5000"),
        2500,
    )


def test_a_day_without_a_low_is_left_out_of_the_history() -> None:
    data = json.loads(GOOD)
    del data["Time Series (Daily)"]["2026-12-04"]["3. low"]
    quote = make(FakeTransport([ok(json.dumps(data))])).fetch(ABC, NOW)
    assert [b.day.day for b in quote.history] == [3, 7]
