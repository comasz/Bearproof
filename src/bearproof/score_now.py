"""Work out today's risk score from the stored readings, keep it, and print a plain summary.

This is the ``score-now`` task. It reads the readings and the owner's indicator profile that are
already in the local database and settings. It never fetches anything and never touches an
order. Unless told to only print (``--dry-run``), it keeps the day in the score history so the
trend can be shown. The day is the date in the owner's own time zone.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bearproof.asof import format_as_of
from bearproof.db import DatabaseError, connect, migrate
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.messages import Message
from bearproof.risk.bands import BandError
from bearproof.risk.history import DailyScore, HistoryError, daily_score
from bearproof.risk.profile import Profile, ProfileError, RiskSetup, apply_profile, load_profile
from bearproof.risk.weighting import RiskScore, WeightingError, compute_score
from bearproof.settings import Settings, SettingsError, load_secrets, load_settings

ProfileLoader = Callable[[], Profile | None]


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _short_day(day: date) -> str:
    return f"{day.day} {day:%b}"


def _group_label(group: str) -> str:
    words = group.replace("_", " ")
    return words[:1].upper() + words[1:]


@dataclass(frozen=True)
class ScoreReport:
    day: date
    score: RiskScore
    record: DailyScore
    # Shown total of the last earlier day that had one, with its date.
    previous: tuple[date, int] | None
    # True when the day was kept, False when a later result was already kept, None when only
    # printing.
    saved: bool | None
    labels: dict[str, str]
    without_levels: tuple[str, ...]
    timezone: str

    def _change_line(self) -> str | None:
        shown = self.record.shown_total
        if shown is None or self.previous is None:
            return None
        since, before = self.previous
        move = shown - before
        if move == 0:
            return f"No change since {_short_day(since)}."
        word = "Up" if move > 0 else "Down"
        return f"{word} {abs(move)} since {_short_day(since)} (it was {before})."

    def _group_lines(self) -> list[str]:
        whole = self.score.whole_points()
        lines: list[str] = []
        ranked = sorted(self.score.groups, key=lambda g: (-g.points, g.group))
        for g in ranked:
            name = _group_label(g.group)
            counts = f"{g.available} of {g.expected} indicator{'' if g.expected == 1 else 's'}"
            if self.record.shown_total is None:
                lines.append(f"  {name}: {counts}")
            elif not g.has_data:
                lines.append(f"  {name}: no current data ({counts}); its weight went to the others")
            else:
                lines.append(f"  {name}: {whole.get(g.group, 0)} points of {g.weight:g} ({counts})")
        return lines

    def _left_out_lines(self) -> list[str]:
        lines: list[str] = []
        for g in self.score.groups:
            for item in g.left_out:
                if item.indicator_id in self.without_levels:
                    continue  # named in the note about missing levels instead
                label = self.labels.get(item.indicator_id, item.indicator_id)
                lines.append(f"  {label}: {item.reason}")
        return sorted(lines)

    def summary(self) -> str:
        """The result in a sentence or two, for the report of a collection run."""
        shown = self.record.shown_total
        if shown is None:
            reason = self.score.unavailable_reason or self.score.availability_label
            return f"Risk score for {_day(self.day)}: not available. {reason}".rstrip(".") + "."
        parts = [
            f"Risk score for {_day(self.day)}: {shown} out of 100, {self.record.band}.",
            self._change_line(),
            f"{self.score.availability_label}.",
        ]
        return " ".join(p for p in parts if p)

    def text(self, now: datetime) -> str:
        when = format_as_of(now, self.timezone, now)
        out: list[str] = []
        shown = self.record.shown_total
        if shown is None:
            out.append(f"Risk score for {_day(self.day)}: not available ({when}).")
            out.append(self.score.unavailable_reason or "")
        else:
            out.append(
                f"Risk score for {_day(self.day)}: {shown} out of 100, {self.record.band} ({when})."
            )
            change = self._change_line()
            if change:
                out.append(change)
        out.append(f"{self.score.availability_label}.")
        out.append("")
        out.append("Points by group:" if shown is not None else "Groups:")
        out.extend(self._group_lines())
        left_out = self._left_out_lines()
        if left_out:
            out.append("")
            out.append("Left out of the score:")
            out.extend(left_out)
        if self.without_levels:
            names = ", ".join(sorted(self.labels.get(n, n) for n in self.without_levels))
            out.append("")
            out.append(
                "No watch and danger levels are set for: "
                f"{names}. They cannot be scored until levels are added to your settings "
                "or profile."
            )
        out.append("")
        if self.saved is None:
            out.append("Nothing was saved (dry run).")
        elif self.saved:
            out.append(f"Saved to the score history for {_day(self.day)}.")
        else:
            out.append(
                f"A score for {_day(self.day)} that was worked out later is already saved, "
                "so it was kept."
            )
        return "\n".join(out) + "\n"


def run_score(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    profile: ProfileLoader = load_profile,
    save: bool = True,
) -> ScoreReport:
    """Score the stored readings now. Raises ``ProfileError`` or ``SettingsError`` to explain."""
    timezone = settings.general.timezone
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise SettingsError(
            f"The time zone '{timezone}' in your settings is not known. "
            "Use a name like Europe/Warsaw."
        ) from None
    now = clock()
    day = now.astimezone(zone).date()
    setup: RiskSetup = apply_profile(settings.risk, profile())
    readings = ReadingStore(conn).latest_all()
    score = compute_score(setup.expected, readings, setup.risk, now)
    record = daily_score(day, score, setup.risk.bands, now)
    history = RiskHistoryStore(conn)
    saved = history.save(record) if save else None
    return ScoreReport(
        day=day,
        score=score,
        record=record,
        previous=history.last_total_before(day),
        saved=saved,
        labels={name: info.label for name, info in setup.indicators.items()},
        without_levels=tuple(setup.without_levels()),
        timezone=timezone,
    )


def _failure(exc: Exception) -> Message:
    if isinstance(exc, ProfileError):
        return Message(
            f"Your indicator profile could not be used: {exc}",
            "No score was worked out.",
            "Fix the profile file and run this again.",
        )
    return Message(f"The score could not be worked out. {exc}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="score-now",
        description="Work out today's risk score from stored data and print a summary.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the score without keeping it in the score history",
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        secrets = load_secrets()
        conn = connect(secrets.database_url)
        migrate(conn)
        clock = datetime.now(UTC)
        report = run_score(conn, settings, clock=lambda: clock, save=not args.dry_run)
    except (
        SettingsError,
        DatabaseError,
        ProfileError,
        WeightingError,
        BandError,
        HistoryError,
    ) as exc:
        print(_failure(exc).text(), file=sys.stderr)
        return 1
    print(report.text(clock), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
