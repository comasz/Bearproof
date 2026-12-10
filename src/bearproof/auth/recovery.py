"""One-time recovery codes for when the authenticator app is lost.

Each code carries 80 random bits, so a fast SHA-256 is enough to store it: the database holds
only hashes, and a code is shown once, when it is created.
"""

from __future__ import annotations

import base64
import hashlib
import secrets

COUNT = 8
GROUPS = 4
GROUP_LEN = 4


def new_code() -> str:
    """A code like ``ABCD-2345-EFGH-6789`` (letters A-Z and digits 2-7)."""
    raw = base64.b32encode(secrets.token_bytes(10)).decode("ascii")  # 16 characters, no padding
    return "-".join(raw[i : i + GROUP_LEN] for i in range(0, GROUPS * GROUP_LEN, GROUP_LEN))


def new_codes(count: int = COUNT) -> list[str]:
    return [new_code() for _ in range(count)]


def normalise(text: str) -> str | None:
    """Upper-case and drop spaces and dashes; None unless it has the right length and letters."""
    cleaned = text.replace(" ", "").replace("-", "").upper()
    if len(cleaned) != GROUPS * GROUP_LEN:
        return None
    if not all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in cleaned):
        return None
    return cleaned


def hash_code(text: str) -> str | None:
    """The stored form of a typed or generated code, or None when it is not a valid code."""
    cleaned = normalise(text)
    return None if cleaned is None else hashlib.sha256(cleaned.encode("ascii")).hexdigest()
