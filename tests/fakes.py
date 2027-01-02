"""Test doubles for the connectors. Nothing here touches the network."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from bearproof.connectors.http import BytesResponse, ConnectorError, Response


@dataclass
class Call:
    url: str
    params: dict[str, str]
    headers: dict[str, str]


@dataclass
class FakeTransport:
    """Replays queued responses (or errors) and records every call."""

    queue: list[Response | ConnectorError] = field(default_factory=list)
    router: Callable[[str, Mapping[str, str]], Response | ConnectorError] | None = None
    calls: list[Call] = field(default_factory=list)

    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> Response:
        self.calls.append(Call(url, dict(params), dict(headers)))
        item = self.router(url, params) if self.router else self.queue.pop(0)
        if isinstance(item, ConnectorError):
            raise item
        return item


def ok(body: str, status: int = 200, **headers: str) -> Response:
    return Response(status, body, headers)


class FakeClock:
    """A clock that only moves when ``sleep`` is called."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@dataclass
class FakeBytesTransport:
    """Replays queued file answers (or errors) and records every call."""

    queue: list[BytesResponse | ConnectorError] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)

    def get(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> BytesResponse:
        self.calls.append(Call(url, dict(params), dict(headers)))
        item = self.queue.pop(0)
        if isinstance(item, ConnectorError):
            raise item
        return item


def file_ok(body: bytes, status: int = 200) -> BytesResponse:
    return BytesResponse(status, body, {})
