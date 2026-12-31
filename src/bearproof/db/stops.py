"""Stops the owner says are set at the broker.

This only records what the owner tells us. It never places, changes or cancels an order, and
nothing here talks to a broker. A holding has a recorded stop or it has none: recording one is
the owner's tick for "stop set", clearing it removes the tick. Recording again replaces the
earlier entry.

Prices are kept in the unit the overview shows, which is pounds for London listings (the
exchange quotes pence), so a recorded stop can be compared with the price and with the
suggestion without converting.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from bearproof.risk.stops import ExistingStop

# Far above any real share price. Catches a pasted account number or a missing decimal dot.
MAX_STOP_PRICE = Decimal("1000000000")


class StopRecordError(ValueError):
    """Raised with a plain-language message when a stop cannot be recorded."""


@dataclass(frozen=True)
class SetStop:
    trigger: Decimal
    # ``None`` for a stop market order, which has no limit price.
    limit: Decimal | None
    set_on: date

    def as_existing(self) -> ExistingStop:
        return ExistingStop(trigger=self.trigger, limit=self.limit)


def check_stop(trigger: Decimal, limit: Decimal | None, set_on: date, today: date) -> None:
    """Refuse a stop that cannot be right, in plain words."""
    if not trigger.is_finite() or trigger <= 0 or trigger > MAX_STOP_PRICE:
        raise StopRecordError("The stop trigger must be a number above zero, such as 39.30.")
    if limit is not None:
        if not limit.is_finite() or limit <= 0 or limit > MAX_STOP_PRICE:
            raise StopRecordError(
                "The stop limit must be a number above zero, or left empty for a stop market order."
            )
        if limit > trigger:
            raise StopRecordError(
                "The limit is above the trigger. For a stop that sells, the limit sits at or "
                "below the trigger. Check that the two are the right way round."
            )
    if set_on > today:
        raise StopRecordError(
            f"The stop is dated {set_on:%d %b %Y}, which is in the future. "
            "Enter the day you set it."
        )


def _dec(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation as exc:  # pragma: no cover - only on a damaged database
        raise ValueError(f"Stored number {value!r} is not valid.") from exc


class StopStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def record(
        self,
        holding_id: int,
        trigger: Decimal,
        limit: Decimal | None,
        set_on: date,
        now: datetime,
        today: date | None = None,
    ) -> SetStop:
        """Record (or replace) the stop set for a holding.

        A stop dated after ``today`` is refused. ``today`` is the owner's own date; without it
        the date in UTC is used, which can be a day behind for someone east of Greenwich.
        """
        check_stop(trigger, limit, set_on, today or now.astimezone(UTC).date())
        with self._conn:
            if (
                self._conn.execute("SELECT 1 FROM holdings WHERE id = ?", (holding_id,)).fetchone()
                is None
            ):
                raise LookupError("That holding no longer exists.")
            self._conn.execute(
                "INSERT INTO holding_stops (holding_id, trigger, limit_price, set_on, recorded_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (holding_id) DO UPDATE SET "
                "trigger = excluded.trigger, limit_price = excluded.limit_price, "
                "set_on = excluded.set_on, recorded_at = excluded.recorded_at",
                (
                    holding_id,
                    str(trigger),
                    None if limit is None else str(limit),
                    set_on.isoformat(),
                    now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                ),
            )
        return SetStop(trigger=trigger, limit=limit, set_on=set_on)

    def clear(self, holding_id: int) -> bool:
        """Remove the tick. Returns False when no stop was recorded."""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM holding_stops WHERE holding_id = ?", (holding_id,)
            )
        return cur.rowcount > 0

    def get(self, holding_id: int) -> SetStop | None:
        row = self._conn.execute(
            "SELECT * FROM holding_stops WHERE holding_id = ?", (holding_id,)
        ).fetchone()
        return None if row is None else _from_row(row)

    def all_stops(self) -> dict[int, SetStop]:
        """Every recorded stop, by holding id."""
        rows = self._conn.execute("SELECT * FROM holding_stops").fetchall()
        return {r["holding_id"]: _from_row(r) for r in rows}


def _from_row(row: sqlite3.Row) -> SetStop:
    trigger = _dec(row["trigger"])
    assert trigger is not None
    return SetStop(
        trigger=trigger, limit=_dec(row["limit_price"]), set_on=date.fromisoformat(row["set_on"])
    )
