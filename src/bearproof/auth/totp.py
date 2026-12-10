"""Time-based one-time codes (RFC 6238, SHA-1, 6 digits, 30 seconds).

This is the format every authenticator app understands. A code is accepted for the current
30-second step and one step either side (clock drift), and never twice: the caller stores the
last accepted step and passes it back in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
SECRET_BYTES = 20  # 160 bits, the size RFC 4226 recommends


def new_secret() -> str:
    """A random shared secret as unpadded base32, the form authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _key(secret: str) -> bytes:
    padded = secret.upper() + "=" * (-len(secret) % 8)
    return base64.b32decode(padded)


def code_for_step(secret: str, step: int) -> str:
    """The code for one 30-second step number."""
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def step_at(unix_seconds: float) -> int:
    return int(unix_seconds // STEP_SECONDS)


def clean_code(text: str) -> str | None:
    """Strip spaces and dashes from what was typed; None unless it is exactly six digits."""
    code = text.replace(" ", "").replace("-", "")
    return code if len(code) == DIGITS and code.isascii() and code.isdigit() else None


def verify(
    secret: str, typed: str, unix_seconds: float, last_used_step: int = 0, window: int = 1
) -> int | None:
    """Return the accepted step, or None. Steps at or before ``last_used_step`` are refused."""
    code = clean_code(typed)
    if code is None:
        return None
    current = step_at(unix_seconds)
    accepted: int | None = None
    # Every candidate is compared, so the time taken does not show which step matched.
    for step in range(current - window, current + window + 1):
        if hmac.compare_digest(code_for_step(secret, step), code) and step > last_used_step:
            accepted = step if accepted is None else max(accepted, step)
    return accepted


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    """The ``otpauth://`` address an authenticator app reads from a QR code or typed in."""
    label = f"{quote(issuer, safe='')}:{quote(account, safe='')}"
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )
