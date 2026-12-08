from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.http import ConnectorError
from bearproof.connectors.price_service import PriceService
from bearproof.connectors.prices import Quote
from bearproof.db import connect, migrate
from bearproof.db.prices import PriceStore
from bearproof.manual_prices import (
    MANUAL_SOURCE,
    build_manual_quote,
    import_manual_prices,
    parse_manual_prices_csv,
    record_manual_price,
)
from bearproof.tickers import Listing

TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def store() -> PriceStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return PriceStore(conn)


def build(**kw: str) -> Quote:
    fields = {"ticker": "DEF", "exchange": "GPW", "price": "12.34", "price_date": "2026-12-05"}
    fields.update(kw)
    return build_manual_quote(
        fields["ticker"],
        fields["exchange"],
        fields["price"],
        fields["price_date"],
        fields.get("previous_close", ""),
        today=TODAY,
    )


def test_builds_an_end_of_day_quote() -> None:
    q = build(previous_close="12.00")
    assert q.ticker == "DEF"
    assert q.exchange == "GPW"
    assert q.price == Decimal("12.34")
    assert q.previous_close == Decimal("12.00")
    assert q.as_of == datetime(2026, 12, 5, tzinfo=UTC)
    assert q.end_of_day is True
    assert q.source == MANUAL_SOURCE


def test_blank_date_means_today_and_suffix_gives_the_exchange() -> None:
    q = build(ticker="def.wa", exchange="", price_date="")
    assert (q.ticker, q.exchange) == ("DEF", "GPW")
    assert q.as_of == datetime(2026, 12, 8, tzinfo=UTC)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"price": "abc"}, "not a number"),
        ({"price": ""}, "Enter the price"),
        ({"price": "0"}, "more than zero"),
        ({"price": "-3"}, "more than zero"),
        ({"price": "NaN"}, "ordinary number"),
        ({"price": "Infinity"}, "ordinary number"),
        ({"price": "99999999999"}, "too large"),
        ({"previous_close": "x"}, "previous close"),
        ({"price_date": "05/12/2026"}, "year-month-day"),
        ({"price_date": "2026-12-09"}, "in the future"),
        ({"exchange": ""}, "Pick the exchange"),
        ({"exchange": "MOON"}, "do not support"),
        ({"ticker": "DEF.TO"}, "ends with TSX"),
        ({"ticker": ""}, "Enter a ticker"),
    ],
)
def test_bad_input_is_explained_in_plain_words(fields: dict[str, str], expected: str) -> None:
    with pytest.raises(ValueError, match=expected):
        build(**fields)


def test_comma_decimal_is_not_guessed() -> None:
    with pytest.raises(ValueError, match="not a number"):
        build(price="12,34")


def test_record_saves_and_replaces_an_older_price() -> None:
    s = store()
    record_manual_price(s, build(price_date="2026-12-03", price="10"), NOW)
    record_manual_price(s, build(price_date="2026-12-05", price="11"), NOW)
    latest = s.latest("DEF", "GPW")
    assert latest is not None
    assert latest.price == Decimal("11")
    assert latest.source == MANUAL_SOURCE


def test_record_never_replaces_a_newer_price() -> None:
    s = store()
    record_manual_price(s, build(price_date="2026-12-05", price="11"), NOW)
    with pytest.raises(ValueError, match="newer price"):
        record_manual_price(s, build(price_date="2026-12-03", price="10"), NOW)
    latest = s.latest("DEF", "GPW")
    assert latest is not None
    assert latest.price == Decimal("11")


def test_same_day_entry_corrects_a_typing_slip() -> None:
    s = store()
    record_manual_price(s, build(price="123.4"), NOW)
    record_manual_price(s, build(price="12.34"), NOW)
    latest = s.latest("DEF", "GPW")
    assert latest is not None
    assert latest.price == Decimal("12.34")


def test_does_not_replace_a_live_quote_from_later_the_same_day() -> None:
    s = store()
    live = Quote(
        "DEF", "GPW", Decimal("13"), None, None, datetime(2026, 12, 5, 14, 0, tzinfo=UTC),
        False, "Finnhub",
    )  # fmt: skip
    s.save_quote(live, NOW)
    with pytest.raises(ValueError, match="from Finnhub"):
        record_manual_price(s, build(price_date="2026-12-05"), NOW)


CSV = """ticker,exchange,price,date,previous_close
DEF,GPW,12.34,2026-12-05,12.00
GHI.TO,,45.5,2026-12-05,
JKL,LSE,1250,,
"""


def test_csv_preview_lists_good_rows() -> None:
    preview = parse_manual_prices_csv(CSV, today=TODAY)
    assert preview.problems == []
    assert [(q.ticker, q.exchange, q.price) for q in preview.quotes] == [
        ("DEF", "GPW", Decimal("12.34")),
        ("GHI", "TSX", Decimal("45.5")),
        ("JKL", "LSE", Decimal("1250")),
    ]


def test_csv_reports_each_bad_row_with_its_line() -> None:
    text = (
        "Ticker,Exchange,Price,Date\n"
        "DEF,GPW,12.34,2026-12-05\n"
        "GHI,TSX,oops,2026-12-05\n"
        "\n"
        "DEF,GPW,12.50,2026-12-04\n"
        "JKL,GPW,5,2027-01-01\n"
    )
    preview = parse_manual_prices_csv(text, today=TODAY)
    assert len(preview.quotes) == 1
    by_line = {p.line: p.message for p in preview.problems}
    assert "not a number" in by_line[3]
    assert "already on line 2" in by_line[5]
    assert "in the future" in by_line[6]


def test_csv_without_price_column_or_empty_is_refused() -> None:
    with pytest.raises(ValueError, match="no price column"):
        parse_manual_prices_csv("ticker,exchange\nDEF,GPW\n", today=TODAY)
    with pytest.raises(ValueError, match="empty"):
        parse_manual_prices_csv("", today=TODAY)


def test_import_saves_good_rows_and_skips_stale_ones() -> None:
    s = store()
    newer = Quote(
        "GHI", "TSX", Decimal("50"), None, None, datetime(2026, 12, 7, tzinfo=UTC), True, "Stooq"
    )
    s.save_quote(newer, NOW)
    preview = parse_manual_prices_csv(CSV, today=TODAY)
    result = import_manual_prices(s, preview, NOW)
    assert [q.ticker for q in result.saved] == ["DEF", "JKL"]
    assert len(result.skipped) == 1
    assert "newer price" in result.skipped[0].message
    ghi = s.latest("GHI", "TSX")
    assert ghi is not None
    assert ghi.price == Decimal("50")


class _Down:
    name = "Finnhub"

    def supports(self, listing: Listing) -> bool:
        return True

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        raise ConnectorError("Finnhub could not be reached.")


def test_service_shows_a_manual_price_as_entered_by_hand() -> None:
    s = store()
    record_manual_price(s, build(price_date="2026-12-04"), NOW)
    listing = Listing("DEF", "Def SA", "GPW")

    no_source = PriceService([], s, "Europe/Warsaw", lambda: NOW).refresh([listing])
    result = no_source.results[0]
    assert result.stale is True
    assert result.quote is not None
    assert result.quote.price == Decimal("12.34")
    assert result.problem is not None
    assert "entered by hand" in result.problem.effect
    assert "Enter a new price" in result.problem.next_step

    failing = PriceService([_Down()], s, "Europe/Warsaw", lambda: NOW).refresh([listing])
    problem = failing.results[0].problem
    assert problem is not None
    assert "entered by hand" in problem.effect
    assert "stays until" not in problem.effect
    assert "could not be reached" in problem.what
