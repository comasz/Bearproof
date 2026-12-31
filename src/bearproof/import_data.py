"""``task import-holdings``, ``import-prices`` and ``import-stops``: read a CSV file you made.

Each command first shows what it would do and keeps nothing; add ``--save`` to keep the good
rows. The preview runs the very same import on a throw-away copy of the database, so what it
promises (for example "a newer price is already saved" or "that holding is not in your list")
is exactly what a real run does. Bad rows are skipped and explained by line number.

Nothing here fetches data, and nothing places, changes or cancels an order.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bearproof.db import DatabaseError, HoldingsRepository, connect, migrate
from bearproof.db.prices import PriceStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from bearproof.importer import RowProblem, import_holdings, parse_holdings_csv
from bearproof.manual_prices import import_manual_prices, parse_manual_prices_csv
from bearproof.messages import Message
from bearproof.settings import Settings, SettingsError, load_secrets, load_settings
from bearproof.stops_import import import_stops, parse_stops_csv

HOLDINGS = "holdings"
PRICES = "prices"
STOPS = "stops"
KINDS = (HOLDINGS, PRICES, STOPS)

# A file of holdings, prices or stops is a few kilobytes. Anything this large is the wrong file.
MAX_FILE_BYTES = 2_000_000

_TITLES = {HOLDINGS: "Holdings file", PRICES: "Prices file", STOPS: "Stops file"}


@dataclass(frozen=True)
class ImportReport:
    """What an import did (or, when nothing was saved, would do), in plain words."""

    kind: str
    saved: bool
    fine: tuple[str, ...]
    skipped: tuple[RowProblem, ...]

    def text(self, web: bool = False) -> str:
        """The report in plain words. ``web`` words the last line for the Holdings page."""
        title = _TITLES[self.kind]
        count = len(self.fine)
        rows = f"{count} {'row is' if count == 1 else 'rows are'} fine"
        if self.saved:
            rows = f"{count} {'row' if count == 1 else 'rows'} saved"
        lines = [f"{title}: {rows}, {len(self.skipped)} skipped."]
        if not self.fine and not self.skipped:
            lines.append("The file has a header row but no rows under it.")
        if self.fine:
            lines.append("")
            lines.append("Saved:" if self.saved else "Would be saved:")
            lines.extend(f"  - {item}" for item in self.fine)
        if self.skipped:
            lines.append("")
            lines.append("Skipped:")
            for problem in self.skipped:
                where = f"Line {problem.line}: " if problem.line else ""
                lines.append(f"  - {where}{problem.message}")
        lines.append("")
        if self.saved and self.fine:
            lines.append("Done.")
        elif self.fine:
            keep = (
                "Press Save these rows to keep them."
                if web
                else "Run the same command with --save to keep these rows."
            )
            lines.append(f"Nothing was saved. {keep}")
        else:
            again = (
                "Fix the text and paste it again."
                if web
                else "Fix the file and run the command again."
            )
            lines.append(f"Nothing was saved. {again}")
        return "\n".join(lines) + "\n"


def today_for(settings: Settings, now: datetime) -> date:
    """The date now in the owner's time zone (a price or stop dated later is refused)."""
    name = settings.general.timezone
    try:
        return now.astimezone(ZoneInfo(name)).date()
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"The time zone '{name}' in your settings is not known. "
            "Use a name such as Europe/Warsaw."
        ) from None


def read_csv(path: Path) -> str:
    """Read a small CSV file as text, explaining in plain words why it cannot be used."""
    try:
        size = path.stat().st_size
    except OSError:
        raise ValueError(
            f"The file {path} was not found. Give the path of the CSV file, "
            "starting from the project folder."
        ) from None
    if not path.is_file():
        raise ValueError(f"{path} is not a file. Give the path of a CSV file.")
    if size > MAX_FILE_BYTES:
        raise ValueError(
            f"{path} is {size // 1000} KB, which is too big for a list of holdings, prices "
            "or stops. Check it is the right file."
        )
    try:
        return path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        raise ValueError(f"{path} could not be read ({exc.strerror}).") from None
    except UnicodeDecodeError:
        raise ValueError(
            f"{path} is not plain text. Save it as CSV (UTF-8) from your spreadsheet and try again."
        ) from None


def clean_pasted(text: str) -> str:
    """Text pasted into the Holdings page: drop a leading byte-order mark and refuse a huge one.

    Raises ``ValueError`` with a plain explanation when nothing is left or it is too big.
    """
    text = text.lstrip("\ufeff")
    if len(text) > MAX_FILE_BYTES or len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError(
            f"The pasted text is over {MAX_FILE_BYTES // 1_000_000} MB, which is too big for a "
            "list of holdings, prices or stops. Check it is the right file."
        )
    if not text.strip():
        raise ValueError("Nothing was pasted. Paste the rows of your CSV file, header row first.")
    return text


def _scratch_copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    """A copy of the database in memory, for rehearsing an import without keeping anything."""
    copy = sqlite3.connect(":memory:")
    copy.row_factory = sqlite3.Row
    copy.execute("PRAGMA foreign_keys = ON")
    conn.backup(copy)
    return copy


def _holding_line(ticker: str, exchange: str, quantity: object, tags: tuple[str, ...]) -> str:
    what = "watch only" if quantity is None else f"quantity {quantity}"
    themes = f", themes: {', '.join(tags)}" if tags else ""
    return f"{ticker} on {exchange}: {what}{themes}"


def _import_holdings(
    conn: sqlite3.Connection, text: str, settings: Settings, _now: datetime, saved: bool
) -> ImportReport:
    limit = settings.themes.max_tags_per_holding
    preview = parse_holdings_csv(text, limit)
    result = import_holdings(HoldingsRepository(conn), preview, ThemeStore(conn), limit)
    fine = tuple(
        _holding_line(
            h.ticker, h.exchange, h.quantity, preview.themes.get((h.ticker, h.exchange), ())
        )
        for h in result.added
    )
    return ImportReport(HOLDINGS, saved, fine, tuple(result.skipped))


def _import_prices(
    conn: sqlite3.Connection, text: str, settings: Settings, now: datetime, saved: bool
) -> ImportReport:
    preview = parse_manual_prices_csv(text, today=today_for(settings, now))
    result = import_manual_prices(PriceStore(conn), preview, now)
    fine = tuple(
        f"{q.ticker} on {q.exchange}: {q.price} {'pence ' if q.exchange == 'LSE' else ''}"
        f"dated {q.as_of:%Y-%m-%d}"
        for q in result.saved
    )
    return ImportReport(PRICES, saved, fine, tuple(result.skipped))


def _import_stops(
    conn: sqlite3.Connection, text: str, settings: Settings, now: datetime, saved: bool
) -> ImportReport:
    today = today_for(settings, now)
    preview = parse_stops_csv(text, today=today)
    result = import_stops(
        HoldingsRepository(conn), StopStore(conn), PriceStore(conn), preview, now, today
    )
    fine = [
        f"{e.ticker} on {e.exchange}: trigger {e.trigger}, "
        + (f"limit {e.limit}" if e.limit is not None else "no limit (stop market)")
        + f", set {e.set_on:%Y-%m-%d}"
        for e in result.recorded
    ]
    fine += [f"{e.ticker} on {e.exchange}: stop removed" for e in result.cleared]
    return ImportReport(STOPS, saved, tuple(fine), tuple(result.skipped))


_IMPORTERS = {HOLDINGS: _import_holdings, PRICES: _import_prices, STOPS: _import_stops}


def run_import(
    kind: str,
    text: str,
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    *,
    save: bool,
) -> ImportReport:
    """Import the CSV ``text``. Without ``save`` it runs on a copy and the database is untouched.

    Raises ``ValueError`` with a plain explanation when the file as a whole cannot be used.
    """
    if kind not in _IMPORTERS:
        raise ValueError(f"Unknown import '{kind}'. Use one of: {', '.join(KINDS)}.")
    try:
        if save:
            return _IMPORTERS[kind](conn, text, settings, now, True)
        scratch = _scratch_copy(conn)
        try:
            return _IMPORTERS[kind](scratch, text, settings, now, False)
        finally:
            scratch.close()
    except csv.Error:
        raise ValueError(
            "The text could not be read as a CSV table (for example, one cell is far too long "
            "or a quote is never closed). Save it again as CSV (UTF-8) from your spreadsheet."
        ) from None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="import",
        description="Read a CSV file of holdings, prices or stops. Shows what it would do "
        "unless you add --save.",
    )
    parser.add_argument("kind", choices=KINDS, help="what the file contains")
    parser.add_argument("file", type=Path, help="path to the CSV file")
    parser.add_argument("--save", action="store_true", help="keep the good rows")
    args = parser.parse_args(argv)
    try:
        text = read_csv(args.file)
        settings = load_settings()
        conn = connect(load_secrets().database_url)
        migrate(conn)
        now = datetime.now(UTC)
        report = run_import(args.kind, text, conn, settings, now, save=args.save)
    except (SettingsError, DatabaseError, ValueError) as exc:
        print(Message(f"The file could not be imported. {exc}").text(), file=sys.stderr)
        return 1
    print(report.text(), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
