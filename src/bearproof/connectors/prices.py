"""Price connectors: Finnhub (US quotes) and Stooq (daily bars for Warsaw).

Each client turns one listing into a ``Quote`` or raises ``ConnectorError`` with a
plain-language reason. Raw responses go to an optional sink before anything is parsed, so
numbers can be re-checked later. Prices are exact ``Decimal`` values, in the units the
provider quotes (London prices are in pence; ``valuation`` converts them).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

from bearproof.connectors.http import ConnectorError, HttpClient, Response
from bearproof.risk.liquidity import DailyBar
from bearproof.tickers import Listing

US_EXCHANGES = frozenset({"NYSE", "NASDAQ", "ARCA"})
FINNHUB_URL = "https://finnhub.io/api/v1/quote"
STOOQ_URL = "https://stooq.com/q/d/l/"

# (source, request description, status, body, fetched_at)
RawSink = Callable[[str, str, int, str, datetime], None]


@dataclass(frozen=True)
class Quote:
    """The latest known price of one listing."""

    ticker: str
    exchange: str
    price: Decimal
    previous_close: Decimal | None
    volume: int | None
    as_of: datetime
    # True for end-of-day bars: ``as_of`` is then the start of the trading day, and the
    # dashboard should show the date, not a time of day.
    end_of_day: bool
    source: str
    # The lowest price of the day, when the provider gives it. Used for stop suggestions.
    day_low: Decimal | None = None
    # Daily bars the answer also held, oldest first, so liquidity and beta can be worked out.
    # Only complete, usable days are listed; the others are left out.
    history: tuple[DailyBar, ...] = ()

    @property
    def change_percent(self) -> Decimal | None:
        """Change since the previous close, in percent, or ``None`` when unknown."""
        if self.previous_close is None or self.previous_close == 0:
            return None
        return (self.price - self.previous_close) / self.previous_close * 100


class PriceProvider(Protocol):
    name: str

    def supports(self, listing: Listing) -> bool: ...

    def fetch(self, listing: Listing, now: datetime) -> Quote: ...


def optional_low(value: object, source: str) -> Decimal | None:
    """The day's low from a provider field, or ``None`` when it is missing or unusable.

    A low is only a helper for stop suggestions, so a missing or odd one never fails the price.
    """
    if value is None or isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        low = parse_decimal(str(value), "low", source)
    except ConnectorError:
        return None
    return low if low > 0 else None


def history_bar(
    day: date,
    high: object,
    low: object,
    close: object,
    volume: object,
    source: str,
) -> DailyBar | None:
    """One day of history from provider fields, or ``None`` when any price is unusable.

    The volume is optional: a missing or odd one gives a bar without a volume.
    """
    try:
        prices = [parse_decimal(str(v), "price", source) for v in (high, low, close)]
    except ConnectorError:
        return None
    if min(prices) <= 0 or prices[0] < prices[1]:
        return None
    count: int | None = None
    text = "" if volume is None else str(volume).strip()
    if text.replace(".", "", 1).isdigit():
        count = int(Decimal(text))
    return DailyBar(day, prices[0], prices[1], prices[2], count)


def parse_decimal(text: str, what: str, source: str) -> Decimal:
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        raise ConnectorError(f"{source} sent a {what} that is not a number.") from None
    if not value.is_finite() or value < 0:
        raise ConnectorError(f"{source} sent a {what} that makes no sense.")
    return value


class FinnhubClient:
    """US quotes from Finnhub's ``/quote`` endpoint. The key travels in a header only."""

    name = "Finnhub"

    def __init__(self, http: HttpClient, api_key: str, raw_sink: RawSink | None = None) -> None:
        self._http = http
        self._key = api_key
        self._sink = raw_sink

    def supports(self, listing: Listing) -> bool:
        # The free key covers US stocks only; other exchanges need a paid plan.
        return bool(self._key) and listing.exchange in US_EXCHANGES

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        if not self._key:
            raise ConnectorError(
                "The Finnhub key is not set, so US prices from Finnhub are skipped.",
                systemic=True,
            )
        symbol = listing.finnhub_symbol
        response = self._http.get(FINNHUB_URL, {"symbol": symbol}, {"X-Finnhub-Token": self._key})
        if self._sink is not None:
            self._sink(self.name, f"quote {symbol}", response.status, response.body, now)
        return self._parse(listing, response)

    def _parse(self, listing: Listing, response: Response) -> Quote:
        if response.status == 401:
            raise ConnectorError(
                "Finnhub did not accept the key. Check it was copied correctly.", systemic=True
            )
        if response.status == 403:
            raise ConnectorError(
                f"Your Finnhub plan does not include {listing.ticker}.", systemic=False
            )
        if response.status == 429:
            raise ConnectorError(
                "Finnhub is limiting requests right now.", retryable=True, systemic=True
            )
        if response.status != 200:
            raise ConnectorError(
                f"Finnhub had a problem (error {response.status}).", retryable=True
            )
        unreadable = ConnectorError("Finnhub sent an answer we could not read.")
        try:
            data = json.loads(response.body)
        except ValueError:
            raise unreadable from None
        if not isinstance(data, dict):
            raise unreadable
        current, previous, stamp = data.get("c"), data.get("pc"), data.get("t")
        if (
            not isinstance(current, int | float | str)
            or isinstance(current, bool)
            or not isinstance(stamp, int)
            or isinstance(stamp, bool)
        ):
            raise unreadable
        price = parse_decimal(str(current), "price", self.name)
        if price == 0 or stamp <= 0:
            raise ConnectorError(f"Finnhub has no price for {listing.ticker}.")
        prev = parse_decimal(str(previous), "previous close", self.name) if previous else None
        try:
            as_of = datetime.fromtimestamp(stamp, UTC)
        except (OverflowError, OSError, ValueError):
            raise ConnectorError("Finnhub sent a time we could not read.") from None
        return Quote(
            listing.ticker,
            listing.exchange,
            price,
            prev or None,
            None,
            as_of,
            end_of_day=False,
            source=self.name,
            day_low=optional_low(data.get("l"), self.name),
        )


_STOOQ_SUFFIX = {
    "NYSE": ".us",
    "NASDAQ": ".us",
    "ARCA": ".us",
    "GPW": ".pl",
}


def stooq_symbol(listing: Listing) -> str:
    suffix = _STOOQ_SUFFIX[listing.exchange]
    ticker = listing.ticker.lower()
    if suffix == ".us":
        ticker = ticker.replace(".", "-")
    return ticker + suffix


class StooqClient:
    """Daily bars from Stooq's CSV download; the last two bars give price and change.

    Stooq has started showing a browser check to automated downloads. We do not try to get
    around it: the client reports it in plain words and the caller falls back to other
    sources or the last good value.
    """

    name = "Stooq"
    # Calendar days of history to ask for: about a year of trading days, enough for beta.
    LOOKBACK_DAYS = 400

    def __init__(self, http: HttpClient, raw_sink: RawSink | None = None) -> None:
        self._http = http
        self._sink = raw_sink

    def supports(self, listing: Listing) -> bool:
        return listing.exchange in _STOOQ_SUFFIX

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        symbol = stooq_symbol(listing)
        today = now.astimezone(UTC).date()
        params = {
            "s": symbol,
            "i": "d",
            "d1": (today - timedelta(days=self.LOOKBACK_DAYS)).strftime("%Y%m%d"),
            "d2": today.strftime("%Y%m%d"),
        }
        response = self._http.get(STOOQ_URL, params)
        if self._sink is not None:
            self._sink(self.name, f"daily {symbol}", response.status, response.body[:50_000], now)
        return self._parse(listing, response)

    def _parse(self, listing: Listing, response: Response) -> Quote:
        if response.status != 200:
            raise ConnectorError(f"Stooq had a problem (error {response.status}).", retryable=True)
        text = response.body.strip()
        if text.startswith("<") or "<html" in text[:200].lower():
            raise ConnectorError(
                "Stooq is asking for a browser check, so prices cannot be downloaded "
                "automatically right now.",
                systemic=True,
            )
        if not text or text.lower().startswith("no data") or text.upper().startswith("N/D"):
            raise ConnectorError(f"Stooq has no price for {listing.ticker}.")
        rows = list(csv.DictReader(io.StringIO(text)))
        needed = {"Date", "Close"}
        if not rows or not needed <= set(rows[0]):
            raise ConnectorError("Stooq sent an answer we could not read.")
        try:
            bars = sorted(
                ((date.fromisoformat(r["Date"]), r) for r in rows), key=lambda item: item[0]
            )
        except ValueError:
            raise ConnectorError("Stooq sent a date we could not read.") from None
        day, last = bars[-1]
        price = parse_decimal(last["Close"], "price", self.name)
        if price == 0:
            raise ConnectorError(f"Stooq has no price for {listing.ticker}.")
        previous = (
            parse_decimal(bars[-2][1]["Close"], "previous close", self.name)
            if len(bars) > 1
            else None
        )
        volume_text = (last.get("Volume") or "").strip()
        volume = int(Decimal(volume_text)) if volume_text.replace(".", "", 1).isdigit() else None
        return Quote(
            listing.ticker,
            listing.exchange,
            price,
            previous,
            volume,
            datetime(day.year, day.month, day.day, tzinfo=UTC),
            end_of_day=True,
            source=self.name,
            day_low=optional_low(last.get("Low"), self.name),
            history=tuple(
                bar
                for d, r in bars
                if (
                    bar := history_bar(
                        d, r.get("High"), r.get("Low"), r.get("Close"), r.get("Volume"), self.name
                    )
                )
            ),
        )
