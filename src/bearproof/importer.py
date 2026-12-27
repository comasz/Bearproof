"""Bulk import of holdings from a CSV file.

Columns (header row required, any order, extra columns ignored): ``ticker``, ``exchange``,
``quantity``, ``avg_cost``, ``purchase_date``, ``notes``, ``themes``. A blank quantity means
watch only. ``themes`` holds theme tags separated by semicolons or commas, such as
``semiconductors; growth``.
The exchange may be left out when the ticker carries a suffix such as ``ABC.TO``.

Parsing never touches the database. ``parse_holdings_csv`` returns a preview that lists the
rows that are fine and, in plain words, the rows that are not, so the owner can check before
anything is saved. ``import_holdings`` then saves the good rows.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.themes import ThemeStore
from bearproof.risk.themes import HARD_MAX_TAGS, parse_tags
from bearproof.tickers import get_exchange, split_symbol

REQUIRED_COLUMNS = ("ticker",)
KNOWN_COLUMNS = ("ticker", "exchange", "quantity", "avg_cost", "purchase_date", "notes")
THEMES_COLUMN = "themes"


@dataclass(frozen=True)
class RowProblem:
    line: int
    message: str


@dataclass
class ImportPreview:
    holdings: list[Holding] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)
    # Theme tags of the good rows that had any, by (ticker, exchange).
    themes: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportResult:
    added: list[Holding]
    skipped: list[RowProblem]


def _number(raw: str, what: str, ticker: str) -> Decimal | None:
    text = raw.strip().replace(" ", "")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(
            f"The {what} for {ticker} is {raw.strip()!r}, which is not a number. "
            "Use digits and a dot, for example 12.50."
        ) from None
    if not value.is_finite():
        raise ValueError(f"The {what} for {ticker} must be an ordinary number.")
    if value < 0:
        raise ValueError(f"The {what} for {ticker} cannot be negative.")
    return value


def build_holding(
    ticker: str,
    exchange: str = "",
    quantity: str = "",
    avg_cost: str = "",
    purchase_date: str = "",
    notes: str = "",
) -> Holding:
    """Turn text fields (from a CSV row or a form) into a holding, or explain what is wrong."""
    symbol, suffix_exchange = split_symbol(ticker)
    if not symbol:
        raise ValueError("Enter a ticker, for example ABC.")
    code = exchange.strip().upper() or suffix_exchange or ""
    if not code:
        raise ValueError(
            f"Pick the exchange for {symbol}, or type it with a suffix such as {symbol}.TO."
        )
    listing_exchange = get_exchange(code)
    if suffix_exchange and suffix_exchange != listing_exchange.code:
        raise ValueError(
            f"{ticker.strip().upper()} ends with {suffix_exchange} but the exchange says "
            f"{listing_exchange.code}. Fix one of them."
        )
    qty = _number(quantity, "quantity", symbol)
    cost = _number(avg_cost, "average cost", symbol)
    if qty is None and cost is not None:
        raise ValueError(f"{symbol} has an average cost but no quantity. Add a quantity.")
    bought: date | None = None
    if purchase_date.strip():
        try:
            bought = date.fromisoformat(purchase_date.strip())
        except ValueError:
            raise ValueError(
                f"The purchase date for {symbol} is {purchase_date.strip()!r}. "
                "Write it as year-month-day, for example 2025-03-14."
            ) from None
    return Holding(
        ticker=symbol,
        exchange=listing_exchange.code,
        currency=listing_exchange.currency,
        quantity=qty,
        avg_cost=cost,
        purchase_date=bought,
        notes=notes.strip(),
    )


def parse_holdings_csv(text: str, max_tags: int = HARD_MAX_TAGS) -> ImportPreview:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if reader.fieldnames is None:
        raise ValueError("The file is empty. Export your holdings with a header row.")
    names = {(name or "").strip().lower(): name for name in reader.fieldnames}
    missing = [c for c in REQUIRED_COLUMNS if c not in names]
    if missing:
        raise ValueError(
            f"The file has no {', '.join(missing)} column. "
            f"The first row should name the columns: {', '.join(KNOWN_COLUMNS)}."
        )

    def cell(row: dict[str, str | None], column: str) -> str:
        key = names.get(column)
        return (row.get(key) or "") if key is not None else ""

    preview = ImportPreview()
    seen: dict[tuple[str, str], int] = {}
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            holding = build_holding(**{c: cell(row, c) for c in KNOWN_COLUMNS})
            tags = parse_tags(cell(row, THEMES_COLUMN), max_tags)
        except ValueError as exc:  # ThemeError is a ValueError
            preview.problems.append(RowProblem(line, str(exc)))
            continue
        key = (holding.ticker, holding.exchange)
        if key in seen:
            preview.problems.append(
                RowProblem(
                    line,
                    f"{holding.ticker} on {holding.exchange} is already on line {seen[key]} "
                    "of this file. Combine them into one row.",
                )
            )
            continue
        seen[key] = line
        preview.holdings.append(holding)
        if tags:
            preview.themes[key] = tags
    return preview


def import_holdings(
    repo: HoldingsRepository,
    preview: ImportPreview,
    themes: ThemeStore | None = None,
    max_tags: int = HARD_MAX_TAGS,
) -> ImportResult:
    """Save the good rows. Rows already in the list are skipped and reported, not overwritten.

    With a ``themes`` store the tags of each saved row are kept too; a row that was skipped
    keeps the tags it already has.
    """
    added: list[Holding] = []
    skipped = list(preview.problems)
    for holding in preview.holdings:
        try:
            saved = repo.add(holding)
        except ValueError as exc:
            skipped.append(RowProblem(0, str(exc)))
            continue
        added.append(saved)
        tags = preview.themes.get((saved.ticker, saved.exchange))
        if themes is not None and tags and saved.id is not None:
            themes.set_tags(saved.id, tags, max_tags)
    return ImportResult(added=added, skipped=skipped)
