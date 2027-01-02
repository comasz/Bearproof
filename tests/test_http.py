import pytest

from bearproof.connectors.http import (
    ConnectorError,
    HttpClient,
    RateLimiter,
    Response,
    RetryPolicy,
    UrllibBytesTransport,
    UrllibTransport,
    _SecureRedirects,
)
from tests.fakes import FakeClock, FakeTransport, ok


def test_limiter_allows_burst_then_waits() -> None:
    clock = FakeClock()
    limiter = RateLimiter(3, 60, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        limiter.acquire()
    assert clock.slept == []
    limiter.acquire()
    assert clock.slept == [60]


def test_limiter_never_exceeds_window() -> None:
    clock = FakeClock()
    limiter = RateLimiter(2, 10, clock=clock, sleep=clock.sleep)
    starts = []
    for _ in range(7):
        limiter.acquire()
        starts.append(clock.now)
    for i in range(len(starts) - 2):
        assert starts[i + 2] - starts[i] >= 10


def test_limiter_rejects_nonsense() -> None:
    with pytest.raises(ValueError, match="rate limit"):
        RateLimiter(0)


def make_client(transport: FakeTransport, clock: FakeClock, retries: int = 3) -> HttpClient:
    return HttpClient(
        transport,
        RateLimiter(100, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(retries, 2.0, 10.0),
        sleep=clock.sleep,
    )


def test_retries_rate_limit_then_succeeds() -> None:
    clock = FakeClock()
    transport = FakeTransport([ok("", 429), ok("", 503), ok("fine")])
    response = make_client(transport, clock).get("https://x.test/a")
    assert response.body == "fine"
    assert clock.slept == [2.0, 4.0]


def test_retry_after_header_is_respected_but_capped() -> None:
    clock = FakeClock()
    transport = FakeTransport(
        [ok("", 429, **{"Retry-After": "7"}), ok("", 429, **{"retry-after": "999"}), ok("x")]
    )
    make_client(transport, clock).get("https://x.test/a")
    assert clock.slept == [7.0, 10.0]


def test_gives_up_and_returns_last_response() -> None:
    clock = FakeClock()
    transport = FakeTransport([ok("", 500)] * 3)
    response = make_client(transport, clock, retries=2).get("https://x.test/a")
    assert response.status == 500
    assert len(transport.calls) == 3


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_client_errors_are_not_retried(status: int) -> None:
    clock = FakeClock()
    transport = FakeTransport([ok("", status)])
    assert make_client(transport, clock).get("https://x.test/a").status == status
    assert len(transport.calls) == 1
    assert clock.slept == []


def test_network_errors_retry_then_raise() -> None:
    clock = FakeClock()
    down = ConnectorError("down", retryable=True)
    transport = FakeTransport([down, down, down])
    with pytest.raises(ConnectorError):
        make_client(transport, clock, retries=2).get("https://x.test/a")
    assert len(transport.calls) == 3


def test_non_retryable_error_raises_at_once() -> None:
    clock = FakeClock()
    transport = FakeTransport([ConnectorError("bad address")])
    with pytest.raises(ConnectorError):
        make_client(transport, clock).get("https://x.test/a")
    assert len(transport.calls) == 1


def test_every_attempt_goes_through_the_limiter() -> None:
    clock = FakeClock()
    transport = FakeTransport([ok("", 500), ok("", 500), ok("ok")])
    limiter = RateLimiter(1, 30, clock=clock, sleep=clock.sleep)
    client = HttpClient(transport, limiter, policy=RetryPolicy(3, 1.0, 5.0), sleep=clock.sleep)
    client.get("https://x.test/a")
    assert len(transport.calls) == 3
    # The window forced a 30 second spacing even though back-off alone was shorter.
    assert sum(clock.slept) >= 60


def test_real_transport_refuses_plain_http() -> None:
    with pytest.raises(ConnectorError, match="https"):
        UrllibTransport().get("http://example.test/a", {}, {}, 1.0)


def test_response_is_plain_data() -> None:
    assert Response(200, "a", {}).status == 200


def test_bytes_transport_refuses_an_address_that_is_not_https() -> None:
    with pytest.raises(ConnectorError):
        UrllibBytesTransport().get("http://example.invalid/file", {}, {}, 1.0)


def test_redirects_to_an_insecure_address_are_refused() -> None:
    import urllib.request

    handler = _SecureRedirects()
    request = urllib.request.Request("https://example.invalid/a")
    with pytest.raises(ConnectorError):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "http://example.invalid/b",  # type: ignore[arg-type]
        )
    followed = handler.redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://example.invalid/b",  # type: ignore[arg-type]
    )
    assert followed is not None
    assert followed.full_url == "https://example.invalid/b"
