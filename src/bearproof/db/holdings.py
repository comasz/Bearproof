"""Holdings and watchlist storage with a history log of every change.

Quantity and cost are stored as exact decimal text. A holding with no quantity is watch only.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class Holding:
    ticker: str
    exchange: str
    currency: str
    quantity: Decimal | None = None
    avg_cost: Decimal | None = None
    purchase_date: date | None = None
    notes: str = ""
    id: int | None = None

    @property
    def watch_only(self) -> bool:
        return self.quantity is None


@dataclass(frozen=True)
class HoldingHistoryEntry:
    holding_id: int
    action: str
    changed_at: datetime
    snapshot: dict[str, str | None]


def _clean(holding: Holding) -> Holding:
    ticker = holding.ticker.strip().upper()
    exchange = holding.exchange.strip().upper()
    currency = holding.currency.strip().upper()
    if not ticker:
        raise ValueError("Enter a ticker, for example ABC.")
    if not exchange:
        raise ValueError(f"Pick the exchange for {ticker}, so the right listing is used.")
    if len(currency) != 3 or not currency.isalpha():
        raise ValueError(f"The currency for {ticker} should be a 3-letter code such as USD.")
    if holding.quantity is not None and holding.quantity < 0:
        raise ValueError(f"The quantity for {ticker} cannot be negative.")
    if holding.avg_cost is not None and holding.avg_cost < 0:
        raise ValueError(f"The average cost for {ticker} cannot be negative.")
    return replace(holding, ticker=ticker, exchange=exchange, currency=currency)


def _dec(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation as exc:  # pragma: no cover - only on a damaged database
        raise ValueError(f"Stored number {value!r} is not valid.") from exc


def _from_row(row: sqlite3.Row) -> Holding:
    return Holding(
        id=row["id"],
        ticker=row["ticker"],
        exchange=row["exchange"],
        currency=row["currency"],
        quantity=_dec(row["quantity"]),
        avg_cost=_dec(row["avg_cost"]),
        purchase_date=date.fromisoformat(row["purchase_date"]) if row["purchase_date"] else None,
        notes=row["notes"],
    )


def _snapshot(holding: Holding) -> str:
    data = {k: (None if v is None else str(v)) for k, v in asdict(holding).items()}
    return json.dumps(data, sort_keys=True)


class HoldingsRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def _now(self) -> str:
        return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def _log(self, holding: Holding, action: str) -> None:
        assert holding.id is not None
        self._conn.execute(
            "INSERT INTO holding_history (holding_id, action, changed_at, snapshot) "
            "VALUES (?, ?, ?, ?)",
            (holding.id, action, self._now(), _snapshot(holding)),
        )

    def add(self, holding: Holding) -> Holding:
        item = _clean(holding)
        now = self._now()
        try:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO holdings (ticker, exchange, currency, quantity, avg_cost, "
                    "purchase_date, notes, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item.ticker,
                        item.exchange,
                        item.currency,
                        None if item.quantity is None else str(item.quantity),
                        None if item.avg_cost is None else str(item.avg_cost),
                        item.purchase_date.isoformat() if item.purchase_date else None,
                        item.notes,
                        now,
                        now,
                    ),
                )
                saved = replace(item, id=cur.lastrowid)
                self._log(saved, "create")
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"{item.ticker} on {item.exchange} is already in your list. "
                "Edit the existing row instead."
            ) from exc
        return saved

    def get(self, holding_id: int) -> Holding | None:
        row = self._conn.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()
        return _from_row(row) if row else None

    def list_all(self) -> list[Holding]:
        rows = self._conn.execute("SELECT * FROM holdings ORDER BY ticker, exchange").fetchall()
        return [_from_row(r) for r in rows]

    def update(self, holding: Holding) -> Holding:
        if holding.id is None:
            raise ValueError("Cannot save changes to a holding that has not been added yet.")
        item = _clean(holding)
        try:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE holdings SET ticker = ?, exchange = ?, currency = ?, quantity = ?, "
                    "avg_cost = ?, purchase_date = ?, notes = ?, updated_at = ? WHERE id = ?",
                    (
                        item.ticker,
                        item.exchange,
                        item.currency,
                        None if item.quantity is None else str(item.quantity),
                        None if item.avg_cost is None else str(item.avg_cost),
                        item.purchase_date.isoformat() if item.purchase_date else None,
                        item.notes,
                        self._now(),
                        item.id,
                    ),
                )
                if cur.rowcount == 0:
                    raise LookupError("That holding no longer exists.")
                self._log(item, "update")
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"{item.ticker} on {item.exchange} is already in your list.") from exc
        return item

    def delete(self, holding_id: int) -> None:
        existing = self.get(holding_id)
        if existing is None:
            raise LookupError("That holding no longer exists.")
        with self._conn:
            self._conn.execute("DELETE FROM holdings WHERE id = ?", (holding_id,))
            self._log(existing, "delete")

    def history(self, holding_id: int) -> list[HoldingHistoryEntry]:
        rows = self._conn.execute(
            "SELECT * FROM holding_history WHERE holding_id = ? ORDER BY id", (holding_id,)
        ).fetchall()
        return [
            HoldingHistoryEntry(
                holding_id=r["holding_id"],
                action=r["action"],
                changed_at=datetime.strptime(r["changed_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
                    tzinfo=UTC
                ),
                snapshot=json.loads(r["snapshot"]),
            )
            for r in rows
        ]
