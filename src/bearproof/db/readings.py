"""Storage for indicator readings: the full history, one row per indicator and as-of time."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from bearproof.risk.readings import IndicatorReading, Score

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC)


def _reading(row: sqlite3.Row) -> IndicatorReading:
    score: Score = row["score"]
    return IndicatorReading(
        indicator_id=row["indicator_id"],
        group=row["group_name"],
        value=row["value"],
        previous_value=row["previous_value"],
        as_of=_parse(row["as_of"]),
        score=score,
        note=row["note"],
        source_name=row["source_name"],
        source_url=row["source_url"],
    )


class ReadingStore:
    """Keeps every reading so scores, history charts and re-checks can use them later."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def record(self, reading: IndicatorReading, recorded_at: datetime) -> None:
        """Store a reading. The same indicator and as-of time is overwritten by the newer one."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO indicator_readings (indicator_id, group_name, as_of, value, "
                "previous_value, score, note, source_name, source_url, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (indicator_id, as_of) DO UPDATE SET "
                "group_name = excluded.group_name, value = excluded.value, "
                "previous_value = excluded.previous_value, score = excluded.score, "
                "note = excluded.note, source_name = excluded.source_name, "
                "source_url = excluded.source_url, recorded_at = excluded.recorded_at",
                (
                    reading.indicator_id,
                    reading.group,
                    _stamp(reading.as_of),
                    reading.value,
                    reading.previous_value,
                    reading.score,
                    reading.note,
                    reading.source_name,
                    reading.source_url,
                    _stamp(recorded_at),
                ),
            )

    def latest(self, indicator_id: str) -> IndicatorReading | None:
        row = self._conn.execute(
            "SELECT * FROM indicator_readings WHERE indicator_id = ? ORDER BY as_of DESC LIMIT 1",
            (indicator_id,),
        ).fetchone()
        return None if row is None else _reading(row)

    def latest_all(self) -> list[IndicatorReading]:
        """The newest reading of every indicator, sorted by group then indicator."""
        rows = self._conn.execute(
            "SELECT r.* FROM indicator_readings r WHERE r.as_of = ("
            "SELECT MAX(as_of) FROM indicator_readings WHERE indicator_id = r.indicator_id) "
            "ORDER BY r.group_name, r.indicator_id"
        ).fetchall()
        return [_reading(r) for r in rows]

    def history(self, indicator_id: str, since: datetime | None = None) -> list[IndicatorReading]:
        """Readings of one indicator, oldest first, optionally from ``since`` on."""
        if since is None:
            rows = self._conn.execute(
                "SELECT * FROM indicator_readings WHERE indicator_id = ? ORDER BY as_of",
                (indicator_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM indicator_readings WHERE indicator_id = ? AND as_of >= ? "
                "ORDER BY as_of",
                (indicator_id, _stamp(since)),
            ).fetchall()
        return [_reading(r) for r in rows]
