"""Theme tags kept per holding.

Tags are cleaned (see ``bearproof.risk.themes``) and kept in the order the owner gave them.
Setting the tags of a holding replaces its old ones in one step, and deleting a holding removes
its tags with it.
"""

from __future__ import annotations

import sqlite3

from bearproof.risk.themes import normalise_tags


class ThemeStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def set_tags(
        self, holding_id: int, tags: list[str] | tuple[str, ...], max_tags: int
    ) -> tuple[str, ...]:
        """Replace the tags of a holding and return the cleaned list that was kept."""
        clean = normalise_tags(tags, max_tags)
        with self._conn:
            if (
                self._conn.execute("SELECT 1 FROM holdings WHERE id = ?", (holding_id,)).fetchone()
                is None
            ):
                raise LookupError("That holding no longer exists.")
            self._conn.execute("DELETE FROM holding_themes WHERE holding_id = ?", (holding_id,))
            self._conn.executemany(
                "INSERT INTO holding_themes (holding_id, tag, position) VALUES (?, ?, ?)",
                [(holding_id, tag, position) for position, tag in enumerate(clean)],
            )
        return clean

    def tags(self, holding_id: int) -> tuple[str, ...]:
        rows = self._conn.execute(
            "SELECT tag FROM holding_themes WHERE holding_id = ? ORDER BY position", (holding_id,)
        ).fetchall()
        return tuple(r["tag"] for r in rows)

    def all_tags(self) -> dict[int, tuple[str, ...]]:
        """The tags of every tagged holding, by holding id."""
        found: dict[int, list[str]] = {}
        rows = self._conn.execute(
            "SELECT holding_id, tag FROM holding_themes ORDER BY holding_id, position"
        ).fetchall()
        for r in rows:
            found.setdefault(r["holding_id"], []).append(r["tag"])
        return {k: tuple(v) for k, v in found.items()}
