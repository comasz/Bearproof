import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from bearproof.connectors.prices import FinnhubClient, StooqClient, stooq_symbol
from bearproof.tickers import Listing
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
ABC = Listing("ABC", "Abc Corp", "NASDAQ")


def client(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def finnhub(transport: FakeTransport, key: str = "dummy-value", sink: list | None = None):
    def record(*args: object) -> None:
        assert sink is not None
        sink.append(args)

    return FinnhubClient(client(transport), key, record if sink is not None else None)


GOOD = json.dumps(
    {"c": 261.74, "d": 2.1, "dp": 0.8, "h": 263, "l": 259, "o": 260, "pc": 259.64, "t": 1796655600}
)


def test_finnhub_quote_parsed_with_header_key() -> None:
    transport = FakeTransport([ok(GOOD)])
    raw: list = []
    quote = finnhub(transport, sink=raw).fetch(ABC, NOW)
    assert quote.price == Decimal("261.74")
    assert quote.previous_close == Decimal("259.64")
    assert quote.as_of == datetime.fromtimestamp(1796655600, UTC)
    assert not quote.end_of_day
    assert quote.source == "Finnhub"
    assert quote.change_percent is not None and round(quote.change_percent, 2) == Decimal("0.81")
    call = transport.calls[0]
    assert call.params == {"symbol": "ABC"}
    assert call.headers == {"X-Finnhub-Token": "dummy-value"}
    assert "dummy-value" not in call.url
    assert raw[0][:3] == ("Finnhub", "quote ABC", 200)
    assert "dummy-value" not in repr(raw)


def test_finnhub_only_supports_us_with_a_key() -> None:
    assert finnhub(FakeTransport()).supports(ABC)
    assert not finnhub(FakeTransport()).supports(Listing("DEF", "Def", "GPW"))
    assert not finnhub(FakeTransport(), key="").supports(ABC)


def test_finnhub_without_key_does_not_call() -> None:
    transport = FakeTransport()
    with pytest.raises(ConnectorError, match="key is not set") as info:
        finnhub(transport, key="").fetch(ABC, NOW)
    assert info.value.systemic
    assert transport.calls == []


def test_finnhub_unknown_symbol_returns_zeros() -> None:
    body = json.dumps({"c": 0, "d": None, "dp": None, "h": 0, "l": 0, "o": 0, "pc": 0, "t": 0})
    with pytest.raises(ConnectorError, match="no price for ABC"):
        finnhub(FakeTransport([ok(body)])).fetch(ABC, NOW)


@pytest.mark.parametrize(
    ("status", "text", "systemic"),
    [
        (401, "did not accept the key", True),
        (403, "plan does not include", False),
        (429, "limiting requests", True),
        (500, "error 500", False),
    ],
)
def test_finnhub_errors_in_plain_words(status: int, text: str, systemic: bool) -> None:
    with pytest.raises(ConnectorError, match=text) as info:
        finnhub(FakeTransport([ok("{}", status)])).fetch(ABC, NOW)
    assert info.value.systemic is systemic


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[1, 2]",
        "{}",
        '{"c": true, "t": 5}',
        '{"c": "abc", "t": 5}',
        '{"c": -3, "t": 5}',
        '{"c": 1e999, "t": 5}',
        '{"c": 5, "t": "soon"}',
        '{"c": 5, "t": 99999999999999999999}',
    ],
)
def test_finnhub_garbage_is_rejected(body: str) -> None:
    with pytest.raises(ConnectorError):
        finnhub(FakeTransport([ok(body)])).fetch(ABC, NOW)


def test_finnhub_network_error_propagates() -> None:
    err = ConnectorError("The data provider could not be reached.", retryable=True)
    with pytest.raises(ConnectorError, match="could not be reached"):
        finnhub(FakeTransport([err])).fetch(ABC, NOW)


STOOQ_CSV = (
    "Date,Open,High,Low,Close,Volume\n"
    "2026-12-03,10,11,9,10.50,1000\n"
    "2026-12-04,10.5,12,10,11.55,2500\n"
    "2026-12-01,9,9,9,9.00,10\n"
)


def stooq(transport: FakeTransport, sink: list | None = None) -> StooqClient:
    def record(*args: object) -> None:
        assert sink is not None
        sink.append(args)

    return StooqClient(client(transport), record if sink is not None else None)


def test_stooq_uses_last_two_bars_whatever_the_order() -> None:
    transport = FakeTransport([ok(STOOQ_CSV)])
    listing = Listing("DEF", "Def SA", "GPW")
    raw: list = []
    quote = stooq(transport, raw).fetch(listing, NOW)
    assert quote.price == Decimal("11.55")
    assert quote.previous_close == Decimal("10.50")
    assert quote.volume == 2500
    assert quote.end_of_day
    assert quote.as_of == datetime(2026, 12, 4, tzinfo=UTC)
    assert quote.change_percent == Decimal("10")
    assert transport.calls[0].params == {
        "s": "def.pl",
        "i": "d",
        "d1": "20251102",
        "d2": "20261207",
    }
    assert raw[0][:3] == ("Stooq", "daily def.pl", 200)


def test_stooq_keeps_the_days_it_sent_as_history_oldest_first() -> None:
    quote = stooq(FakeTransport([ok(STOOQ_CSV)])).fetch(Listing("DEF", "Def SA", "GPW"), NOW)
    assert [b.day.day for b in quote.history] == [1, 3, 4]
    last = quote.history[-1]
    assert (last.high, last.low, last.close, last.volume) == (
        Decimal(12),
        Decimal(10),
        Decimal("11.55"),
        2500,
    )


def test_stooq_history_leaves_out_unusable_days_but_keeps_the_price() -> None:
    body = (
        "Date,Open,High,Low,Close,Volume\n"
        "2026-12-01,1,2,1,1.5,10\n"
        "2026-12-02,1,,1,1.5,10\n"  # no high
        "2026-12-03,1,1,2,1.5,10\n"  # high below low
        "2026-12-04,1,2,1,1.5,n/a\n"  # volume unknown: the day is still usable
    )
    quote = stooq(FakeTransport([ok(body)])).fetch(ABC, NOW)
    assert [(b.day.day, b.volume) for b in quote.history] == [(1, 10), (4, None)]
    assert quote.price == Decimal("1.5")


def test_stooq_single_bar_has_no_change() -> None:
    body = "Date,Open,High,Low,Close,Volume\n2026-12-04,1,1,1,2.5,\n"
    quote = stooq(FakeTransport([ok(body)])).fetch(ABC, NOW)
    assert quote.previous_close is None
    assert quote.volume is None
    assert quote.change_percent is None


def test_stooq_browser_check_is_reported_not_bypassed() -> None:
    page = "<!DOCTYPE html><html><body>This site requires JavaScript to verify</body></html>"
    transport = FakeTransport([ok(page)])
    with pytest.raises(ConnectorError, match="browser check") as info:
        stooq(transport).fetch(ABC, NOW)
    assert info.value.systemic
    assert len(transport.calls) == 1


@pytest.mark.parametrize("body", ["No data", "", "N/D"])
def test_stooq_no_data(body: str) -> None:
    with pytest.raises(ConnectorError, match="no price for ABC"):
        stooq(FakeTransport([ok(body)])).fetch(ABC, NOW)


@pytest.mark.parametrize(
    "body",
    [
        "foo,bar\n1,2\n",
        "Date,Close\nyesterday,5\n",
        "Date,Close\n2026-12-04,abc\n",
        "Date,Close\n2026-12-04,0\n",
        "Date,Close\n2026-12-04,-4\n",
    ],
)
def test_stooq_garbage_is_rejected(body: str) -> None:
    with pytest.raises(ConnectorError):
        stooq(FakeTransport([ok(body)])).fetch(ABC, NOW)


def test_stooq_server_error() -> None:
    with pytest.raises(ConnectorError, match="error 503"):
        stooq(FakeTransport([ok("", 503)])).fetch(ABC, NOW)


def test_stooq_symbols_and_support() -> None:
    assert stooq_symbol(Listing("BRK.B", "x", "NYSE")) == "brk-b.us"
    assert stooq_symbol(Listing("GHI", "x", "GPW")) == "ghi.pl"
    # Toronto, London and Xetra prices come from Alpha Vantage, not from Stooq.
    for exchange in ("TSX", "LSE", "XETRA"):
        assert not stooq(FakeTransport()).supports(Listing("MNO", "x", exchange))


def test_finnhub_gives_the_days_low() -> None:
    quote = finnhub(FakeTransport([ok(GOOD)])).fetch(ABC, NOW)
    assert quote.day_low == Decimal("259")


@pytest.mark.parametrize("low", [None, 0, "", "abc", "-4", True, [1]])
def test_a_missing_or_odd_low_does_not_fail_the_price(low: object) -> None:
    data = json.loads(GOOD)
    data["l"] = low
    quote = finnhub(FakeTransport([ok(json.dumps(data))])).fetch(ABC, NOW)
    assert quote.price == Decimal("261.74")
    assert quote.day_low is None


def test_stooq_gives_the_low_of_the_last_bar() -> None:
    quote = stooq(FakeTransport([ok(STOOQ_CSV)])).fetch(Listing("DEF", "Def SA", "GPW"), NOW)
    assert quote.day_low == Decimal("10")


def test_stooq_row_without_a_low_still_gives_the_price() -> None:
    body = "Date,Open,High,Low,Close,Volume\n2026-12-04,1,1,,2.5,\n"
    quote = stooq(FakeTransport([ok(body)])).fetch(ABC, NOW)
    assert quote.price == Decimal("2.5") and quote.day_low is None
