"""Changes the owner types in by hand: add or edit a holding, its theme tags, its stop and a price.

Each method takes the text of a form, checks it with the same builders the CSV imports use, and
returns an ``EntryResult`` that says in plain words what happened. Nothing is raised to the
caller for a bad entry; a bad entry changes nothing. Recording a stop only records what the
owner has set at the broker. Nothing here places, changes or cancels an order.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from bearproof.import_data import today_for
from bearproof.importer import build_holding
from bearproof.manual_prices import build_manual_quote, record_manual_price
from bearproof.risk.themes import ThemeError, parse_tags
from bearproof.settings import Settings
from bearproof.stops_import import StopPreview, build_stop_entry, import_stops

MAX_NOTES_LENGTH = 500
_MAX_ID = 2**63 - 1  # the largest whole number SQLite keeps
GONE = "That holding is no longer in your list. Reload the page."


@dataclass(frozen=True)
class EntryResult:
    ok: bool
    message: str


def _fail(message: str) -> EntryResult:
    return EntryResult(False, message)


def _done(message: str) -> EntryResult:
    return EntryResult(True, message)


class HoldingEntry:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, now: datetime) -> None:
        self._holdings = HoldingsRepository(conn)
        self._themes = ThemeStore(conn)
        self._stops = StopStore(conn)
        self._prices = PriceStore(conn)
        self._max_tags = settings.themes.max_tags_per_holding
        self._now = now
        try:
            self._today = today_for(settings, now)
        except ValueError as exc:
            self._today_error: str | None = str(exc)
            self._today = now.date()
        else:
            self._today_error = None

    def _holding(self, holding_id: int) -> Holding | None:
        if not 0 < holding_id <= _MAX_ID:  # an id from a web address can be any size
            return None
        return self._holdings.get(holding_id)

    @staticmethod
    def _notes(text: str) -> str | None:
        if len(text.strip()) > MAX_NOTES_LENGTH:
            return f"The note is longer than {MAX_NOTES_LENGTH} characters. Shorten it."
        return None

    # --- holdings ---

    def add(self, form: Mapping[str, str]) -> EntryResult:
        """Add a holding, with its theme tags when given. Nothing is saved unless all of it fits."""
        long_note = self._notes(form.get("notes", ""))
        if long_note:
            return _fail(long_note)
        try:
            holding = build_holding(
                form.get("ticker", ""),
                form.get("exchange", ""),
                form.get("quantity", ""),
                form.get("avg_cost", ""),
                form.get("purchase_date", ""),
                form.get("notes", ""),
            )
            tags = parse_tags(form.get("themes", ""), self._max_tags)
            saved = self._holdings.add(holding)
        except ValueError as exc:  # ThemeError is a ValueError
            return _fail(str(exc))
        if tags and saved.id is not None:
            self._themes.set_tags(saved.id, tags, self._max_tags)
        what = "watch list" if saved.watch_only else "holdings"
        return _done(f"{saved.ticker} on {saved.exchange} was added to your {what}.")

    def edit(self, holding_id: int, form: Mapping[str, str]) -> EntryResult:
        """Change the quantity, average cost, purchase date and note. Ticker and exchange stay."""
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        long_note = self._notes(form.get("notes", ""))
        if long_note:
            return _fail(long_note)
        try:
            built = build_holding(
                current.ticker,
                current.exchange,
                form.get("quantity", ""),
                form.get("avg_cost", ""),
                form.get("purchase_date", ""),
                form.get("notes", ""),
            )
            self._holdings.update(replace(built, id=current.id))
        except (ValueError, LookupError) as exc:
            return _fail(str(exc))
        return _done(f"{current.ticker} on {current.exchange} was updated.")

    def delete(self, holding_id: int) -> EntryResult:
        """Remove a holding with its tags and recorded stop. The change stays in the history log."""
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        try:
            self._holdings.delete(holding_id)
        except LookupError:
            return _fail(GONE)
        return _done(
            f"{current.ticker} on {current.exchange} was deleted from your list, with its theme "
            "tags and recorded stop. Nothing was changed at your broker."
        )

    # --- theme tags ---

    def set_tags(self, holding_id: int, text: str) -> EntryResult:
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        try:
            tags = parse_tags(text, self._max_tags)
            kept = self._themes.set_tags(holding_id, tags, self._max_tags)
        except ThemeError as exc:
            return _fail(str(exc))
        except LookupError:
            return _fail(GONE)
        if not kept:
            return _done(f"The theme tags of {current.ticker} were removed.")
        return _done(f"{current.ticker} is now tagged: {', '.join(kept)}.")

    # --- stops ---

    def record_stop(self, holding_id: int, form: Mapping[str, str]) -> EntryResult:
        """Record the stop the owner has set at the broker. Never touches an order."""
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        if self._today_error:
            return _fail(self._today_error)
        try:
            entry = build_stop_entry(
                current.ticker,
                current.exchange,
                form.get("trigger", ""),
                form.get("limit", ""),
                form.get("date", ""),
                "",
                today=self._today,
            )
        except ValueError as exc:
            return _fail(str(exc))
        result = import_stops(
            self._holdings,
            self._stops,
            self._prices,
            StopPreview(entries=[entry]),
            self._now,
            self._today,
        )
        if result.skipped:
            return _fail(result.skipped[0].message)
        limit = "no limit (stop market order)" if entry.limit is None else f"limit {entry.limit}"
        return _done(
            f"Recorded the {current.ticker} stop: trigger {entry.trigger}, {limit}. "
            "This only notes what you set at your broker; nothing was sent to it."
        )

    def clear_stop(self, holding_id: int) -> EntryResult:
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        if self._stops.clear(holding_id):
            return _done(
                f"The recorded stop for {current.ticker} was removed. "
                "Nothing was changed at your broker."
            )
        return _done(f"No stop was recorded for {current.ticker}.")

    # --- prices ---

    def enter_price(self, holding_id: int, form: Mapping[str, str]) -> EntryResult:
        """Save an end-of-day price typed in by hand, unless a newer one is already stored."""
        current = self._holding(holding_id)
        if current is None:
            return _fail(GONE)
        if self._today_error:
            return _fail(self._today_error)
        try:
            quote = build_manual_quote(
                current.ticker,
                current.exchange,
                form.get("price", ""),
                form.get("date", ""),
                form.get("previous_close", ""),
                today=self._today,
            )
            record_manual_price(self._prices, quote, self._now)
        except ValueError as exc:
            return _fail(str(exc))
        return _done(
            f"Saved the {current.ticker} price {quote.price} dated {quote.as_of:%Y-%m-%d}."
        )
