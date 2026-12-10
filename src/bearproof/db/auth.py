"""Storage for the single login: the account, recovery codes, sessions and the lockout counter.

Session tokens are never stored, only their SHA-256 hashes (the tokens are long random values,
so a fast hash is enough). Times are UTC.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

SessionKind = Literal["pending", "full"]

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def parse(text: str) -> datetime:
    return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC)


@dataclass(frozen=True)
class Account:
    password_hash: str
    totp_secret: str
    totp_last_step: int
    created_at: datetime


@dataclass(frozen=True)
class StoredSession:
    token_hash: str
    kind: SessionKind
    csrf_token: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    wrong_codes: int


class AuthStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # --- account and recovery codes ---

    def account(self) -> Account | None:
        row = self._conn.execute("SELECT * FROM login_account WHERE id = 1").fetchone()
        if row is None:
            return None
        return Account(
            row["password_hash"],
            row["totp_secret"],
            row["totp_last_step"],
            parse(row["created_at"]),
        )

    def replace_account(
        self,
        password_hash: str,
        totp_secret: str,
        recovery_hashes: list[str],
        now: datetime,
    ) -> None:
        """Create the login, or replace it. Old recovery codes and every session are removed."""
        with self._conn:
            self._conn.execute("DELETE FROM login_account")
            self._conn.execute("DELETE FROM recovery_codes")
            self._conn.execute("DELETE FROM login_sessions")
            self._conn.execute("DELETE FROM login_throttle")
            self._conn.execute(
                "INSERT INTO login_account (id, password_hash, totp_secret, created_at) "
                "VALUES (1, ?, ?, ?)",
                (password_hash, totp_secret, stamp(now)),
            )
            self._conn.executemany(
                "INSERT INTO recovery_codes (code_hash) VALUES (?)",
                [(h,) for h in recovery_hashes],
            )

    def claim_step(self, step: int) -> bool:
        """Remember the accepted one-time-code step. False if it was already used or is older."""
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE login_account SET totp_last_step = ? WHERE id = 1 AND totp_last_step < ?",
                (step, step),
            )
        return cursor.rowcount == 1

    def use_recovery_code(self, code_hash: str, now: datetime) -> bool:
        """Burn a recovery code. False if it does not exist or was already used."""
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE recovery_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL",
                (stamp(now), code_hash),
            )
        return cursor.rowcount == 1

    def recovery_codes_left(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM recovery_codes WHERE used_at IS NULL"
        ).fetchone()
        return int(row[0])

    # --- lockout ---

    def throttle(self) -> tuple[int, datetime | None]:
        row = self._conn.execute("SELECT failures, locked_until FROM login_throttle").fetchone()
        if row is None:
            return 0, None
        until = None if row["locked_until"] is None else parse(row["locked_until"])
        return int(row["failures"]), until

    def record_failure(
        self, now: datetime, max_failures: int, lock_minutes: int
    ) -> datetime | None:
        """Count one wrong password or code. Returns the end of the lock if this one set it."""
        with self._conn:
            failures, _ = self.throttle()
            failures += 1
            locked_until: datetime | None = None
            if failures >= max_failures:
                locked_until = now + _minutes(lock_minutes)
                failures = 0
            self._conn.execute(
                "INSERT INTO login_throttle (id, failures, locked_until) VALUES (1, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET failures = excluded.failures, "
                "locked_until = excluded.locked_until",
                (failures, None if locked_until is None else stamp(locked_until)),
            )
        return locked_until

    def clear_failures(self) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM login_throttle")

    # --- sessions ---

    def add_session(
        self,
        token_hash: str,
        kind: SessionKind,
        csrf_token: str,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO login_sessions "
                "(token_hash, kind, csrf_token, created_at, last_seen_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (token_hash, kind, csrf_token, stamp(now), stamp(now), stamp(expires_at)),
            )

    def session(self, token_hash: str) -> StoredSession | None:
        row = self._conn.execute(
            "SELECT * FROM login_sessions WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        if row is None:
            return None
        return StoredSession(
            row["token_hash"],
            row["kind"],
            row["csrf_token"],
            parse(row["created_at"]),
            parse(row["last_seen_at"]),
            parse(row["expires_at"]),
            row["wrong_codes"],
        )

    def touch_session(self, token_hash: str, now: datetime) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE login_sessions SET last_seen_at = ? WHERE token_hash = ?",
                (stamp(now), token_hash),
            )

    def count_wrong_code(self, token_hash: str) -> int:
        with self._conn:
            self._conn.execute(
                "UPDATE login_sessions SET wrong_codes = wrong_codes + 1 WHERE token_hash = ?",
                (token_hash,),
            )
        row = self._conn.execute(
            "SELECT wrong_codes FROM login_sessions WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        return 0 if row is None else int(row[0])

    def delete_session(self, token_hash: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM login_sessions WHERE token_hash = ?", (token_hash,))

    def delete_all_sessions(self) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM login_sessions")

    def purge_sessions(self, now: datetime, idle_minutes: int) -> int:
        """Remove sessions past their end or idle limit. Returns how many were removed."""
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM login_sessions WHERE expires_at <= ? OR last_seen_at <= ?",
                (stamp(now), stamp(now - _minutes(idle_minutes))),
            )
        return cursor.rowcount


def _minutes(count: int) -> timedelta:
    return timedelta(minutes=count)
