from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.cboe import CboeClient, file_url
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 18, 23, 0, tzinfo=UTC)
HEADER = "DATE,OPEN,HIGH,LOW,CLOSE"


def http(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def csv_file(*rows: tuple[str, str], header: str = HEADER) -> str:
    """Oldest first, like the real file. Each row is a date and a close."""
    return "\n".join([header, *(f"{d},1.0,2.0,0.5,{c}" for d, c in rows)]) + "\n"


def client(transport: FakeTransport, sink: list[tuple[str, str, int, str]] | None = None):  # type: ignore[no-untyped-def]
    def keep(source: str, request: str, status: int, text: str, at: datetime) -> None:
        assert sink is not None
        sink.append((source, request, status, text))

    return CboeClient(http(transport), keep if sink is not None else None)


def test_closes_come_back_newest_first_as_exact_decimals() -> None:
    body = csv_file(("12/15/2026", "17.240000"), ("12/16/2026", "18.5"), ("12/17/2026", "19"))
    series = client(FakeTransport([ok(body)])).fetch_closes("ABC", NOW)
    assert [c.day for c in series.closes] == [
        date(2026, 12, 17),
        date(2026, 12, 16),
        date(2026, 12, 15),
    ]
    assert series.latest is not None and series.latest.value == Decimal("19")
    assert series.closes[2].value == Decimal("17.240000")
    assert series.symbol == "ABC"


def test_only_the_asked_for_number_of_closes_is_returned() -> None:
    rows = tuple((f"12/{day:02d}/2026", str(10 + day)) for day in range(1, 11))
    series = client(FakeTransport([ok(csv_file(*rows))])).fetch_closes("ABC", NOW, count=3)
    assert [c.day.day for c in series.closes] == [10, 9, 8]


def test_a_row_with_no_close_is_skipped_not_turned_into_zero() -> None:
    body = csv_file(("12/16/2026", "18.5"), ("12/17/2026", ""))
    series = client(FakeTransport([ok(body)])).fetch_closes("ABC", NOW)
    assert [c.value for c in series.closes] == [Decimal("18.5")]


def test_columns_are_found_by_name_not_position() -> None:
    body = "Close,Date\n20.5,12/17/2026\n21.5,12/18/2026\n"
    series = client(FakeTransport([ok(body)])).fetch_closes("ABC", NOW)
    assert series.latest is not None
    assert (series.latest.day, series.latest.value) == (date(2026, 12, 18), Decimal("21.5"))


def test_a_byte_order_mark_and_blank_lines_are_tolerated() -> None:
    body = "﻿" + csv_file(("12/17/2026", "19.0")).replace("\n", "\n\n")
    series = client(FakeTransport([ok(body)])).fetch_closes("ABC", NOW)
    assert len(series.closes) == 1


def test_a_damaged_old_row_does_not_spoil_the_newest_closes() -> None:
    old = [("01/02/1990", "not-a-number")]
    recent = [(f"11/{d:02d}/2026", "20") for d in range(1, 29)] + [
        (f"12/{d:02d}/2026", "21") for d in range(1, 19)
    ]
    series = client(FakeTransport([ok(csv_file(*old, *recent))])).fetch_closes("ABC", NOW, count=5)
    assert len(series.closes) == 5


@pytest.mark.parametrize(
    "body",
    [
        "",
        "hello",
        "DATE,OPEN\n12/17/2026,1\n",  # no close column
        csv_file(("2026-12-17", "19.0")),  # wrong date style
        csv_file(("12/17/2026", "abc")),
        csv_file(("12/17/2026", "0")),
        csv_file(("12/17/2026", "-3")),
        csv_file(("12/17/2026", "NaN")),
        "DATE,OPEN,HIGH,LOW,CLOSE\n12/17/2026,1\n",  # short row
    ],
)
def test_an_unreadable_file_is_reported_in_plain_words(body: str) -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok(body)])).fetch_closes("ABC", NOW)
    assert "could not read" in caught.value.plain
    assert not caught.value.systemic


def test_a_web_page_instead_of_the_file_is_reported_not_worked_around() -> None:
    page = "<!DOCTYPE html><html><body>Checking your browser</body></html>"
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok(page)])).fetch_closes("ABC", NOW)
    assert caught.value.systemic
    assert "browser check" in caught.value.plain


def test_a_block_stops_the_provider_for_the_run() -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("denied", 403)])).fetch_closes("ABC", NOW)
    assert caught.value.systemic and not caught.value.retryable


def test_a_limit_answer_is_retryable_and_systemic() -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("", 429)])).fetch_closes("ABC", NOW)
    assert caught.value.systemic and caught.value.retryable


def test_a_missing_file_affects_only_that_index() -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("", 404)])).fetch_closes("ABC", NOW)
    assert not caught.value.systemic
    assert "ABC" in caught.value.plain


def test_a_server_error_is_retryable_but_not_systemic() -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("", 500)])).fetch_closes("ABC", NOW)
    assert caught.value.retryable and not caught.value.systemic


def test_only_the_header_and_newest_rows_are_kept_as_the_raw_copy() -> None:
    rows = tuple((f"{1 + i // 28:02d}/{1 + i % 28:02d}/2026", str(10 + i % 7)) for i in range(120))
    kept: list[tuple[str, str, int, str]] = []
    client(FakeTransport([ok(csv_file(*rows))]), kept).fetch_closes("ABC", NOW)
    source, request, status, text = kept[0]
    assert (source, request, status) == ("Cboe", "daily closes ABC", 200)
    lines = text.splitlines()
    assert lines[0] == HEADER and len(lines) == 41
    assert lines[-1].startswith(rows[-1][0])


def test_the_request_goes_to_the_symbol_file_with_nothing_else() -> None:
    transport = FakeTransport([ok(csv_file(("12/17/2026", "19.0")))])
    client(transport).fetch_closes("VIX3M", NOW)
    call = transport.calls[0]
    assert call.url == file_url("VIX3M")
    assert call.url.endswith("/VIX3M_History.csv")
    assert call.params == {}


@pytest.mark.parametrize("symbol", ["", "vix", "../x", "VIX/../a", "A B", "V" * 11])
def test_a_bad_symbol_is_refused_before_any_request(symbol: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        client(transport).fetch_closes(symbol, NOW)
    assert transport.calls == []


@pytest.mark.parametrize("count", [0, 501])
def test_a_silly_count_is_refused(count: int) -> None:
    with pytest.raises(ValueError):
        client(FakeTransport([])).fetch_closes("ABC", NOW, count=count)
