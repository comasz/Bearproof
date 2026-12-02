"""Opening SQLite connections from the configured database URL."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SQLITE_PREFIX = "sqlite:///"
MEMORY = ":memory:"


class DatabaseError(RuntimeError):
    """Raised with a plain-language message when the database cannot be used."""


def path_from_url(url: str) -> str:
    """Return the file path for a ``sqlite:///path`` URL (or ``:memory:``)."""
    if not url.startswith(SQLITE_PREFIX):
        raise DatabaseError(
            "Only a local SQLite database is supported for now. "
            "Set the database address to something like sqlite:///data/bearproof.db."
        )
    path = url[len(SQLITE_PREFIX) :]
    if not path:
        raise DatabaseError("The database address has no file name after sqlite:///.")
    return path


def connect(url: str) -> sqlite3.Connection:
    """Open a connection with foreign keys on and rows readable by column name."""
    path = path_from_url(url)
    if path != MEMORY:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DatabaseError(
                f"Could not create the folder for the database ({exc.strerror}). "
                "Check the folder is writable."
            ) from exc
    try:
        conn = sqlite3.connect(path)
    except sqlite3.Error as exc:
        raise DatabaseError(f"Could not open the database file: {exc}") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
