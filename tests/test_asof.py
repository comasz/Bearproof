from datetime import UTC, datetime, timedelta

import pytest

from bearproof import asof

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=UTC)


def test_same_day_label_uses_local_time() -> None:
    earlier = datetime(2026, 3, 10, 13, 5, tzinfo=UTC)
    assert asof.format_as_of(earlier, "Europe/Warsaw", NOW) == "as of 14:05"


def test_other_day_label_includes_date() -> None:
    earlier = datetime(2026, 3, 3, 21, 0, tzinfo=UTC)
    assert asof.format_as_of(earlier, "America/Toronto", NOW) == "as of 3 Mar, 16:00"


def test_stale_boundary() -> None:
    limit = timedelta(hours=24)
    assert not asof.is_stale(NOW - limit, limit, NOW)
    assert asof.is_stale(NOW - limit - timedelta(seconds=1), limit, NOW)


def test_label_adds_word_when_stale() -> None:
    old = NOW - timedelta(days=3)
    assert asof.label(old, timedelta(hours=24), "UTC", NOW).endswith("(stale)")
    assert "stale" not in asof.label(NOW, timedelta(hours=24), "UTC", NOW)


def test_naive_time_rejected() -> None:
    with pytest.raises(ValueError, match="timezone"):
        asof.is_stale(datetime(2026, 3, 10, 12, 0), timedelta(hours=1), NOW)
