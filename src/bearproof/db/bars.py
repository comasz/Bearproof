"""Storage for daily price history: one bar per listing and day, and closes of a market index.

Liquidity and beta need weeks to months of daily figures, not just the latest quote. Bars are
kept per ticker, exchange and trading day. Saving a day again replaces it, so a corrected
figure from a provider wins over the old one. Index closes (for example the S&P 500) are kept
the same way under a series name. Prices are exact ``Decimal`` values, stored as text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal

from bearproof.risk.liquidity import DailyBar

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def _positive(value: Decimal) -> bool:
    return value.is_finite() and value > 0


def _check_bar(bar: DailyBar) -> None:
    if not (_positive(bar.high) and _positive(bar.low) and _positive(bar.close)):
        raise ValueError(f"The prices for {bar.day} are not all positive numbers.")
    if bar.high < bar.low:
        raise ValueError(f"The high for {bar.day} is below its low.")
    if bar.volume is not None and bar.volume < 0:
        raise ValueError(f"The volume for {bar.day} is negative.")


class BarStore:
    """Daily bars per listing and closes per market series."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def save_bars(
        self,
        ticker: str,
        exchange: str,
        bars: Iterable[DailyBar],
        source: str,
        recorded_at: datetime,
    ) -> int:
        """Keep ``bars`` for one listing and return how many were written.

        Every bar is checked first, and nothing is written if any is unusable, so a damaged
        answer never leaves half a history behind.
        """
        wanted = list(bars)
        for bar in wanted:
            _check_bar(bar)
        stamp = _stamp(recorded_at)
        with self._conn:
            self._conn.executemany(
                "INSERT INTO daily_bars (ticker, exchange, day, high, low, close, volume, "
                "source, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (ticker, exchange, day) DO UPDATE SET high = excluded.high, "
                "low = excluded.low, close = excluded.close, volume = excluded.volume, "
                "source = excluded.source, recorded_at = excluded.recorded_at",
                [
                    (
                        ticker,
                        exchange,
                        bar.day.isoformat(),
                        str(bar.high),
                        str(bar.low),
                        str(bar.close),
                        bar.volume,
                        source,
                        stamp,
                    )
                    for bar in wanted
                ],
            )
        return len(wanted)

    def bars(self, ticker: str, exchange: str, limit: int | None = None) -> list[DailyBar]:
        """The newest ``limit`` bars of a listing (all when ``None``), oldest first."""
        rows = self._conn.execute(
            "SELECT day, high, low, close, volume FROM daily_bars "
            "WHERE ticker = ? AND exchange = ? ORDER BY day DESC LIMIT ?",
            (ticker, exchange, -1 if limit is None else limit),
        ).fetchall()
        return [
            DailyBar(
                date.fromisoformat(r["day"]),
                Decimal(r["high"]),
                Decimal(r["low"]),
                Decimal(r["close"]),
                r["volume"],
            )
            for r in reversed(rows)
        ]

    def latest_bar_day(self, ticker: str, exchange: str) -> date | None:
        row = self._conn.execute(
            "SELECT MAX(day) FROM daily_bars WHERE ticker = ? AND exchange = ?",
            (ticker, exchange),
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    def save_closes(
        self,
        series: str,
        closes: Mapping[date, Decimal],
        source: str,
        recorded_at: datetime,
    ) -> int:
        """Keep the closes of a market series (for example ``SP500``) and return the count."""
        for day, close in closes.items():
            if not _positive(close):
                raise ValueError(f"The close for {day} is not a positive number.")
        stamp = _stamp(recorded_at)
        with self._conn:
            self._conn.executemany(
                "INSERT INTO market_closes (series, day, close, source, recorded_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (series, day) DO UPDATE SET close = excluded.close, "
                "source = excluded.source, recorded_at = excluded.recorded_at",
                [(series, d.isoformat(), str(c), source, stamp) for d, c in closes.items()],
            )
        return len(closes)

    def closes(self, series: str, limit: int | None = None) -> dict[date, Decimal]:
        """The newest ``limit`` closes of a series (all when ``None``), oldest first."""
        rows = self._conn.execute(
            "SELECT day, close FROM market_closes WHERE series = ? ORDER BY day DESC LIMIT ?",
            (series, -1 if limit is None else limit),
        ).fetchall()
        return {date.fromisoformat(r["day"]): Decimal(r["close"]) for r in reversed(rows)}

    def latest_close_day(self, series: str) -> date | None:
        row = self._conn.execute(
            "SELECT MAX(day) FROM market_closes WHERE series = ?", (series,)
        ).fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])
