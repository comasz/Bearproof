"""Storage for official exchange rates: the full history, one row per currency and day."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal

from bearproof.connectors.fx import NbpRate

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def _rate(row: sqlite3.Row) -> NbpRate:
    return NbpRate(
        row["currency"],
        date.fromisoformat(row["effective_date"]),
        Decimal(row["pln_per_unit"]),
        row["table_no"],
    )


class FxStore:
    """Keeps every published NBP rate, so tax records can look up any past business day.

    Rates are zloty per one unit of the currency. The zloty itself is never stored: its
    rate is always 1.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def save_rates(self, rates: Iterable[NbpRate], fetched_at: datetime) -> int:
        """Store rates; a repeated day and currency is overwritten by the newer answer."""
        stamp = _stamp(fetched_at)
        rows = [
            (r.currency, r.effective_date.isoformat(), str(r.pln_per_unit), r.table_no, stamp)
            for r in rates
        ]
        with self._conn:
            self._conn.executemany(
                "INSERT INTO fx_rates (currency, effective_date, pln_per_unit, table_no, "
                "fetched_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (currency, effective_date) DO UPDATE SET "
                "pln_per_unit = excluded.pln_per_unit, table_no = excluded.table_no, "
                "fetched_at = excluded.fetched_at",
                rows,
            )
        return len(rows)

    def latest_date(self) -> date | None:
        row = self._conn.execute("SELECT MAX(effective_date) FROM fx_rates").fetchone()
        return None if row[0] is None else date.fromisoformat(row[0])

    def latest_table(self) -> tuple[date, dict[str, Decimal]] | None:
        """Every rate of the most recent publication day, keyed by currency code."""
        day = self.latest_date()
        if day is None:
            return None
        return day, self.rates_on(day)

    def rates_on(self, day: date) -> dict[str, Decimal]:
        rows = self._conn.execute(
            "SELECT currency, pln_per_unit FROM fx_rates WHERE effective_date = ?",
            (day.isoformat(),),
        ).fetchall()
        return {row["currency"]: Decimal(row["pln_per_unit"]) for row in rows}

    def rate_on(self, currency: str, day: date) -> NbpRate | None:
        """The rate published on exactly ``day``, or ``None`` (weekend, holiday, no data)."""
        row = self._conn.execute(
            "SELECT * FROM fx_rates WHERE currency = ? AND effective_date = ?",
            (currency.strip().upper(), day.isoformat()),
        ).fetchone()
        return None if row is None else _rate(row)

    def rate_before(
        self, currency: str, day: date, max_age_days: int | None = None
    ) -> NbpRate | None:
        """The latest rate published strictly before ``day``.

        This is the "business day before the transaction" rule used for Polish tax records:
        for a trade on Monday it finds Friday's table, and it skips holidays by itself.
        Where the stored history may have gaps, pass ``max_age_days`` so a rate from long
        before ``day`` is reported as missing instead of being used by mistake.
        """
        row = self._conn.execute(
            "SELECT * FROM fx_rates WHERE currency = ? AND effective_date < ? "
            "ORDER BY effective_date DESC LIMIT 1",
            (currency.strip().upper(), day.isoformat()),
        ).fetchone()
        if row is None:
            return None
        found = _rate(row)
        if max_age_days is not None and (day - found.effective_date).days > max_age_days:
            return None
        return found

    def count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0])
