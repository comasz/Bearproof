"""SEC EDGAR client: who files what, for insider, big-investor and stake notices.

The SEC asks every automatic visitor to say who it is and to stay at or below 10 requests a
second. This client therefore refuses to send anything until the owner's contact name and email
are set, sends them in the ``User-Agent`` of every request, and is built with a request limiter
that can never be set above 10 a second (``build_edgar_http``).

It reads three things:

* the SEC's list of tickers and their company numbers (CIK), to find the company behind a ticker;
* a company's recent filings (form type, filing date, accession number, main document);
* one filing document, only from ``www.sec.gov/Archives`` (the Form 4 item parses those).

The contact details are the owner's personal data: they are sent to the SEC as required but are
never put in the raw copy of an answer, in a message or in a log line.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from bearproof.connectors.http import (
    RETRYABLE_STATUS,
    Clock,
    ConnectorError,
    HttpClient,
    RateLimiter,
    Response,
    RetryPolicy,
    Sleeper,
    Transport,
)
from bearproof.connectors.prices import RawSink
from bearproof.settings import ConnectorSettings

SOURCE = "SEC EDGAR"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
ARCHIVE_PREFIX = "/Archives/edgar/data/"
# The SEC's own limit. Whatever the setting says, the client never goes above it.
SEC_MAX_REQUESTS_PER_SECOND = 10

# Form types, as the SEC writes them in a filing list. Amendments end in "/A".
FORMS_INSIDER_TRADES = ("4", "4/A")
FORMS_PLANNED_SALE = ("144", "144/A")
# Stakes above 5%. The SEC renamed these in December 2024 ("SC 13D" became "SCHEDULE 13D"),
# and older filings keep the old names, so both are listed.
FORMS_BIG_STAKE = (
    "SC 13D",
    "SC 13D/A",
    "SC 13G",
    "SC 13G/A",
    "SCHEDULE 13D",
    "SCHEDULE 13D/A",
    "SCHEDULE 13G",
    "SCHEDULE 13G/A",
)
FORMS_FUND_HOLDINGS = ("13F-HR", "13F-HR/A")

_CIK = re.compile(r"[0-9]{1,10}")
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_DOCUMENT_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,9}")
_EMAIL = re.compile(r"[^\s@<>()\[\],;:\"\\]+@[^\s@<>()\[\],;:\"\\]+\.[^\s@<>()\[\],;:\"\\]+")
MAX_CONTACT_CHARS = 120
RAW_BODY_CHARS = 200_000


@dataclass(frozen=True)
class Company:
    """A company the SEC knows, by its company number (CIK)."""

    cik: int
    ticker: str
    name: str


@dataclass(frozen=True)
class Filing:
    """One line of a company's filing list."""

    accession: str  # for example 0001234567-26-000123
    form: str  # for example "4" or "SCHEDULE 13D/A"
    filed_on: date
    # The day the filing is about (the trade day for a Form 4), when the SEC gives one.
    report_date: date | None
    accepted_at: datetime | None
    # The main document's name inside the filing folder; can be empty.
    document: str


@dataclass(frozen=True)
class CompanyFilings:
    cik: int
    name: str
    # Newest first.
    filings: tuple[Filing, ...]
    # True when the SEC lists older filings in extra files that are not read here.
    older_not_read: bool


class TickerDirectory:
    """The SEC's ticker list, looked up by ticker."""

    def __init__(self, companies: dict[str, Company]) -> None:
        self._by_ticker = companies

    def __len__(self) -> int:
        return len(self._by_ticker)

    def find(self, ticker: str) -> Company | None:
        """The company for a ticker, or ``None``.

        The SEC writes share classes with a hyphen (``ABC-B``); a dot (``ABC.B``) is accepted.
        """
        return self._by_ticker.get(ticker.strip().upper().replace(".", "-"))


def declared_user_agent(name: str, email: str) -> str:
    """The ``User-Agent`` the SEC asks for: a program name plus who is responsible for it.

    Raises ``ConnectorError`` (with nothing sent) when either part is missing or cannot be a
    name or an email, so a request never goes out undeclared or with a broken header.
    """
    name, email = name.strip(), email.strip()
    if not name or not email:
        raise ConnectorError(
            "The SEC asks everyone who downloads filings to say who they are, and the contact "
            "name and email are not set, so SEC filings are skipped. Set "
            "BEARPROOF_EDGAR_CONTACT_NAME and BEARPROOF_EDGAR_CONTACT_EMAIL in your .env file.",
            systemic=True,
        )
    if (
        len(name) > MAX_CONTACT_CHARS
        or len(email) > MAX_CONTACT_CHARS
        or any(ord(c) < 32 or ord(c) == 127 for c in name + email)
        or not _EMAIL.fullmatch(email)
    ):
        raise ConnectorError(
            "The SEC contact name or email in your .env file cannot be used. The name must be "
            "one short line and the email must look like an address, so SEC filings are "
            "skipped until that is fixed.",
            systemic=True,
        )
    return f"Bearproof {name} {email}"


def build_edgar_http(
    transport: Transport,
    connectors: ConnectorSettings,
    *,
    clock: Clock = time.monotonic,
    sleep: Sleeper = time.sleep,
) -> HttpClient:
    """An ``HttpClient`` that makes at most the allowed requests a second, and never above 10."""
    per_second = max(1, min(connectors.edgar_max_requests_per_second, SEC_MAX_REQUESTS_PER_SECOND))
    return HttpClient(
        transport,
        RateLimiter(per_second, 1.0, clock=clock, sleep=sleep),
        policy=RetryPolicy(
            connectors.max_retries,
            connectors.retry_backoff_seconds,
            connectors.retry_backoff_max_seconds,
        ),
        timeout=connectors.request_timeout_seconds,
        sleep=sleep,
        # Asking again right after the SEC says "too many" only prolongs the block.
        retry_statuses=RETRYABLE_STATUS - {429},
    )


def cik_text(cik: int | str) -> str:
    """A company number as digits, or ``ValueError``."""
    text = str(cik).strip()
    if not _CIK.fullmatch(text) or int(text) == 0:
        raise ValueError(f"'{cik}' is not an SEC company number.")
    return str(int(text))


def filing_url(cik: int | str, accession: str, document: str) -> str:
    """The address of one document inside a filing, for example a Form 4's XML file."""
    if not _ACCESSION.fullmatch(accession):
        raise ValueError(f"'{accession}' is not an SEC accession number.")
    parts = document.split("/")
    if not all(_DOCUMENT_PART.fullmatch(p) and ".." not in p for p in parts):
        raise ValueError(f"'{document}' is not a document name inside an SEC filing.")
    return ARCHIVE_URL.format(
        cik=cik_text(cik), accession=accession.replace("-", ""), document=document
    )


class EdgarClient:
    """Reads the SEC's ticker list, company filing lists and filing documents."""

    name = SOURCE

    def __init__(
        self,
        http: HttpClient,
        contact_name: str,
        contact_email: str,
        raw_sink: RawSink | None = None,
    ) -> None:
        self._http = http
        self._name = contact_name
        self._email = contact_email
        self._sink = raw_sink

    def fetch_tickers(self, now: datetime) -> TickerDirectory:
        """The SEC's list of tickers and company numbers (about one megabyte)."""
        response = self._get(TICKERS_URL)
        self._keep("tickers", response, now)
        data = self._json(response)
        if not isinstance(data, dict):
            raise _unreadable()
        companies: dict[str, Company] = {}
        for row in data.values():
            if not isinstance(row, dict):
                raise _unreadable()
            cik, ticker, title = row.get("cik_str"), row.get("ticker"), row.get("title")
            if (
                not isinstance(cik, int)
                or isinstance(cik, bool)
                or cik <= 0
                or not isinstance(ticker, str)
                or not isinstance(title, str)
            ):
                raise _unreadable()
            symbol = ticker.strip().upper()
            if not _TICKER.fullmatch(symbol):
                raise _unreadable()
            companies.setdefault(symbol, Company(cik, symbol, title.strip()))
        return TickerDirectory(companies)

    def fetch_filings(
        self,
        cik: int | str,
        now: datetime,
        *,
        forms: Collection[str] | None = None,
        since: date | None = None,
    ) -> CompanyFilings:
        """A company's recent filings, newest first.

        ``forms`` keeps only those form types (see the ``FORMS_*`` lists); ``since`` leaves out
        anything filed before that day. The SEC's main list holds roughly the latest thousand
        filings or a year, whichever is more; older ones sit in extra files that are not read,
        and ``older_not_read`` says so.
        """
        number = cik_text(cik)
        response = self._get(SUBMISSIONS_URL.format(cik=int(number)), missing_is_unknown=True)
        self._keep(f"submissions CIK{int(number):010d}", response, now)
        data = self._json(response)
        recent = _dig(data, "filings", "recent")
        if not isinstance(recent, dict):
            raise _unreadable()
        name = data.get("name") if isinstance(data, dict) else None
        wanted = {f.strip().upper() for f in forms} if forms is not None else None
        filings = [
            f
            for f in _filings(recent)
            if (wanted is None or f.form.upper() in wanted)
            and (since is None or f.filed_on >= since)
        ]
        filings.sort(key=lambda f: (f.filed_on, f.accepted_at or _EPOCH), reverse=True)
        extra = _dig(data, "filings", "files")
        return CompanyFilings(
            int(number),
            name.strip() if isinstance(name, str) else "",
            tuple(filings),
            older_not_read=isinstance(extra, list) and bool(extra),
        )

    def fetch_document(self, url: str, now: datetime, *, keep_raw: bool = True) -> str:
        """The text of one filing document. Only ``www.sec.gov/Archives/edgar/data`` is read."""
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != "www.sec.gov"
            or parts.port is not None
            or parts.username is not None
            or parts.query
            or parts.fragment
            or not parts.path.startswith(ARCHIVE_PREFIX)
            or ".." in parts.path.split("/")
        ):
            raise ValueError("Only filing documents on www.sec.gov can be downloaded.")
        response = self._get(url, missing_is_unknown=True)
        if keep_raw:
            self._keep(f"document {parts.path[len(ARCHIVE_PREFIX) :]}", response, now)
        return response.body

    def _get(self, url: str, *, missing_is_unknown: bool = False) -> Response:
        agent = declared_user_agent(self._name, self._email)
        response = self._http.get(url, headers={"User-Agent": agent})
        status = response.status
        if status in (403, 429):
            raise ConnectorError(
                "The SEC refused the request. This happens when requests come too fast or when "
                "the contact name and email are missing or not accepted, and it usually "
                "passes after about ten minutes. Filings are skipped for now.",
                systemic=True,
            )
        if status == 404 and missing_is_unknown:
            raise ConnectorError("The SEC has no such company or filing.")
        if status != 200:
            raise ConnectorError(f"The SEC had a problem (error {status}).", retryable=True)
        return response

    def _keep(self, request: str, response: Response, now: datetime) -> None:
        if self._sink is not None:
            self._sink(self.name, request, response.status, response.body[:RAW_BODY_CHARS], now)

    @staticmethod
    def _json(response: Response) -> Any:
        try:
            return json.loads(response.body)
        except ValueError:
            raise _unreadable() from None


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _unreadable() -> ConnectorError:
    return ConnectorError("The SEC sent an answer we could not read.")


def _dig(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _text_column(recent: dict[str, Any], key: str, *, required: bool) -> list[str] | None:
    column = recent.get(key)
    if column is None and not required:
        return None
    if not isinstance(column, list) or not all(isinstance(v, str) for v in column):
        raise _unreadable()
    return column


def _filings(recent: dict[str, Any]) -> list[Filing]:
    """Turn the SEC's column-by-column lists into one ``Filing`` per row."""
    accessions = _text_column(recent, "accessionNumber", required=True)
    forms = _text_column(recent, "form", required=True)
    filed = _text_column(recent, "filingDate", required=True)
    documents = _text_column(recent, "primaryDocument", required=True)
    reported = _text_column(recent, "reportDate", required=False)
    accepted = _text_column(recent, "acceptanceDateTime", required=False)
    assert accessions is not None and forms is not None and filed is not None
    assert documents is not None
    size = len(accessions)
    columns = [forms, filed, documents] + [c for c in (reported, accepted) if c is not None]
    if any(len(c) != size for c in columns):
        raise _unreadable()
    rows: list[Filing] = []
    for i in range(size):
        if not _ACCESSION.fullmatch(accessions[i]) or not forms[i].strip():
            raise _unreadable()
        try:
            filed_on = date.fromisoformat(filed[i])
            report_date = date.fromisoformat(reported[i]) if reported and reported[i] else None
            accepted_at = _moment(accepted[i]) if accepted and accepted[i] else None
        except ValueError:
            raise _unreadable() from None
        rows.append(
            Filing(
                accessions[i], forms[i].strip(), filed_on, report_date, accepted_at, documents[i]
            )
        )
    return rows


def _moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
