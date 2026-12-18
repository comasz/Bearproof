import json
import sqlite3
from datetime import UTC, datetime

import pytest

from bearproof.connectors.fred import FredClient
from bearproof.connectors.fred_service import FredService
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, Response, RetryPolicy
from bearproof.db import connect, migrate
from bearproof.db.readings import ReadingStore
from bearproof.risk.scoring import Threshold
from bearproof.settings import load_settings
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
EXPECTED = {
    "hy_spread": "credit",
    "hy_spread_change_20d": "credit",
    "yield_curve_10y_2y": "economy",
    "vix_level": "volatility",  # not a FRED indicator: ignored here
}
LEVELS = load_settings().risk.thresholds


def observations(*rows: tuple[str, str]) -> str:
    return json.dumps({"observations": [{"date": d, "value": v} for d, v in rows]})


def daily(start_value: float, days: int = 25) -> str:
    """Business-day-like rows going back from 2026-12-17, newest first."""
    rows = []
    for i in range(days):
        day = f"2026-{12 if i < 17 else 11}-{17 - i if i < 17 else 30 - (i - 17):02d}"
        rows.append((day, f"{start_value - i * 0.01:.2f}"))
    return observations(*rows)


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


def service(conn: sqlite3.Connection, transport: FakeTransport, key: str = "k") -> FredService:
    clock = FakeClock()
    http = HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )
    return FredService(FredClient(http, key), ReadingStore(conn), lambda: NOW)


def router(answers: dict[str, Response | ConnectorError]):  # type: ignore[no-untyped-def]
    return lambda url, params: answers[params["series_id"]]


def test_each_series_is_fetched_once_and_readings_are_saved(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(
        router=router(
            {
                "BAMLH0A0HYM2": ok(daily(5.0)),
                "T10Y2Y": ok(observations(("2026-12-17", "0.40"), ("2026-12-16", "0.38"))),
            }
        )
    )
    report = service(conn, transport).refresh(EXPECTED, LEVELS)
    assert sorted(c.params["series_id"] for c in transport.calls) == ["BAMLH0A0HYM2", "T10Y2Y"]
    assert [r.indicator_id for r in report.results] == [
        "hy_spread",
        "hy_spread_change_20d",
        "yield_curve_10y_2y",
    ]
    assert report.updated == 3 and report.provider_problem is None
    store = ReadingStore(conn)
    spread = store.latest("hy_spread")
    assert spread is not None and spread.value == 5.0 and spread.score == 1
    assert spread.group == "credit"
    curve = store.latest("yield_curve_10y_2y")
    assert curve is not None and curve.group == "economy" and curve.score == 0
    assert store.latest("vix_level") is None


def test_running_again_does_not_duplicate_readings(conn: sqlite3.Connection) -> None:
    answers = {"T10Y2Y": ok(observations(("2026-12-17", "0.40")))}
    for _ in range(2):
        service(conn, FakeTransport(router=router(answers))).refresh(
            {"yield_curve_10y_2y": "economy"}, LEVELS
        )
    assert len(ReadingStore(conn).history("yield_curve_10y_2y")) == 1


def test_a_failed_series_keeps_the_last_good_reading_and_says_so(conn: sqlite3.Connection) -> None:
    good = {"T10Y2Y": ok(observations(("2026-12-10", "0.40")))}
    service(conn, FakeTransport(router=router(good))).refresh(
        {"yield_curve_10y_2y": "economy"}, LEVELS
    )
    bad = {"T10Y2Y": ok("{}", 503)}
    report = service(conn, FakeTransport(router=router(bad))).refresh(
        {"yield_curve_10y_2y": "economy"}, LEVELS
    )
    result = report.results[0]
    assert result.reading is None and result.problem is not None
    assert "503" in result.problem.text()
    assert "10 Dec 2026" in result.problem.effect
    stored = ReadingStore(conn).latest("yield_curve_10y_2y")
    assert stored is not None and stored.value == 0.4


def test_without_any_earlier_figure_the_effect_is_explained(conn: sqlite3.Connection) -> None:
    report = service(conn, FakeTransport(router=router({"T10Y2Y": ok("{}", 503)}))).refresh(
        {"yield_curve_10y_2y": "economy"}, LEVELS
    )
    assert report.results[0].problem is not None
    assert "left out of the score" in report.results[0].problem.effect


def test_a_rejected_key_stops_further_requests_and_is_reported_once(
    conn: sqlite3.Connection,
) -> None:
    transport = FakeTransport(router=router({"BAMLH0A0HYM2": ok("{}", 403), "T10Y2Y": ok("{}")}))
    report = service(conn, transport).refresh(EXPECTED, LEVELS)
    assert [c.params["series_id"] for c in transport.calls] == ["BAMLH0A0HYM2"]
    assert report.updated == 0
    assert report.provider_problem is not None and "key" in report.provider_problem
    assert all(r.problem is not None for r in report.results)


def test_a_missing_key_makes_no_request(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(queue=[])
    report = service(conn, transport, key="").refresh(EXPECTED, LEVELS)
    assert transport.calls == []
    assert report.provider_problem is not None and "key" in report.provider_problem


def test_an_unrelated_failure_does_not_stop_the_other_series(conn: sqlite3.Connection) -> None:
    answers = {
        "BAMLH0A0HYM2": ok(json.dumps({"error_message": "The series does not exist."}), 400),
        "T10Y2Y": ok(observations(("2026-12-17", "0.40"))),
    }
    report = service(conn, FakeTransport(router=router(answers))).refresh(EXPECTED, LEVELS)
    assert report.provider_problem is None
    by_id = {r.indicator_id: r for r in report.results}
    assert by_id["hy_spread"].problem is not None
    assert by_id["yield_curve_10y_2y"].reading is not None


def test_an_indicator_without_levels_is_reported_and_not_fetched(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(queue=[])
    levels: dict[str, Threshold] = {}
    report = service(conn, transport).refresh({"hy_spread": "credit"}, levels)
    assert transport.calls == []
    problem = report.results[0].problem
    assert problem is not None and "[risk.thresholds.hy_spread]" in problem.text()


def test_too_little_history_for_a_change_is_a_problem_for_that_indicator_only(
    conn: sqlite3.Connection,
) -> None:
    answers = {"BAMLH0A0HYM2": ok(observations(("2026-12-17", "5.0"), ("2026-12-16", "4.9")))}
    report = service(conn, FakeTransport(router=router(answers))).refresh(
        {"hy_spread": "credit", "hy_spread_change_20d": "credit"}, LEVELS
    )
    by_id = {r.indicator_id: r for r in report.results}
    assert by_id["hy_spread"].reading is not None
    assert by_id["hy_spread_change_20d"].problem is not None
    assert "too little history" in by_id["hy_spread_change_20d"].problem.what


def test_nothing_to_do_when_no_fred_indicator_is_expected(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(queue=[])
    report = service(conn, transport).refresh({"vix_level": "volatility"}, LEVELS)
    assert report.results == () and transport.calls == []
