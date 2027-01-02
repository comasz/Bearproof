from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from bearproof.connectors.http import ConnectorError
from bearproof.connectors.price_service import PriceService
from bearproof.connectors.prices import Quote
from bearproof.db import connect, migrate
from bearproof.db.bars import BarStore
from bearproof.db.prices import PriceStore
from bearproof.risk.liquidity import DailyBar
from bearproof.tickers import Listing

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
ABC = Listing("ABC", "Abc Corp", "NASDAQ")
DEF = Listing("DEF", "Def SA", "GPW")
GHI = Listing("GHI", "Ghi Inc", "TSX")


def quote(listing: Listing, price: str, source: str, eod: bool = False) -> Quote:
    return Quote(
        listing.ticker,
        listing.exchange,
        Decimal(price),
        Decimal("10"),
        None,
        datetime(2026, 12, 4, tzinfo=UTC) if eod else NOW,
        eod,
        source,
    )


class FakeProvider:
    def __init__(self, name: str, exchanges: set[str], outcomes: dict[str, object]) -> None:
        self.name = name
        self._exchanges = exchanges
        self._outcomes = outcomes
        self.calls: list[str] = []

    def supports(self, listing: Listing) -> bool:
        return listing.exchange in self._exchanges

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        self.calls.append(listing.ticker)
        outcome = self._outcomes[listing.ticker]
        if isinstance(outcome, ConnectorError):
            raise outcome
        assert isinstance(outcome, Quote)
        return outcome


def make(*providers: FakeProvider) -> tuple[PriceService, PriceStore]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = PriceStore(conn)
    return PriceService(list(providers), store, "Europe/Warsaw", lambda: NOW), store


def test_fresh_quote_is_returned_and_saved() -> None:
    primary = FakeProvider("Finnhub", {"NASDAQ"}, {"ABC": quote(ABC, "12.5", "Finnhub")})
    service, store = make(primary)
    report = service.refresh([ABC])
    result = report.results[0]
    assert result.quote is not None and result.quote.price == Decimal("12.5")
    assert not result.stale and result.problem is None
    saved = store.latest("ABC", "NASDAQ")
    assert saved == result.quote


def test_falls_back_to_next_provider() -> None:
    down = FakeProvider("Finnhub", {"NASDAQ"}, {"ABC": ConnectorError("Finnhub is down.")})
    backup = FakeProvider("Stooq", {"NASDAQ"}, {"ABC": quote(ABC, "11", "Stooq", eod=True)})
    service, _ = make(down, backup)
    result = service.refresh([ABC]).results[0]
    assert result.quote is not None and result.quote.source == "Stooq"
    assert not result.stale


def test_failure_keeps_last_good_value_marked_stale() -> None:
    good = FakeProvider("Finnhub", {"NASDAQ"}, {"ABC": quote(ABC, "12.5", "Finnhub")})
    service, store = make(good)
    service.refresh([ABC])
    bad = FakeProvider("Finnhub", {"NASDAQ"}, {"ABC": ConnectorError("Finnhub is down.")})
    service = PriceService([bad], store, "Europe/Warsaw", lambda: NOW)
    result = service.refresh([ABC]).results[0]
    assert result.stale
    assert result.quote is not None and result.quote.price == Decimal("12.5")
    assert result.problem is not None
    text = result.problem.text()
    assert "Finnhub is down." in text
    assert "last good price, as of 16:00" in text


def test_end_of_day_fallback_names_the_close_date() -> None:
    first = FakeProvider("Stooq", {"GPW"}, {"DEF": quote(DEF, "7", "Stooq", eod=True)})
    service, store = make(first)
    service.refresh([DEF])
    bad = FakeProvider("Stooq", {"GPW"}, {"DEF": ConnectorError("Stooq is down.")})
    result = PriceService([bad], store, "Europe/Warsaw", lambda: NOW).refresh([DEF]).results[0]
    assert result.problem is not None
    assert "the close of 4 Dec" in result.problem.text()


def test_failure_with_nothing_saved_leaves_holding_out() -> None:
    bad = FakeProvider("Stooq", {"GPW"}, {"DEF": ConnectorError("Stooq is down.")})
    service, _ = make(bad)
    result = service.refresh([DEF]).results[0]
    assert result.quote is None and not result.stale
    assert result.problem is not None
    assert "left out of the portfolio value" in result.problem.text()


def test_systemic_failure_skips_provider_for_rest_of_run() -> None:
    blocked = ConnectorError("Stooq is asking for a browser check.", systemic=True)
    stooq = FakeProvider("Stooq", {"GPW"}, {"DEF": blocked, "JKL": blocked})
    service, _ = make(stooq)
    jkl = Listing("JKL", "Jkl SA", "GPW")
    report = service.refresh([DEF, jkl])
    assert stooq.calls == ["DEF"]
    assert report.provider_problems == {"Stooq": "Stooq is asking for a browser check."}
    assert all(r.quote is None and r.problem is not None for r in report.results)
    assert "browser check" in report.results[1].problem.text()  # type: ignore[union-attr]


def test_exchange_without_provider_is_explained() -> None:
    service, _ = make(FakeProvider("Stooq", {"GPW"}, {}))
    result = service.refresh([GHI]).results[0]
    assert result.problem is not None
    assert "no free price source for GHI on TSX" in result.problem.text()


def test_quotes_lookup_by_ticker_and_exchange() -> None:
    p = FakeProvider("Finnhub", {"NASDAQ"}, {"ABC": quote(ABC, "12.5", "Finnhub")})
    service, _ = make(p)
    assert set(service.refresh([ABC, GHI]).quotes) == {("ABC", "NASDAQ")}


def test_store_round_trip_and_raw_responses() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = PriceStore(conn)
    q = Quote("ABC", "NASDAQ", Decimal("1.230"), None, 5, NOW, False, "Finnhub")
    store.save_quote(q, NOW)
    store.save_quote(quote(ABC, "2", "Finnhub"), NOW)
    latest = store.latest("ABC", "NASDAQ")
    assert latest is not None and latest.price == Decimal("2")
    assert store.latest("ABC", "NYSE") is None
    store.save_raw("Finnhub", "quote ABC", 200, "{}", NOW)
    assert store.raw_count() == 1 and store.raw_count("Stooq") == 0


def test_the_days_low_is_stored_and_replaced_with_the_quote() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = PriceStore(conn)
    with_low = Quote("ABC", "NASDAQ", Decimal("9"), None, None, NOW, True, "Stooq", Decimal("8.5"))
    store.save_quote(with_low, NOW)
    saved = store.latest("ABC", "NASDAQ")
    assert saved is not None and saved.day_low == Decimal("8.5")
    store.save_quote(quote(ABC, "10", "Stooq"), NOW)
    again = store.latest("ABC", "NASDAQ")
    assert again is not None and again.day_low is None


def test_raw_answers_are_counted_from_a_moment_on_per_source() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = PriceStore(conn)
    day = timedelta(days=1)
    store.save_raw("Alpha Vantage", "daily ABC.LON", 200, "{}", NOW - day - timedelta(minutes=1))
    store.save_raw("Alpha Vantage", "daily ABC.LON", 200, "{}", NOW - day)
    store.save_raw("Alpha Vantage", "daily DEF.TRT", 200, "{}", NOW)
    store.save_raw("Finnhub", "quote ABC", 200, "{}", NOW)
    assert store.raw_count_since("Alpha Vantage", NOW - day) == 2
    assert store.raw_count_since("Alpha Vantage", NOW + timedelta(seconds=1)) == 0
    assert store.raw_count_since("Finnhub", NOW - day) == 1


def test_a_database_from_before_the_low_was_kept_keeps_its_prices(monkeypatch) -> None:
    from bearproof.db import migrations

    conn = connect("sqlite:///:memory:")
    monkeypatch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:7])
    assert migrate(conn) == 7
    conn.execute(
        "INSERT INTO latest_prices (ticker, exchange, price, as_of, end_of_day, source, "
        "fetched_at) VALUES ('ABC', 'NASDAQ', '5', '2026-12-04T00:00:00.000000Z', 1, 'Stooq', "
        "'2026-12-04T20:00:00.000000Z')"
    )
    conn.commit()
    monkeypatch.undo()
    assert migrate(conn) == migrations.MIGRATIONS[-1][0]
    old = PriceStore(conn).latest("ABC", "NASDAQ")
    assert old is not None and old.price == Decimal("5") and old.day_low is None


def test_history_in_a_quote_is_kept_and_a_quote_without_it_adds_nothing() -> None:
    bars = (
        DailyBar(date(2026, 12, 3), Decimal(11), Decimal(9), Decimal(10), 100),
        DailyBar(date(2026, 12, 4), Decimal(12), Decimal(10), Decimal(11), None),
    )
    with_history = replace(quote(DEF, "11", "Stooq", eod=True), history=bars)
    provider = FakeProvider(
        "Stooq", {"GPW", "NASDAQ"}, {"DEF": with_history, "ABC": quote(ABC, "5", "Stooq", eod=True)}
    )
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    service = PriceService(
        [provider], PriceStore(conn), "Europe/Warsaw", lambda: NOW, bars=BarStore(conn)
    )
    service.refresh([DEF, ABC])
    assert BarStore(conn).bars("DEF", "GPW") == list(bars)
    assert BarStore(conn).bars("ABC", "NASDAQ") == []


def test_a_failed_fetch_leaves_the_kept_history_alone() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    bar = DailyBar(date(2026, 12, 3), Decimal(11), Decimal(9), Decimal(10), 100)
    BarStore(conn).save_bars("DEF", "GPW", [bar], "Stooq", NOW)
    down = FakeProvider("Stooq", {"GPW"}, {"DEF": ConnectorError("No.", retryable=True)})
    PriceService(
        [down], PriceStore(conn), "Europe/Warsaw", lambda: NOW, bars=BarStore(conn)
    ).refresh([DEF])
    assert BarStore(conn).bars("DEF", "GPW") == [bar]


def test_latest_raw_gives_the_newest_answer_for_a_request() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = PriceStore(conn)
    assert store.latest_raw("GPW archive", "session 2026-12-07") is None
    store.save_raw("GPW archive", "session 2026-12-07", 0, "first", NOW)
    store.save_raw("GPW archive", "session 2026-12-07", 200, "second", NOW)
    store.save_raw("GPW archive", "session 2026-12-08", 200, "other", NOW)
    assert store.latest_raw("GPW archive", "session 2026-12-07") == (200, "second")
    assert store.latest_raw("Other", "session 2026-12-07") is None
