"""Run every collector once and print a plain-language report (the ``fetch-data`` task).

This module is the wiring: it reads the settings and keys, builds a rate-limited HTTP
client for each provider, then refreshes prices for the holdings and the official
exchange rates. The services it calls already keep the last good value when a fetch
fails, so a failing provider never blanks anything; here the outcome is written out so
the owner can read it. Keys are only handed to the connectors and never printed.

``python -m bearproof.fetch_data`` exits with 0 when the run completed (even if a
provider had problems, which are reported), and with 1 when it could not run at all or
a step failed unexpectedly.
"""

from __future__ import annotations

import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bearproof.connectors.fx import NbpClient
from bearproof.connectors.fx_service import FxReport, FxService
from bearproof.connectors.http import (
    HttpClient,
    RateLimiter,
    RetryPolicy,
    Sleeper,
    Transport,
    UrllibTransport,
)
from bearproof.connectors.price_service import PriceService, RefreshReport
from bearproof.connectors.prices import US_EXCHANGES, FinnhubClient, PriceProvider, StooqClient
from bearproof.db import DatabaseError, HoldingsRepository, connect, migrate
from bearproof.db.fx import FxStore
from bearproof.db.prices import PriceStore
from bearproof.messages import Message, missing_key
from bearproof.settings import Secrets, Settings, SettingsError, load_secrets, load_settings
from bearproof.tickers import EXCHANGES, Listing

FINNHUB_KEY_NAME = "BEARPROOF_FINNHUB_API_KEY"


@dataclass(frozen=True)
class FetchReport:
    """What one run did. ``text()`` is the plain-language version."""

    holdings_count: int
    prices: RefreshReport | None = None
    fx: FxReport | None = None
    # Setup notes and unexpected failures that belong to no single holding.
    notes: tuple[Message, ...] = ()
    # True when a step crashed for a reason we did not anticipate.
    failed: bool = False
    skipped_holdings: tuple[str, ...] = field(default=())

    def text(self) -> str:
        lines: list[str] = []
        lines += self._price_lines()
        lines += self._fx_lines()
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

    def _fx_lines(self) -> list[str]:
        lines = ["", "Exchange rates"]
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


def _unexpected(step: str, exc: Exception) -> Message:
    return Message(
        f"{step} stopped because of an unexpected problem ({type(exc).__name__}).",
        "Nothing was removed; the last saved values stay in use.",
        "Run the check again. If it keeps happening, report it as a bug (without any keys).",
    )


def run_fetch(
    conn: sqlite3.Connection,
    settings: Settings,
    secrets: Secrets,
    transport: Transport,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Sleeper,
) -> FetchReport:
    """Refresh prices for every holding, then the exchange rates. Writes to ``conn``."""
    timezone = settings.general.timezone
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise SettingsError(
            f"The time zone '{timezone}' in your settings is not known. "
            "Use a name like Europe/Warsaw."
        ) from None
    listings, skipped = listings_from_holdings(conn)
    prices_store = PriceStore(conn)
    notes: list[Message] = []
    failed = False

    prices: RefreshReport | None = None
    if (
        listings
        and not secrets.finnhub_api_key
        and any(x.exchange in US_EXCHANGES for x in listings)
    ):
        notes.append(missing_key(FINNHUB_KEY_NAME))
    providers: list[PriceProvider] = [
        FinnhubClient(
            build_http(
                transport, settings, settings.connectors.finnhub_max_requests_per_minute, sleep
            ),
            secrets.finnhub_api_key,
            prices_store.save_raw,
        ),
        StooqClient(
            build_http(
                transport, settings, settings.connectors.stooq_max_requests_per_minute, sleep
            ),
            prices_store.save_raw,
        ),
    ]
    try:
        prices = PriceService(providers, prices_store, timezone, clock).refresh(listings)
    except Exception as exc:  # one broken step must not stop the exchange rates
        notes.append(_unexpected("The price update", exc))
        failed = True

    fx: FxReport | None = None
    nbp_http = build_http(
        transport, settings, settings.connectors.nbp_max_requests_per_minute, sleep
    )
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

    return FetchReport(len(listings), prices, fx, tuple(notes), failed, tuple(skipped))


def main() -> int:
    try:
        settings = load_settings()
        secrets = load_secrets()
        conn = connect(secrets.database_url)
        migrate(conn)
        report = run_fetch(conn, settings, secrets, UrllibTransport(), sleep=time.sleep)
    except (SettingsError, DatabaseError) as exc:
        print(f"Could not fetch data. {exc}", file=sys.stderr)
        return 1
    print(report.text(), end="")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
