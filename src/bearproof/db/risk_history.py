"""Storage for the daily risk score history: one row per day, one row per group and day."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime

from bearproof.risk.history import DailyScore, GroupDay, ScoreChange

_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_FORMAT)


def _parse(text: str) -> datetime:
    return datetime.strptime(text, _FORMAT).replace(tzinfo=UTC)


class RiskHistoryStore:
    """Keeps the total and group scores of every day for charts, the banner and alerts."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def save(self, record: DailyScore) -> bool:
        """Keep a day. Working it out again replaces the day, but never with an older result.

        Returns False when the stored day was worked out later than ``record`` and was kept.
        """
        key = record.day.isoformat()
        with self._conn:
            existing = self._conn.execute(
                "SELECT computed_at FROM risk_score_days WHERE score_date = ?", (key,)
            ).fetchone()
            if existing is not None and _parse(existing["computed_at"]) > record.computed_at:
                return False
            self._conn.execute("DELETE FROM risk_group_days WHERE score_date = ?", (key,))
            self._conn.execute(
                "INSERT INTO risk_score_days (score_date, total, shown_total, band, available, "
                "expected, covered_weight_percent, unavailable_reason, computed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (score_date) DO UPDATE SET total = excluded.total, "
                "shown_total = excluded.shown_total, band = excluded.band, "
                "available = excluded.available, expected = excluded.expected, "
                "covered_weight_percent = excluded.covered_weight_percent, "
                "unavailable_reason = excluded.unavailable_reason, "
                "computed_at = excluded.computed_at",
                (
                    key,
                    record.total,
                    record.shown_total,
                    record.band,
                    record.available,
                    record.expected,
                    record.covered_weight_percent,
                    record.unavailable_reason,
                    _stamp(record.computed_at),
                ),
            )
            self._conn.executemany(
                "INSERT INTO risk_group_days (score_date, group_name, position, weight, points, "
                "shown_points, average, available, expected) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        key,
                        g.group,
                        position,
                        g.weight,
                        g.points,
                        g.shown_points,
                        g.average,
                        g.available,
                        g.expected,
                    )
                    for position, g in enumerate(record.groups)
                ],
            )
        return True

    def _build(self, rows: list[sqlite3.Row]) -> list[DailyScore]:
        if not rows:
            return []
        first, last = rows[0]["score_date"], rows[-1]["score_date"]
        by_day: dict[str, list[GroupDay]] = {}
        for g in self._conn.execute(
            "SELECT * FROM risk_group_days WHERE score_date BETWEEN ? AND ? "
            "ORDER BY score_date, position",
            (first, last),
        ):
            by_day.setdefault(g["score_date"], []).append(
                GroupDay(
                    group=g["group_name"],
                    weight=g["weight"],
                    points=g["points"],
                    shown_points=g["shown_points"],
                    average=g["average"],
                    available=g["available"],
                    expected=g["expected"],
                )
            )
        return [
            DailyScore(
                day=date.fromisoformat(r["score_date"]),
                total=r["total"],
                shown_total=r["shown_total"],
                band=r["band"],
                available=r["available"],
                expected=r["expected"],
                covered_weight_percent=r["covered_weight_percent"],
                unavailable_reason=r["unavailable_reason"],
                computed_at=_parse(r["computed_at"]),
                groups=tuple(by_day.get(r["score_date"], ())),
            )
            for r in rows
        ]

    def get(self, day: date) -> DailyScore | None:
        rows = self._conn.execute(
            "SELECT * FROM risk_score_days WHERE score_date = ?", (day.isoformat(),)
        ).fetchall()
        built = self._build(rows)
        return built[0] if built else None

    def latest(self) -> DailyScore | None:
        rows = self._conn.execute(
            "SELECT * FROM risk_score_days ORDER BY score_date DESC LIMIT 1"
        ).fetchall()
        built = self._build(rows)
        return built[0] if built else None

    def between(self, start: date, end: date) -> list[DailyScore]:
        """Days from ``start`` to ``end`` (both included), oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM risk_score_days WHERE score_date BETWEEN ? AND ? ORDER BY score_date",
            (start.isoformat(), end.isoformat()),
        ).fetchall()
        return self._build(rows)

    def last_total_before(self, day: date) -> tuple[date, int] | None:
        """The shown total of the last day before ``day`` that had one, with its date."""
        row = self._conn.execute(
            "SELECT score_date, shown_total FROM risk_score_days "
            "WHERE score_date < ? AND shown_total IS NOT NULL ORDER BY score_date DESC LIMIT 1",
            (day.isoformat(),),
        ).fetchone()
        if row is None:
            return None
        return date.fromisoformat(row["score_date"]), row["shown_total"]

    def change_since_previous(self, day: date) -> ScoreChange | None:
        """Movement of the shown total against the last earlier day that had a total.

        None when ``day`` has no total, or when no earlier day does.
        """
        today = self._conn.execute(
            "SELECT shown_total FROM risk_score_days WHERE score_date = ?", (day.isoformat(),)
        ).fetchone()
        if today is None or today["shown_total"] is None:
            return None
        before = self.last_total_before(day)
        if before is None:
            return None
        return ScoreChange(change=today["shown_total"] - before[1], since=before[0])

    def group_series(self, group: str, start: date, end: date) -> list[tuple[date, float]]:
        """Points of one group on each day from ``start`` to ``end``, oldest first."""
        rows = self._conn.execute(
            "SELECT score_date, points FROM risk_group_days "
            "WHERE group_name = ? AND score_date BETWEEN ? AND ? ORDER BY score_date",
            (group, start.isoformat(), end.isoformat()),
        ).fetchall()
        return [(date.fromisoformat(r["score_date"]), r["points"]) for r in rows]
