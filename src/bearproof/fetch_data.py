"""Run every collector once and print a plain-language report (the ``fetch-data`` task).

This module is the wiring: it reads the settings and keys, builds a rate-limited HTTP
client for each provider, then refreshes prices for the holdings, the official exchange
rates, the economy and credit indicators from FRED and the volatility indicators from Cboe
(the ones the owner's indicator profile expects). The services it calls already keep the
last good value when a fetch fails, so a failing provider never blanks anything; here the
outcome is written out so the owner can read it. Keys are only handed to the connectors and
never printed.

Every step writes a run record (when it ran and whether everything updated), so the app
can show when data was last collected. ``--if-due`` runs only the collectors whose
scheduled time has passed (see ``bearproof.schedule``); it is meant to be started every
few minutes by cron or a systemd timer and does nothing when nothing is due.

``python -m bearproof.fetch_data`` exits with 0 when the run completed (even if a
provider had problems, which are reported), and with 1 when it could not run at all or
a step failed unexpectedly.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bearproof.asof import format_as_of
from bearproof.connectors.alphavantage import NAME as ALPHAVANTAGE_NAME
from bearproof.connectors.alphavantage import AlphaVantageClient
from bearproof.connectors.cboe import CboeClient
from bearproof.connectors.cboe_indicators import CBOE_INDICATORS
from bearproof.connectors.cboe_service import CboeReport, CboeService
from bearproof.connectors.fred import FredClient
from bearproof.connectors.fred_indicators import FRED_INDICATORS
from bearproof.connectors.fred_service import FredReport, FredService
from bearproof.connectors.fx import NbpClient
from bearproof.connectors.fx_service import FxReport, FxService
from bearproof.connectors.gpw import NAME as GPW_NAME
from bearproof.connectors.gpw import USER_AGENT as GPW_USER_AGENT
from bearproof.connectors.gpw import GpwArchiveClient
from bearproof.connectors.http import (
    BytesTransport,
    HttpClient,
    RateLimiter,
    RetryPolicy,
    Sleeper,
    Transport,
    UrllibBytesTransport,
    UrllibTransport,
)
from bearproof.connectors.price_service import PriceResult, PriceService, RefreshReport
from bearproof.connectors.prices import (
    US_EXCHANGES,
    FinnhubClient,
    PriceProvider,
    Quote,
    StooqClient,
)
from bearproof.db import DatabaseError, HoldingsRepository, connect, migrate
from bearproof.db.bars import BarStore
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.status import CollectorRun, Outcome, RunStatusStore
from bearproof.messages import Message, missing_key
from bearproof.risk.profile import Profile, ProfileError, RiskSetup, apply_profile, load_profile
from bearproof.schedule import (
    CBOE_COLLECTOR,
    FRED_COLLECTOR,
    FX_COLLECTOR,
    PRICES_PREFIX,
    SCORE_COLLECTOR,
    due_collectors,
    exchange_of,
    latest_close_day,
    prices_collector,
)
from bearproof.score_now import ScoreReport, run_score
from bearproof.settings import Secrets, Settings, SettingsError, load_secrets, load_settings
from bearproof.tickers import EXCHANGES, Listing

FINNHUB_KEY_NAME = "BEARPROOF_FINNHUB_API_KEY"
FRED_KEY_NAME = "BEARPROOF_FRED_API_KEY"
ALPHAVANTAGE_KEY_NAME = "BEARPROOF_ALPHAVANTAGE_API_KEY"
# Exchanges whose end-of-day prices come from Alpha Vantage.
ALPHAVANTAGE_EXCHANGES = frozenset({"TSX", "LSE", "XETRA"})

# Reads the owner's private indicator profile (``None`` when there is none).
ProfileLoader = Callable[[], Profile | None]


@dataclass(frozen=True)
class FetchReport:
    """What one run did. ``text()`` is the plain-language version."""

    holdings_count: int
    prices: RefreshReport | None = None
    fx: FxReport | None = None
    fred: FredReport | None = None
    cboe: CboeReport | None = None
    score: ScoreReport | None = None
    # Setup notes and unexpected failures that belong to no single holding.
    notes: tuple[Message, ...] = ()
    # True when a step crashed for a reason we did not anticipate.
    failed: bool = False
    skipped_holdings: tuple[str, ...] = field(default=())
    # False when a scheduled run had no reason to touch that part.
    ran_prices: bool = True
    ran_fx: bool = True
    ran_fred: bool = False
    ran_cboe: bool = False
    ran_score: bool = False

    def text(self) -> str:
        lines: list[str] = []
        if self.ran_prices:
            lines += self._price_lines()
        if self.ran_fx:
            lines += ([""] if lines else []) + self._fx_lines()
        if self.ran_fred:
            lines += ([""] if lines else []) + _indicator_lines(
                "Economy and credit", "FRED", self.fred
            )
        if self.ran_cboe:
            lines += ([""] if lines else []) + _indicator_lines("Volatility", "Cboe", self.cboe)
        if self.ran_score:
            lines += ([""] if lines else []) + self._score_lines()
        for note in self.notes:
            lines += ["", note.text()]
        return "\n".join(lines).strip() + "\n"

    def _price_lines(self) -> list[str]:
        lines = ["Prices"]
        if self.prices is None:
            lines.append("  Not updated this time (see below).")
            return lines
        results = self.prices.results
        if not results:
            lines.append("  No holdings to price yet.")
        else:
            fresh = sum(1 for r in results if r.problem is None)
            lines.append(f"  {fresh} of {len(results)} prices are up to date.")
        reasons = list(self.prices.provider_problems.values())
        for r in results:
            if r.problem is None:
                continue
            what = r.problem.what
            for reason in reasons:
                what = what.replace(reason, "")
            sentence = " ".join(f"{what} {r.problem.effect}".split())
            lines.append(f"  {r.listing.ticker} ({r.listing.exchange}): {sentence}")
        for source, reason in self.prices.provider_problems.items():
            lines.append(f"  {source}: {reason}")
        for name in self.skipped_holdings:
            lines.append(
                f"  {name}: skipped because its exchange is not supported yet. "
                "Edit the holding to use a supported exchange."
            )
        return lines

    def _score_lines(self) -> list[str]:
        if self.score is None:
            return ["Risk score", "  Not worked out this time (see below)."]
        return ["Risk score", "  " + self.score.summary()]

    def _fx_lines(self) -> list[str]:
        lines = ["Exchange rates"]
        fx = self.fx
        if fx is None:
            lines.append("  Not updated this time (see below).")
            return lines
        if fx.latest is None:
            lines.append("  No rates saved yet.")
        else:
            lines.append(f"  Official rates of {_day(fx.latest)} are the newest saved.")
        if fx.saved:
            noun = "rate was" if fx.saved == 1 else "rates were"
            lines.append(f"  {fx.saved} new {noun} saved.")
        if fx.problem is not None:
            lines.append("  " + fx.problem.text())
        return lines


def _indicator_lines(
    title: str, provider: str, report: FredReport | CboeReport | None
) -> list[str]:
    """The report section of one indicator source (FRED or Cboe)."""
    lines = [title]
    if report is None:
        lines.append("  Not updated this time (see below).")
        return lines
    lines.append(f"  {report.updated} of {len(report.results)} indicators are up to date.")
    for r in report.results:
        if r.problem is None:
            continue
        what = r.problem.what
        if report.provider_problem:
            what = what.replace(report.provider_problem, "")
        sentence = " ".join(f"{what} {r.problem.effect}".split())
        if r.problem.next_step.startswith("Add a [risk."):
            sentence += f" What to do: {r.problem.next_step}"
        lines.append(f"  {sentence}")
    if report.provider_problem:
        lines.append(f"  {provider}: {report.provider_problem}")
    return lines


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def listings_from_holdings(conn: sqlite3.Connection) -> tuple[list[Listing], list[str]]:
    """Listings to price (one per holding, watch-only included) and unsupported tickers."""
    listings: list[Listing] = []
    skipped: list[str] = []
    for holding in HoldingsRepository(conn).list_all():
        if holding.exchange not in EXCHANGES:
            skipped.append(f"{holding.ticker} ({holding.exchange})")
            continue
        listings.append(Listing(holding.ticker, holding.ticker, holding.exchange))
    return listings, skipped


def build_http(
    transport: Transport, settings: Settings, per_minute: int, sleep: Sleeper
) -> HttpClient:
    c = settings.connectors
    return HttpClient(
        transport,
        RateLimiter(per_minute, 60.0, sleep=sleep),
        policy=RetryPolicy(c.max_retries, c.retry_backoff_seconds, c.retry_backoff_max_seconds),
        timeout=c.request_timeout_seconds,
        sleep=sleep,
    )


def _alphavantage_key_missing() -> Message:
    return Message(
        f"The key called {ALPHAVANTAGE_KEY_NAME} is not set.",
        "Prices for holdings in Toronto, London and Xetra are not fetched; the last price "
        "you entered by hand stays in use.",
        f"Add {ALPHAVANTAGE_KEY_NAME} to your .env file and restart, or enter these prices "
        "by hand.",
    )


def _alphavantage_client(
    http: HttpClient, key: str, store: PriceStore, settings: Settings
) -> AlphaVantageClient:
    """The Alpha Vantage client with its daily allowance and its "already have it" check."""
    per_day = settings.connectors.alphavantage_max_requests_per_day
    delay = timedelta(minutes=settings.schedule.prices_after_close_minutes)

    def requests_left(now: datetime) -> int:
        return per_day - store.raw_count_since(ALPHAVANTAGE_NAME, now - timedelta(days=1))

    def saved_close(listing: Listing, now: datetime) -> Quote | None:
        saved = store.latest(listing.ticker, listing.exchange)
        if (
            saved is not None
            and saved.source == ALPHAVANTAGE_NAME
            and saved.as_of.date() >= latest_close_day(listing.exchange, now, delay)
        ):
            return saved
        return None

    return AlphaVantageClient(
        http, key, store.save_raw, requests_left=requests_left, current=saved_close
    )


def _gpw_client(
    transport: BytesTransport, settings: Settings, store: PriceStore, bars: BarStore, sleep: Sleeper
) -> GpwArchiveClient:
    """The Warsaw archive client: one download a day, what was kept is read before any request."""
    delay = timedelta(minutes=settings.schedule.prices_after_close_minutes)

    def saved(request: str) -> tuple[int, str] | None:
        return store.latest_raw(GPW_NAME, request)

    def previous_close(listing: Listing, day: date) -> Decimal | None:
        earlier = [b for b in bars.bars(listing.ticker, listing.exchange, 5) if b.day < day]
        return earlier[-1].close if earlier else None

    return GpwArchiveClient(
        transport,
        RateLimiter(settings.connectors.gpw_max_requests_per_minute, 60.0, sleep=sleep),
        session_day=lambda now: latest_close_day("GPW", now, delay),
        saved=saved,
        raw_sink=store.save_raw,
        previous_close=previous_close,
        timeout=max(settings.connectors.request_timeout_seconds, 30.0),
    )


def _unexpected(step: str, exc: Exception) -> Message:
    return Message(
        f"{step} stopped because of an unexpected problem ({type(exc).__name__}).",
        "Nothing was removed; the last saved values stay in use.",
        "Run the check again. If it keeps happening, report it as a bug (without any keys).",
    )


def _profile_problem(exc: ProfileError) -> Message:
    return Message(
        str(exc),
        "Economy, credit and volatility figures were not updated this time.",
        "Fix the indicator profile file named above, then run the check again.",
    )


def _price_outcome(results: Sequence[PriceResult]) -> tuple[Outcome, str]:
    fresh = sum(1 for r in results if r.problem is None)
    outcome: Outcome = "ok" if fresh == len(results) else "problem"
    return outcome, f"{fresh} of {len(results)} prices are up to date."


def _fx_outcome(fx: FxReport) -> tuple[Outcome, str]:
    if fx.problem is not None:
        return "problem", fx.problem.what
    if fx.latest is None:
        return "problem", "No exchange rates are saved yet."
    return "ok", f"Official rates of {_day(fx.latest)} are the newest saved."


def _fred_outcome(fred: FredReport) -> tuple[Outcome, str]:
    outcome: Outcome = "ok" if fred.updated == len(fred.results) else "problem"
    return outcome, f"{fred.updated} of {len(fred.results)} indicators are up to date."


def _cboe_outcome(cboe: CboeReport) -> tuple[Outcome, str]:
    outcome: Outcome = "ok" if cboe.updated == len(cboe.results) else "problem"
    return outcome, f"{cboe.updated} of {len(cboe.results)} indicators are up to date."


def _score_outcome(report: ScoreReport) -> tuple[Outcome, str]:
    if report.record.shown_total is None:
        return "problem", report.summary()
    return "ok", report.summary()


def risk_setup(settings: Settings, profile: ProfileLoader) -> RiskSetup:
    """The settings with the owner's private profile applied (raises ``ProfileError``)."""
    return apply_profile(settings.risk, profile())


def has_fred_indicators(setup: RiskSetup) -> bool:
    return any(name in FRED_INDICATORS for name in setup.expected)


def has_cboe_indicators(setup: RiskSetup) -> bool:
    return any(name in CBOE_INDICATORS for name in setup.expected)


def run_fetch(
    conn: sqlite3.Connection,
    settings: Settings,
    secrets: Secrets,
    transport: Transport,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Sleeper,
    only: Collection[str] | None = None,
    profile: ProfileLoader = load_profile,
    archive_transport: BytesTransport | None = None,
) -> FetchReport:
    """Refresh prices for the holdings, then the exchange rates and the FRED and Cboe indicators.

    Writes to ``conn``. ``only`` names the collectors to run (``"fx"``, ``"fred"``, ``"cboe"``
    and ``"prices:<exchange>"``); the default runs everything. ``profile`` reads the owner's
    private indicator profile, which decides which FRED and Cboe indicators are wanted. Each
    collector that runs leaves a record in the run history.
    """
    timezone = settings.general.timezone
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise SettingsError(
            f"The time zone '{timezone}' in your settings is not known. "
            "Use a name like Europe/Warsaw."
        ) from None
    listings, skipped = listings_from_holdings(conn)
    run_prices = only is None or any(c.startswith(PRICES_PREFIX) for c in only)
    run_fx = only is None or FX_COLLECTOR in only
    if only is not None:
        listings = [x for x in listings if prices_collector(x.exchange) in only]
    prices_store = PriceStore(conn)
    status = RunStatusStore(conn)
    notes: list[Message] = []
    failed = False

    prices: RefreshReport | None = None
    if run_prices:
        if (
            listings
            and not secrets.finnhub_api_key
            and any(x.exchange in US_EXCHANGES for x in listings)
        ):
            notes.append(missing_key(FINNHUB_KEY_NAME))
        if not secrets.alphavantage_api_key and any(
            x.exchange in ALPHAVANTAGE_EXCHANGES for x in listings
        ):
            notes.append(_alphavantage_key_missing())
        providers: list[PriceProvider] = [
            FinnhubClient(
                build_http(
                    transport, settings, settings.connectors.finnhub_max_requests_per_minute, sleep
                ),
                secrets.finnhub_api_key,
                prices_store.save_raw,
            ),
            _alphavantage_client(
                build_http(
                    transport,
                    settings,
                    settings.connectors.alphavantage_max_requests_per_minute,
                    sleep,
                ),
                secrets.alphavantage_api_key,
                prices_store,
                settings,
            ),
            *(
                [
                    _gpw_client(
                        archive_transport,
                        settings,
                        prices_store,
                        BarStore(conn),
                        sleep,
                    )
                ]
                if archive_transport is not None
                else []
            ),
            StooqClient(
                build_http(
                    transport, settings, settings.connectors.stooq_max_requests_per_minute, sleep
                ),
                prices_store.save_raw,
            ),
        ]
        started = clock()
        try:
            prices = PriceService(
                providers, prices_store, timezone, clock, bars=BarStore(conn)
            ).refresh(listings)
        except Exception as exc:  # one broken step must not stop the exchange rates
            notes.append(_unexpected("The price update", exc))
            failed = True
        finished = clock()
        for code in sorted({x.exchange for x in listings}):
            if prices is None:
                outcome: Outcome = "failed"
                summary = "The price update stopped because of an unexpected problem."
            else:
                outcome, summary = _price_outcome(
                    [r for r in prices.results if r.listing.exchange == code]
                )
            status.record(CollectorRun(prices_collector(code), started, finished, outcome, summary))

    fx: FxReport | None = None
    if run_fx:
        nbp_http = build_http(
            transport, settings, settings.connectors.nbp_max_requests_per_minute, sleep
        )
        started = clock()
        try:
            fx = FxService(
                NbpClient(nbp_http, prices_store.save_raw),
                FxStore(conn),
                timezone,
                settings.fx.backfill_days,
                settings.fx.stale_after_days,
                clock,
            ).refresh()
        except Exception as exc:
            notes.append(_unexpected("The exchange-rate update", exc))
            failed = True
        if fx is None:
            fx_outcome: Outcome = "failed"
            fx_summary = "The exchange-rate update stopped because of an unexpected problem."
        else:
            fx_outcome, fx_summary = _fx_outcome(fx)
        status.record(CollectorRun(FX_COLLECTOR, started, clock(), fx_outcome, fx_summary))

    run_fred = only is None or FRED_COLLECTOR in only
    run_cboe = only is None or CBOE_COLLECTOR in only
    setup: RiskSetup | None = None
    if run_fred or run_cboe:
        try:
            setup = risk_setup(settings, profile)
        except ProfileError as exc:
            notes.append(_profile_problem(exc))
            failed = True

    fred: FredReport | None = None
    if run_fred:
        started = clock()
        fred_outcome: Outcome = "failed"
        fred_summary = "The economy and credit update stopped because of an unexpected problem."
        if setup is None:
            fred_summary = "The indicator profile could not be used."
        elif not has_fred_indicators(setup):
            run_fred = False  # the profile expects nothing from FRED
        elif not secrets.fred_api_key:
            notes.append(missing_key(FRED_KEY_NAME))
            fred_outcome, fred_summary = "problem", "The FRED key is not set."
        else:
            try:
                fred = FredService(
                    FredClient(
                        build_http(
                            transport,
                            settings,
                            settings.connectors.fred_max_requests_per_minute,
                            sleep,
                        ),
                        secrets.fred_api_key,
                        prices_store.save_raw,
                    ),
                    ReadingStore(conn),
                    clock,
                    bars=BarStore(conn),
                    market_days=settings.liquidity.beta_days + 1,
                ).refresh(setup.expected, setup.risk.thresholds)
            except Exception as exc:
                notes.append(_unexpected("The economy and credit update", exc))
                failed = True
            else:
                fred_outcome, fred_summary = _fred_outcome(fred)
        if run_fred:
            status.record(
                CollectorRun(FRED_COLLECTOR, started, clock(), fred_outcome, fred_summary)
            )

    cboe: CboeReport | None = None
    if run_cboe:
        started = clock()
        cboe_outcome: Outcome = "failed"
        cboe_summary = "The volatility update stopped because of an unexpected problem."
        if setup is None:
            cboe_summary = "The indicator profile could not be used."
        elif not has_cboe_indicators(setup):
            run_cboe = False  # the profile expects nothing from Cboe
        else:
            try:
                cboe = CboeService(
                    CboeClient(
                        build_http(
                            transport,
                            settings,
                            settings.connectors.cboe_max_requests_per_minute,
                            sleep,
                        ),
                        prices_store.save_raw,
                    ),
                    ReadingStore(conn),
                    clock,
                ).refresh(setup.expected, setup.risk.thresholds)
            except Exception as exc:
                notes.append(_unexpected("The volatility update", exc))
                failed = True
            else:
                cboe_outcome, cboe_summary = _cboe_outcome(cboe)
        if run_cboe:
            status.record(
                CollectorRun(CBOE_COLLECTOR, started, clock(), cboe_outcome, cboe_summary)
            )

    # The score reads only stored readings, so it follows any run that touched the indicators.
    score: ScoreReport | None = None
    run_score_step = setup is not None and (run_fred or run_cboe)
    if run_score_step:
        started = clock()
        score_outcome: Outcome = "failed"
        score_summary = "The risk score stopped because of an unexpected problem."
        try:
            score = run_score(conn, settings, clock=clock, profile=profile)
        except (SettingsError, ProfileError) as exc:
            notes.append(Message(str(exc), "No risk score was worked out this time."))
            failed = True
        except Exception as exc:
            notes.append(_unexpected("The risk score", exc))
            failed = True
        else:
            score_outcome, score_summary = _score_outcome(score)
        status.record(CollectorRun(SCORE_COLLECTOR, started, clock(), score_outcome, score_summary))

    return FetchReport(
        len(listings),
        prices,
        fx,
        fred,
        cboe,
        score,
        tuple(notes),
        failed,
        tuple(skipped),
        run_prices,
        run_fx,
        run_fred,
        run_cboe,
        run_score_step,
    )


def _collector_name(collector: str) -> str:
    exchange = exchange_of(collector)
    if collector == FRED_COLLECTOR:
        return "Economy and credit"
    if collector == CBOE_COLLECTOR:
        return "Volatility"
    if collector == SCORE_COLLECTOR:
        return "Risk score"
    return "Exchange rates" if exchange is None else f"Prices ({exchange})"


_OUTCOME_WORDS: dict[str, str] = {
    "ok": "all updated",
    "problem": "finished with problems",
    "failed": "did not complete",
}


def status_lines(runs: Sequence[CollectorRun], timezone: str, now: datetime) -> list[str]:
    """One plain line per collector: how its latest run went and when."""
    return [
        f"  {_collector_name(r.collector)}: {_OUTCOME_WORDS[r.outcome]} "
        f"({format_as_of(r.finished_at, timezone, now)}). {r.summary}"
        for r in runs
    ]


def run_due(
    conn: sqlite3.Connection,
    settings: Settings,
    secrets: Secrets,
    transport: Transport,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Sleeper,
    profile: ProfileLoader = load_profile,
    archive_transport: BytesTransport | None = None,
) -> tuple[FetchReport | None, str]:
    """Run only what is due. Returns the report (``None`` if nothing was due) and the text.

    The FRED check is scheduled only when a key is set and the profile expects a FRED
    indicator; the Cboe check needs no key and is scheduled when the profile expects a Cboe
    indicator. A profile that cannot be read still schedules both, so the problem is reported.
    """
    now = clock()
    listings, _ = listings_from_holdings(conn)
    try:
        setup = risk_setup(settings, profile)
        fred_wanted, cboe_wanted = has_fred_indicators(setup), has_cboe_indicators(setup)
    except ProfileError:
        fred_wanted = cboe_wanted = True
    due = due_collectors(
        settings.schedule,
        RunStatusStore(conn),
        now,
        {x.exchange for x in listings},
        fred=fred_wanted and bool(secrets.fred_api_key),
        cboe=cboe_wanted,
    )
    if not due:
        lines = ["Nothing is due right now."]
        recent = status_lines(RunStatusStore(conn).latest_runs(), settings.general.timezone, now)
        if recent:
            lines += ["", "Latest runs", *recent]
        return None, "\n".join(lines) + "\n"
    report = run_fetch(
        conn,
        settings,
        secrets,
        transport,
        clock=clock,
        sleep=sleep,
        only={item.collector for item in due},
        profile=profile,
        archive_transport=archive_transport,
    )
    return report, report.text()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fetch-data", description="Fetch prices, exchange rates and risk indicators once."
    )
    parser.add_argument(
        "--if-due",
        action="store_true",
        help="run only what is scheduled and not yet done (for cron or a timer)",
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        secrets = load_secrets()
        conn = connect(secrets.database_url)
        migrate(conn)
        archive = UrllibBytesTransport(GPW_USER_AGENT)
        if args.if_due:
            report, text = run_due(
                conn,
                settings,
                secrets,
                UrllibTransport(),
                sleep=time.sleep,
                archive_transport=archive,
            )
        else:
            report = run_fetch(
                conn,
                settings,
                secrets,
                UrllibTransport(),
                sleep=time.sleep,
                archive_transport=archive,
            )
            text = report.text()
    except (SettingsError, DatabaseError) as exc:
        print(f"Could not fetch data. {exc}", file=sys.stderr)
        return 1
    print(text, end="")
    return 1 if report is not None and report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
