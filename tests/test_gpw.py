"""The Warsaw price archive reader. Spreadsheets are built in memory; nothing is downloaded."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import xlwt

from bearproof.connectors.gpw import (
    ARCHIVE_URL,
    NAME,
    ROBOTS_URL,
    GpwArchiveClient,
    Session,
    SessionRow,
    find_row,
    parse_session,
    quote_from_row,
    read_sheet,
    request_name,
    session_from_text,
    session_to_text,
)
from bearproof.connectors.http import ConnectorError, RateLimiter
from bearproof.tickers import Listing
from tests.fakes import FakeBytesTransport, file_ok

DAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 17, 30, tzinfo=UTC)
HEADINGS = [
    "Data",
    "Nazwa",
    "ISIN",
    "Waluta",
    "Kurs otwarcia",
    "Kurs max",
    "Kurs min",
    "Kurs zamknięcia",
    "Zmiana",
    "Wolumen",
    "Liczba Transakcji",
    "Obrót",
]


def sheet_rows() -> list[list[object]]:
    """A tiny made-up price list: two shares and a fund quoted in another currency."""
    return [
        list(HEADINGS),
        [
            "2026-12-30",
            "ABC",
            "PLABC0000011",
            "PLN",
            10.0,
            10.5,
            9.9,
            10.2,
            2.0,
            5000.0,
            30.0,
            51.0,
        ],
        ["2026-12-30", "DEFCO", "PLDEF0000012", "PLN", 20.0, 21.0, 19.5, 19.6, -2.0, 0.0, 0.0, 0.0],
        ["2026-12-30", "EURO", "PLEUR0000013", "EUR", 1.0, 1.1, 0.9, 1.0, 0.0, 10.0, 1.0, 1.0],
    ]


def make_xls(rows: list[list[object]]) -> bytes:
    book = xlwt.Workbook()
    sheet = book.add_sheet("Worksheet")
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            sheet.write(r, c, value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def listing(ticker: str = "ABC") -> Listing:
    return Listing(ticker, ticker, "GPW")


def session() -> Session:
    return parse_session(sheet_rows(), DAY)


# --- reading the file -------------------------------------------------------------------


def test_read_sheet_returns_the_rows_of_the_first_sheet() -> None:
    table = read_sheet(make_xls(sheet_rows()))
    assert table[0][1] == "Nazwa"
    assert table[1][1] == "ABC"
    assert len(table) == 4


def test_read_sheet_refuses_a_web_page_and_a_damaged_file() -> None:
    with pytest.raises(ValueError):
        read_sheet(b"<html><body>Please confirm you are not a robot</body></html>")
    with pytest.raises(ValueError):
        read_sheet(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    with pytest.raises(ValueError):
        read_sheet(b"")


def test_parse_session_reads_figures_as_exact_decimals() -> None:
    abc = find_row(session(), "ABC")
    assert abc == SessionRow(
        "ABC",
        "PLABC0000011",
        "PLN",
        Decimal("10.0"),
        Decimal("10.5"),
        Decimal("9.9"),
        Decimal("10.2"),
        Decimal("2.0"),
        5000,
    )


def test_parse_session_accepts_numbers_typed_as_text_with_commas() -> None:
    rows = sheet_rows()
    rows[1][7] = "10,25"
    rows[1][9] = "1 200"
    abc = find_row(parse_session(rows, DAY), "ABC")
    assert abc.close == Decimal("10.25")
    assert abc.volume == 1200


def test_parse_session_keeps_none_for_a_figure_it_cannot_read_and_never_zero() -> None:
    rows = sheet_rows()
    rows[1][7] = ""
    rows[1][6] = "n/a"
    rows[1][9] = -5.0
    abc = find_row(parse_session(rows, DAY), "ABC")
    assert abc.close is None
    assert abc.low is None
    assert abc.volume is None


def test_parse_session_skips_empty_rows() -> None:
    rows = [*sheet_rows(), [""] * len(HEADINGS)]
    assert len(parse_session(rows, DAY).rows) == 3


def test_parse_session_refuses_a_changed_layout_in_plain_words() -> None:
    rows = sheet_rows()
    rows[0][7] = "Close"
    with pytest.raises(ConnectorError) as caught:
        parse_session(rows, DAY)
    assert "changed its layout" in caught.value.plain
    assert caught.value.systemic


def test_parse_session_refuses_a_file_for_another_day() -> None:
    rows = sheet_rows()
    rows[2][0] = "2026-12-29"
    with pytest.raises(ConnectorError) as caught:
        parse_session(rows, DAY)
    assert "another day" in caught.value.plain


def test_parse_session_refuses_a_short_row() -> None:
    rows = sheet_rows()
    rows[1] = rows[1][:5]
    with pytest.raises(ConnectorError):
        parse_session(rows, DAY)


def test_parse_session_of_an_empty_sheet_has_no_rows() -> None:
    assert parse_session([], DAY).rows == ()


def test_kept_text_reads_back_the_same_session() -> None:
    rows = sheet_rows()
    rows[2][7] = ""  # a missing close stays missing
    original = parse_session(rows, DAY)
    assert session_from_text(session_to_text(original)) == original


def test_kept_text_that_is_damaged_is_refused() -> None:
    with pytest.raises(ValueError):
        session_from_text("nonsense")
    with pytest.raises(ValueError):
        session_from_text("day,2026-12-30\nname,isin\nA,B\n")


# --- finding a holding --------------------------------------------------------------------


def test_find_row_matches_name_or_isin_in_any_case() -> None:
    assert find_row(session(), " abc ").name == "ABC"
    assert find_row(session(), "pldef0000012").name == "DEFCO"


def test_find_row_explains_an_unknown_share() -> None:
    with pytest.raises(ConnectorError) as caught:
        find_row(session(), "XYZ")
    assert "no share called XYZ" in caught.value.plain
    assert not caught.value.systemic


def test_find_row_refuses_a_name_listed_twice() -> None:
    rows = sheet_rows()
    rows.append(list(rows[1]))
    with pytest.raises(ConnectorError) as caught:
        find_row(parse_session(rows, DAY), "ABC")
    assert "more than once" in caught.value.plain


# --- the quote ------------------------------------------------------------------------------


def test_quote_has_close_low_volume_and_one_bar() -> None:
    s = session()
    quote = quote_from_row(listing(), s, find_row(s, "ABC"), previous=Decimal("10.00"))
    assert quote.price == Decimal("10.2")
    assert quote.previous_close == Decimal("10.00")
    assert quote.day_low == Decimal("9.9")
    assert quote.volume == 5000
    assert quote.end_of_day
    assert quote.source == NAME
    assert quote.as_of == datetime(2026, 12, 30, tzinfo=UTC)
    (bar,) = quote.history
    assert (bar.day, bar.high, bar.low, bar.close, bar.volume) == (
        DAY,
        Decimal("10.5"),
        Decimal("9.9"),
        Decimal("10.2"),
        5000,
    )


def test_previous_close_is_worked_back_from_the_change_when_unknown() -> None:
    s = session()
    quote = quote_from_row(listing(), s, find_row(s, "ABC"), previous=None)
    # 10.2 is 2% above 10.00
    assert quote.previous_close == Decimal("10.0000")
    assert quote.change_percent is not None
    assert round(quote.change_percent, 2) == Decimal("2.00")


def test_a_day_without_trades_still_gives_the_close_but_no_bad_bar() -> None:
    rows = sheet_rows()
    rows[2][5] = 0.0  # no high on a day nothing traded
    rows[2][6] = 0.0
    s = parse_session(rows, DAY)
    quote = quote_from_row(listing("DEFCO"), s, find_row(s, "DEFCO"), previous=None)
    assert quote.price == Decimal("19.6")
    assert quote.day_low is None
    assert quote.history == ()


def test_a_share_quoted_in_another_currency_is_not_used() -> None:
    s = session()
    with pytest.raises(ConnectorError) as caught:
        quote_from_row(listing("EURO"), s, find_row(s, "EURO"), previous=None)
    assert "quoted in EUR" in caught.value.plain


def test_a_missing_close_gives_no_price() -> None:
    rows = sheet_rows()
    rows[1][7] = ""
    s = parse_session(rows, DAY)
    with pytest.raises(ConnectorError) as caught:
        quote_from_row(listing(), s, find_row(s, "ABC"), previous=None)
    assert "no closing price" in caught.value.plain


# --- the client: at most one download a day -------------------------------------------------

ROBOTS_OK = file_ok(b"User-agent: *\nDisallow: /pub/NEWCONNECT/DI/EUROSNACK\n")


class Kept:
    """Stands in for the raw-answer store: what was saved, and what is looked up."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[int, str]] = {}
        self.saved: list[tuple[str, str, int, str, datetime]] = []

    def lookup(self, request: str) -> tuple[int, str] | None:
        return self.items.get(request)

    def sink(self, source: str, request: str, status: int, body: str, at: datetime) -> None:
        self.saved.append((source, request, status, body, at))
        self.items[request] = (status, body)


def client(
    transport: FakeBytesTransport,
    kept: Kept,
    *,
    previous: dict[str, Decimal] | None = None,
) -> GpwArchiveClient:
    return GpwArchiveClient(
        transport,
        RateLimiter(10, 60.0, clock=lambda: 0.0, sleep=lambda s: None),
        session_day=lambda now: DAY,
        saved=kept.lookup,
        raw_sink=kept.sink,
        previous_close=(lambda item, day: (previous or {}).get(item.ticker)),
    )


def test_one_download_serves_every_holding_of_the_day() -> None:
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls(sheet_rows()))])
    kept = Kept()
    gpw = client(transport, kept)
    first = gpw.fetch(listing("ABC"), NOW)
    second = gpw.fetch(listing("DEFCO"), NOW)
    assert (first.price, second.price) == (Decimal("10.2"), Decimal("19.6"))
    assert [c.url for c in transport.calls] == [ROBOTS_URL, ARCHIVE_URL]
    assert transport.calls[1].params == {
        "fetch": "1",
        "type": "10",
        "instrument": "",
        "date": "30-12-2026",
    }


def test_the_downloaded_day_is_kept_and_never_downloaded_again() -> None:
    kept = Kept()
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls(sheet_rows()))])
    client(transport, kept).fetch(listing("ABC"), NOW)
    (source, request, status, body, _at) = kept.saved[0]
    assert (source, request, status) == (NAME, request_name(DAY), 200)
    assert "PLABC0000011" in body

    # A later run, with a new holding, reads what was kept and makes no request at all.
    later = FakeBytesTransport([])
    quote = client(later, kept).fetch(listing("DEFCO"), NOW)
    assert quote.price == Decimal("19.6")
    assert later.calls == []


def test_the_previous_close_comes_from_stored_history_when_known() -> None:
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls(sheet_rows()))])
    gpw = client(transport, Kept(), previous={"ABC": Decimal("10.1")})
    assert gpw.fetch(listing("ABC"), NOW).previous_close == Decimal("10.1")


@pytest.mark.parametrize(
    ("answers", "words"),
    [
        ([ROBOTS_OK, file_ok(b"", 403)], "refused"),
        ([ROBOTS_OK, file_ok(b"", 429)], "refused"),
        ([ROBOTS_OK, file_ok(b"oops", 503)], "error 503"),
        ([ROBOTS_OK, file_ok(b"<html>check</html>")], "something other than the price file"),
        ([ROBOTS_OK, file_ok(make_xls([["a", "b"], ["c", "d"]]))], "changed its layout"),
        ([file_ok(b"", 500)], "rules for automatic visitors"),
        ([file_ok(b"User-agent: *\nDisallow: /price-archive\n")], "stay away"),
        ([file_ok(b"User-agent: Bearproof\nDisallow: /\n")], "stay away"),
        ([ConnectorError("The data provider could not be reached.", retryable=True)], "reached"),
        ([ROBOTS_OK, ConnectorError("The data provider could not be reached.")], "reached"),
    ],
)
def test_any_failure_is_explained_kept_and_not_retried(answers: list[object], words: str) -> None:
    kept = Kept()
    transport = FakeBytesTransport(list(answers))  # type: ignore[arg-type]
    with pytest.raises(ConnectorError) as caught:
        client(transport, kept).fetch(listing(), NOW)
    assert words in caught.value.plain
    assert caught.value.systemic
    assert "http" not in caught.value.plain
    calls = len(transport.calls)
    assert kept.saved[0][2] == 0  # the failure is kept, with no status from the site

    # The same day, even in a new run: no request, and a plain note that it waits.
    again = FakeBytesTransport([])
    with pytest.raises(ConnectorError) as second:
        client(again, kept).fetch(listing(), NOW)
    assert again.calls == []
    assert "not asked again before the next session" in second.value.plain
    assert words in second.value.plain
    assert calls <= 2


def test_a_missing_robots_file_means_nothing_is_forbidden() -> None:
    transport = FakeBytesTransport([file_ok(b"", 404), file_ok(make_xls(sheet_rows()))])
    assert client(transport, Kept()).fetch(listing(), NOW).price == Decimal("10.2")


def test_the_next_session_starts_fresh_after_a_failure() -> None:
    kept = Kept()
    kept.items[request_name(date(2026, 12, 29))] = (0, "GPW had a problem.")
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls(sheet_rows()))])
    assert client(transport, kept).fetch(listing(), NOW).price == Decimal("10.2")


def test_a_market_holiday_with_no_shares_says_so_and_keeps_the_last_price() -> None:
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls([HEADINGS]))])
    with pytest.raises(ConnectorError) as caught:
        client(transport, Kept()).fetch(listing(), NOW)
    assert "holiday" in caught.value.plain


def test_an_unknown_share_is_not_a_provider_wide_problem() -> None:
    transport = FakeBytesTransport([ROBOTS_OK, file_ok(make_xls(sheet_rows()))])
    gpw = client(transport, Kept())
    with pytest.raises(ConnectorError) as caught:
        gpw.fetch(listing("XYZ"), NOW)
    assert not caught.value.systemic
    assert gpw.fetch(listing("ABC"), NOW).price == Decimal("10.2")  # the file is still used


def test_a_kept_day_that_is_damaged_is_not_downloaded_again() -> None:
    kept = Kept()
    kept.items[request_name(DAY)] = (200, "garbage")
    transport = FakeBytesTransport([])
    with pytest.raises(ConnectorError) as caught:
        client(transport, kept).fetch(listing(), NOW)
    assert transport.calls == []
    assert "not downloaded again" in caught.value.plain


def test_only_warsaw_listings_are_supported() -> None:
    gpw = client(FakeBytesTransport([]), Kept())
    assert gpw.supports(listing())
    assert not gpw.supports(Listing("ABC", "ABC", "NYSE"))
