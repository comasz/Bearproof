"""The login flow: password first, then a one-time code (or a recovery code).

Everything here is plain functions over the store, with the clock passed in, so every rule can
be tested. Anything that could help a guesser (which of the two steps failed, whether a code
was valid but already used) is kept out of the results.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from bearproof.auth import passwords, recovery, totp
from bearproof.db.auth import AuthStore, SessionKind
from bearproof.settings import WebSettings

ISSUER = "Bearproof"
ACCOUNT_LABEL = "owner"
TOKEN_BYTES = 32


class LoginStatus(StrEnum):
    NEEDS_SECOND_FACTOR = "needs_second_factor"
    SIGNED_IN = "signed_in"
    WRONG = "wrong"
    LOCKED = "locked"
    NOT_SET_UP = "not_set_up"
    # The password step is too old, or too many wrong codes were typed: start again.
    RESTART = "restart"


@dataclass(frozen=True)
class LoginResult:
    status: LoginStatus
    token: str | None = None
    csrf_token: str | None = None
    locked_until: datetime | None = None
    recovery_codes_left: int | None = None


@dataclass(frozen=True)
class Enrolment:
    """Shown once when the login is created. None of it can be looked up again."""

    totp_secret: str
    provisioning_uri: str
    recovery_codes: list[str]


@dataclass(frozen=True)
class Session:
    csrf_token: str
    expires_at: datetime


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


class LoginService:
    def __init__(
        self,
        store: AuthStore,
        settings: WebSettings,
        hash_cost: int = passwords.DEFAULT_N,
    ) -> None:
        self._store = store
        self._settings = settings
        self._hash_cost = hash_cost

    # --- creating the login ---

    def create_account(self, password: str, now: datetime) -> Enrolment:
        """Set the password and make a new authenticator secret and recovery codes.

        Replaces any earlier login: its recovery codes stop working and every session ends.
        """
        passwords.check_policy(password, self._settings.min_password_length)
        secret = totp.new_secret()
        codes = recovery.new_codes()
        hashes = [h for h in (recovery.hash_code(c) for c in codes) if h is not None]
        self._store.replace_account(
            passwords.hash_password(password, n=self._hash_cost), secret, hashes, now
        )
        return Enrolment(secret, totp.provisioning_uri(secret, ACCOUNT_LABEL, ISSUER), codes)

    # --- signing in ---

    def locked_until(self, now: datetime) -> datetime | None:
        _, until = self._store.throttle()
        return until if until is not None and until > now else None

    def begin_login(self, password: str, now: datetime) -> LoginResult:
        """Step one: check the password. Success starts a short-lived pending sign-in."""
        until = self.locked_until(now)
        if until is not None:
            return LoginResult(LoginStatus.LOCKED, locked_until=until)
        self._store.purge_sessions(now, self._settings.idle_minutes)
        account = self._store.account()
        if account is None:
            passwords.verify_decoy(password)
            return LoginResult(LoginStatus.NOT_SET_UP)
        if not passwords.verify_password(password, account.password_hash):
            return self._wrong(now)
        token, csrf = self._open_session(
            "pending", now, timedelta(minutes=self._settings.pending_login_minutes)
        )
        return LoginResult(LoginStatus.NEEDS_SECOND_FACTOR, token=token, csrf_token=csrf)

    def complete_login(self, pending_token: str, typed: str, now: datetime) -> LoginResult:
        """Step two: a one-time code from the app, or an unused recovery code."""
        until = self.locked_until(now)
        if until is not None:
            return LoginResult(LoginStatus.LOCKED, locked_until=until)
        token_hash = hash_token(pending_token)
        pending = self._store.session(token_hash)
        account = self._store.account()
        if pending is None or pending.kind != "pending" or account is None:
            return LoginResult(LoginStatus.RESTART)
        if pending.expires_at <= now:
            self._store.delete_session(token_hash)
            return LoginResult(LoginStatus.RESTART)

        used_recovery = False
        accepted = totp.verify(account.totp_secret, typed, now.timestamp(), account.totp_last_step)
        ok = accepted is not None and self._store.claim_step(accepted)
        if not ok:
            code_hash = recovery.hash_code(typed)
            if code_hash is not None and self._store.use_recovery_code(code_hash, now):
                ok = used_recovery = True
        if not ok:
            tries = self._store.count_wrong_code(token_hash)
            result = self._wrong(now)
            if result.status is LoginStatus.WRONG and tries >= self._settings.second_factor_tries:
                # Too many wrong codes for this sign-in: the password must be entered again.
                self._store.delete_session(token_hash)
                return LoginResult(LoginStatus.RESTART)
            return result

        # A new token for the signed-in session, so the pending one can never be reused.
        self._store.delete_session(token_hash)
        self._store.clear_failures()
        token, csrf = self._open_session("full", now, timedelta(hours=self._settings.session_hours))
        left = self._store.recovery_codes_left() if used_recovery else None
        return LoginResult(
            LoginStatus.SIGNED_IN, token=token, csrf_token=csrf, recovery_codes_left=left
        )

    def _wrong(self, now: datetime) -> LoginResult:
        until = self._store.record_failure(
            now, self._settings.max_failed_attempts, self._settings.lockout_minutes
        )
        if until is not None:
            return LoginResult(LoginStatus.LOCKED, locked_until=until)
        return LoginResult(LoginStatus.WRONG)

    def _open_session(
        self, kind: SessionKind, now: datetime, lifetime: timedelta
    ) -> tuple[str, str]:
        token, csrf = _new_token(), _new_token()
        self._store.add_session(hash_token(token), kind, csrf, now, now + lifetime)
        return token, csrf

    # --- signed-in sessions ---

    def session(self, token: str | None, now: datetime) -> Session | None:
        """The signed-in session for this cookie value, or None. Extends the idle timer."""
        if not token:
            return None
        token_hash = hash_token(token)
        stored = self._store.session(token_hash)
        if stored is None or stored.kind != "full":
            return None
        idle_limit = stored.last_seen_at + timedelta(minutes=self._settings.idle_minutes)
        if stored.expires_at <= now or idle_limit <= now:
            self._store.delete_session(token_hash)
            return None
        self._store.touch_session(token_hash, now)
        return Session(stored.csrf_token, stored.expires_at)

    def pending_csrf(self, token: str | None, now: datetime) -> str | None:
        """The form token for a pending sign-in, or None when there is none (or it ran out)."""
        if not token:
            return None
        stored = self._store.session(hash_token(token))
        if stored is None or stored.kind != "pending" or stored.expires_at <= now:
            return None
        return stored.csrf_token

    def sign_out(self, token: str | None) -> None:
        if token:
            self._store.delete_session(hash_token(token))


def csrf_matches(expected: str, submitted: str) -> bool:
    return hmac.compare_digest(expected.encode("utf-8"), submitted.encode("utf-8"))
