import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.fx import NbpClient
from bearproof.connectors.fx_service import FxService
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from bearproof.db import connect, migrate
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.valuation import MissingRateError
from tests.fakes import FakeClock, FakeTransport, ok

# Tuesday 8 December 2026, 16:00 in Warsaw.
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def table(day: str, **mids: float) -> dict[str, object]:
    return {
        "table": "A",
        "no": f"n/{day}",
        "effectiveDate": day,
        "rates": [{"currency": "x", "code": c, "mid": m} for c, m in mids.items()],
    }


def make(
    *answers: object, clock: datetime = NOW, stale_after: int = 5
) -> tuple[FxService, FxStore, FakeTransport]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    store = FxStore(conn)
    transport = FakeTransport(list(answers))  # type: ignore[arg-type]
    fake = FakeClock()
    http = HttpClient(
        transport,
        RateLimiter(1000, 1, clock=fake, sleep=fake.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=fake.sleep,
    )
    raw = PriceStore(conn)
    service = FxService(
        NbpClient(http, raw.save_raw), store, "Europe/Warsaw", 90, stale_after, lambda: clock
    )
    return service, store, transport


def good(*tables: dict[str, object]):
    return ok(json.dumps(list(tables)))


def test_first_run_backfills_history() -> None:
    service, store, transport = make(
        good(table("2026-12-04", USD=4.1, EUR=4.25), table("2026-12-07", USD=4.12, EUR=4.26))
    )
    report = service.refresh()
    assert (report.saved, report.latest, report.stale, report.problem) == (
        4,
        date(2026, 12, 7),
        False,
        None,
    )
    assert transport.calls[0].url.endswith("/tables/A/2026-09-09/2026-12-08/")
    assert store.count() == 4


def test_later_run_fetches_only_what_is_new() -> None:
    service, store, transport = make(
        good(table("2026-12-04", USD=4.1)), good(table("2026-12-07", USD=4.12))
    )
    service.refresh()
    report = service.refresh()
    assert transport.calls[1].url.endswith("/tables/A/2026-12-05/2026-12-08/")
    assert report.saved == 1 and report.latest == date(2026, 12, 7)


def test_nothing_new_is_fine_and_quiet() -> None:
    service, _, transport = make(good(table("2026-12-04", USD=4.1)), ok("none", status=404))
    service.refresh()
    report = service.refresh()
    assert report.saved == 0 and report.problem is None and not report.stale


def test_already_up_to_date_makes_no_request() -> None:
    service, _, transport = make(good(table("2026-12-08", USD=4.1)))
    service.refresh()
    report = service.refresh()
    assert len(transport.calls) == 1
    assert report.latest == date(2026, 12, 8) and report.problem is None


def test_failure_keeps_stored_rates_and_explains() -> None:
    service, store, _ = make(
        good(table("2026-12-07", USD=4.12)),
        ConnectorError("The data provider could not be reached.", retryable=True),
    )
    service.refresh()
    report = service.refresh()
    assert report.saved == 0 and report.latest == date(2026, 12, 7) and not report.stale
    assert report.problem is not None
    text = report.problem.text()
    assert "could not be reached" in text and "7 Dec" in text
    assert "out of date" not in text
    assert store.count() == 1


def test_failure_with_nothing_stored_says_so() -> None:
    service, _, _ = make(ConnectorError("The data provider could not be reached."))
    report = service.refresh()
    assert report.latest is None and report.stale
    assert report.problem is not None
    assert "No exchange rates are saved yet" in report.problem.text()
    assert service.rates("PLN") is None


def test_old_rates_are_marked_stale_even_without_an_error() -> None:
    service, _, _ = make(good(table("2026-11-27", USD=4.0)), ok("none", status=404))
    first = service.refresh()
    assert first.stale and first.problem is not None
    assert "out of date" in first.problem.text()
    second = service.refresh()
    assert second.stale and second.problem is not None
    assert "no new rates since 27 Nov" in second.problem.text()


def test_a_long_weekend_gap_is_not_stale() -> None:
    # Friday's table seen on Tuesday: four days, inside the default limit of five.
    service, _, _ = make(good(table("2026-12-04", USD=4.1)))
    report = service.refresh()
    assert not report.stale and report.problem is None


def test_empty_first_answer_leaves_nothing_stored() -> None:
    service, _, _ = make(ok("none", status=404))
    report = service.refresh()
    assert report.latest is None and report.stale
    assert report.problem is not None and "no new rates yet" in report.problem.text()


def test_today_follows_the_configured_timezone() -> None:
    # 23:30 UTC on 7 Dec is already 8 Dec in Warsaw, so 8 Dec is the end of the range.
    late = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)
    service, _, transport = make(ok("none", status=404), clock=late)
    service.refresh()
    assert transport.calls[0].url.endswith("/2026-12-08/")


def test_rates_for_zloty_base() -> None:
    service, _, _ = make(good(table("2026-12-07", USD=4.0, EUR=4.5)))
    service.refresh()
    fx = service.rates("PLN")
    assert fx is not None
    assert fx.rate_to_base("USD") == Decimal("4.0")
    assert fx.rate_to_base("PLN") == 1
    assert fx.as_of == datetime(2026, 12, 7, tzinfo=UTC)


def test_rates_for_another_base_are_cross_rates() -> None:
    service, _, _ = make(good(table("2026-12-07", USD=4.0, EUR=5.0)))
    service.refresh()
    fx = service.rates("EUR")
    assert fx is not None
    assert fx.rate_to_base("USD") == Decimal("0.8")
    assert fx.rate_to_base("PLN") == Decimal("0.2")
    assert fx.to_base(Decimal(100), "EUR") == 100


def test_unknown_base_currency_is_explained() -> None:
    service, _, _ = make(good(table("2026-12-07", USD=4.0)))
    service.refresh()
    with pytest.raises(MissingRateError, match="XYZ"):
        service.rates("XYZ")
