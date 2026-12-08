"""Official exchange rates from the National Bank of Poland (NBP), table A.

NBP publishes one table of average rates on each Polish business day. Every rate is the
number of zloty for one unit of the foreign currency, which is also what Polish tax uses.
The API needs no key. A range with no table in it (a weekend or a holiday) answers "404",
which is not an error here: it only means nothing new was published.

The client turns a date range into ``NbpRate`` rows or raises ``ConnectorError`` with a
plain-language reason. The raw answer goes to an optional sink before it is parsed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from bearproof.connectors.http import ConnectorError, HttpClient, Response
from bearproof.connectors.prices import RawSink

NBP_TABLES_URL = "https://api.nbp.pl/api/exchangerates/tables/A/"
# NBP refuses a table query that spans more than 93 days.
MAX_RANGE_DAYS = 93
SOURCE = "NBP"


@dataclass(frozen=True)
class NbpRate:
    """The official rate of one currency on one publication day."""

    currency: str
    effective_date: date
    # Zloty per one unit of ``currency``.
    pln_per_unit: Decimal
    table_no: str


def date_chunks(start: date, end: date, max_days: int = MAX_RANGE_DAYS) -> list[tuple[date, date]]:
    """Split ``start..end`` (both included) into pieces NBP accepts. Empty if ``end < start``."""
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        stop = min(cursor + timedelta(days=max_days - 1), end)
        chunks.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return chunks


class NbpClient:
    """Fetches table A for a date range, ``MAX_RANGE_DAYS`` or fewer at a time."""

    name = SOURCE

    def __init__(self, http: HttpClient, raw_sink: RawSink | None = None) -> None:
        self._http = http
        self._sink = raw_sink

    def fetch_range(self, start: date, end: date, now: datetime) -> list[NbpRate]:
        """All rates published from ``start`` to ``end``, oldest first.

        Longer ranges are split into several requests. A range with nothing published
        gives an empty list.
        """
        rates: list[NbpRate] = []
        for first, last in date_chunks(start, end):
            rates.extend(self._fetch_chunk(first, last, now))
        rates.sort(key=lambda r: (r.effective_date, r.currency))
        return rates

    def _fetch_chunk(self, start: date, end: date, now: datetime) -> list[NbpRate]:
        url = f"{NBP_TABLES_URL}{start.isoformat()}/{end.isoformat()}/"
        response = self._http.get(url, {"format": "json"})
        if self._sink is not None:
            self._sink(
                self.name,
                f"tables A {start.isoformat()} to {end.isoformat()}",
                response.status,
                response.body[:200_000],
                now,
            )
        return self._parse(response)

    def _parse(self, response: Response) -> list[NbpRate]:
        if response.status == 404:
            return []
        if response.status != 200:
            raise ConnectorError(
                f"The National Bank of Poland had a problem (error {response.status}).",
                retryable=True,
            )
        unreadable = ConnectorError("The National Bank of Poland sent an answer we could not read.")
        try:
            tables = json.loads(response.body, parse_float=Decimal)
        except ValueError:
            raise unreadable from None
        if not isinstance(tables, list):
            raise unreadable
        rates: list[NbpRate] = []
        for table in tables:
            if not isinstance(table, dict):
                raise unreadable
            rates.extend(self._parse_table(table, unreadable))
        return rates

    @staticmethod
    def _parse_table(table: dict[str, object], unreadable: ConnectorError) -> list[NbpRate]:
        stamp, number, rows = table.get("effectiveDate"), table.get("no"), table.get("rates")
        if not isinstance(stamp, str) or not isinstance(number, str) or not isinstance(rows, list):
            raise unreadable
        try:
            day = date.fromisoformat(stamp)
        except ValueError:
            raise unreadable from None
        parsed: list[NbpRate] = []
        for row in rows:
            if not isinstance(row, dict):
                raise unreadable
            code, mid = row.get("code"), row.get("mid")
            if not isinstance(code, str) or isinstance(mid, bool):
                raise unreadable
            if not isinstance(mid, Decimal | int):
                raise unreadable
            value = Decimal(mid)
            code = code.strip().upper()
            if len(code) != 3 or not code.isalpha():
                raise unreadable
            if not value.is_finite() or value <= 0:
                # One bad row should not hide the day's other rates.
                continue
            parsed.append(NbpRate(code, day, value, number))
        return parsed
