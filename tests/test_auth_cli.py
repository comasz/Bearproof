"""Creating and unlocking the login from the terminal, and the dashboard start-up check."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bearproof.auth import totp
from bearproof.auth.cli import create_login, enrolment_text, unlock_login
from bearproof.auth.service import LoginService, LoginStatus
from bearproof.db import connect
from bearproof.db.auth import AuthStore
from bearproof.settings import load_settings
from bearproof.web.__main__ import is_loopback, startup_problem

PASSWORD = "tulip anchor velvet 42"
NOW = datetime(2026, 3, 3, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    url = f"sqlite:///{tmp_path / 'cli.db'}"
    monkeypatch.setenv("BEARPROOF_DATABASE_URL", url)
    monkeypatch.delenv("BEARPROOF_SETTINGS_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    yield url


def typed(*answers: str) -> Callable[[str], str]:
    queue = list(answers)
    return lambda _prompt: queue.pop(0)


def test_create_shows_the_enrolment_once_and_the_login_works(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    shown: list[str] = []
    assert create_login([], typed(PASSWORD, PASSWORD), shown.append, NOW) == 0
    text = shown[0]
    assert "Setup key:" in text and "otpauth://totp/" in text
    assert text.count("-") >= 8 * 3  # eight codes with three dashes each
    assert PASSWORD not in text
    secret = text.split("Setup key: ")[1].split()[0]

    conn = connect(db_url)
    service = LoginService(AuthStore(conn), load_settings().web)
    pending = service.begin_login(PASSWORD, NOW)
    assert pending.status is LoginStatus.NEEDS_SECOND_FACTOR and pending.token
    code = totp.code_for_step(secret, totp.step_at(NOW.timestamp()))
    assert service.complete_login(pending.token, code, NOW).status is LoginStatus.SIGNED_IN
    conn.close()
    assert capsys.readouterr().out == ""  # nothing else was printed


def test_a_second_create_needs_replace(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert create_login([], typed(PASSWORD, PASSWORD), lambda _: None, NOW) == 0
    assert create_login([], typed("never asked"), lambda _: None, NOW) == 1
    assert "--replace" in capsys.readouterr().err
    assert (
        create_login(
            ["--replace"],
            typed("another long passphrase", "another long passphrase"),
            lambda _: None,
            NOW,
        )
        == 0
    )
    conn = connect(db_url)
    service = LoginService(AuthStore(conn), load_settings().web)
    assert service.begin_login(PASSWORD, NOW).status is LoginStatus.WRONG
    assert (
        service.begin_login("another long passphrase", NOW).status
        is LoginStatus.NEEDS_SECOND_FACTOR
    )
    conn.close()


def test_passwords_that_do_not_match_change_nothing(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert create_login([], typed(PASSWORD, "something else entirely"), lambda _: None, NOW) == 1
    assert "did not match" in capsys.readouterr().err
    assert AuthStore(connect(db_url)).account() is None


def test_a_weak_password_is_explained(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert create_login([], typed("short", "short"), lambda _: None, NOW) == 1
    err = capsys.readouterr().err
    assert "at least 12 characters" in err and "short" not in err.replace("at least", "")
    assert AuthStore(connect(db_url)).account() is None


def test_unlock_clears_a_pause(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    conn = connect(db_url)
    from bearproof.db import migrate

    migrate(conn)
    store = AuthStore(conn)
    assert store.record_failure(NOW, 3, 15) is None
    store.record_failure(NOW, 3, 15)
    assert store.record_failure(NOW, 3, 15) is not None
    shown: list[str] = []
    assert unlock_login([], shown.append) == 0
    assert store.throttle() == (0, None)
    assert "no longer paused" in shown[0]
    conn.close()


def test_a_bad_database_address_is_explained(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BEARPROOF_DATABASE_URL", "postgres://nope")
    assert create_login([], typed(), lambda _: None, NOW) == 1
    assert "Could not create the login" in capsys.readouterr().err
    assert unlock_login([], lambda _: None) == 1


def test_enrolment_text_lists_every_code() -> None:
    from bearproof.auth.service import Enrolment

    text = enrolment_text(
        Enrolment("SECRETKEY", "otpauth://x", ["AAAA-BBBB-CCCC-DDDD", "EEEE-FFFF-GGGG-HHHH"])
    )
    assert "SECRETKEY" in text and "AAAA-BBBB-CCCC-DDDD" in text and "EEEE-FFFF-GGGG-HHHH" in text


class TestStartupCheck:
    @pytest.mark.parametrize(
        ("host", "loopback"),
        [
            ("127.0.0.1", True),
            ("localhost", True),
            ("::1", True),
            ("0.0.0.0", False),
            ("10.0.0.5", False),
            ("example.com", False),
        ],
    )
    def test_loopback(self, host: str, loopback: bool) -> None:
        assert is_loopback(host) is loopback

    def test_defaults_are_fine(self) -> None:
        assert startup_problem(load_settings()) is None

    def test_plain_cookies_are_only_allowed_on_this_machine(self) -> None:
        base = load_settings()
        local = replace(base, web=replace(base.web, secure_cookies=False))
        assert startup_problem(local) is None
        open_host = replace(base, web=replace(base.web, secure_cookies=False, host="0.0.0.0"))
        assert "secure cookies" in (startup_problem(open_host) or "")

    def test_listening_widely_with_secure_cookies_is_allowed(self) -> None:
        base = load_settings()
        assert startup_problem(replace(base, web=replace(base.web, host="0.0.0.0"))) is None
