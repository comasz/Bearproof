"""Helpers for the "as of" time shown next to every number, and for stale-data checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("Times must carry a timezone so 'as of' labels are not ambiguous")
    return moment


def is_stale(as_of: datetime, max_age: timedelta, now: datetime | None = None) -> bool:
    """True when the reading is older than its expected refresh interval."""
    current = _aware(now) if now is not None else datetime.now(UTC)
    return current - _aware(as_of) > max_age


def format_as_of(as_of: datetime, timezone: str, now: datetime | None = None) -> str:
    """Short label such as ``as of 14:05`` (today) or ``as of 3 Mar, 16:00`` in ``timezone``."""
    zone = ZoneInfo(timezone)
    local = _aware(as_of).astimezone(zone)
    current = (_aware(now) if now is not None else datetime.now(UTC)).astimezone(zone)
    if local.date() == current.date():
        return f"as of {local:%H:%M}"
    return f"as of {local.day} {local:%b}, {local:%H:%M}"


def label(as_of: datetime, max_age: timedelta, timezone: str, now: datetime | None = None) -> str:
    """The as-of label, with a word added when the data is stale (never colour alone)."""
    text = format_as_of(as_of, timezone, now)
    return f"{text} (stale)" if is_stale(as_of, max_age, now) else text
