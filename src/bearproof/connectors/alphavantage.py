"""Alpha Vantage end-of-day prices for Toronto, London and Xetra listings.

The free key allows a small number of requests a day (25 at the time of writing), so the
client costs one request per listing and asks for none when it can see that the newest close
is already saved or that today's allowance is used up. Each listing becomes one
``TIME_SERIES_DAILY`` call; the two newest daily bars give the price and the change.

The key travels as a query parameter, which is the only way the service accepts it, so the
raw copy of every answer is checked and the key is removed before it is kept, and no message
shown to the owner ever contains a web address.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal

from bearproof.connectors.http import ConnectorError, HttpClient, Response
from bearproof.connectors.prices import Quote, RawSink, history_bar, optional_low, parse_decimal
from bearproof.tickers import Listing

NAME = "Alpha Vantage"
ALPHAVANTAGE_URL = "https://www.alphavantage.co/query"

# Exchange code -> the suffix Alpha Vantage puts after a ticker. London (.LON), Toronto (.TRT)
# and Xetra (.DEX) are the suffixes its documentation shows in its examples.
_SUFFIX = {"TSX": ".TRT", "LSE": ".LON", "XETRA": ".DEX"}

# Words in the answer that tell us what kind of message it is. Checked in this order.
_LIMIT_WORDS = ("rate limit", "requests per day", "requests per minute", "call frequency")
_KEY_WORDS = ("apikey", "api key")
_PLAN_WORDS = ("premium",)

# Called with the time of the request; returns how many requests today's allowance still has.
RequestsLeft = Callable[[datetime], int]
# Called with a listing and the time; returns the saved quote when it is already the newest.
CurrentQuote = Callable[[Listing, datetime], Quote | None]


def alphavantage_symbol(listing: Listing) -> str:
    return listing.ticker.strip().upper() + _SUFFIX[listing.exchange]


class AlphaVantageClient:
    name = NAME

    def __init__(
        self,
        http: HttpClient,
        api_key: str,
        raw_sink: RawSink | None = None,
        *,
        requests_left: RequestsLeft | None = None,
        current: CurrentQuote | None = None,
    ) -> None:
        self._http = http
        self._key = api_key
        self._sink = raw_sink
        self._left = requests_left
        self._current = current

    def supports(self, listing: Listing) -> bool:
        return bool(self._key) and listing.exchange in _SUFFIX

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        if not self._key:
            raise ConnectorError(
                "The Alpha Vantage key is not set, so these prices are skipped.", systemic=True
            )
        if self._current is not None:
            saved = self._current(listing, now)
            if saved is not None:
                return saved
        if self._left is not None and self._left(now) < 1:
            raise ConnectorError(
                "The daily allowance of Alpha Vantage requests is used up, so this price "
                "waits until tomorrow.",
                systemic=True,
            )
        symbol = alphavantage_symbol(listing)
        params = {
            "function": "TIME_SERIES_DAILY",
            "symbol": symbol,
            "outputsize": "compact",
            "apikey": self._key,
        }
        response = self._http.get(ALPHAVANTAGE_URL, params)
        if self._sink is not None:
            body = response.body[:50_000].replace(self._key, "***")
            self._sink(self.name, f"daily {symbol}", response.status, body, now)
        return self._parse(listing, response)

    def _parse(self, listing: Listing, response: Response) -> Quote:
        if response.status != 200:
            raise ConnectorError(
                f"Alpha Vantage had a problem (error {response.status}).", retryable=True
            )
        unreadable = ConnectorError("Alpha Vantage sent an answer we could not read.")
        try:
            data = json.loads(response.body)
        except ValueError:
            raise unreadable from None
        if not isinstance(data, dict):
            raise unreadable
        series = data.get("Time Series (Daily)")
        if series is None:
            raise _message_error(data, listing)
        if not isinstance(series, dict):
            raise unreadable
        bars: list[tuple[date, Mapping[str, object]]] = []
        for day_text, bar in series.items():
            if not isinstance(bar, dict):
                raise unreadable
            try:
                bars.append((date.fromisoformat(day_text), bar))
            except ValueError:
                raise ConnectorError("Alpha Vantage sent a date we could not read.") from None
        if not bars:
            raise ConnectorError(f"Alpha Vantage has no price for {listing.ticker}.")
        bars.sort(key=lambda item: item[0])
        day, last = bars[-1]
        price = _field(last, "4. close", "price")
        if price == 0:
            raise ConnectorError(f"Alpha Vantage has no price for {listing.ticker}.")
        previous = _field(bars[-2][1], "4. close", "previous close") if len(bars) > 1 else None
        volume_text = str(last.get("5. volume", "")).strip()
        volume = int(volume_text) if volume_text.isdigit() else None
        return Quote(
            listing.ticker,
            listing.exchange,
            price,
            previous or None,
            volume,
            datetime(day.year, day.month, day.day, tzinfo=UTC),
            end_of_day=True,
            source=self.name,
            day_low=optional_low(last.get("3. low"), self.name),
            history=tuple(
                bar
                for d, r in bars
                if (
                    bar := history_bar(
                        d,
                        r.get("2. high"),
                        r.get("3. low"),
                        r.get("4. close"),
                        r.get("5. volume"),
                        self.name,
                    )
                )
            ),
        )


def _field(bar: Mapping[str, object], key: str, what: str) -> Decimal:
    value = bar.get(key)
    if not isinstance(value, str):
        raise ConnectorError("Alpha Vantage sent an answer we could not read.")
    return parse_decimal(value, what, NAME)


def _message_error(data: Mapping[str, object], listing: Listing) -> ConnectorError:
    """Explain an answer that has no prices: a notice, a rejected key or an unknown symbol."""
    texts = [
        str(data[key]).lower() for key in ("Error Message", "Note", "Information") if key in data
    ]
    text = " ".join(texts)
    if any(word in text for word in _LIMIT_WORDS):
        return ConnectorError(
            "Alpha Vantage is limiting requests (the free key allows only a few a day).",
            systemic=True,
        )
    if any(word in text for word in _KEY_WORDS):
        return ConnectorError(
            "Alpha Vantage did not accept the key. Check it was copied correctly.", systemic=True
        )
    if any(word in text for word in _PLAN_WORDS):
        return ConnectorError(
            "Your Alpha Vantage plan does not include daily prices for these exchanges.",
            systemic=True,
        )
    if "Error Message" in data:
        return ConnectorError(
            f"Alpha Vantage has no daily prices for {listing.ticker}. "
            "Check the ticker and the exchange."
        )
    if text:
        return ConnectorError(
            "Alpha Vantage sent a notice instead of prices.", retryable=True, systemic=True
        )
    return ConnectorError("Alpha Vantage sent an answer we could not read.")
