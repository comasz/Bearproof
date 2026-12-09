"""A record of every collector run, so the app can show when data was last collected.

One row is written each time a collector (prices for one exchange, exchange rates) finishes.
``ok`` means everything was fresh, ``problem`` means the run finished but something could not
be updated (the last good values stayed in use), and ``failed`` means the step crashed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

Outcome = Literal["ok", "problem", "failed"]
OUTCOMES: tuple[str, ...] = ("ok", "problem", "failed")

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    return moment.astimezone(UTC).strftime(_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC)


@dataclass(frozen=True)
class CollectorRun:
    collector: str
    started_at: datetime
    finished_at: datetime
    outcome: Outcome
    # One plain-language line, for example "2 of 3 prices are up to date."
    summary: str


def _run(row: sqlite3.Row) -> CollectorRun:
    return CollectorRun(
        row["collector"],
        _parse(row["started_at"]),
        _parse(row["finished_at"]),
        row["outcome"],
        row["summary"],
    )


class RunStatusStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def record(self, run: CollectorRun) -> None:
        if run.outcome not in OUTCOMES:
            raise ValueError(f"Unknown outcome {run.outcome!r}.")
        if run.finished_at < run.started_at:
            raise ValueError("A run cannot finish before it started.")
        with self._conn:
            self._conn.execute(
                "INSERT INTO collector_runs (collector, started_at, finished_at, outcome, summary) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    run.collector,
                    _stamp(run.started_at),
                    _stamp(run.finished_at),
                    run.outcome,
                    run.summary,
                ),
            )

    def last_run(self, collector: str) -> CollectorRun | None:
        row = self._conn.execute(
            "SELECT * FROM collector_runs WHERE collector = ? "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            (collector,),
        ).fetchone()
        return None if row is None else _run(row)

    def last_ok(self, collector: str) -> CollectorRun | None:
        """The latest run that updated everything, for "last fully collected" labels."""
        row = self._conn.execute(
            "SELECT * FROM collector_runs WHERE collector = ? AND outcome = 'ok' "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            (collector,),
        ).fetchone()
        return None if row is None else _run(row)

    def runs_since(self, collector: str, since: datetime) -> list[CollectorRun]:
        """Runs that started at or after ``since``, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM collector_runs WHERE collector = ? AND started_at >= ? "
            "ORDER BY started_at, id",
            (collector, _stamp(since)),
        ).fetchall()
        return [_run(r) for r in rows]

    def latest_runs(self) -> list[CollectorRun]:
        """The most recent run of every collector, sorted by collector name."""
        rows = self._conn.execute(
            "SELECT r.* FROM collector_runs r WHERE r.id = ("
            "SELECT id FROM collector_runs WHERE collector = r.collector "
            "ORDER BY started_at DESC, id DESC LIMIT 1) ORDER BY r.collector"
        ).fetchall()
        return [_run(r) for r in rows]
