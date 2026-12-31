"""The Holdings page: the list of holdings with the forms to add and change them.

``build_holding_rows`` only reads the database. ``render_holdings`` draws the page body, and
every value that came from the owner or the database is escaped. Each form carries the
signed-in session's form token. Nothing here places or changes an order: a stop is only a note
of what the owner set at the broker.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from html import escape

from bearproof.asof import format_as_of
from bearproof.db.holdings import HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from bearproof.tickers import EXCHANGES, get_exchange
from bearproof.web.import_panel import render_import_form


@dataclass(frozen=True)
class HoldingEntryRow:
    id: int
    ticker: str
    exchange: str
    currency: str
    quantity: str
    avg_cost: str
    purchase_date: str
    notes: str
    tags: tuple[str, ...]
    # Text for the stop and the latest price, ready to show.
    stop_text: str
    price_text: str
    stop_trigger: str
    stop_limit: str
    stop_date: str
    # "pence" for London, where prices are typed as the exchange quotes them.
    price_unit: str
    stop_unit: str

    @property
    def watch_only(self) -> bool:
        return not self.quantity


def _plain(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def build_holding_rows(
    conn: sqlite3.Connection, now: datetime, timezone: str
) -> list[HoldingEntryRow]:
    """One row per holding, from what is stored. Reading only."""
    tags = ThemeStore(conn).all_tags()
    stops = StopStore(conn).all_stops()
    prices = PriceStore(conn)
    rows: list[HoldingEntryRow] = []
    for holding in HoldingsRepository(conn).list_all():
        if holding.id is None:
            continue
        minor = get_exchange(holding.exchange).quoted_in_minor_units
        quote = prices.latest(holding.ticker, holding.exchange)
        if quote is None:
            price_text = "No price yet"
        else:
            when = quote.as_of.strftime("%Y-%m-%d") if quote.end_of_day else None
            stamp = f"as of {when}" if when else format_as_of(quote.as_of, timezone, now)
            unit = " pence" if minor else f" {holding.currency}"
            price_text = f"{quote.price:f}{unit}, {stamp}"
        stop = stops.get(holding.id)
        if stop is None:
            stop_text = "No stop recorded"
        else:
            limit = "no limit (stop market)" if stop.limit is None else f"limit {stop.limit:f}"
            stop_text = f"Trigger {stop.trigger:f}, {limit}, set {stop.set_on:%Y-%m-%d}"
        rows.append(
            HoldingEntryRow(
                id=holding.id,
                ticker=holding.ticker,
                exchange=holding.exchange,
                currency=holding.currency,
                quantity=_plain(holding.quantity),
                avg_cost=_plain(holding.avg_cost),
                purchase_date=holding.purchase_date.isoformat() if holding.purchase_date else "",
                notes=holding.notes,
                tags=tags.get(holding.id, ()),
                stop_text=stop_text,
                price_text=price_text,
                stop_trigger=_plain(stop.trigger) if stop else "",
                stop_limit=_plain(stop.limit) if stop else "",
                stop_date=stop.set_on.isoformat() if stop else "",
                price_unit="pence" if minor else holding.currency,
                stop_unit="pounds" if minor else holding.currency,
            )
        )
    return rows


def _attr(value: str) -> str:
    return escape(value, quote=True)


def _field(
    name: str,
    label: str,
    value: str = "",
    hint: str = "",
    max_length: int = 100,
    required: bool = False,
    identifier: str = "",
    mode: str = "",
) -> str:
    field_id = _attr(identifier or name)
    extra = f' inputmode="{mode}"' if mode else ""
    if required:
        extra += " required"
    note = f'<span class="hint">{escape(hint)}</span>' if hint else ""
    return (
        f'<div class="field"><label for="{field_id}">{escape(label)}</label>'
        f'<input id="{field_id}" name="{_attr(name)}" type="text" value="{_attr(value)}" '
        f'maxlength="{max_length}" autocomplete="off" spellcheck="false"{extra}>{note}</div>'
    )


def _form(action: str, csrf: str, fields: str, button: str, css: str = "") -> str:
    kind = f' class="{css}"' if css else ""
    return (
        f'<form method="post" action="{_attr(action)}"{kind}>\n'
        f'<input type="hidden" name="csrf" value="{_attr(csrf)}">\n'
        f"{fields}\n"
        f'<button type="submit">{escape(button)}</button>\n</form>'
    )


def _exchange_picker() -> str:
    options = "".join(
        f'<option value="{_attr(e.code)}">{escape(e.name)} ({escape(e.code)}, '
        f"{escape(e.currency)})</option>"
        for e in EXCHANGES.values()
    )
    return (
        '<div class="field"><label for="add-exchange">Exchange</label>'
        f'<select id="add-exchange" name="exchange" required>{options}</select></div>'
    )


def _add_form(csrf: str) -> str:
    fields = (
        _field("ticker", "Ticker", "", "For example ABC", 20, True, "add-ticker")
        + _exchange_picker()
        + _field(
            "quantity",
            "Quantity",
            "",
            "Leave empty to only watch it",
            30,
            identifier="add-quantity",
            mode="decimal",
        )
        + _field(
            "avg_cost", "Average cost per share", "", "", 30, identifier="add-cost", mode="decimal"
        )
        + _field(
            "purchase_date",
            "Purchase date",
            "",
            "Year-month-day, for example 2026-03-14",
            10,
            identifier="add-date",
        )
        + _field(
            "themes",
            "Theme tags",
            "",
            "Separated by commas, such as defence, semiconductors",
            400,
            identifier="add-themes",
        )
        + _field("notes", "Note", "", "", 500, identifier="add-notes")
    )
    return (
        '<section class="card">\n<h2>Add a holding</h2>\n'
        + _form("/holdings/add", csrf, fields, "Add holding")
        + "\n</section>"
    )


def _summary(row: HoldingEntryRow) -> str:
    quantity = "watch only" if row.watch_only else f"{escape(row.quantity)} shares"
    tags = ", ".join(escape(t) for t in row.tags) if row.tags else "none yet"
    return (
        f'<h2>{escape(row.ticker)} <span class="muted">on {escape(row.exchange)}</span></h2>\n'
        '<ul class="plain facts">\n'
        f"<li>{quantity}</li>\n"
        f"<li>Latest price: {escape(row.price_text)}</li>\n"
        f"<li>Stop set at your broker: {escape(row.stop_text)}</li>\n"
        f"<li>Theme tags: {tags}</li>\n</ul>"
    )


def _forms_for(row: HoldingEntryRow, csrf: str) -> str:
    base = f"/holdings/{row.id}"
    key = f"h{row.id}"
    details = _form(
        f"{base}/edit",
        csrf,
        _field(
            "quantity",
            "Quantity",
            row.quantity,
            "Empty means watch only",
            30,
            identifier=f"{key}-q",
            mode="decimal",
        )
        + _field(
            "avg_cost",
            "Average cost per share",
            row.avg_cost,
            "",
            30,
            identifier=f"{key}-c",
            mode="decimal",
        )
        + _field(
            "purchase_date",
            "Purchase date",
            row.purchase_date,
            "Year-month-day",
            10,
            identifier=f"{key}-d",
        )
        + _field("notes", "Note", row.notes, "", 500, identifier=f"{key}-n"),
        "Save changes",
    )
    tags = _form(
        f"{base}/tags",
        csrf,
        _field(
            "themes",
            "Theme tags",
            ", ".join(row.tags),
            "Separated by commas. Empty removes them",
            400,
            identifier=f"{key}-t",
        ),
        "Save tags",
    )
    stop = _form(
        f"{base}/stop",
        csrf,
        _field(
            "trigger",
            f"Stop trigger ({row.stop_unit})",
            row.stop_trigger,
            "",
            20,
            identifier=f"{key}-st",
            mode="decimal",
        )
        + _field(
            "limit",
            f"Stop limit ({row.stop_unit})",
            row.stop_limit,
            "Empty for a stop market order",
            20,
            identifier=f"{key}-sl",
            mode="decimal",
        )
        + _field(
            "date", "Day you set it", row.stop_date, "Empty means today", 10, identifier=f"{key}-sd"
        ),
        "Record stop",
    )
    clear = ""
    if row.stop_trigger:
        clear = _form(f"{base}/stop/clear", csrf, "", "Remove recorded stop")
    price = _form(
        f"{base}/price",
        csrf,
        _field(
            "price", f"End-of-day price ({row.price_unit})", "", "", 20, True, f"{key}-p", "decimal"
        )
        + _field("date", "Price date", "", "Empty means today", 10, identifier=f"{key}-pd")
        + _field(
            "previous_close",
            f"Previous close ({row.price_unit})",
            "",
            "Optional",
            20,
            identifier=f"{key}-pc",
            mode="decimal",
        ),
        "Save price",
    )
    return (
        "<details>\n<summary>Change this holding</summary>\n"
        f"<h3>Quantity, cost and note</h3>\n{details}\n"
        f"<h3>Theme tags</h3>\n{tags}\n"
        "<h3>Stop</h3>\n"
        '<p class="muted">This only notes the stop you have set at your broker. '
        "Bearproof never places or changes an order.</p>\n"
        f"{stop}\n{clear}\n"
        f"<h3>Price</h3>\n{price}\n"
        "<h3>Delete</h3>\n"
        f'<p><a href="{base}/delete">Delete this holding</a> (you are asked to confirm first)</p>\n'
        "</details>"
    )


def render_holdings(rows: list[HoldingEntryRow], csrf: str) -> str:
    parts = [_add_form(csrf), render_import_form(csrf)]
    if not rows:
        parts.append(
            '<p class="muted">No holdings yet. Add one above, or use '
            "<code>task import-holdings</code> to bring in a spreadsheet saved as CSV.</p>"
        )
    for row in rows:
        parts.append(
            f'<section class="card holding" id="holding-{row.id}">\n'
            f"{_summary(row)}\n{_forms_for(row, csrf)}\n</section>"
        )
    return "\n".join(parts)


def render_delete_confirm(row: HoldingEntryRow, csrf: str) -> str:
    """The "are you sure" step before a holding is deleted. Nothing is deleted by seeing it."""
    fields = '<input type="hidden" name="confirm" value="yes">'
    form = _form(f"/holdings/{row.id}/delete", csrf, fields, "Yes, delete it", "danger")
    return (
        '<section class="card">\n'
        f"<h2>Delete {escape(row.ticker)} on {escape(row.exchange)}?</h2>\n"
        "<p>This removes the holding from your list, together with its theme tags and the stop "
        "you recorded for it. The change is kept in the history log.</p>\n"
        '<p class="muted">It changes nothing at your broker: if you still own the shares, or '
        "a stop is still set there, they stay as they are.</p>\n"
        f"{_summary(row)}\n{form}\n"
        f'<p><a href="/holdings#holding-{row.id}">No, keep it</a></p>\n</section>'
    )
