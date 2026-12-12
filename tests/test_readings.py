import math
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from bearproof.db import connect, current_version, migrate
from bearproof.db.readings import ReadingStore
from bearproof.risk.readings import IndicatorReading, ReadingError

T0 = datetime(2026, 12, 10, 21, 5, tzinfo=UTC)


def reading(**changes: object) -> IndicatorReading:
    base = IndicatorReading(
        indicator_id="vix_level",
        group="volatility",
        value=24.1,
        previous_value=21.5,
        as_of=T0,
        score=1,
        note="Fear gauge is 24.1, above its watch level.",
        source_name="Sample source",
        source_url="https://example.com/vix",
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def store() -> tuple[ReadingStore, sqlite3.Connection]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return ReadingStore(conn), conn


def test_migration_creates_the_table() -> None:
    _, conn = store()
    assert current_version(conn) >= 6
    assert conn.execute("SELECT COUNT(*) FROM indicator_readings").fetchone()[0] == 0


def test_a_valid_reading_is_accepted() -> None:
    assert reading().score == 1
    assert reading(previous_value=None).previous_value is None


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"indicator_id": "VIX"}, "indicator name"),
        ({"indicator_id": ""}, "indicator name"),
        ({"group": "my group"}, "group name"),
        ({"value": math.nan}, "not a usable number"),
        ({"value": math.inf}, "not a usable number"),
        ({"previous_value": -math.inf}, "not a usable number"),
        ({"as_of": datetime(2026, 12, 10, 21, 5)}, "timezone"),
        ({"score": 3}, "0, 1 or 2"),
        ({"score": -1}, "0, 1 or 2"),
        ({"note": "  "}, "one non-empty line"),
        ({"note": "two\nlines"}, "one non-empty line"),
        ({"source_name": " "}, "name its source"),
        ({"source_url": ""}, "web address"),
        ({"source_url": "javascript:alert(1)"}, "web address"),
        ({"source_url": "ftp://example.com/a"}, "web address"),
        ({"source_url": "https://"}, "web address"),
    ],
)
def test_bad_readings_are_refused_in_plain_words(changes: dict[str, object], words: str) -> None:
    with pytest.raises(ReadingError, match=words):
        reading(**changes)


def test_nothing_stored_yet() -> None:
    s, _ = store()
    assert s.latest("vix_level") is None
    assert s.latest_all() == []
    assert s.history("vix_level") == []


def test_round_trip_keeps_every_field() -> None:
    s, _ = store()
    s.record(reading(), T0)
    assert s.latest("vix_level") == reading()


def test_round_trip_keeps_missing_previous_value_and_local_time_zone() -> None:
    s, _ = store()
    warsaw = timezone(timedelta(hours=1))
    r = reading(previous_value=None, as_of=datetime(2026, 12, 10, 22, 5, tzinfo=warsaw))
    s.record(r, T0)
    got = s.latest("vix_level")
    assert got is not None
    assert got.previous_value is None
    assert got.as_of == r.as_of  # same moment, stored as UTC


def test_latest_is_the_newest_as_of_not_the_last_written() -> None:
    s, _ = store()
    s.record(reading(value=30.0, as_of=T0 + timedelta(days=1)), T0)
    s.record(reading(value=20.0), T0)
    latest = s.latest("vix_level")
    assert latest is not None and latest.value == 30.0


def test_same_indicator_and_time_is_replaced_not_duplicated() -> None:
    s, _ = store()
    s.record(reading(value=24.1), T0)
    s.record(reading(value=25.0, score=2), T0 + timedelta(minutes=5))
    assert len(s.history("vix_level")) == 1
    latest = s.latest("vix_level")
    assert latest is not None and (latest.value, latest.score) == (25.0, 2)


def test_history_is_oldest_first_and_can_start_later() -> None:
    s, _ = store()
    for day in (2, 0, 1):
        s.record(reading(value=float(day), as_of=T0 + timedelta(days=day)), T0)
    assert [r.value for r in s.history("vix_level")] == [0.0, 1.0, 2.0]
    assert [r.value for r in s.history("vix_level", since=T0 + timedelta(days=1))] == [1.0, 2.0]


def test_latest_all_gives_one_reading_per_indicator_sorted_by_group() -> None:
    s, _ = store()
    s.record(reading(), T0)
    s.record(reading(value=30.0, as_of=T0 + timedelta(days=1)), T0)
    s.record(reading(indicator_id="hy_spread", group="credit", value=4.1), T0)
    s.record(reading(indicator_id="claims", group="economy", value=210.0), T0)
    got = s.latest_all()
    assert [(r.group, r.indicator_id, r.value) for r in got] == [
        ("credit", "hy_spread", 4.1),
        ("economy", "claims", 210.0),
        ("volatility", "vix_level", 30.0),
    ]


def test_one_indicator_does_not_leak_into_another() -> None:
    s, _ = store()
    s.record(reading(), T0)
    assert s.latest("hy_spread") is None
    assert s.history("hy_spread") == []


def test_database_itself_refuses_a_score_outside_0_to_2() -> None:
    _, conn = store()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO indicator_readings (indicator_id, group_name, as_of, value, score, "
            "note, source_name, source_url, recorded_at) "
            "VALUES ('a', 'g', 't', 1.0, 5, 'n', 's', 'https://x.example', 't')"
        )
