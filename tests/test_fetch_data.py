import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.http import ConnectorError, Response
from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.db.status import RunStatusStore
from bearproof.fetch_data import listings_from_holdings, run_due, run_fetch
from bearproof.settings import Secrets, load_settings
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
KEY = "dummy-finnhub-value"

FINNHUB_BODY = json.dumps({"c": 12.5, "pc": 12.0, "t": 1796738400})
STOOQ_CSV = (
    "Date,Open,High,Low,Close,Volume\n2026-12-04,9,10,9,10.0,100\n2026-12-07,10,11,10,10.5,200\n"
)
NBP_BODY = json.dumps(
    [
        {
            "table": "A",
            "no": "n/1",
            "effectiveDate": "2026-12-07",
            "rates": [{"currency": "x", "code": "USD", "mid": 4.1}],
        }
    ]
)


def router(
    *,
    finnhub: Response | ConnectorError | None = None,
    stooq: Response | ConnectorError | None = None,
):
    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "finnhub" in url:
            return finnhub or ok(FINNHUB_BODY)
        if "stooq" in url:
            return stooq or ok(STOOQ_CSV)
        if "nbp" in url:
            return ok(NBP_BODY)
        raise AssertionError(f"unexpected address {url}")

    return route


def setup(*holdings: Holding):
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    repo = HoldingsRepository(conn)
    for h in holdings:
        repo.add(h)
    return conn


def run(conn, transport: FakeTransport, key: str = KEY):
    fake = FakeClock()
    return run_fetch(
        conn,
        load_settings(),
        Secrets(finnhub_api_key=key),
        transport,
        clock=lambda: NOW,
        sleep=fake.sleep,
    )


ABC = Holding("ABC", "NASDAQ", "USD", Decimal("2"))
DEF = Holding("DEF", "GPW", "PLN", Decimal("5"))


def test_prices_and_rates_are_fetched_and_stored() -> None:
    conn = setup(ABC, DEF)
    report = run(conn, FakeTransport(router=router()))
    store = PriceStore(conn)
    abc, dfe = store.latest("ABC", "NASDAQ"), store.latest("DEF", "GPW")
    assert abc and abc.source == "Finnhub" and abc.price == Decimal("12.5")
    assert dfe and dfe.source == "Stooq" and dfe.price == Decimal("10.5")
    assert FxStore(conn).count() == 1
    assert store.raw_count() == 3
    text = report.text()
    assert "2 of 2 prices are up to date." in text
    assert "7 Dec 2026" in text
    assert "1 new rate was saved." in text
    assert not report.failed


def test_key_goes_in_the_header_and_never_into_the_report_or_database() -> None:
    conn = setup(ABC)
    transport = FakeTransport(router=router())
    report = run(conn, transport)
    finnhub_calls = [c for c in transport.calls if "finnhub" in c.url]
    assert finnhub_calls[0].headers == {"X-Finnhub-Token": KEY}
    assert KEY not in report.text()
    dump = "\n".join(conn.iterdump())
    assert KEY not in dump
    assert KEY not in repr(Secrets(finnhub_api_key=KEY))


def test_blocked_provider_is_reported_once_and_last_price_is_kept() -> None:
    conn = setup(DEF, Holding("GHI", "GPW", "PLN"))
    # An earlier good price exists for DEF only.
    first = run(conn, FakeTransport(router=router()))
    assert first.prices is not None
    blocked = ok("<html>check your browser</html>")
    transport = FakeTransport(router=router(stooq=blocked))
    # Make a second run on a later day so the stored quote is the "last good" one.
    report = run(conn, transport)
    text = report.text()
    assert text.count("asking for a browser check") == 1
    assert "0 of 2 prices are up to date." in text
    assert "Showing the last good price" in text
    stooq_calls = [c for c in transport.calls if "stooq" in c.url]
    assert len(stooq_calls) == 1
    kept = PriceStore(conn).latest("DEF", "GPW")
    assert kept and kept.price == Decimal("10.5")


def test_missing_finnhub_key_is_explained_and_us_falls_back_to_stooq() -> None:
    conn = setup(ABC)
    transport = FakeTransport(router=router())
    report = run(conn, transport, key="")
    assert not [c for c in transport.calls if "finnhub" in c.url]
    assert "BEARPROOF_FINNHUB_API_KEY" in report.text()
    quote = PriceStore(conn).latest("ABC", "NASDAQ")
    assert quote and quote.source == "Stooq"


def test_no_holdings_still_refreshes_rates() -> None:
    conn = setup()
    report = run(conn, FakeTransport(router=router()))
    text = report.text()
    assert "No holdings to price yet." in text
    assert FxStore(conn).count() == 1


def test_rate_outage_does_not_stop_prices() -> None:
    conn = setup(ABC)

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "nbp" in url:
            return ConnectorError("The data provider could not be reached.")
        return router()(url, params)

    report = run(conn, FakeTransport(router=route))
    text = report.text()
    assert "1 of 1 prices are up to date." in text
    assert "New exchange rates could not be fetched" in text
    assert not report.failed


def test_unexpected_crash_in_one_step_is_reported_and_other_step_runs() -> None:
    conn = setup(ABC)

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "finnhub" in url:
            raise RuntimeError("boom")
        return router()(url, params)

    report = run(conn, FakeTransport(router=route))
    text = report.text()
    assert report.failed
    assert "The price update stopped because of an unexpected problem (RuntimeError)." in text
    assert "boom" not in text
    assert FxStore(conn).count() == 1


def test_unsupported_exchange_is_skipped_with_a_plain_note() -> None:
    conn = setup(ABC)
    conn.execute(
        "INSERT INTO holdings (ticker, exchange, currency, created_at, updated_at) "
        "VALUES ('ZZZ', 'MOON', 'USD', 'x', 'x')"
    )
    listings, skipped = listings_from_holdings(conn)
    assert [x.ticker for x in listings] == ["ABC"]
    assert skipped == ["ZZZ (MOON)"]


def test_bad_time_zone_is_a_plain_settings_error() -> None:
    from dataclasses import replace

    from bearproof.settings import SettingsError

    conn = setup()
    settings = load_settings()
    bad = replace(settings, general=replace(settings.general, timezone="Mars/Base"))
    with pytest.raises(SettingsError, match="not known"):
        run_fetch(conn, bad, Secrets(), FakeTransport(router=router()), sleep=FakeClock().sleep)


# --- run records and the schedule ---


def outcomes(conn) -> dict[str, str]:
    return {r.collector: r.outcome for r in RunStatusStore(conn).latest_runs()}


def test_every_collector_that_ran_leaves_a_record() -> None:
    conn = setup(ABC, DEF)
    run(conn, FakeTransport(router=router()))
    assert outcomes(conn) == {"fx": "ok", "prices:GPW": "ok", "prices:NASDAQ": "ok"}
    last = RunStatusStore(conn).last_run("prices:GPW")
    assert last and last.started_at == NOW
    assert last.summary == "1 of 1 prices are up to date."
    fx = RunStatusStore(conn).last_run("fx")
    assert fx and fx.summary == "Official rates of 7 Dec 2026 are the newest saved."


def test_a_blocked_provider_marks_only_its_exchange_as_a_problem() -> None:
    conn = setup(ABC, DEF)
    blocked = ok("<html>check your browser</html>")
    run(conn, FakeTransport(router=router(stooq=blocked)))
    assert outcomes(conn) == {"fx": "ok", "prices:GPW": "problem", "prices:NASDAQ": "ok"}


def test_a_crashed_step_is_recorded_as_failed_and_the_other_step_still_records() -> None:
    conn = setup(ABC)

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "finnhub" in url:
            raise RuntimeError("boom")
        return router()(url, params)

    run(conn, FakeTransport(router=route))
    assert outcomes(conn) == {"fx": "ok", "prices:NASDAQ": "failed"}
    assert "boom" not in RunStatusStore(conn).last_run("prices:NASDAQ").summary


def test_a_rate_outage_is_recorded_as_a_problem() -> None:
    conn = setup()

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        return ConnectorError("The data provider could not be reached.")

    run(conn, FakeTransport(router=route))
    assert outcomes(conn) == {"fx": "problem"}


def test_only_the_named_collectors_run() -> None:
    conn = setup(ABC, DEF)
    transport = FakeTransport(router=router())
    report = run_fetch(
        conn,
        load_settings(),
        Secrets(finnhub_api_key=KEY),
        transport,
        clock=lambda: NOW,
        sleep=FakeClock().sleep,
        only={"prices:GPW"},
    )
    assert [c.url for c in transport.calls if "finnhub" in c.url or "nbp" in c.url] == []
    assert outcomes(conn) == {"prices:GPW": "ok"}
    assert PriceStore(conn).latest("ABC", "NASDAQ") is None
    text = report.text()
    assert "Prices" in text and "Exchange rates" not in text
    assert not report.ran_fx


def due(conn, transport: FakeTransport, now: datetime):
    return run_due(
        conn,
        load_settings(),
        Secrets(finnhub_api_key=KEY),
        transport,
        clock=lambda: now,
        sleep=FakeClock().sleep,
    )


def test_due_run_fetches_everything_once_then_has_nothing_to_do() -> None:
    conn = setup(ABC, DEF)
    first_transport = FakeTransport(router=router())
    report, text = due(conn, first_transport, NOW)
    assert report is not None and not report.failed
    assert "2 of 2 prices are up to date." in text
    assert outcomes(conn) == {"fx": "ok", "prices:GPW": "ok", "prices:NASDAQ": "ok"}

    second_transport = FakeTransport(router=router())
    report, text = due(conn, second_transport, NOW + timedelta(minutes=10))
    assert report is None
    assert second_transport.calls == []
    assert text.startswith("Nothing is due right now.")
    assert "Prices (GPW): all updated (as of 16:00). 1 of 1 prices are up to date." in text
    assert "Exchange rates: all updated" in text


def test_due_run_retries_only_what_had_a_problem_after_the_pause() -> None:
    conn = setup(ABC, DEF)
    blocked = ok("<html>check your browser</html>")
    due(conn, FakeTransport(router=router(stooq=blocked)), NOW)

    soon = FakeTransport(router=router())
    report, _ = due(conn, soon, NOW + timedelta(minutes=30))
    assert report is None and soon.calls == []

    later = FakeTransport(router=router())
    report, text = due(conn, later, NOW + timedelta(minutes=61))
    assert report is not None
    assert [c for c in later.calls if "finnhub" in c.url or "nbp" in c.url] == []
    assert "1 of 1 prices are up to date." in text
    assert "Exchange rates" not in text
    assert outcomes(conn)["prices:GPW"] == "ok"


def test_due_run_with_nothing_recorded_and_no_holdings_only_needs_the_rates() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report, text = due(conn, transport, NOW)
    assert report is not None and not report.ran_prices
    assert text.startswith("Exchange rates")
    assert outcomes(conn) == {"fx": "ok"}
