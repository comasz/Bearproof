"""A small HTTP layer shared by the connectors: rate limiting, retries and back-off.

Connectors never call the network directly. They receive a ``Transport``, so tests can
pass a fake one and nothing in the test suite touches the internet.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

Clock = Callable[[], float]
Sleeper = Callable[[float], None]

RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class ConnectorError(Exception):
    """A fetch failed. ``plain`` is a sentence the owner can read."""

    def __init__(self, plain: str, *, retryable: bool = False, systemic: bool = False) -> None:
        super().__init__(plain)
        self.plain = plain
        self.retryable = retryable
        # True when every further request to this provider is pointless this run
        # (bad key, plan limits, access blocked), so callers can stop asking it.
        self.systemic = systemic


@dataclass(frozen=True)
class Response:
    status: int
    body: str
    headers: Mapping[str, str]


class Transport(Protocol):
    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> Response:
        """Perform one GET. Raise ``ConnectorError`` (retryable) on network failure."""
        ...


class RateLimiter:
    """Allow at most ``max_requests`` in any ``period`` seconds, waiting when needed.

    A sliding window, so a burst never exceeds the provider's limit. The clock and the
    sleep function are injectable so tests run instantly.
    """

    def __init__(
        self,
        max_requests: int,
        period: float = 60.0,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleeper = time.sleep,
    ) -> None:
        if max_requests < 1 or period <= 0:
            raise ValueError("A rate limit needs at least one request and a period above zero.")
        self._max = max_requests
        self._period = period
        self._clock = clock
        self._sleep = sleep
        self._starts: deque[float] = deque()

    def acquire(self) -> None:
        """Block until one more request is allowed, then record it."""
        while True:
            now = self._clock()
            while self._starts and now - self._starts[0] >= self._period:
                self._starts.popleft()
            if len(self._starts) < self._max:
                self._starts.append(now)
                return
            self._sleep(self._period - (now - self._starts[0]))


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    backoff_seconds: float = 2.0
    backoff_max_seconds: float = 60.0

    def wait_for(self, attempt: int, retry_after: float | None = None) -> float:
        """Seconds to wait before retry number ``attempt`` (1 for the first retry)."""
        wait = min(self.backoff_seconds * (2.0 ** (attempt - 1)), self.backoff_max_seconds)
        if retry_after is not None:
            wait = max(wait, min(retry_after, self.backoff_max_seconds))
        return wait


def _retry_after(response: Response) -> float | None:
    for key, value in response.headers.items():
        if key.lower() == "retry-after":
            try:
                return max(0.0, float(value))
            except ValueError:
                return None
    return None


class HttpClient:
    """Rate-limited GET with retries on rate-limit and server errors.

    Returns the final ``Response`` whatever its status once retries are used up or the
    status is not worth retrying; callers decide what a 401 or 404 means for them.
    """

    def __init__(
        self,
        transport: Transport,
        limiter: RateLimiter,
        *,
        policy: RetryPolicy | None = None,
        timeout: float = 15.0,
        sleep: Sleeper = time.sleep,
        retry_statuses: frozenset[int] = RETRYABLE_STATUS,
    ) -> None:
        self._transport = transport
        self._limiter = limiter
        self._retry_statuses = retry_statuses
        self._policy = policy or RetryPolicy()
        self._timeout = timeout
        self._sleep = sleep

    def get(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        attempt = 0
        while True:
            self._limiter.acquire()
            try:
                response = self._transport.get(url, params or {}, headers or {}, self._timeout)
            except ConnectorError as exc:
                if not exc.retryable or attempt >= self._policy.max_retries:
                    raise
                attempt += 1
                self._sleep(self._policy.wait_for(attempt))
                continue
            if response.status not in self._retry_statuses or attempt >= self._policy.max_retries:
                return response
            attempt += 1
            self._sleep(self._policy.wait_for(attempt, _retry_after(response)))


class UrllibTransport:
    """The real transport, using only the standard library. Not used in tests."""

    def __init__(self, user_agent: str = "Bearproof") -> None:
        self._user_agent = user_agent

    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> Response:
        full = f"{url}?{urlencode(params)}" if params else url
        if not full.lower().startswith("https://"):
            raise ConnectorError("Only secure (https) data addresses are allowed.")
        request = urllib.request.Request(full, headers={"User-Agent": self._user_agent, **headers})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                body = resp.read(5_000_000).decode("utf-8", errors="replace")
                return Response(resp.status, body, dict(resp.headers.items()))
        except urllib.error.HTTPError as exc:
            body = exc.read(100_000).decode("utf-8", errors="replace")
            return Response(exc.code, body, dict(exc.headers.items()))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ConnectorError("The data provider could not be reached.", retryable=True) from exc


@dataclass(frozen=True)
class BytesResponse:
    """An answer whose body is kept as bytes, for files that are not text."""

    status: int
    body: bytes
    headers: Mapping[str, str]


class BytesTransport(Protocol):
    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> BytesResponse:
        """Perform one GET. Raise ``ConnectorError`` on network failure."""
        ...


class _SecureRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never to an address that is not https."""

    def redirect_request(  # type: ignore[no-untyped-def]
        self, req, fp, code, msg, headers, newurl
    ):
        if not newurl.lower().startswith("https://"):
            raise ConnectorError("The data provider tried to send us to an insecure address.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrllibBytesTransport:
    """The real transport for file downloads, using only the standard library.

    Not used in tests. It reads at most ``max_bytes`` and refuses anything larger, so a wrong
    answer cannot fill the memory.
    """

    def __init__(self, user_agent: str = "Bearproof", max_bytes: int = 8_000_000) -> None:
        self._user_agent = user_agent
        self._max_bytes = max_bytes
        self._opener = urllib.request.build_opener(_SecureRedirects)

    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> BytesResponse:
        full = f"{url}?{urlencode(params)}" if params else url
        if not full.lower().startswith("https://"):
            raise ConnectorError("Only secure (https) data addresses are allowed.")
        request = urllib.request.Request(full, headers={"User-Agent": self._user_agent, **headers})
        try:
            with self._opener.open(request, timeout=timeout) as resp:
                body = resp.read(self._max_bytes + 1)
                status, reply = resp.status, dict(resp.headers.items())
        except urllib.error.HTTPError as exc:
            return BytesResponse(exc.code, exc.read(100_000), dict(exc.headers.items()))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ConnectorError("The data provider could not be reached.") from exc
        if len(body) > self._max_bytes:
            raise ConnectorError("The data provider sent a file larger than expected.")
        return BytesResponse(status, body, reply)
