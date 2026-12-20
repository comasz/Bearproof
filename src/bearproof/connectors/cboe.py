"""Cboe client: daily closing values of volatility indices (VIX and VIX3M).

Cboe publishes one CSV file per index, with every day since the index began, oldest first and
columns ``DATE,OPEN,HIGH,LOW,CLOSE`` (dates as ``MM/DD/YYYY``). ``CboeClient.fetch_closes``
downloads one file and returns only the newest closes, as exact ``Decimal`` values, newest first.
Older rows are never read, so a damaged old line cannot spoil today's figure.

The files are public and linked from Cboe's own VIX history page for personal use. This client
asks for each file once per run, keeps only a short tail of the answer as the raw copy (not the
whole history), and does not try to get past a browser check or a block: it reports it.
The put/call ratios are not here: Cboe offers them only as a web page and as files that end in
2019, so no automatic source exists for them yet.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from bearproof.connectors.http import ConnectorError, HttpClient, Response
from bearproof.connectors.prices import RawSink

CBOE_FILE_URL = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv"
SOURCE = "Cboe"
SOURCE_PAGE_URL = "https://www.cboe.com/tradable-products/vix/vix-historical-data/"
# Index symbols are capital letters and digits, for example ``VIX3M``.
_SYMBOL = re.compile(r"[A-Z0-9]{1,10}")
MAX_CLOSES = 500
# Data rows kept as the raw copy of an answer (the header is always kept).
RAW_TAIL_ROWS = 40


@dataclass(frozen=True)
class Close:
    """The closing value of an index on one day."""

    day: date
    value: Decimal


@dataclass(frozen=True)
class CboeSeries:
    symbol: str
    # Newest first.
    closes: tuple[Close, ...]

    @property
    def latest(self) -> Close | None:
        return self.closes[0] if self.closes else None


def file_url(symbol: str) -> str:
    if not _SYMBOL.fullmatch(symbol):
        raise ValueError(f"'{symbol}' is not a Cboe index symbol.")
    return CBOE_FILE_URL.format(symbol=symbol)


class CboeClient:
    """Fetches the newest daily closes of Cboe volatility indices."""

    name = SOURCE

    def __init__(self, http: HttpClient, raw_sink: RawSink | None = None) -> None:
        self._http = http
        self._sink = raw_sink

    def fetch_closes(self, symbol: str, now: datetime, *, count: int = 30) -> CboeSeries:
        """The newest ``count`` closes of ``symbol``, newest first.

        Rows with no close are skipped, so the result can hold fewer than ``count`` entries.
        """
        url = file_url(symbol)
        if not 1 <= count <= MAX_CLOSES:
            raise ValueError(f"Ask for between 1 and {MAX_CLOSES} closes.")
        response = self._http.get(url)
        if self._sink is not None:
            self._sink(self.name, f"daily closes {symbol}", response.status, _tail(response), now)
        return CboeSeries(symbol, self._parse(symbol, response, count))

    def _parse(self, symbol: str, response: Response, count: int) -> tuple[Close, ...]:
        if response.status in (401, 403):
            raise ConnectorError(
                "Cboe is not letting automated downloads through right now. "
                "We do not try to get around that.",
                systemic=True,
            )
        if response.status == 429:
            raise ConnectorError(
                "Cboe is limiting requests right now.", retryable=True, systemic=True
            )
        if response.status == 404:
            raise ConnectorError(
                f"Cboe has no data file for {symbol}. It may have been renamed or retired."
            )
        if response.status != 200:
            raise ConnectorError(f"Cboe had a problem (error {response.status}).", retryable=True)
        text = response.body.lstrip("﻿")
        if text.lstrip().startswith("<") or "<html" in text[:300].lower():
            raise ConnectorError(
                "Cboe showed a web page instead of the data file, possibly a browser check. "
                "We do not try to get around that.",
                systemic=True,
            )
        unreadable = ConnectorError("Cboe sent a file we could not read.")
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            raise unreadable
        header = [cell.strip().upper() for cell in next(csv.reader([lines[0]]))]
        if "DATE" not in header or "CLOSE" not in header:
            raise unreadable
        date_at, close_at = header.index("DATE"), header.index("CLOSE")
        # Newest rows are last. Read a short tail, a little more than asked for.
        parsed: list[Close] = []
        for line in lines[1:][-(count * 3 + 10) :]:
            cells = next(csv.reader([line]))
            if len(cells) <= max(date_at, close_at):
                raise unreadable
            stamp, value_text = cells[date_at].strip(), cells[close_at].strip()
            try:
                day = datetime.strptime(stamp, "%m/%d/%Y").date()
            except ValueError:
                raise unreadable from None
            if value_text in ("", "."):
                continue
            try:
                value = Decimal(value_text)
            except InvalidOperation:
                raise unreadable from None
            # A volatility index is never zero or negative; such a figure is a damaged row.
            if not value.is_finite() or value <= 0:
                raise unreadable
            parsed.append(Close(day, value))
        parsed.sort(key=lambda c: c.day, reverse=True)
        return tuple(parsed[:count])


def _tail(response: Response) -> str:
    """The header and newest rows of an answer: enough to re-check a figure, not a copy of
    the whole history."""
    if response.status != 200:
        return response.body[:2_000]
    lines = response.body.splitlines()
    if len(lines) <= RAW_TAIL_ROWS + 1:
        return "\n".join(lines)
    return "\n".join([lines[0], *lines[-RAW_TAIL_ROWS:]])
