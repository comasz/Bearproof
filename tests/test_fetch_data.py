import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.fred_indicators import FRED_INDICATORS
from bearproof.connectors.http import ConnectorError, Response
from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.status import RunStatusStore
from bearproof.fetch_data import listings_from_holdings, run_due, run_fetch
from bearproof.risk.profile import Profile, ProfileError, parse_profile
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


FRED_KEY = "dummy-fred-value"


def fred_body(newest: str = "3.50") -> str:
    """Twenty-five made-up daily figures, newest first, the newest being ``newest``."""
    rows = [
        {"date": f"2026-12-{7 - i:02d}" if i < 7 else f"2026-11-{37 - i:02d}", "value": "3.00"}
        for i in range(25)
    ]
    rows[0]["value"] = newest
    return json.dumps({"observations": rows})


def profile_with(*kept: str):
    """A profile that leaves only the named FRED indicators (none by default)."""
    gone = sorted(set(FRED_INDICATORS) - set(kept))
    text = "remove_indicators = [" + ", ".join(f'"{name}"' for name in gone) + "]"
    return lambda: parse_profile(text, "a test profile")


WITHOUT_FRED = profile_with()


def router(
    *,
    finnhub: Response | ConnectorError | None = None,
    stooq: Response | ConnectorError | None = None,
    fred: Response | ConnectorError | None = None,
):
    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "stlouisfed" in url:
            return fred or ok(fred_body())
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
        profile=WITHOUT_FRED,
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
        profile=WITHOUT_FRED,
    )
    assert [c.url for c in transport.calls if "finnhub" in c.url or "nbp" in c.url] == []
    assert outcomes(conn) == {"prices:GPW": "ok"}
    assert PriceStore(conn).latest("ABC", "NASDAQ") is None
    text = report.text()
    assert "Prices" in text and "Exchange rates" not in text
    assert not report.ran_fx


def due(
    conn,
    transport: FakeTransport,
    now: datetime,
    secrets: Secrets | None = None,
    profile=WITHOUT_FRED,
):
    return run_due(
        conn,
        load_settings(),
        secrets or Secrets(finnhub_api_key=KEY),
        transport,
        clock=lambda: now,
        sleep=FakeClock().sleep,
        profile=profile,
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


# --- economy and credit indicators (FRED) ---


def run_fred(
    conn,
    transport: FakeTransport,
    profile=None,
    fred_key: str = FRED_KEY,
    only=None,
    settings=None,
):
    return run_fetch(
        conn,
        settings or load_settings(),
        Secrets(finnhub_api_key=KEY, fred_api_key=fred_key),
        transport,
        clock=lambda: NOW,
        sleep=FakeClock().sleep,
        only=only,
        profile=profile or profile_with("yield_2y", "yield_curve_10y_2y"),
    )


def test_fred_indicators_are_fetched_stored_and_reported() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_fred(conn, transport)
    text = report.text()
    assert "Economy and credit\n  2 of 2 indicators are up to date." in text
    assert sorted(c.params["series_id"] for c in transport.calls if "stlouisfed" in c.url) == [
        "DGS2",
        "T10Y2Y",
    ]
    reading = ReadingStore(conn).latest("yield_2y")
    assert reading is not None and reading.value == Decimal("3.50")
    run_record = RunStatusStore(conn).last_run("fred")
    assert run_record and run_record.outcome == "ok"
    assert run_record.summary == "2 of 2 indicators are up to date."
    assert not report.failed


def test_the_fred_key_is_never_saved_or_shown() -> None:
    conn = setup()
    report = run_fred(conn, FakeTransport(router=router()))
    assert FRED_KEY not in report.text()
    assert FRED_KEY not in "\n".join(conn.iterdump())
    assert FRED_KEY not in repr(Secrets(fred_api_key=FRED_KEY))


def test_a_missing_fred_key_is_explained_and_nothing_is_requested() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_fred(conn, transport, fred_key="")
    text = report.text()
    assert not [c for c in transport.calls if "stlouisfed" in c.url]
    assert "BEARPROOF_FRED_API_KEY" in text
    assert "Economy and credit\n  Not updated this time (see below)." in text
    run_record = RunStatusStore(conn).last_run("fred")
    assert run_record and run_record.outcome == "problem"
    assert run_record.summary == "The FRED key is not set."


def test_one_failing_series_does_not_stop_the_others() -> None:
    conn = setup()

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if params.get("series_id") == "T10Y2Y":
            return ConnectorError("The data provider could not be reached.")
        return router()(url, params)

    report = run_fred(conn, FakeTransport(router=route))
    text = report.text()
    assert "1 of 2 indicators are up to date." in text
    assert "The yield curve (10-year minus 2-year) could not be updated." in text
    assert ReadingStore(conn).latest("yield_2y") is not None
    assert ReadingStore(conn).latest("yield_curve_10y_2y") is None
    run_record = RunStatusStore(conn).last_run("fred")
    assert run_record and run_record.outcome == "problem"


def test_a_rejected_key_is_reported_once() -> None:
    conn = setup()
    rejected = ConnectorError("FRED did not accept the key.", systemic=True)
    transport = FakeTransport(router=router(fred=rejected))
    report = run_fred(conn, transport)
    text = report.text()
    assert text.count("FRED did not accept the key.") == 1
    assert "0 of 2 indicators are up to date." in text
    assert len([c for c in transport.calls if "stlouisfed" in c.url]) == 1


def test_fred_requests_follow_the_request_limit_setting(monkeypatch) -> None:
    from dataclasses import replace

    import bearproof.fetch_data as module

    limits: list[tuple[int, float]] = []

    class SpyLimiter:
        def __init__(self, max_requests: int, period: float = 60.0, **_: object) -> None:
            limits.append((max_requests, period))

        def acquire(self) -> None:
            pass

    monkeypatch.setattr(module, "RateLimiter", SpyLimiter)
    settings = load_settings()
    slow = replace(
        settings, connectors=replace(settings.connectors, fred_max_requests_per_minute=7)
    )
    run_fred(
        setup(),
        FakeTransport(router=router()),
        only={"fred"},
        settings=slow,
    )
    assert limits == [(7, 60.0)]


def test_an_unusable_profile_is_explained_and_the_rest_still_runs() -> None:
    conn = setup(ABC)

    def broken() -> Profile | None:
        raise ProfileError("The profile 'profile.toml' could not be read: bad line.")

    report = run_fred(conn, FakeTransport(router=router()), profile=broken)
    text = report.text()
    assert report.failed
    assert "The profile 'profile.toml' could not be read: bad line." in text
    assert PriceStore(conn).latest("ABC", "NASDAQ") is not None
    assert FxStore(conn).count() == 1
    run_record = RunStatusStore(conn).last_run("fred")
    assert run_record and run_record.outcome == "failed"


def test_a_profile_without_fred_indicators_skips_the_step_quietly() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_fred(conn, transport, profile=WITHOUT_FRED)
    assert not [c for c in transport.calls if "stlouisfed" in c.url]
    assert "Economy and credit" not in report.text()
    assert RunStatusStore(conn).last_run("fred") is None
    assert not report.ran_fred


def test_a_crash_in_the_fred_step_is_recorded_and_never_shows_details() -> None:
    conn = setup()

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "stlouisfed" in url:
            raise RuntimeError("boom")
        return router()(url, params)

    report = run_fred(conn, FakeTransport(router=route))
    text = report.text()
    assert report.failed
    assert "The economy and credit update stopped because of an unexpected problem" in text
    assert "boom" not in text
    run_record = RunStatusStore(conn).last_run("fred")
    assert run_record and run_record.outcome == "failed" and "boom" not in run_record.summary
    assert FxStore(conn).count() == 1


def test_only_fred_runs_when_only_fred_is_named() -> None:
    conn = setup(ABC)
    transport = FakeTransport(router=router())
    report = run_fred(conn, transport, only={"fred"})
    assert [c for c in transport.calls if "finnhub" in c.url or "nbp" in c.url] == []
    assert report.text().startswith("Economy and credit")
    assert not report.ran_prices and not report.ran_fx


def test_due_run_includes_fred_once_a_key_is_set() -> None:
    conn = setup()
    secrets = Secrets(fred_api_key=FRED_KEY)
    profile = profile_with("yield_2y")
    report, text = due(conn, FakeTransport(router=router()), NOW, secrets, profile)
    assert report is not None and report.ran_fred
    assert "1 of 1 indicators are up to date." in text
    assert outcomes(conn) == {"fred": "ok", "fx": "ok"}

    again = FakeTransport(router=router())
    report, text = due(conn, again, NOW + timedelta(minutes=10), secrets, profile)
    assert report is None and again.calls == []
    assert "Economy and credit: all updated" in text


def test_due_run_leaves_fred_alone_without_a_key_or_without_fred_indicators() -> None:
    profile = profile_with("yield_2y")
    conn = setup()
    report, _ = due(conn, FakeTransport(router=router()), NOW, Secrets(), profile)
    assert report is not None and not report.ran_fred
    assert "fred" not in outcomes(conn)

    conn = setup()
    secrets = Secrets(fred_api_key=FRED_KEY)
    report, _ = due(conn, FakeTransport(router=router()), NOW, secrets, WITHOUT_FRED)
    assert report is not None and not report.ran_fred
    assert "fred" not in outcomes(conn)


def test_due_run_with_an_unusable_profile_still_reports_the_problem() -> None:
    conn = setup()

    def broken() -> Profile | None:
        raise ProfileError("The profile file 'x.toml' was not found.")

    report, text = due(conn, FakeTransport(router=router()), NOW, Secrets(fred_api_key="k"), broken)
    assert report is not None and report.failed
    assert "The profile file 'x.toml' was not found." in text
