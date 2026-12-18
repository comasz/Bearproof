import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.fred import FRED_OBSERVATIONS_URL, FredClient, series_page_url
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
KEY = "test-key-not-real"


def http(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def body(*rows: tuple[str, str]) -> str:
    return json.dumps(
        {
            "observations": [
                {
                    "realtime_start": "2026-12-18",
                    "realtime_end": "2026-12-18",
                    "date": d,
                    "value": v,
                }
                for d, v in rows
            ]
        }
    )


def client(
    transport: FakeTransport, sink: list[tuple[str, str, int, str]] | None = None
) -> FredClient:
    def keep(source: str, request: str, status: int, text: str, at: datetime) -> None:
        assert sink is not None
        sink.append((source, request, status, text))

    return FredClient(http(transport), KEY, keep if sink is not None else None)


def test_values_come_back_newest_first_as_exact_decimals() -> None:
    transport = FakeTransport(
        [ok(body(("2026-12-15", "3.10"), ("2026-12-16", "3.12"), ("2026-12-14", "3.05")))]
    )
    series = client(transport).fetch_series("ABC1", NOW)
    assert [o.day for o in series.observations] == [
        date(2026, 12, 16),
        date(2026, 12, 15),
        date(2026, 12, 14),
    ]
    assert series.latest is not None
    assert series.latest.value == Decimal("3.12")
    assert series.series_id == "ABC1"


def test_missing_values_are_skipped_not_turned_into_zero() -> None:
    transport = FakeTransport([ok(body(("2026-12-17", "."), ("2026-12-16", "4.5")))])
    series = client(transport).fetch_series("ABC1", NOW)
    assert [o.value for o in series.observations] == [Decimal("4.5")]


def test_only_the_asked_for_number_of_observations_is_returned() -> None:
    rows = tuple((f"2026-12-{day:02d}", str(day)) for day in range(1, 11))
    series = client(FakeTransport([ok(body(*rows))])).fetch_series("ABC1", NOW, count=3)
    assert [o.day.day for o in series.observations] == [10, 9, 8]


def test_the_request_asks_for_json_newest_first_and_a_start_day() -> None:
    transport = FakeTransport([ok(body())])
    client(transport).fetch_series("ABC1", NOW, count=5, since=date(2026, 11, 1))
    call = transport.calls[0]
    assert call.url == FRED_OBSERVATIONS_URL
    assert call.params["series_id"] == "ABC1"
    assert call.params["file_type"] == "json"
    assert call.params["sort_order"] == "desc"
    assert call.params["observation_start"] == "2026-11-01"
    assert int(call.params["limit"]) >= 5


def test_an_empty_series_gives_no_latest_value() -> None:
    series = client(FakeTransport([ok(body())])).fetch_series("ABC1", NOW)
    assert series.observations == ()
    assert series.latest is None


def test_the_raw_answer_is_kept_without_the_key() -> None:
    kept: list[tuple[str, str, int, str]] = []
    payload = body(("2026-12-16", "3.12"))
    client(FakeTransport([ok(payload)]), kept).fetch_series("ABC1", NOW)
    assert kept == [("FRED", "observations ABC1", 200, payload)]
    assert KEY not in kept[0][1]


def test_without_a_key_nothing_is_requested() -> None:
    transport = FakeTransport([])
    with pytest.raises(ConnectorError) as caught:
        FredClient(http(transport), "").fetch_series("ABC1", NOW)
    assert caught.value.systemic
    assert "key" in caught.value.plain
    assert transport.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_key_stops_the_provider_without_showing_the_key(status: int) -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("{}", status)])).fetch_series("ABC1", NOW)
    assert caught.value.systemic
    assert KEY not in caught.value.plain


def test_a_bad_request_about_the_key_is_a_key_problem() -> None:
    answer = json.dumps(
        {
            "error_code": 400,
            "error_message": "Bad Request.  The value for variable api_key is not registered.",
        }
    )
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok(answer, 400)])).fetch_series("ABC1", NOW)
    assert caught.value.systemic
    assert "key" in caught.value.plain


def test_a_bad_request_about_the_series_is_not_systemic() -> None:
    answer = json.dumps(
        {"error_code": 400, "error_message": "Bad Request.  The series does not exist."}
    )
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok(answer, 400)])).fetch_series("ABC1", NOW)
    assert not caught.value.systemic
    assert "ABC1" in caught.value.plain


def test_an_unreadable_bad_request_is_a_series_problem() -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok("<html>", 400)])).fetch_series("ABC1", NOW)
    assert not caught.value.systemic


def test_rate_limit_and_server_errors_can_be_retried_later() -> None:
    with pytest.raises(ConnectorError) as limited:
        client(FakeTransport([ok("{}", 429)])).fetch_series("ABC1", NOW)
    assert limited.value.retryable and limited.value.systemic
    with pytest.raises(ConnectorError) as down:
        client(FakeTransport([ok("{}", 503)])).fetch_series("ABC1", NOW)
    assert down.value.retryable and not down.value.systemic
    assert "503" in down.value.plain


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"observations": 3}',
        '{"observations": [3]}',
        json.dumps({"observations": [{"date": "2026-13-45", "value": "1"}]}),
        json.dumps({"observations": [{"date": "2026-12-01", "value": "abc"}]}),
        json.dumps({"observations": [{"date": "2026-12-01", "value": "NaN"}]}),
        json.dumps({"observations": [{"date": "2026-12-01", "value": 1.5}]}),
        json.dumps({"observations": [{"value": "1"}]}),
    ],
)
def test_unreadable_answers_are_reported_in_plain_words(payload: str) -> None:
    with pytest.raises(ConnectorError) as caught:
        client(FakeTransport([ok(payload)])).fetch_series("ABC1", NOW)
    assert "could not read" in caught.value.plain
    assert not caught.value.systemic


@pytest.mark.parametrize("series_id", ["", "abc", "A B", "A/../B", "X" * 41])
def test_odd_series_ids_are_refused_before_any_request(series_id: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError):
        client(transport).fetch_series(series_id, NOW)
    assert transport.calls == []


@pytest.mark.parametrize("count", [0, 1001])
def test_count_must_be_sensible(count: int) -> None:
    with pytest.raises(ValueError):
        client(FakeTransport([])).fetch_series("ABC1", NOW, count=count)


def test_source_page_link() -> None:
    assert series_page_url("T10Y2Y") == "https://fred.stlouisfed.org/series/T10Y2Y"
