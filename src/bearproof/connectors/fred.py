"""FRED (Federal Reserve Economic Data) client: the numbers behind several risk indicators.

``FredClient.fetch_series`` asks for the newest observations of one series (for example
``BAMLH0A0HYM2``, the high-yield spread) and returns them newest first as exact ``Decimal``
values. FRED writes a missing value as ``.``; those days are left out, never turned into zero.

The free key is sent as a request parameter (FRED offers no other way), so it is never put in
the description saved with the raw answer, and it never appears in an error message. The raw
answer goes to an optional sink before anything is parsed, so numbers can be re-checked later.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from bearproof.connectors.http import ConnectorError, HttpClient, Response
from bearproof.connectors.prices import RawSink

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
SOURCE = "FRED"
# Series ids are capital letters, digits and underscores, for example ``T10Y2Y``.
_SERIES_ID = re.compile(r"[A-Z0-9_]{1,40}")
MAX_OBSERVATIONS = 1000


@dataclass(frozen=True)
class Observation:
    """One published value of a series, for the day it describes."""

    day: date
    value: Decimal


@dataclass(frozen=True)
class FredSeries:
    series_id: str
    # Newest first, with days that have no value left out.
    observations: tuple[Observation, ...]

    @property
    def latest(self) -> Observation | None:
        return self.observations[0] if self.observations else None


def series_page_url(series_id: str) -> str:
    """The public FRED page of a series, used as the source link on screen."""
    return f"https://fred.stlouisfed.org/series/{series_id}"


class FredClient:
    """Fetches the newest observations of FRED series."""

    name = SOURCE

    def __init__(self, http: HttpClient, api_key: str, raw_sink: RawSink | None = None) -> None:
        self._http = http
        self._key = api_key
        self._sink = raw_sink

    def fetch_series(
        self, series_id: str, now: datetime, *, count: int = 30, since: date | None = None
    ) -> FredSeries:
        """The newest ``count`` published observations of ``series_id``, newest first.

        ``since`` leaves out anything before that day. Missing values are skipped, so the
        result can hold fewer than ``count`` entries.
        """
        if not _SERIES_ID.fullmatch(series_id):
            raise ValueError(f"'{series_id}' is not a FRED series id.")
        if not 1 <= count <= MAX_OBSERVATIONS:
            raise ValueError(f"Ask for between 1 and {MAX_OBSERVATIONS} observations.")
        if not self._key:
            raise ConnectorError(
                "The FRED key is not set, so economy and credit figures from FRED are skipped.",
                systemic=True,
            )
        params = {
            "series_id": series_id,
            "api_key": self._key,
            "file_type": "json",
            "sort_order": "desc",
            # Missing values are dropped after the request, so ask for a few extra.
            "limit": str(min(count + 10, MAX_OBSERVATIONS)),
        }
        if since is not None:
            params["observation_start"] = since.isoformat()
        response = self._http.get(FRED_OBSERVATIONS_URL, params)
        if self._sink is not None:
            self._sink(
                self.name,
                f"observations {series_id}",
                response.status,
                response.body[:200_000],
                now,
            )
        observations = self._parse(series_id, response)
        return FredSeries(series_id, observations[:count])

    def _parse(self, series_id: str, response: Response) -> tuple[Observation, ...]:
        if response.status in (401, 403):
            raise ConnectorError(
                "FRED did not accept the key. Check it was copied correctly.", systemic=True
            )
        if response.status == 429:
            raise ConnectorError(
                "FRED is limiting requests right now.", retryable=True, systemic=True
            )
        if response.status == 400:
            raise self._bad_request(series_id, response)
        if response.status != 200:
            raise ConnectorError(f"FRED had a problem (error {response.status}).", retryable=True)
        unreadable = ConnectorError("FRED sent an answer we could not read.")
        try:
            data = json.loads(response.body)
        except ValueError:
            raise unreadable from None
        rows = data.get("observations") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise unreadable
        parsed: list[Observation] = []
        for row in rows:
            if not isinstance(row, dict):
                raise unreadable
            stamp, text = row.get("date"), row.get("value")
            if not isinstance(stamp, str) or not isinstance(text, str):
                raise unreadable
            try:
                day = date.fromisoformat(stamp)
            except ValueError:
                raise unreadable from None
            text = text.strip()
            if text in ("", "."):
                continue  # FRED's way of saying "no value that day"
            try:
                value = Decimal(text)
            except InvalidOperation:
                raise unreadable from None
            if not value.is_finite():
                raise unreadable
            parsed.append(Observation(day, value))
        parsed.sort(key=lambda o: o.day, reverse=True)
        return tuple(parsed)

    def _bad_request(self, series_id: str, response: Response) -> ConnectorError:
        """FRED answers 400 for a bad key as well as for an unknown series; tell them apart."""
        message = ""
        try:
            data = json.loads(response.body)
            if isinstance(data, dict) and isinstance(data.get("error_message"), str):
                message = data["error_message"].lower()
        except ValueError:
            pass
        if "api_key" in message:
            return ConnectorError(
                "FRED did not accept the key. Check it was copied correctly.", systemic=True
            )
        return ConnectorError(
            f"FRED does not know the data series {series_id}. It may have been renamed or retired."
        )
