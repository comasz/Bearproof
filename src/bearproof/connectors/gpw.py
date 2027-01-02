"""End-of-day prices for Warsaw shares from the Warsaw Stock Exchange's own price archive.

The archive page offers one spreadsheet per trading day with every share's open, high, low,
close, change and volume. This is how it is used, inside the limits the owner set for this
private, single-user dashboard:

* at most one download per trading day, and only after that day's session has closed;
* the day's figures are kept (as text, in the raw answers), and a day that is already kept is
  never downloaded again, so a new holding on a day already fetched costs no request;
* any error or refusal is kept as well, and that day is not asked for again: no retries, the
  next session starts fresh;
* a plain descriptive User-Agent, and the site's ``robots.txt`` is read first and obeyed;
* the file is used on this machine only and never passed on.

Shares are listed under the exchange's own short name (for example ``11BIT``), so a holding is
matched by that name or by its ISIN. The spreadsheet has a column for every figure by its
Polish heading; if the headings change the file is refused and prices can be typed in instead.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from urllib.robotparser import RobotFileParser

from bearproof.connectors.http import BytesResponse, BytesTransport, ConnectorError, RateLimiter
from bearproof.connectors.prices import Quote, RawSink, history_bar
from bearproof.tickers import Listing, get_exchange

NAME = "GPW archive"
ARCHIVE_URL = "https://www.gpw.pl/price-archive"
ROBOTS_URL = "https://www.gpw.pl/robots.txt"
USER_AGENT = "Bearproof/0.1 (personal dashboard; one daily download)"
# The name robots.txt rules are matched against.
ROBOTS_AGENT = "Bearproof"
# The archive's code for the list of shares.
SHARES_TYPE = "10"
EXCHANGE = "GPW"
# A share list has a few hundred rows; this only stops a wrong file from filling the memory.
MAX_ROWS = 5000
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# Column headings of the spreadsheet (Polish, as the exchange writes them).
_COLUMNS = {
    "day": "Data",
    "name": "Nazwa",
    "isin": "ISIN",
    "currency": "Waluta",
    "open": "Kurs otwarcia",
    "high": "Kurs max",
    "low": "Kurs min",
    "close": "Kurs zamknięcia",
    "change": "Zmiana",
    "volume": "Wolumen",
}

# Answered with the status and text of what was kept for a request, or ``None``.
SavedAnswer = Callable[[str], tuple[int, str] | None]
# Called with a listing and the session day; returns the close of the session before it.
PreviousClose = Callable[[Listing, date], Decimal | None]
# Called with the time; returns the day of the newest session that has closed.
SessionDay = Callable[[datetime], date]


@dataclass(frozen=True)
class SessionRow:
    """One share's figures for a session. A figure the file left out is ``None``."""

    name: str
    isin: str
    currency: str
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    change_percent: Decimal | None
    volume: int | None


@dataclass(frozen=True)
class Session:
    day: date
    rows: tuple[SessionRow, ...]


def request_name(day: date) -> str:
    """The label under which a session's answer is kept."""
    return f"session {day.isoformat()}"


def archive_date(day: date) -> str:
    """The date as the archive's form writes it."""
    return day.strftime("%d-%m-%Y")


def read_sheet(data: bytes) -> list[list[object]]:
    """The first worksheet of an old-style spreadsheet file as rows of cell values."""
    import xlrd  # imported here: only this download needs it

    if not data.startswith(_OLE_MAGIC):
        raise ValueError("not a spreadsheet")
    try:
        book = xlrd.open_workbook(file_contents=data)
        sheet = book.sheet_by_index(0)
        if sheet.nrows > MAX_ROWS + 1:
            raise ValueError("too many rows")
        return [list(sheet.row_values(i)) for i in range(sheet.nrows)]
    except ValueError:
        raise
    except Exception as exc:  # the reader raises many kinds of error on a damaged file
        raise ValueError("damaged spreadsheet") from exc


def _number(cell: object) -> Decimal | None:
    """A finite, non-negative number from a cell, or ``None`` when empty or unusable."""
    if isinstance(cell, bool):
        return None
    if isinstance(cell, int | float):
        text = repr(cell)
    elif isinstance(cell, str):
        text = cell.strip().replace(",", ".").replace("\xa0", "").replace(" ", "")
    else:
        return None
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value >= 0 else None


def _signed(cell: object) -> Decimal | None:
    """Like ``_number`` but a negative figure is allowed (the change in percent)."""
    if isinstance(cell, int | float) and not isinstance(cell, bool):
        try:
            value = Decimal(repr(cell))
        except InvalidOperation:
            return None
        return value if value.is_finite() else None
    if isinstance(cell, str) and cell.strip().startswith("-"):
        positive = _number(cell.strip()[1:])
        return None if positive is None else -positive
    return _number(cell)


def _text(cell: object) -> str:
    return cell.strip() if isinstance(cell, str) else ""


def parse_session(table: Sequence[Sequence[object]], day: date) -> Session:
    """The shares of the session on ``day`` from the spreadsheet's rows.

    Raises ``ConnectorError`` when the headings are not the expected ones or the file is for
    another day. A row whose figures cannot be read keeps ``None`` for them and is never
    turned into a zero.
    """
    unreadable = ConnectorError(
        "The Warsaw price archive sent a file we could not read.", systemic=True
    )
    if not table:
        return Session(day, ())
    headings = [_text(cell) for cell in table[0]]
    missing = [title for title in _COLUMNS.values() if title not in headings]
    if missing:
        raise ConnectorError(
            "The Warsaw price archive has changed its layout, so its prices are not used. "
            "Enter the prices by hand for now.",
            systemic=True,
        )
    at = {key: headings.index(title) for key, title in _COLUMNS.items()}
    rows: list[SessionRow] = []
    for raw in table[1:]:
        if not any(str(cell).strip() for cell in raw):
            continue
        if len(raw) < len(headings):
            raise unreadable
        if _text(raw[at["day"]]) != day.isoformat():
            raise ConnectorError(
                f"The Warsaw price archive sent a file for another day than {day:%d %b %Y}, "
                "so it is not used.",
                systemic=True,
            )
        volume = _number(raw[at["volume"]])
        rows.append(
            SessionRow(
                name=_text(raw[at["name"]]),
                isin=_text(raw[at["isin"]]),
                currency=_text(raw[at["currency"]]).upper(),
                open=_number(raw[at["open"]]),
                high=_number(raw[at["high"]]),
                low=_number(raw[at["low"]]),
                close=_number(raw[at["close"]]),
                change_percent=_signed(raw[at["change"]]),
                volume=None if volume is None else int(volume),
            )
        )
    return Session(day, tuple(rows))


_CSV_HEADER = ("name", "isin", "currency", "open", "high", "low", "close", "change", "volume")


def _cell(value: object) -> str:
    return "" if value is None else str(value)


def session_to_text(session: Session) -> str:
    """The session as CSV text, which is what is kept."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("day", session.day.isoformat()))
    writer.writerow(_CSV_HEADER)
    for r in session.rows:
        writer.writerow(
            [r.name, r.isin, r.currency]
            + [_cell(v) for v in (r.open, r.high, r.low, r.close, r.change_percent, r.volume)]
        )
    return out.getvalue()


def session_from_text(text: str) -> Session:
    """Read back what ``session_to_text`` kept. Raises ``ValueError`` when it is damaged."""
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2 or rows[0][:1] != ["day"] or tuple(rows[1]) != _CSV_HEADER:
        raise ValueError("the kept session is damaged")
    day = date.fromisoformat(rows[0][1])

    def dec(value: str) -> Decimal | None:
        return Decimal(value) if value else None

    parsed = []
    for r in rows[2:]:
        if len(r) != len(_CSV_HEADER):
            raise ValueError("the kept session is damaged")
        volume = dec(r[8])
        parsed.append(
            SessionRow(
                r[0],
                r[1],
                r[2],
                dec(r[3]),
                dec(r[4]),
                dec(r[5]),
                dec(r[6]),
                dec(r[7]),
                None if volume is None else int(volume),
            )
        )
    return Session(day, tuple(parsed))


def find_row(session: Session, ticker: str) -> SessionRow:
    """The row of a holding, matched by the exchange's short name or by ISIN."""
    key = ticker.strip().upper()
    matches = [r for r in session.rows if key in (r.name.upper(), r.isin.upper())]
    if not matches:
        raise ConnectorError(
            f"The Warsaw price archive has no share called {ticker} on {session.day:%d %b %Y}. "
            "The exchange lists shares under its own short name (for example 11BIT), so check "
            "the ticker, or enter the price by hand."
        )
    if len(matches) > 1:
        raise ConnectorError(
            f"The Warsaw price archive lists {ticker} more than once, so it cannot tell "
            "which is yours. Enter the price by hand."
        )
    return matches[0]


def quote_from_row(
    listing: Listing, session: Session, row: SessionRow, previous: Decimal | None
) -> Quote:
    """The quote of one holding from its row."""
    currency = get_exchange(EXCHANGE).currency
    if row.currency != currency:
        raise ConnectorError(
            f"{listing.ticker} is quoted in {row.currency or 'an unknown currency'} in the "
            f"Warsaw price archive, not {currency}, so the price is not used. "
            "Enter the price by hand."
        )
    if row.close is None or row.close <= 0:
        raise ConnectorError(
            f"The Warsaw price archive has no closing price for {listing.ticker} "
            f"on {session.day:%d %b %Y}."
        )
    if previous is None and row.change_percent is not None and row.change_percent > Decimal(-100):
        # The file gives the change in percent, not the earlier close: work it back.
        previous = (row.close / (1 + row.change_percent / 100)).quantize(Decimal("0.0001"))
    day_low = row.low if row.low is not None and row.low > 0 else None
    bar = (
        history_bar(session.day, row.high, row.low, row.close, row.volume, NAME)
        if row.high is not None
        else None
    )
    return Quote(
        listing.ticker,
        listing.exchange,
        row.close,
        previous if previous is not None and previous > 0 else None,
        row.volume,
        datetime(session.day.year, session.day.month, session.day.day, tzinfo=UTC),
        end_of_day=True,
        source=NAME,
        day_low=day_low,
        history=(bar,) if bar is not None else (),
    )


class GpwArchiveClient:
    """Prices for Warsaw listings from the exchange's daily archive, one download a day."""

    name = NAME

    def __init__(
        self,
        transport: BytesTransport,
        limiter: RateLimiter,
        *,
        session_day: SessionDay,
        saved: SavedAnswer,
        raw_sink: RawSink,
        previous_close: PreviousClose | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._transport = transport
        self._limiter = limiter
        self._session_day = session_day
        self._saved = saved
        self._sink = raw_sink
        self._previous = previous_close
        self._timeout = timeout
        self._sessions: dict[date, Session | ConnectorError] = {}

    def supports(self, listing: Listing) -> bool:
        return listing.exchange == EXCHANGE

    def fetch(self, listing: Listing, now: datetime) -> Quote:
        day = self._session_day(now)
        session = self._session(day, now)
        if not session.rows:
            raise ConnectorError(
                f"The Warsaw price archive has no shares for {day:%d %b %Y}, which is usually a "
                "market holiday. The last price stays in use.",
                systemic=True,
            )
        row = find_row(session, listing.ticker)
        previous = self._previous(listing, day) if self._previous is not None else None
        return quote_from_row(listing, session, row, previous)

    def _session(self, day: date, now: datetime) -> Session:
        known = self._sessions.get(day)
        if known is None:
            try:
                known = self._load(day, now)
            except ConnectorError as exc:
                known = exc
            self._sessions[day] = known
        if isinstance(known, ConnectorError):
            raise known
        return known

    def _load(self, day: date, now: datetime) -> Session:
        request = request_name(day)
        kept = self._saved(request)
        if kept is not None:
            status, text = kept
            if status == 200:
                try:
                    return session_from_text(text)
                except (ValueError, InvalidOperation):
                    raise ConnectorError(
                        "The kept Warsaw price list for this day could not be read, and it is "
                        "not downloaded again today. Enter the prices by hand.",
                        systemic=True,
                    ) from None
            raise ConnectorError(
                f"{text} The archive is not asked again before the next session.", systemic=True
            )
        return self._download(day, request, now)

    def _download(self, day: date, request: str, now: datetime) -> Session:
        try:
            self._check_robots()
            session = parse_session(self._get_sheet(day), day)
        except ConnectorError as exc:
            self._sink(NAME, request, 0, exc.plain, now)
            raise ConnectorError(exc.plain, systemic=True) from exc
        self._sink(NAME, request, 200, session_to_text(session), now)
        return session

    def _check_robots(self) -> None:
        self._limiter.acquire()
        response = self._transport.get(ROBOTS_URL, {}, {}, self._timeout)
        if response.status >= 500 or response.status in (408, 429):
            raise ConnectorError(
                f"The Warsaw exchange website had a problem (error {response.status}) "
                "when its rules for automatic visitors were read."
            )
        if response.status != 200:
            return  # no rules file: nothing is forbidden
        rules = RobotFileParser()
        rules.parse(response.body.decode("utf-8", errors="replace").splitlines())
        if not rules.can_fetch(ROBOTS_AGENT, ARCHIVE_URL):
            raise ConnectorError(
                "The Warsaw exchange website now asks automatic visitors to stay away from "
                "its price archive, so it is no longer used. Enter the prices by hand."
            )

    def _get_sheet(self, day: date) -> list[list[object]]:
        self._limiter.acquire()
        params = {"fetch": "1", "type": SHARES_TYPE, "instrument": "", "date": archive_date(day)}
        response = self._transport.get(ARCHIVE_URL, params, {}, self._timeout)
        _check_status(response, day)
        try:
            return read_sheet(response.body)
        except ValueError:
            raise ConnectorError(
                "The Warsaw price archive sent something other than the price file "
                "(perhaps a web page or a check for visitors), so no price was read."
            ) from None


def _check_status(response: BytesResponse, day: date) -> None:
    if response.status in (401, 403, 429):
        raise ConnectorError(
            "The Warsaw exchange website refused the download of its price archive, "
            "so it is left alone. Enter the prices by hand."
        )
    if response.status != 200:
        raise ConnectorError(
            f"The Warsaw exchange website had a problem (error {response.status}) "
            f"with the price archive of {day:%d %b %Y}."
        )
