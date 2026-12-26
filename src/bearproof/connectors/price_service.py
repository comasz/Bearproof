"""Refresh prices for a list of listings, keeping the last good value when a fetch fails.

For each listing the providers are tried in order. A failed fetch never blanks a price:
the last stored quote is returned and marked stale, with a plain-language explanation.
A provider that fails in a way that will repeat (bad key, blocked access, rate limit) is
skipped for the rest of the run, so one problem is reported once and not once per holding.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from bearproof.asof import format_as_of
from bearproof.connectors.http import ConnectorError
from bearproof.connectors.prices import PriceProvider, Quote
from bearproof.db.bars import BarStore
from bearproof.db.prices import PriceStore
from bearproof.manual_prices import MANUAL_SOURCE
from bearproof.messages import Message
from bearproof.tickers import Listing


@dataclass(frozen=True)
class PriceResult:
    listing: Listing
    quote: Quote | None
    # True when ``quote`` is the last good value because today's fetch failed.
    stale: bool
    problem: Message | None = None


@dataclass(frozen=True)
class RefreshReport:
    results: tuple[PriceResult, ...]
    # One plain-language reason per provider that was switched off for this run.
    provider_problems: dict[str, str] = field(default_factory=dict)

    @property
    def quotes(self) -> dict[tuple[str, str], Quote]:
        return {(r.listing.ticker, r.listing.exchange): r.quote for r in self.results if r.quote}


class PriceService:
    def __init__(
        self,
        providers: Sequence[PriceProvider],
        store: PriceStore,
        timezone: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        bars: BarStore | None = None,
    ) -> None:
        self._bars = bars
        self._providers = tuple(providers)
        self._store = store
        self._timezone = timezone
        self._clock = clock

    def refresh(self, listings: Iterable[Listing]) -> RefreshReport:
        disabled: dict[str, str] = {}
        results: list[PriceResult] = []
        for listing in listings:
            results.append(self._refresh_one(listing, disabled))
        return RefreshReport(tuple(results), disabled)

    def _refresh_one(self, listing: Listing, disabled: dict[str, str]) -> PriceResult:
        reasons: list[str] = []
        for provider in self._providers:
            if not provider.supports(listing):
                continue
            if provider.name in disabled:
                reasons.append(disabled[provider.name])
                continue
            now = self._clock()
            try:
                quote = provider.fetch(listing, now)
            except ConnectorError as exc:
                reasons.append(exc.plain)
                if exc.systemic:
                    disabled[provider.name] = exc.plain
                continue
            self._store.save_quote(quote, now)
            if self._bars is not None and quote.history:
                self._bars.save_bars(
                    listing.ticker, listing.exchange, quote.history, provider.name, now
                )
            return PriceResult(listing, quote, stale=False)
        return self._fallback(listing, reasons)

    def _fallback(self, listing: Listing, reasons: list[str]) -> PriceResult:
        retry = "Nothing, unless this lasts more than a day. The check will retry by itself."
        if reasons:
            what = f"The price of {listing.ticker} could not be updated. " + " ".join(reasons)
        else:
            what = f"There is no free price source for {listing.ticker} on {listing.exchange} yet."
            retry = "Nothing for now. A price source for this exchange will be added later."
        last = self._store.latest(listing.ticker, listing.exchange)
        if last is None:
            effect = (
                "No earlier price is saved, so this holding is left out of the "
                "portfolio value for now."
            )
            return PriceResult(listing, None, stale=False, problem=Message(what, effect, retry))
        if last.end_of_day:
            label = f"the close of {last.as_of.day} {last.as_of:%b}"
        else:
            label = format_as_of(last.as_of, self._timezone, self._clock())
        if last.source == MANUAL_SOURCE:
            effect = f"Showing the price you entered by hand, {label}."
            if not reasons:
                effect += " It stays until you enter a newer one."
                retry = "Enter a new price when you want to refresh it."
        else:
            effect = f"Showing the last good price, {label}. It may be out of date."
        return PriceResult(listing, last, stale=True, problem=Message(what, effect, retry))
