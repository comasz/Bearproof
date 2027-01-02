"""Storage for fetched prices: the last good quote per listing and the raw responses."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal

from bearproof.connectors.prices import Quote

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC)


class PriceStore:
    """Keeps one latest quote per ticker and exchange, plus raw provider responses."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def save_quote(self, quote: Quote, fetched_at: datetime) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO latest_prices (ticker, exchange, price, previous_close, volume, "
                "as_of, end_of_day, source, fetched_at, day_low) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (ticker, exchange) DO UPDATE SET price = excluded.price, "
                "previous_close = excluded.previous_close, volume = excluded.volume, "
                "as_of = excluded.as_of, end_of_day = excluded.end_of_day, "
                "source = excluded.source, fetched_at = excluded.fetched_at, "
                "day_low = excluded.day_low",
                (
                    quote.ticker,
                    quote.exchange,
                    str(quote.price),
                    None if quote.previous_close is None else str(quote.previous_close),
                    quote.volume,
                    _stamp(quote.as_of),
                    int(quote.end_of_day),
                    quote.source,
                    _stamp(fetched_at),
                    None if quote.day_low is None else str(quote.day_low),
                ),
            )

    def latest(self, ticker: str, exchange: str) -> Quote | None:
        row = self._conn.execute(
            "SELECT * FROM latest_prices WHERE ticker = ? AND exchange = ?", (ticker, exchange)
        ).fetchone()
        if row is None:
            return None
        previous, low = row["previous_close"], row["day_low"]
        return Quote(
            ticker=row["ticker"],
            exchange=row["exchange"],
            price=Decimal(row["price"]),
            previous_close=None if previous is None else Decimal(previous),
            volume=row["volume"],
            as_of=_parse(row["as_of"]),
            end_of_day=bool(row["end_of_day"]),
            source=row["source"],
            day_low=None if low is None else Decimal(low),
        )

    def save_raw(
        self, source: str, request: str, status: int, body: str, fetched_at: datetime
    ) -> None:
        """Keep the raw provider answer. Matches the connectors' ``RawSink`` signature."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO raw_responses (source, request, status, body, fetched_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (source, request, status, body, _stamp(fetched_at)),
            )

    def latest_raw(self, source: str, request: str) -> tuple[int, str] | None:
        """The status and body of the newest raw answer kept for a request, or ``None``."""
        row = self._conn.execute(
            "SELECT status, body FROM raw_responses WHERE source = ? AND request = ? "
            "ORDER BY id DESC LIMIT 1",
            (source, request),
        ).fetchone()
        return None if row is None else (int(row["status"]), str(row["body"]))

    def raw_count(self, source: str | None = None) -> int:
        if source is None:
            row = self._conn.execute("SELECT COUNT(*) FROM raw_responses").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM raw_responses WHERE source = ?", (source,)
            ).fetchone()
        return int(row[0])

    def raw_count_since(self, source: str, since: datetime) -> int:
        """How many raw answers from ``source`` were saved at or after ``since``.

        Each request to a provider leaves one raw answer, so this is how a daily allowance
        is counted without a table of its own.
        """
        row = self._conn.execute(
            "SELECT COUNT(*) FROM raw_responses WHERE source = ? AND fetched_at >= ?",
            (source, _stamp(since)),
        ).fetchone()
        return int(row[0])
