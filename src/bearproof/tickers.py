"""Exchanges, listings and the listing picker.

The same company can trade on several exchanges in different currencies, so a ticker
alone is not enough. A listing is a ticker on one exchange, and the exchange decides the
currency. The picker ranks matches from a catalogue so the owner chooses the right one.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class Exchange:
    code: str
    name: str
    country: str
    currency: str
    finnhub_suffix: str = ""
    quoted_in_minor_units: bool = False
    # Where the exchange is, and when its regular session ends there. Half days and
    # holidays are not modelled here; a run on a closed day just finds the last close.
    timezone: str = "UTC"
    close: time = time(16, 0)


NEW_YORK = "America/New_York"

EXCHANGES: dict[str, Exchange] = {
    e.code: e
    for e in (
        Exchange("NYSE", "New York Stock Exchange", "US", "USD", timezone=NEW_YORK),
        Exchange("NASDAQ", "Nasdaq", "US", "USD", timezone=NEW_YORK),
        Exchange("ARCA", "NYSE Arca", "US", "USD", timezone=NEW_YORK),
        Exchange("TSX", "Toronto Stock Exchange", "CA", "CAD", ".TO", timezone="America/Toronto"),
        Exchange(
            "GPW",
            "Warsaw Stock Exchange",
            "PL",
            "PLN",
            ".WA",
            timezone="Europe/Warsaw",
            close=time(17, 0),
        ),
        Exchange(
            "XETRA",
            "Xetra (Frankfurt)",
            "DE",
            "EUR",
            ".DE",
            timezone="Europe/Berlin",
            close=time(17, 30),
        ),
        Exchange(
            "LSE",
            "London Stock Exchange",
            "GB",
            "GBP",
            ".L",
            quoted_in_minor_units=True,
            timezone="Europe/London",
            close=time(16, 30),
        ),
    )
}

_SUFFIX_TO_EXCHANGE = {
    e.finnhub_suffix.upper(): e.code for e in EXCHANGES.values() if e.finnhub_suffix
}


@dataclass(frozen=True)
class Listing:
    ticker: str
    name: str
    exchange: str

    @property
    def currency(self) -> str:
        return get_exchange(self.exchange).currency

    @property
    def label(self) -> str:
        """Text for a picker row, showing exchange and currency."""
        return f"{self.ticker} - {self.name} ({self.exchange}, {self.currency})"

    @property
    def finnhub_symbol(self) -> str:
        return self.ticker + get_exchange(self.exchange).finnhub_suffix


def get_exchange(code: str) -> Exchange:
    key = code.strip().upper()
    try:
        return EXCHANGES[key]
    except KeyError:
        known = ", ".join(sorted(EXCHANGES))
        raise ValueError(
            f"We do not support the exchange {code!r} yet. Supported: {known}."
        ) from None


def split_symbol(text: str) -> tuple[str, str | None]:
    """Split a typed symbol such as ``ABC.TO`` into ticker and exchange code.

    Returns ``(ticker, None)`` when there is no known exchange suffix.
    """
    symbol = text.strip().upper()
    dot = symbol.rfind(".")
    if dot > 0:
        exchange = _SUFFIX_TO_EXCHANGE.get(symbol[dot:])
        if exchange:
            return symbol[:dot], exchange
    return symbol, None


def search_listings(query: str, catalogue: Iterable[Listing], limit: int = 7) -> list[Listing]:
    """Find listings by symbol or company name, best matches first.

    Order: exact symbol, symbol starts with, name starts with, name contains. The same
    symbol on several exchanges returns one row each so the owner can pick. At most
    ``limit`` rows come back (the dashboard never shows more than seven items in a list).
    """
    text = query.strip()
    if not text:
        return []
    ticker, exchange = split_symbol(text)
    lowered = text.lower()
    scored: list[tuple[int, str, str, Listing]] = []
    for item in catalogue:
        if exchange is not None:
            if item.exchange != exchange or item.ticker.upper() != ticker:
                continue
            rank = 0
        elif item.ticker.upper() == ticker:
            rank = 0
        elif item.ticker.upper().startswith(ticker):
            rank = 1
        elif item.name.lower().startswith(lowered):
            rank = 2
        elif lowered in item.name.lower():
            rank = 3
        else:
            continue
        scored.append((rank, item.ticker.upper(), item.exchange, item))
    scored.sort(key=lambda s: s[:3])
    return [s[3] for s in scored[:limit]]


def resolve_listing(text: str, catalogue: Iterable[Listing]) -> Listing:
    """Return the single listing for ``text`` or explain why one cannot be chosen."""
    matches = search_listings(text, catalogue, limit=100)
    exact = [m for m in matches if m.ticker.upper() == split_symbol(text)[0]]
    if not exact:
        raise ValueError(
            f"We could not find {text.strip()!r}. Check the spelling or search by company name."
        )
    if len(exact) > 1:
        options = "; ".join(m.label for m in exact)
        raise ValueError(
            f"{text.strip().upper()} trades on more than one exchange. Pick one: {options}."
        )
    return exact[0]
