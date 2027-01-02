import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof.connectors.cboe_indicators import CBOE_INDICATORS
from bearproof.connectors.fred_indicators import FRED_INDICATORS
from bearproof.connectors.http import ConnectorError, Response
from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.bars import BarStore
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.db.status import CollectorRun, RunStatusStore
from bearproof.fetch_data import listings_from_holdings, run_due, run_fetch
from bearproof.risk.liquidity import DailyBar
from bearproof.risk.profile import Profile, ProfileError, parse_profile
from bearproof.settings import Secrets, load_settings
from tests.fakes import FakeBytesTransport, FakeClock, FakeTransport, file_ok, ok
from tests.test_gpw import HEADINGS, make_xls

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
AV_KEY = "dummy-alphavantage-value"


def alphavantage_body(newest: str = "2026-12-07") -> str:
    """Made-up daily bars for any symbol: the newest dated ``newest``, close 12.5."""
    last = date.fromisoformat(newest)
    bars = {
        last.isoformat(): {"4. close": "12.5000", "5. volume": "900"},
        (last - timedelta(days=3)).isoformat(): {"4. close": "12.0000", "5. volume": "800"},
    }
    return json.dumps({"Time Series (Daily)": bars})


def fred_body(newest: str = "3.50") -> str:
    """Twenty-five made-up daily figures, newest first, the newest being ``newest``."""
    rows = [
        {"date": f"2026-12-{7 - i:02d}" if i < 7 else f"2026-11-{37 - i:02d}", "value": "3.00"}
        for i in range(25)
    ]
    rows[0]["value"] = newest
    return json.dumps({"observations": rows})


def profile_with(*kept: str):
    """A profile that leaves only the named FRED and Cboe indicators (none by default)."""
    gone = sorted((set(FRED_INDICATORS) | set(CBOE_INDICATORS)) - set(kept))
    text = "remove_indicators = [" + ", ".join(f'"{name}"' for name in gone) + "]"
    return lambda: parse_profile(text, "a test profile")


WITHOUT_FRED = profile_with()


def cboe_file(*closes: str) -> str:
    """A tiny Cboe-style file with made-up closes, oldest first, on consecutive days."""
    rows = [f"12/{i + 1:02d}/2026,0,0,0,{close}" for i, close in enumerate(closes)]
    return "\n".join(["DATE,OPEN,HIGH,LOW,CLOSE", *rows]) + "\n"


VIX_FILE = cboe_file("18.0", "19.0", "21.5")
VIX3M_FILE = cboe_file("20.0", "20.5", "21.0")


def router(
    *,
    finnhub: Response | ConnectorError | None = None,
    stooq: Response | ConnectorError | None = None,
    fred: Response | ConnectorError | None = None,
    cboe: Response | ConnectorError | None = None,
    alphavantage: Response | ConnectorError | None = None,
):
    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "alphavantage" in url:
            return alphavantage or ok(alphavantage_body())
        if "cboe" in url:
            return cboe or ok(VIX3M_FILE if "VIX3M" in url else VIX_FILE)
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


def run(conn, transport: FakeTransport, key: str = KEY, archive=None):
    fake = FakeClock()
    return run_fetch(
        conn,
        load_settings(),
        Secrets(finnhub_api_key=key),
        transport,
        clock=lambda: NOW,
        sleep=fake.sleep,
        profile=WITHOUT_FRED,
        archive_transport=archive,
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
    # Stooq's two made-up days are kept as history; Finnhub sends only a quote.
    assert [b.close for b in BarStore(conn).bars("DEF", "GPW")] == [
        Decimal("10.0"),
        Decimal("10.5"),
    ]
    assert BarStore(conn).bars("ABC", "NASDAQ") == []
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


def test_sp500_closes_are_kept_for_beta() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    run_fred(conn, transport, profile=profile_with("sp500_vs_50d"))
    closes = BarStore(conn).closes("SP500")
    assert len(closes) == 25  # all the made-up fixture rows
    wanted = [c for c in transport.calls if "stlouisfed" in c.url]
    assert wanted[0].params["limit"] == str(load_settings().liquidity.beta_days + 11)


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
    assert outcomes(conn) == {"fred": "ok", "fx": "ok", "score": "problem"}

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


# --- volatility indicators (Cboe) ---


def run_cboe(
    conn,
    transport: FakeTransport,
    profile=None,
    only=None,
    settings=None,
    secrets: Secrets | None = None,
    now: datetime = NOW,
):
    return run_fetch(
        conn,
        settings or load_settings(),
        secrets or Secrets(finnhub_api_key=KEY),
        transport,
        clock=lambda: now,
        sleep=FakeClock().sleep,
        only=only,
        profile=profile or profile_with("vix_level", "vix_vs_vix3m"),
    )


def cboe_calls(transport: FakeTransport) -> list[str]:
    return sorted(c.url.rsplit("/", 1)[1] for c in transport.calls if "cboe" in c.url)


def test_cboe_indicators_are_fetched_stored_and_reported_without_a_key() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_cboe(conn, transport)
    assert "Volatility\n  2 of 2 indicators are up to date." in report.text()
    assert cboe_calls(transport) == ["VIX3M_History.csv", "VIX_History.csv"]
    reading = ReadingStore(conn).latest("vix_level")
    assert reading is not None and reading.value == Decimal("21.5")
    run_record = RunStatusStore(conn).last_run("cboe")
    assert run_record and run_record.outcome == "ok"
    assert run_record.summary == "2 of 2 indicators are up to date."
    assert not report.failed and report.ran_cboe


def test_only_the_files_the_profile_needs_are_requested() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_cboe(conn, transport, profile=profile_with("vix_level"))
    assert cboe_calls(transport) == ["VIX_History.csv"]
    assert "1 of 1 indicators are up to date." in report.text()


def test_one_missing_file_does_not_stop_the_other_indicator() -> None:
    conn = setup()

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "VIX3M" in url:
            return ConnectorError("The data provider could not be reached.")
        return router()(url, params)

    report = run_cboe(conn, FakeTransport(router=route))
    text = report.text()
    assert "1 of 2 indicators are up to date." in text
    assert "The VIX compared with the 3-month VIX could not be updated." in text
    assert ReadingStore(conn).latest("vix_level") is not None
    assert ReadingStore(conn).latest("vix_vs_vix3m") is None
    run_record = RunStatusStore(conn).last_run("cboe")
    assert run_record and run_record.outcome == "problem"


def test_a_block_is_reported_once_and_stops_further_requests() -> None:
    conn = setup()
    blocked = ConnectorError("Cboe is not letting automated downloads through right now.")
    blocked = ConnectorError(blocked.plain, systemic=True)
    transport = FakeTransport(router=router(cboe=blocked))
    report = run_cboe(conn, transport)
    text = report.text()
    assert text.count("Cboe is not letting automated downloads through right now.") == 1
    assert "0 of 2 indicators are up to date." in text
    assert len(cboe_calls(transport)) == 1


def test_cboe_requests_follow_the_request_limit_setting(monkeypatch) -> None:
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
        settings, connectors=replace(settings.connectors, cboe_max_requests_per_minute=3)
    )
    run_cboe(setup(), FakeTransport(router=router()), only={"cboe"}, settings=slow)
    assert limits == [(3, 60.0)]


def test_a_profile_without_cboe_indicators_skips_the_step_quietly() -> None:
    conn = setup()
    transport = FakeTransport(router=router())
    report = run_cboe(conn, transport, profile=WITHOUT_FRED)
    assert cboe_calls(transport) == []
    assert "Volatility" not in report.text()
    assert RunStatusStore(conn).last_run("cboe") is None
    assert not report.ran_cboe


def test_a_crash_in_the_cboe_step_is_recorded_and_never_shows_details() -> None:
    conn = setup()

    def route(url: str, params: Mapping[str, str]) -> Response | ConnectorError:
        if "cboe" in url:
            raise RuntimeError("boom")
        return router()(url, params)

    report = run_cboe(conn, FakeTransport(router=route))
    text = report.text()
    assert report.failed
    assert "The volatility update stopped because of an unexpected problem" in text
    assert "boom" not in text
    run_record = RunStatusStore(conn).last_run("cboe")
    assert run_record and run_record.outcome == "failed" and "boom" not in run_record.summary
    assert FxStore(conn).count() == 1


def test_only_cboe_runs_when_only_cboe_is_named() -> None:
    conn = setup(ABC)
    transport = FakeTransport(router=router())
    report = run_cboe(conn, transport, only={"cboe"})
    assert [c for c in transport.calls if "finnhub" in c.url or "nbp" in c.url] == []
    assert report.text().startswith("Volatility")
    assert not report.ran_prices and not report.ran_fx and not report.ran_fred


def test_an_unusable_profile_is_explained_once_for_both_indicator_steps() -> None:
    conn = setup(ABC)

    def broken() -> Profile | None:
        raise ProfileError("The profile 'profile.toml' could not be read: bad line.")

    transport = FakeTransport(router=router())
    report = run_cboe(conn, transport, profile=broken)
    text = report.text()
    assert report.failed
    assert text.count("The profile 'profile.toml' could not be read: bad line.") == 1
    assert PriceStore(conn).latest("ABC", "NASDAQ") is not None
    assert FxStore(conn).count() == 1
    assert outcomes(conn)["cboe"] == "failed" and outcomes(conn)["fred"] == "failed"
    assert cboe_calls(transport) == []


def test_both_indicator_sources_run_in_one_pass_in_order() -> None:
    conn = setup()
    secrets = Secrets(finnhub_api_key=KEY, fred_api_key=FRED_KEY)
    profile = profile_with("yield_2y", "vix_level")
    report = run_cboe(conn, FakeTransport(router=router()), profile=profile, secrets=secrets)
    text = report.text()
    assert text.index("Exchange rates") < text.index("Economy and credit")
    assert text.index("Economy and credit") < text.index("Volatility")
    assert outcomes(conn) == {"fx": "ok", "fred": "ok", "cboe": "ok", "score": "problem"}


def test_due_run_includes_cboe_without_any_key_then_has_nothing_to_do() -> None:
    conn = setup()
    now = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)  # after 17:30 in New York
    profile = profile_with("vix_level")
    report, text = due(conn, FakeTransport(router=router()), now, Secrets(), profile)
    assert report is not None and report.ran_cboe
    assert "1 of 1 indicators are up to date." in text
    assert outcomes(conn) == {"cboe": "ok", "fx": "ok", "score": "problem"}

    again = FakeTransport(router=router())
    report, text = due(conn, again, now + timedelta(minutes=10), Secrets(), profile)
    assert report is None and again.calls == []
    assert "Volatility: all updated" in text


def test_due_run_waits_for_the_us_close() -> None:
    conn = setup()
    # Monday's run is done; Tuesday 16:00 in New York is before the 17:30 check.
    RunStatusStore(conn).record(
        CollectorRun(
            "cboe",
            datetime(2026, 12, 7, 23, 0, tzinfo=UTC),
            datetime(2026, 12, 7, 23, 1, tzinfo=UTC),
            "ok",
            "done",
        )
    )
    early = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
    profile = profile_with("vix_level")
    report, _ = due(conn, FakeTransport(router=router()), early, Secrets(), profile)
    assert report is not None and not report.ran_cboe
    late = datetime(2026, 12, 8, 22, 45, tzinfo=UTC)
    report, _ = due(conn, FakeTransport(router=router()), late, Secrets(), profile)
    assert report is not None and report.ran_cboe


def test_due_run_leaves_cboe_alone_when_the_profile_expects_none() -> None:
    conn = setup()
    now = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    report, _ = due(conn, FakeTransport(router=router()), now, Secrets(), WITHOUT_FRED)
    assert report is not None and not report.ran_cboe
    assert "cboe" not in outcomes(conn)


def test_due_run_with_an_unusable_profile_still_reports_the_problem_for_cboe() -> None:
    conn = setup()
    now = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)

    def broken() -> Profile | None:
        raise ProfileError("The profile file 'x.toml' was not found.")

    report, text = due(conn, FakeTransport(router=router()), now, Secrets(), broken)
    assert report is not None and report.failed
    assert "The profile file 'x.toml' was not found." in text
    assert outcomes(conn)["cboe"] == "failed"


# --- Toronto, London and Xetra prices (Alpha Vantage) ---

GHI = Holding("GHI", "LSE", "GBP", Decimal("3"))
JKL = Holding("JKL", "TSX", "CAD", Decimal("4"))
MNO = Holding("MNO", "XETRA", "EUR", Decimal("6"))


def run_av(conn, transport: FakeTransport, key: str = AV_KEY, now: datetime = NOW, settings=None):
    return run_fetch(
        conn,
        settings or load_settings(),
        Secrets(finnhub_api_key=KEY, alphavantage_api_key=key),
        transport,
        clock=lambda: now,
        sleep=FakeClock().sleep,
        only={"prices:LSE", "prices:TSX", "prices:XETRA"},
        profile=WITHOUT_FRED,
    )


def av_calls(transport: FakeTransport) -> list[str]:
    return [c.params["symbol"] for c in transport.calls if "alphavantage" in c.url]


def with_av_limit(per_day: int):
    from dataclasses import replace

    settings = load_settings()
    return replace(
        settings, connectors=replace(settings.connectors, alphavantage_max_requests_per_day=per_day)
    )


def test_toronto_london_and_xetra_prices_come_from_alpha_vantage() -> None:
    conn = setup(GHI, JKL, MNO)
    transport = FakeTransport(router=router())
    report = run_av(conn, transport)
    assert sorted(av_calls(transport)) == ["GHI.LON", "JKL.TRT", "MNO.DEX"]
    assert not [c for c in transport.calls if "stooq" in c.url]
    assert "3 of 3 prices are up to date." in report.text()
    quote = PriceStore(conn).latest("GHI", "LSE")
    assert quote and quote.source == "Alpha Vantage" and quote.price == Decimal("12.5")
    assert outcomes(conn) == {"prices:LSE": "ok", "prices:TSX": "ok", "prices:XETRA": "ok"}


def test_the_alpha_vantage_key_is_never_saved_or_shown() -> None:
    conn = setup(GHI)
    transport = FakeTransport(router=router())
    report = run_av(conn, transport)
    assert KEY not in report.text() and AV_KEY not in report.text()
    assert AV_KEY not in "\n".join(conn.iterdump())
    assert AV_KEY not in repr(Secrets(alphavantage_api_key=AV_KEY))
    assert PriceStore(conn).raw_count("Alpha Vantage") == 1


def test_a_missing_key_is_explained_and_nothing_is_requested() -> None:
    conn = setup(GHI)
    transport = FakeTransport(router=router())
    report = run_av(conn, transport, key="")
    assert av_calls(transport) == [] and not [c for c in transport.calls if "stooq" in c.url]
    text = report.text()
    assert "BEARPROOF_ALPHAVANTAGE_API_KEY" in text and "enter these prices by hand" in text
    assert "GHI (LSE)" in text
    assert outcomes(conn) == {"prices:LSE": "problem"}


def test_no_note_without_a_key_when_no_holding_needs_it() -> None:
    conn = setup(ABC, DEF)
    report = run(conn, FakeTransport(router=router()))
    assert "ALPHAVANTAGE" not in report.text()


def test_a_price_that_is_already_the_newest_close_costs_no_request() -> None:
    conn = setup(GHI)
    run_av(conn, FakeTransport(router=router()))
    again = FakeTransport(router=router())
    report = run_av(conn, again, now=NOW + timedelta(hours=1))
    assert av_calls(again) == []
    assert "1 of 1 prices are up to date." in report.text()


def test_an_older_price_is_requested_again() -> None:
    conn = setup(GHI)
    run_av(conn, FakeTransport(router=router(alphavantage=ok(alphavantage_body("2026-12-04")))))
    again = FakeTransport(router=router())
    run_av(conn, again, now=NOW + timedelta(hours=1))
    assert av_calls(again) == ["GHI.LON"]


def test_after_the_next_close_the_saved_price_is_requested_again() -> None:
    conn = setup(GHI)
    run_av(conn, FakeTransport(router=router()))  # Tuesday 15:00 UTC: Monday's close is newest
    evening = FakeTransport(router=router(alphavantage=ok(alphavantage_body("2026-12-08"))))
    run_av(conn, evening, now=NOW + timedelta(hours=3))  # past Tuesday's close plus 30 minutes
    assert av_calls(evening) == ["GHI.LON"]
    quote = PriceStore(conn).latest("GHI", "LSE")
    assert quote and quote.as_of.date().isoformat() == "2026-12-08"


def test_the_daily_allowance_is_shared_across_runs_and_reported_once() -> None:
    conn = setup(GHI, JKL, MNO)
    transport = FakeTransport(router=router())
    report = run_av(conn, transport, settings=with_av_limit(2))
    assert len(av_calls(transport)) == 2
    text = report.text()
    assert text.count("allowance") == 1
    assert "2 of 3 prices are up to date." in text
    # The same day, a second run has nothing left to spend.
    later = FakeTransport(router=router())
    run_av(conn, later, now=NOW + timedelta(hours=2), settings=with_av_limit(2))
    assert av_calls(later) == []


def test_requests_older_than_a_day_do_not_count_against_the_allowance() -> None:
    conn = setup(GHI)
    store = PriceStore(conn)
    for _ in range(2):
        store.save_raw("Alpha Vantage", "daily OLD.LON", 200, "{}", NOW - timedelta(hours=25))
    transport = FakeTransport(router=router())
    run_av(conn, transport, settings=with_av_limit(2))
    assert len(av_calls(transport)) == 1
    store.save_raw("Alpha Vantage", "daily OLD.LON", 200, "{}", NOW - timedelta(hours=3))
    # Recent requests do: the allowance is 2, one was used just now and one three hours ago.
    other = setup(JKL)
    for _ in range(2):
        PriceStore(other).save_raw("Alpha Vantage", "x", 200, "{}", NOW - timedelta(hours=3))
    blocked = FakeTransport(router=router())
    run_av(other, blocked, settings=with_av_limit(2))
    assert av_calls(blocked) == []


def test_a_limit_notice_is_reported_once_and_stops_further_requests() -> None:
    conn = setup(GHI, JKL, MNO)
    notice = ok(json.dumps({"Information": "Our standard API rate limit is 25 requests per day."}))
    transport = FakeTransport(router=router(alphavantage=notice))
    report = run_av(conn, transport)
    assert len(av_calls(transport)) == 1
    text = report.text()
    assert text.count("Alpha Vantage is limiting requests") == 1
    assert "0 of 3 prices are up to date." in text
    assert "rate limit is 25" not in text
    assert outcomes(conn)["prices:LSE"] == "problem"


def test_a_failed_price_keeps_the_last_good_one_marked_out_of_date() -> None:
    conn = setup(GHI)
    run_av(conn, FakeTransport(router=router(alphavantage=ok(alphavantage_body("2026-12-01")))))
    bad = ok(json.dumps({"Error Message": "Invalid API call."}))
    report = run_av(
        conn, FakeTransport(router=router(alphavantage=bad)), now=NOW + timedelta(days=2)
    )
    assert "GHI (LSE)" in report.text() and "last good price" in report.text()
    quote = PriceStore(conn).latest("GHI", "LSE")
    assert quote and quote.as_of.date().isoformat() == "2026-12-01"


def test_alpha_vantage_requests_follow_the_request_limit_setting(monkeypatch) -> None:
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
        settings, connectors=replace(settings.connectors, alphavantage_max_requests_per_minute=3)
    )
    run_av(setup(GHI), FakeTransport(router=router()), settings=slow)
    assert (3, 60.0) in limits


def test_due_run_fetches_london_prices_after_the_close_and_then_waits() -> None:
    conn = setup(GHI)
    secrets = Secrets(alphavantage_api_key=AV_KEY)
    # Tuesday 18:00 UTC is after the London close plus the 30 minute delay.
    evening = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    transport = FakeTransport(router=router())
    report, text = due(conn, transport, evening, secrets)
    assert report is not None and "1 of 1 prices are up to date." in text
    assert av_calls(transport) == ["GHI.LON"]
    again = FakeTransport(router=router())
    report, text = due(conn, again, evening + timedelta(minutes=10), secrets)
    assert report is None and again.calls == []


# --- the risk score after the indicator collectors ---


def volatility_only(*kept: str):
    """A profile where only the volatility group carries weight, so the score has a total."""
    gone = sorted((set(FRED_INDICATORS) | set(CBOE_INDICATORS)) - set(kept))
    groups = list(load_settings().risk.weights)
    text = (
        "remove_indicators = ["
        + ", ".join(f'"{name}"' for name in gone)
        + "]\n[weights]\n"
        + "\n".join(f"{g} = {100 if g == 'volatility' else 0}" for g in groups)
        + "\n"
    )
    return lambda: parse_profile(text, "a test profile")


def saved_days(conn) -> list[date]:
    return [
        score.day for score in RiskHistoryStore(conn).between(date(2026, 1, 1), date(2026, 12, 31))
    ]


def test_the_score_is_worked_out_and_kept_after_the_indicators() -> None:
    conn = setup()
    # The made-up Cboe closes end on 3 December, so the readings are still current on the 4th.
    day = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    report = run_cboe(
        conn, FakeTransport(router=router()), profile=volatility_only("vix_level"), now=day
    )
    assert report.ran_score and report.score is not None and not report.failed
    text = report.text()
    assert text.index("Volatility") < text.index("Risk score")
    assert (
        "Risk score for 4 Dec 2026: 50 out of 100, Elevated. 1 of 1 indicators available." in text
    )
    record = RunStatusStore(conn).last_run("score")
    assert record is not None and record.outcome == "ok"
    assert record.summary.startswith("Risk score for 4 Dec 2026: ")
    assert saved_days(conn) == [date(2026, 12, 4)]


def test_a_score_with_too_little_data_is_a_problem_not_a_failure() -> None:
    conn = setup()
    report = run_cboe(conn, FakeTransport(router=router()), profile=profile_with("vix_level"))
    assert report.ran_score and not report.failed
    record = RunStatusStore(conn).last_run("score")
    assert record is not None and record.outcome == "problem"
    assert "not available" in record.summary
    assert "Risk score for 8 Dec 2026: not available." in report.text()


def test_no_score_is_worked_out_when_no_indicator_collector_ran() -> None:
    conn = setup(ABC)
    report = run(conn, FakeTransport(router=router()))
    assert not report.ran_score and report.score is None
    assert "Risk score" not in report.text()
    assert "score" not in outcomes(conn)
    assert saved_days(conn) == []

    report = run_cboe(conn, FakeTransport(router=router()), only={"fx"})
    assert not report.ran_score
    assert "score" not in outcomes(conn)


def test_a_profile_that_expects_no_indicator_source_leaves_the_score_alone() -> None:
    conn = setup()
    report = run_cboe(conn, FakeTransport(router=router()), profile=WITHOUT_FRED)
    assert not report.ran_score
    assert "score" not in outcomes(conn)


def test_an_unusable_profile_is_reported_once_and_no_score_is_attempted() -> None:
    conn = setup()

    def broken() -> Profile | None:
        raise ProfileError("The profile 'profile.toml' could not be read: bad line.")

    report = run_cboe(conn, FakeTransport(router=router()), profile=broken)
    assert not report.ran_score
    assert "score" not in outcomes(conn)
    assert report.text().count("bad line.") == 1


def test_a_score_that_crashes_is_reported_and_leaves_a_failed_record(monkeypatch) -> None:
    from bearproof import fetch_data

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(fetch_data, "run_score", boom)
    conn = setup()
    report = run_cboe(conn, FakeTransport(router=router()), profile=volatility_only("vix_level"))
    text = report.text()
    assert report.failed and report.score is None
    assert "The risk score stopped because of an unexpected problem (RuntimeError)." in text
    assert "secret detail" not in text
    assert "Not worked out this time" in text
    assert outcomes(conn)["score"] == "failed"
    assert outcomes(conn)["cboe"] == "ok"


def test_a_later_scheduled_run_updates_the_same_day_and_does_not_double_it() -> None:
    conn = setup()
    now = datetime(2026, 12, 8, 23, 0, tzinfo=UTC)
    profile = volatility_only("vix_level")
    report, _ = due(conn, FakeTransport(router=router()), now, Secrets(), profile)
    assert report is not None and report.ran_score
    assert len(saved_days(conn)) == 1
    again = FakeTransport(router=router())
    report, text = due(conn, again, now + timedelta(minutes=10), Secrets(), profile)
    assert report is None and again.calls == []  # the score is not a collector of its own
    assert "Risk score: " in text
    assert len(saved_days(conn)) == 1


def test_the_score_is_not_run_when_only_prices_are_due() -> None:
    conn = setup(ABC)
    RunStatusStore(conn)  # no earlier runs: prices and rates are due, no indicator step applies
    report, _ = due(conn, FakeTransport(router=router()), NOW)
    assert report is not None and not report.ran_score


# --- Warsaw prices from the exchange's price archive ------------------------------------------

ARCHIVE_ROBOTS = file_ok(b"User-agent: *\nDisallow: /pub/NEWCONNECT/DI/EUROSNACK\n")


def archive_file(day: str = "2026-12-07"):
    rows = [
        list(HEADINGS),
        [day, "DEF", "PLDEF0000012", "PLN", 10.0, 11.0, 9.5, 10.8, 2.857, 700.0, 9.0, 7.0],
    ]
    return file_ok(make_xls(rows))


def test_a_warsaw_holding_is_priced_from_the_archive_before_stooq_is_tried() -> None:
    conn = setup(DEF)
    transport = FakeTransport(router=router())
    archive = FakeBytesTransport([ARCHIVE_ROBOTS, archive_file()])
    report = run(conn, transport, archive=archive)
    quote = PriceStore(conn).latest("DEF", "GPW")
    assert quote and quote.source == "GPW archive" and quote.price == Decimal("10.8")
    assert quote.end_of_day and quote.as_of.date() == date(2026, 12, 7)
    assert not [c for c in transport.calls if "stooq" in c.url]
    assert "1 of 1 prices are up to date." in report.text()
    # The day's figures are kept as history, and the downloaded day is kept as text.
    assert [b.close for b in BarStore(conn).bars("DEF", "GPW")] == [Decimal("10.8")]
    kept = PriceStore(conn).latest_raw("GPW archive", "session 2026-12-07")
    assert kept is not None and kept[0] == 200 and "PLDEF0000012" in kept[1]


def test_a_second_run_the_same_day_does_not_download_again() -> None:
    conn = setup(DEF)
    archive = FakeBytesTransport([ARCHIVE_ROBOTS, archive_file()])
    run(conn, FakeTransport(router=router()), archive=archive)
    assert len(archive.calls) == 2
    again = FakeBytesTransport([])
    run(conn, FakeTransport(router=router()), archive=again)
    assert again.calls == []
    # A holding added later the same day is priced from what was kept.
    HoldingsRepository(conn).add(Holding("DEF2", "GPW", "PLN"))
    run(conn, FakeTransport(router=router()), archive=again)
    assert again.calls == []


def test_a_refused_download_is_explained_not_retried_and_stooq_is_the_fallback() -> None:
    conn = setup(DEF)
    archive = FakeBytesTransport([ARCHIVE_ROBOTS, file_ok(b"", 403)])
    report = run(conn, FakeTransport(router=router()), archive=archive)
    assert "refused the download" in report.text()
    quote = PriceStore(conn).latest("DEF", "GPW")
    assert quote is not None and quote.source == "Stooq"
    assert PriceStore(conn).latest_raw("GPW archive", "session 2026-12-07") is not None
    again = FakeBytesTransport([])
    run(conn, FakeTransport(router=router()), archive=again)
    assert again.calls == []


def test_the_previous_close_comes_from_the_kept_history() -> None:
    conn = setup(DEF)
    BarStore(conn).save_bars(
        "DEF",
        "GPW",
        [DailyBar(date(2026, 12, 4), Decimal("10"), Decimal("9"), Decimal("10.0"), 100)],
        "GPW archive",
        NOW,
    )
    archive = FakeBytesTransport([ARCHIVE_ROBOTS, archive_file()])
    run(conn, FakeTransport(router=router()), archive=archive)
    quote = PriceStore(conn).latest("DEF", "GPW")
    assert quote and quote.previous_close == Decimal("10.0")
