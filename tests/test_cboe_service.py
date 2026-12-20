import sqlite3
from datetime import UTC, datetime

import pytest

from bearproof.connectors.cboe import CboeClient
from bearproof.connectors.cboe_service import CboeService
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, Response, RetryPolicy
from bearproof.db import connect, migrate
from bearproof.db.readings import ReadingStore
from bearproof.risk.scoring import Threshold
from bearproof.settings import load_settings
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
EXPECTED = {
    "vix_level": "volatility",
    "vix_vs_vix3m": "volatility",
    "hy_spread": "credit",  # not a Cboe indicator: ignored here
}
LEVELS = load_settings().risk.thresholds


def csv_file(*rows: tuple[str, str]) -> str:
    """Oldest first, like the real file."""
    return "\n".join(["DATE,OPEN,HIGH,LOW,CLOSE", *(f"{d},1,2,0.5,{c}" for d, c in rows)]) + "\n"


VIX = csv_file(("12/16/2026", "24"), ("12/17/2026", "22"), ("12/18/2026", "17.4"))
VIX3M = csv_file(("12/16/2026", "25"), ("12/17/2026", "23"), ("12/18/2026", "20"))


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


def service(conn: sqlite3.Connection, transport: FakeTransport) -> CboeService:
    clock = FakeClock()
    http = HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )
    return CboeService(CboeClient(http), ReadingStore(conn), lambda: NOW)


def router(answers: dict[str, Response | ConnectorError]):  # type: ignore[no-untyped-def]
    return lambda url, params: answers[url.rsplit("/", 1)[1].removesuffix("_History.csv")]


def test_each_file_is_fetched_once_and_readings_are_saved(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(router=router({"VIX": ok(VIX), "VIX3M": ok(VIX3M)}))
    report = service(conn, transport).refresh(EXPECTED, LEVELS)
    assert sorted(c.url.rsplit("/", 1)[1] for c in transport.calls) == [
        "VIX3M_History.csv",
        "VIX_History.csv",
    ]
    assert [r.indicator_id for r in report.results] == ["vix_level", "vix_vs_vix3m"]
    assert report.updated == 2 and report.provider_problem is None
    store = ReadingStore(conn)
    level = store.latest("vix_level")
    assert level is not None and level.value == 17.4 and level.score == 0
    assert level.previous_value == 22 and level.group == "volatility"
    ratio = store.latest("vix_vs_vix3m")
    assert ratio is not None and ratio.value == pytest.approx(17.4 / 20) and ratio.score == 0
    assert store.latest("hy_spread") is None


def test_the_level_alone_needs_only_the_vix_file(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(router=router({"VIX": ok(VIX)}))
    report = service(conn, transport).refresh({"vix_level": "volatility"}, LEVELS)
    assert len(transport.calls) == 1 and report.updated == 1


def test_running_again_does_not_duplicate_readings(conn: sqlite3.Connection) -> None:
    for _ in range(2):
        service(conn, FakeTransport(router=router({"VIX": ok(VIX)}))).refresh(
            {"vix_level": "volatility"}, LEVELS
        )
    assert len(ReadingStore(conn).history("vix_level")) == 1


def test_a_failed_file_keeps_the_last_good_reading_and_says_so(conn: sqlite3.Connection) -> None:
    service(conn, FakeTransport(router=router({"VIX": ok(VIX)}))).refresh(
        {"vix_level": "volatility"}, LEVELS
    )
    report = service(conn, FakeTransport(router=router({"VIX": ok("", 503)}))).refresh(
        {"vix_level": "volatility"}, LEVELS
    )
    result = report.results[0]
    assert result.reading is None and result.problem is not None
    assert "503" in result.problem.text()
    assert "18 Dec 2026" in result.problem.effect
    stored = ReadingStore(conn).latest("vix_level")
    assert stored is not None and stored.value == 17.4


def test_without_any_earlier_figure_the_effect_is_explained(conn: sqlite3.Connection) -> None:
    report = service(conn, FakeTransport(router=router({"VIX": ok("", 503)}))).refresh(
        {"vix_level": "volatility"}, LEVELS
    )
    assert report.results[0].problem is not None
    assert "left out of the score" in report.results[0].problem.effect


def test_a_block_stops_further_requests_and_is_reported_once(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(router=router({"VIX": ok("no", 403), "VIX3M": ok(VIX3M)}))
    report = service(conn, transport).refresh(EXPECTED, LEVELS)
    assert [c.url.rsplit("/", 1)[1] for c in transport.calls] == ["VIX_History.csv"]
    assert report.updated == 0
    assert report.provider_problem is not None and "automated" in report.provider_problem
    assert all(r.problem is not None for r in report.results)


def test_a_failure_of_one_file_does_not_stop_the_other(conn: sqlite3.Connection) -> None:
    answers = {"VIX": ok(VIX), "VIX3M": ok("", 404)}
    report = service(conn, FakeTransport(router=router(answers))).refresh(EXPECTED, LEVELS)
    assert report.provider_problem is None
    by_id = {r.indicator_id: r for r in report.results}
    assert by_id["vix_level"].reading is not None
    assert by_id["vix_vs_vix3m"].problem is not None
    assert "VIX3M" in by_id["vix_vs_vix3m"].problem.what


def test_a_ratio_with_no_shared_day_is_a_problem_for_that_indicator_only(
    conn: sqlite3.Connection,
) -> None:
    old = csv_file(("06/01/2026", "20"))
    report = service(
        conn, FakeTransport(router=router({"VIX": ok(VIX), "VIX3M": ok(old)}))
    ).refresh(EXPECTED, LEVELS)
    by_id = {r.indicator_id: r for r in report.results}
    assert by_id["vix_level"].reading is not None
    assert by_id["vix_vs_vix3m"].problem is not None
    assert "both files share" in by_id["vix_vs_vix3m"].problem.what


def test_an_indicator_without_levels_is_reported_and_not_fetched(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(queue=[])
    levels: dict[str, Threshold] = {}
    report = service(conn, transport).refresh({"vix_level": "volatility"}, levels)
    assert transport.calls == []
    problem = report.results[0].problem
    assert problem is not None and "[risk.thresholds.vix_level]" in problem.text()


def test_nothing_to_do_when_no_cboe_indicator_is_expected(conn: sqlite3.Connection) -> None:
    transport = FakeTransport(queue=[])
    report = service(conn, transport).refresh({"hy_spread": "credit"}, LEVELS)
    assert report.results == () and transport.calls == []
