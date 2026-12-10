"""The login flow end to end against an in-memory database, with a fixed clock."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from bearproof.auth import passwords, recovery, totp
from bearproof.auth.service import (
    Enrolment,
    LoginResult,
    LoginService,
    LoginStatus,
    csrf_matches,
    hash_token,
)
from bearproof.db.auth import AuthStore
from bearproof.db.connection import connect
from bearproof.db.migrations import migrate
from bearproof.settings import WebSettings, load_settings

PASSWORD = "tulip anchor velvet 42"
START = datetime(2026, 3, 3, 9, 0, 0, tzinfo=UTC)


def web_settings(**changes: int | bool | str) -> WebSettings:
    return replace(load_settings().web, **changes)


class Env:
    def __init__(self, settings: WebSettings | None = None) -> None:
        self.conn: sqlite3.Connection = connect("sqlite:///:memory:")
        migrate(self.conn)
        self.store = AuthStore(self.conn)
        self.settings = settings or web_settings()
        self.service = LoginService(self.store, self.settings, hash_cost=2**4)
        self.enrolment: Enrolment | None = None

    def set_up(self, now: datetime = START) -> Enrolment:
        self.enrolment = self.service.create_account(PASSWORD, now)
        return self.enrolment

    def code(self, now: datetime, offset: int = 0) -> str:
        assert self.enrolment is not None
        return totp.code_for_step(
            self.enrolment.totp_secret, totp.step_at(now.timestamp()) + offset
        )

    def pending(self, now: datetime = START) -> str:
        result = self.service.begin_login(PASSWORD, now)
        assert result.status is LoginStatus.NEEDS_SECOND_FACTOR
        assert result.token
        return result.token

    def sign_in(self, now: datetime = START) -> LoginResult:
        token = self.pending(now)
        result = self.service.complete_login(token, self.code(now), now)
        assert result.status is LoginStatus.SIGNED_IN
        return result


@pytest.fixture
def env() -> Env:
    e = Env()
    e.set_up()
    return e


class TestCreateAccount:
    def test_enrolment_has_secret_uri_and_recovery_codes(self, env: Env) -> None:
        assert env.enrolment is not None
        assert env.enrolment.provisioning_uri.startswith("otpauth://totp/Bearproof:owner?")
        assert env.enrolment.totp_secret in env.enrolment.provisioning_uri
        assert len(env.enrolment.recovery_codes) == recovery.COUNT

    def test_only_hashes_are_stored(self, env: Env) -> None:
        assert env.enrolment is not None
        dump = "\n".join(
            str(tuple(r))
            for t in ("login_account", "recovery_codes")
            for r in env.conn.execute(f"SELECT * FROM {t}")
        )
        assert PASSWORD not in dump
        for code in env.enrolment.recovery_codes:
            assert code not in dump
            assert code.replace("-", "") not in dump

    def test_weak_password_is_refused_before_anything_is_stored(self) -> None:
        e = Env()
        with pytest.raises(passwords.PasswordError):
            e.service.create_account("short", START)
        assert e.store.account() is None

    def test_creating_again_replaces_everything(self, env: Env) -> None:
        old = env.enrolment
        assert old is not None
        signed_in = env.sign_in()
        env.service.begin_login("wrong password!", START)
        fresh = env.service.create_account("another long passphrase", START)
        assert fresh.totp_secret != old.totp_secret
        assert env.service.session(signed_in.token, START) is None
        assert env.store.throttle() == (0, None)
        assert env.store.recovery_codes_left() == recovery.COUNT
        old_code = old.recovery_codes[0]
        h = recovery.hash_code(old_code)
        assert h is not None
        assert not env.store.use_recovery_code(h, START)


class TestFirstStep:
    def test_right_password_needs_the_second_step(self, env: Env) -> None:
        result = env.service.begin_login(PASSWORD, START)
        assert result.status is LoginStatus.NEEDS_SECOND_FACTOR
        assert result.token and result.csrf_token
        # A password alone is not a session.
        assert env.service.session(result.token, START) is None

    def test_wrong_password(self, env: Env) -> None:
        assert env.service.begin_login("nope nope nope", START).status is LoginStatus.WRONG

    def test_nothing_set_up_yet(self) -> None:
        e = Env()
        assert e.service.begin_login(PASSWORD, START).status is LoginStatus.NOT_SET_UP
        assert e.store.throttle() == (0, None)

    def test_tokens_are_stored_hashed(self, env: Env) -> None:
        token = env.pending()
        rows = [r[0] for r in env.conn.execute("SELECT token_hash FROM login_sessions")]
        assert token not in rows
        assert hash_token(token) in rows


class TestSecondStep:
    def test_code_from_the_app_signs_in(self, env: Env) -> None:
        result = env.sign_in()
        assert env.service.session(result.token, START) is not None

    def test_the_pending_token_cannot_be_used_as_a_session(self, env: Env) -> None:
        token = env.pending()
        env.service.complete_login(token, env.code(START), START)
        assert env.service.session(token, START) is None
        # ... and it cannot be used a second time either.
        again = env.service.complete_login(token, env.code(START, 1), START)
        assert again.status is LoginStatus.RESTART

    def test_a_code_cannot_be_used_twice(self, env: Env) -> None:
        env.sign_in()
        token = env.pending()
        result = env.service.complete_login(token, env.code(START), START)
        assert result.status is LoginStatus.WRONG

    def test_clock_drift_of_one_step_is_accepted(self, env: Env) -> None:
        token = env.pending()
        result = env.service.complete_login(token, env.code(START, -1), START)
        assert result.status is LoginStatus.SIGNED_IN

    def test_old_code_is_refused(self, env: Env) -> None:
        token = env.pending()
        result = env.service.complete_login(token, env.code(START, -2), START)
        assert result.status is LoginStatus.WRONG

    def test_unknown_pending_token(self, env: Env) -> None:
        result = env.service.complete_login("not-a-token", env.code(START), START)
        assert result.status is LoginStatus.RESTART

    def test_a_full_session_token_is_not_a_pending_token(self, env: Env) -> None:
        full = env.sign_in()
        assert full.token
        later = START + timedelta(seconds=60)
        result = env.service.complete_login(full.token, env.code(later), later)
        assert result.status is LoginStatus.RESTART

    def test_pending_sign_in_expires(self, env: Env) -> None:
        token = env.pending()
        late = START + timedelta(minutes=env.settings.pending_login_minutes, seconds=1)
        result = env.service.complete_login(token, env.code(late), late)
        assert result.status is LoginStatus.RESTART
        assert env.service.pending_csrf(token, late) is None

    def test_too_many_wrong_codes_end_the_attempt(self, env: Env) -> None:
        token = env.pending()
        tries = env.settings.second_factor_tries
        for _ in range(tries - 1):
            assert env.service.complete_login(token, "000000", START).status is LoginStatus.WRONG
        assert env.service.complete_login(token, "000000", START).status is LoginStatus.RESTART
        # Even the right code no longer works with that token.
        result = env.service.complete_login(token, env.code(START), START)
        assert result.status is LoginStatus.RESTART

    def test_pending_form_token(self, env: Env) -> None:
        result = env.service.begin_login(PASSWORD, START)
        assert result.csrf_token
        assert env.service.pending_csrf(result.token, START) == result.csrf_token
        assert env.service.pending_csrf(None, START) is None
        assert env.service.pending_csrf("other", START) is None


class TestRecoveryCodes:
    def test_recovery_code_signs_in_once(self, env: Env) -> None:
        assert env.enrolment is not None
        code = env.enrolment.recovery_codes[0]
        result = env.service.complete_login(env.pending(), code.lower(), START)
        assert result.status is LoginStatus.SIGNED_IN
        assert result.recovery_codes_left == recovery.COUNT - 1
        again = env.service.complete_login(env.pending(), code, START)
        assert again.status is LoginStatus.WRONG

    def test_an_authenticator_code_reports_no_recovery_count(self, env: Env) -> None:
        assert env.sign_in().recovery_codes_left is None

    def test_made_up_recovery_code(self, env: Env) -> None:
        result = env.service.complete_login(env.pending(), "ABCD-EFGH-ABCD-EFGH", START)
        assert result.status is LoginStatus.WRONG


class TestLockout:
    def test_repeated_wrong_passwords_lock_sign_in(self, env: Env) -> None:
        limit = env.settings.max_failed_attempts
        for _ in range(limit - 1):
            assert env.service.begin_login("bad password 1", START).status is LoginStatus.WRONG
        locked = env.service.begin_login("bad password 1", START)
        assert locked.status is LoginStatus.LOCKED
        assert locked.locked_until == START + timedelta(minutes=env.settings.lockout_minutes)

    def test_the_right_password_is_refused_while_locked(self, env: Env) -> None:
        for _ in range(env.settings.max_failed_attempts):
            env.service.begin_login("bad password 1", START)
        soon = START + timedelta(minutes=1)
        assert env.service.begin_login(PASSWORD, soon).status is LoginStatus.LOCKED

    def test_a_lock_does_not_extend_while_it_is_being_hit(self, env: Env) -> None:
        for _ in range(env.settings.max_failed_attempts):
            env.service.begin_login("bad password 1", START)
        for minute in range(1, 10):
            env.service.begin_login("bad password 1", START + timedelta(minutes=minute))
        after = START + timedelta(minutes=env.settings.lockout_minutes, seconds=1)
        assert env.service.begin_login(PASSWORD, after).status is LoginStatus.NEEDS_SECOND_FACTOR

    def test_wrong_codes_count_towards_the_same_lock(self, env: Env) -> None:
        limit = env.settings.max_failed_attempts
        results = []
        for _ in range(limit):
            token = env.pending()
            results.append(env.service.complete_login(token, "000000", START).status)
        assert results[-1] is LoginStatus.LOCKED
        token_after = env.service.begin_login(PASSWORD, START)
        assert token_after.status is LoginStatus.LOCKED

    def test_second_step_is_refused_while_locked(self, env: Env) -> None:
        token = env.pending()
        for _ in range(env.settings.max_failed_attempts):
            env.service.begin_login("bad password 1", START)
        result = env.service.complete_login(token, env.code(START), START)
        assert result.status is LoginStatus.LOCKED

    def test_a_good_sign_in_resets_the_count(self, env: Env) -> None:
        for _ in range(env.settings.max_failed_attempts - 1):
            env.service.begin_login("bad password 1", START)
        env.sign_in()
        assert env.store.throttle() == (0, None)

    def test_a_correct_password_alone_does_not_reset_the_count(self, env: Env) -> None:
        for _ in range(env.settings.max_failed_attempts - 1):
            env.service.begin_login("bad password 1", START)
        env.pending()
        failures, _ = env.store.throttle()
        assert failures == env.settings.max_failed_attempts - 1


class TestSessions:
    def test_absolute_lifetime(self) -> None:
        env2 = Env(web_settings(session_hours=2, idle_minutes=60))
        env2.set_up()
        result = env2.sign_in()
        # Keep it active so only the absolute limit can end it.
        moment = START
        for _ in range(6):
            moment += timedelta(minutes=19)
            assert env2.service.session(result.token, moment) is not None
        moment = START + timedelta(hours=2, seconds=1)
        assert env2.service.session(result.token, moment) is None

    def test_idle_timeout_and_activity_extends_it(self, env: Env) -> None:
        result = env.sign_in()
        idle = env.settings.idle_minutes
        mid = START + timedelta(minutes=idle - 1)
        assert env.service.session(result.token, mid) is not None
        # Active at ``mid``, so the idle clock restarted.
        again = mid + timedelta(minutes=idle - 1)
        assert env.service.session(result.token, again) is not None
        gone = again + timedelta(minutes=idle)
        assert env.service.session(result.token, gone) is None
        # An ended session stays ended.
        assert env.service.session(result.token, gone - timedelta(minutes=1)) is None

    def test_sign_out(self, env: Env) -> None:
        result = env.sign_in()
        env.service.sign_out(result.token)
        assert env.service.session(result.token, START) is None
        env.service.sign_out(None)
        env.service.sign_out("unknown")

    @pytest.mark.parametrize("token", [None, "", "guess", "x" * 500])
    def test_unknown_cookie_values(self, env: Env, token: str | None) -> None:
        assert env.service.session(token, START) is None

    def test_each_sign_in_gets_its_own_tokens(self, env: Env) -> None:
        one = env.sign_in()
        two = env.sign_in(START + timedelta(seconds=60))
        assert one.token != two.token
        assert one.csrf_token != two.csrf_token

    def test_session_exposes_the_form_token(self, env: Env) -> None:
        result = env.sign_in()
        session = env.service.session(result.token, START)
        assert session is not None
        assert result.csrf_token is not None
        assert csrf_matches(session.csrf_token, result.csrf_token)
        assert not csrf_matches(session.csrf_token, "other")

    def test_old_sessions_are_cleaned_up(self, env: Env) -> None:
        env.sign_in()
        later = START + timedelta(days=3)
        env.service.begin_login("bad password 1", later)
        count = env.conn.execute("SELECT COUNT(*) FROM login_sessions").fetchone()[0]
        assert count == 0


class TestSettingsChecks:
    @pytest.mark.parametrize(
        "change",
        [
            {"port": 0},
            {"min_password_length": 4},
            {"session_hours": 0},
            {"idle_minutes": 1},
            {"pending_login_minutes": 0},
            {"second_factor_tries": 0},
            {"max_failed_attempts": 1},
            {"lockout_minutes": 0},
        ],
    )
    def test_bad_values_are_explained(self, change: dict[str, int], tmp_path) -> None:  # type: ignore[no-untyped-def]
        from bearproof.settings import SettingsError

        ((key, value),) = change.items()
        path = tmp_path / "s.toml"
        path.write_text(f"[web]\n{key} = {value}\n")
        with pytest.raises(SettingsError, match=f"web.{key}"):
            load_settings(path)
