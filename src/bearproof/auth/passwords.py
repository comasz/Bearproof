"""Password hashing with scrypt from the standard library.

A stored hash looks like ``scrypt$16384$8$1$<salt>$<hash>`` so the cost can be raised later and
old hashes still verify. Comparison is constant time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from functools import cache

SCHEME = "scrypt"
# About 32 MB and under a second on a small server. Raise it when hardware allows.
DEFAULT_N = 2**15
DEFAULT_R = 8
DEFAULT_P = 1
SALT_BYTES = 16
KEY_BYTES = 32
# Refuse to run a stored hash that asks for more memory than this (a damaged or planted value).
MAX_N = 2**16
MAX_PASSWORD_CHARS = 256


class PasswordError(ValueError):
    """The password cannot be accepted. The message is plain language for the owner."""


def check_policy(password: str, min_length: int) -> None:
    """Raise ``PasswordError`` when the password is too short, too long or trivially weak."""
    if len(password) < min_length:
        raise PasswordError(
            f"The password needs at least {min_length} characters. "
            "A few random words joined together works well."
        )
    if len(password) > MAX_PASSWORD_CHARS:
        raise PasswordError(f"The password can be at most {MAX_PASSWORD_CHARS} characters.")
    if len(set(password)) < 5:
        raise PasswordError("The password repeats too few different characters. Pick another.")
    if not password.strip():
        raise PasswordError("The password cannot be only spaces.")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=KEY_BYTES,
        maxmem=256 * n * r,
    )


def hash_password(password: str, n: int = DEFAULT_N, r: int = DEFAULT_R, p: int = DEFAULT_P) -> str:
    """Return a salted hash for storage. Never store or log the password itself."""
    salt = secrets.token_bytes(SALT_BYTES)
    key = _derive(password, salt, n, r, p)
    return f"{SCHEME}${n}${r}${p}${_b64(salt)}${_b64(key)}"


def verify_password(password: str, stored: str) -> bool:
    """True when the password matches the stored hash. A malformed hash never matches."""
    if len(password) > MAX_PASSWORD_CHARS:
        return False
    try:
        scheme, n_text, r_text, p_text, salt_text, key_text = stored.split("$")
        n, r, p = int(n_text), int(r_text), int(p_text)
        salt = base64.b64decode(salt_text, validate=True)
        expected = base64.b64decode(key_text, validate=True)
    except ValueError:
        return False
    if scheme != SCHEME or not (2 <= n <= MAX_N) or n & (n - 1) or r < 1 or p < 1:
        return False
    if len(expected) != KEY_BYTES or not salt:
        return False
    try:
        actual = _derive(password, salt, n, r, p)
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


@cache
def _decoy() -> str:
    return hash_password("decoy-password-never-used")


def verify_decoy(password: str) -> None:
    """Spend the same time as a real check when there is no account to check against.

    A missing account then takes as long as a wrong password, so the login page does not
    reveal which one it was.
    """
    verify_password(password, _decoy())
