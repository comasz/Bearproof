import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.fx import NbpClient, date_chunks
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def http(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def table(day: str, no: str, **mids: object) -> dict[str, object]:
    return {
        "table": "A",
        "no": no,
        "effectiveDate": day,
        "rates": [{"currency": "x", "code": code, "mid": mid} for code, mid in mids.items()],
    }


def body(*tables: dict[str, object]) -> str:
    return json.dumps(list(tables))


def test_date_chunks_respect_the_limit() -> None:
    assert date_chunks(date(2026, 1, 1), date(2026, 1, 10)) == [
        (date(2026, 1, 1), date(2026, 1, 10))
    ]
    chunks = date_chunks(date(2026, 1, 1), date(2026, 12, 31), max_days=93)
    assert chunks[0] == (date(2026, 1, 1), date(2026, 4, 3))
    assert chunks[1][0] == date(2026, 4, 4)
    assert chunks[-1][1] == date(2026, 12, 31)
    assert all((stop - start).days + 1 <= 93 for start, stop in chunks)
    # No gaps and no overlaps.
    for (_, stop), (start, _) in zip(chunks, chunks[1:], strict=False):
        assert (start - stop).days == 1
    assert date_chunks(date(2026, 1, 2), date(2026, 1, 1)) == []


def test_tables_are_parsed_with_exact_decimals() -> None:
    payload = body(
        table("2026-12-03", "235/A/NBP/2026", USD=4.1002, EUR=4.25),
        table("2026-12-04", "236/A/NBP/2026", USD=4.1, JPY=0.025573),
    )
    transport = FakeTransport([ok(payload)])
    rates = NbpClient(http(transport)).fetch_range(date(2026, 12, 3), date(2026, 12, 4), NOW)
    by_key = {(r.effective_date, r.currency): r for r in rates}
    assert by_key[(date(2026, 12, 3), "USD")].pln_per_unit == Decimal("4.1002")
    assert by_key[(date(2026, 12, 4), "JPY")].pln_per_unit == Decimal("0.025573")
    assert by_key[(date(2026, 12, 4), "USD")].table_no == "236/A/NBP/2026"
    assert [r.effective_date for r in rates] == sorted(r.effective_date for r in rates)
    call = transport.calls[0]
    assert call.url.endswith("/tables/A/2026-12-03/2026-12-04/")
    assert call.params == {"format": "json"}
    assert call.headers == {}


def test_integer_rate_is_accepted() -> None:
    transport = FakeTransport([ok(body(table("2026-12-03", "1/A/NBP/2026", USD=4)))])
    rates = NbpClient(http(transport)).fetch_range(date(2026, 12, 3), date(2026, 12, 3), NOW)
    assert rates[0].pln_per_unit == Decimal(4)


def test_nothing_published_is_not_an_error() -> None:
    transport = FakeTransport([ok("404 NotFound - Not Found - Brak danych", status=404)])
    assert NbpClient(http(transport)).fetch_range(date(2026, 12, 5), date(2026, 12, 6), NOW) == []


def test_long_range_is_split_into_several_requests() -> None:
    transport = FakeTransport(
        [
            ok(body(table("2026-02-02", "1/A/NBP/2026", USD=4.0))),
            ok("not found", status=404),
            ok("not found", status=404),
            ok(body(table("2026-10-01", "2/A/NBP/2026", USD=4.2))),
        ]
    )
    rates = NbpClient(http(transport)).fetch_range(date(2026, 1, 1), date(2026, 10, 15), NOW)
    assert len(transport.calls) == 4
    assert [r.effective_date for r in rates] == [date(2026, 2, 2), date(2026, 10, 1)]


def test_raw_answer_is_kept_before_parsing() -> None:
    seen: list[tuple[object, ...]] = []

    def sink(*args: object) -> None:
        seen.append(args)

    transport = FakeTransport([ok("this is not json")])
    with pytest.raises(ConnectorError, match="could not read"):
        NbpClient(http(transport), sink).fetch_range(date(2026, 12, 3), date(2026, 12, 4), NOW)
    assert seen == [("NBP", "tables A 2026-12-03 to 2026-12-04", 200, "this is not json", NOW)]


def test_bad_rows_are_skipped_but_bad_shapes_are_errors() -> None:
    payload = body(table("2026-12-03", "1/A/NBP/2026", USD=4.1, EUR=0, GBP=-1.0))
    transport = FakeTransport([ok(payload)])
    rates = NbpClient(http(transport)).fetch_range(date(2026, 12, 3), date(2026, 12, 3), NOW)
    assert [r.currency for r in rates] == ["USD"]


@pytest.mark.parametrize(
    "payload",
    [
        "{}",
        "[1]",
        '[{"effectiveDate": "2026-12-03", "no": "1", "rates": "x"}]',
        '[{"effectiveDate": "03/12/2026", "no": "1", "rates": []}]',
        '[{"effectiveDate": "2026-12-03", "rates": []}]',
        '[{"effectiveDate": "2026-12-03", "no": "1", "rates": [{"code": "USD", "mid": "4.1"}]}]',
        '[{"effectiveDate": "2026-12-03", "no": "1", "rates": [{"code": "USD", "mid": true}]}]',
        '[{"effectiveDate": "2026-12-03", "no": "1", "rates": [{"code": "US", "mid": 4.1}]}]',
        '[{"effectiveDate": "2026-12-03", "no": "1", "rates": [{"code": "USD", "mid": NaN}]}]',
    ],
)
def test_unreadable_answers_give_a_plain_error(payload: str) -> None:
    transport = FakeTransport([ok(payload)])
    with pytest.raises(ConnectorError) as caught:
        NbpClient(http(transport)).fetch_range(date(2026, 12, 3), date(2026, 12, 3), NOW)
    assert "National Bank of Poland" in caught.value.plain
    assert not caught.value.systemic


def test_server_error_is_retryable_and_network_errors_pass_through() -> None:
    transport = FakeTransport([ok("oops", status=503)])
    with pytest.raises(ConnectorError) as caught:
        NbpClient(http(transport)).fetch_range(date(2026, 12, 3), date(2026, 12, 3), NOW)
    assert caught.value.retryable
    assert "503" in caught.value.plain

    down = FakeTransport([ConnectorError("The data provider could not be reached.")])
    with pytest.raises(ConnectorError, match="could not be reached"):
        NbpClient(http(down)).fetch_range(date(2026, 12, 3), date(2026, 12, 3), NOW)
