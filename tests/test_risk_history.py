import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from bearproof.db import connect, current_version, migrate
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.risk.bands import BandLevels
from bearproof.risk.history import DailyScore, HistoryError, daily_score
from bearproof.risk.readings import IndicatorReading, Score
from bearproof.risk.weighting import RiskScore, compute_score
from bearproof.settings import RiskSettings

NOW = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
LEVELS = BandLevels(25, 45, 65, 80)
SETTINGS = RiskSettings(
    thresholds={},
    weights={"trend": 50.0, "credit": 30.0, "mood": 20.0},
    stale_after_days=5,
    stale_after_days_by_group={},
    min_available_weight_percent=50.0,
    bands=LEVELS,
)
EXPECTED = {"trend_a": "trend", "credit_a": "credit", "mood_a": "mood"}


def reading(indicator_id: str, score: Score, group: str) -> IndicatorReading:
    return IndicatorReading(
        indicator_id=indicator_id,
        group=group,
        value=1.0,
        previous_value=None,
        as_of=NOW,
        score=score,
        note="A made-up reading.",
        source_name="Example source",
        source_url="https://example.com/data",
    )


def score_of(trend: Score, credit: Score, mood: Score | None) -> RiskScore:
    readings = [reading("trend_a", trend, "trend"), reading("credit_a", credit, "credit")]
    if mood is not None:
        readings.append(reading("mood_a", mood, "mood"))
    return compute_score(EXPECTED, readings, SETTINGS, NOW)


def day_record(
    day: date,
    trend: Score = 1,
    credit: Score = 1,
    mood: Score | None = 1,
    computed_at: datetime = NOW,
) -> DailyScore:
    return daily_score(day, score_of(trend, credit, mood), LEVELS, computed_at)


def store() -> RiskHistoryStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return RiskHistoryStore(conn)


# --- the record -------------------------------------------------------------------------


def test_record_carries_total_band_and_group_points() -> None:
    record = day_record(date(2026, 12, 16), trend=2, credit=1, mood=0)
    # trend 50, credit 15, mood 0
    assert record.total == 65.0
    assert record.shown_total == 65
    assert record.band == "High"
    assert {g.group: g.shown_points for g in record.groups} == {
        "trend": 50,
        "credit": 15,
        "mood": 0,
    }
    assert sum(g.shown_points or 0 for g in record.groups) == record.shown_total
    assert record.available == record.expected == 3


def test_record_without_a_total_keeps_the_reason_and_no_band() -> None:
    low = compute_score(EXPECTED, [reading("mood_a", 2, "mood")], SETTINGS, NOW)
    record = daily_score(date(2026, 12, 16), low, LEVELS, NOW)
    assert record.total is None and record.shown_total is None and record.band is None
    assert "not available yet" in (record.unavailable_reason or "")
    assert record.group("mood") is not None
    assert record.group("mood").shown_points is None  # type: ignore[union-attr]


def test_group_points_must_add_up_to_the_total() -> None:
    record = day_record(date(2026, 12, 16))
    wrong = (replace(record.groups[0], shown_points=99), *record.groups[1:])
    with pytest.raises(HistoryError, match="add up to its total"):
        replace(record, groups=wrong)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"computed_at": datetime(2026, 12, 16, 21, 0)}, "timezone"),
        ({"band": "Panic"}, "needs its shown score and its band"),
        ({"band": None}, "needs its shown score and its band"),
        ({"total": None}, "cannot have a shown score"),
        ({"total": None, "shown_total": None, "band": None}, "must say why"),
    ],
)
def test_inconsistent_records_are_refused(changes: dict[str, object], words: str) -> None:
    with pytest.raises(HistoryError, match=words):
        replace(day_record(date(2026, 12, 16)), **changes)  # type: ignore[arg-type]


def test_a_group_cannot_appear_twice() -> None:
    record = day_record(date(2026, 12, 16))
    twice = (*record.groups, replace(record.groups[0], shown_points=0))
    with pytest.raises(HistoryError):
        replace(record, groups=twice)


def test_halves_in_the_total_round_up_when_shown() -> None:
    # trend 1 -> 25, credit 1 -> 15, mood 1 -> 10: 50. Make 24.5 with weights 49/51-style input.
    odd = RiskSettings({}, {"a": 49.0, "b": 51.0}, 5, {}, 50.0, LEVELS)
    exp = {"a1": "a", "b1": "b"}
    result = compute_score(exp, [reading("a1", 1, "a"), reading("b1", 0, "b")], odd, NOW)
    assert result.total == 24.5
    assert result.whole_total == 25
    assert daily_score(date(2026, 12, 16), result, LEVELS, NOW).band == "Watch"


# --- the store --------------------------------------------------------------------------


def test_migration_creates_the_history_tables() -> None:
    s = store()
    assert current_version(s._conn) >= 7
    assert s.latest() is None


def test_a_day_round_trips_with_its_groups() -> None:
    s = store()
    record = day_record(date(2026, 12, 16), trend=2, credit=1, mood=0)
    assert s.save(record) is True
    assert s.get(date(2026, 12, 16)) == record
    assert s.latest() == record
    assert s.get(date(2026, 12, 15)) is None


def test_a_day_without_a_total_round_trips() -> None:
    s = store()
    low = compute_score(EXPECTED, [reading("mood_a", 2, "mood")], SETTINGS, NOW)
    record = daily_score(date(2026, 12, 16), low, LEVELS, NOW)
    s.save(record)
    assert s.get(record.day) == record


def test_working_a_day_out_again_replaces_it_including_its_groups() -> None:
    s = store()
    s.save(day_record(date(2026, 12, 16), trend=0, credit=0, mood=0))
    later = day_record(
        date(2026, 12, 16), trend=2, credit=2, mood=2, computed_at=NOW + timedelta(hours=1)
    )
    assert s.save(later) is True
    got = s.get(date(2026, 12, 16))
    assert got == later and got.total == 100.0  # type: ignore[union-attr]
    assert s._conn.execute("SELECT COUNT(*) FROM risk_group_days").fetchone()[0] == 3
    assert s._conn.execute("SELECT COUNT(*) FROM risk_score_days").fetchone()[0] == 1


def test_an_older_result_never_replaces_a_newer_one() -> None:
    s = store()
    newer = day_record(date(2026, 12, 16), trend=2, computed_at=NOW + timedelta(hours=2))
    older = day_record(date(2026, 12, 16), trend=0, computed_at=NOW)
    s.save(newer)
    assert s.save(older) is False
    assert s.get(date(2026, 12, 16)) == newer


def test_between_lists_days_oldest_first_with_both_ends_included() -> None:
    s = store()
    for offset in (3, 0, 2, 1):
        s.save(day_record(date(2026, 12, 10) + timedelta(days=offset), trend=offset % 3 or 1))  # type: ignore[arg-type]
    got = s.between(date(2026, 12, 11), date(2026, 12, 12))
    assert [d.day for d in got] == [date(2026, 12, 11), date(2026, 12, 12)]
    assert all(len(d.groups) == 3 for d in got)
    assert s.between(date(2027, 1, 1), date(2027, 1, 5)) == []


def test_change_since_previous_uses_the_last_earlier_day_with_a_total() -> None:
    s = store()
    low = compute_score(EXPECTED, [reading("mood_a", 2, "mood")], SETTINGS, NOW)
    s.save(day_record(date(2026, 12, 10), trend=0, credit=0, mood=0))  # 0
    s.save(daily_score(date(2026, 12, 11), low, LEVELS, NOW))  # no total
    s.save(day_record(date(2026, 12, 14), trend=1, credit=1, mood=1))  # 50
    change = s.change_since_previous(date(2026, 12, 14))
    assert change is not None
    assert (change.change, change.since) == (50, date(2026, 12, 10))
    s.save(day_record(date(2026, 12, 15), trend=0, credit=0, mood=0))
    drop = s.change_since_previous(date(2026, 12, 15))
    assert drop is not None and drop.change == -50 and drop.since == date(2026, 12, 14)


def test_no_change_without_an_earlier_total_or_without_a_total_today() -> None:
    s = store()
    low = compute_score(EXPECTED, [reading("mood_a", 2, "mood")], SETTINGS, NOW)
    s.save(day_record(date(2026, 12, 10)))
    s.save(daily_score(date(2026, 12, 11), low, LEVELS, NOW))
    assert s.change_since_previous(date(2026, 12, 10)) is None  # nothing earlier
    assert s.change_since_previous(date(2026, 12, 11)) is None  # no total that day
    assert s.change_since_previous(date(2026, 12, 12)) is None  # day not stored


def test_last_total_before_skips_days_without_a_total_and_later_days() -> None:
    s = store()
    low = compute_score(EXPECTED, [reading("mood_a", 2, "mood")], SETTINGS, NOW)
    s.save(day_record(date(2026, 12, 10), trend=0, credit=0, mood=0))
    s.save(daily_score(date(2026, 12, 11), low, LEVELS, NOW))  # no total
    s.save(day_record(date(2026, 12, 14), trend=1, credit=1, mood=1))
    assert s.last_total_before(date(2026, 12, 13)) == (date(2026, 12, 10), 0)
    assert s.last_total_before(date(2026, 12, 14)) == (date(2026, 12, 10), 0)
    assert s.last_total_before(date(2026, 12, 20)) == (date(2026, 12, 14), 50)
    assert s.last_total_before(date(2026, 12, 10)) is None


def test_group_series_follows_one_group_over_time() -> None:
    s = store()
    s.save(day_record(date(2026, 12, 14), credit=0))
    s.save(day_record(date(2026, 12, 15), credit=1))
    s.save(day_record(date(2026, 12, 16), credit=2))
    series = s.group_series("credit", date(2026, 12, 15), date(2026, 12, 31))
    assert series == [(date(2026, 12, 15), 15.0), (date(2026, 12, 16), 30.0)]
    assert s.group_series("nothing", date(2026, 12, 1), date(2026, 12, 31)) == []


def test_the_database_refuses_a_half_filled_day() -> None:
    s = store()
    with pytest.raises(sqlite3.IntegrityError):
        s._conn.execute(
            "INSERT INTO risk_score_days (score_date, total, shown_total, band, available, "
            "expected, covered_weight_percent, unavailable_reason, computed_at) "
            "VALUES ('2026-12-16', 50.0, NULL, NULL, 1, 1, 100, NULL, 'x')"
        )


def test_groups_come_back_in_the_order_they_were_saved() -> None:
    s = store()
    record = day_record(date(2026, 12, 16))
    reordered = replace(record, groups=tuple(reversed(record.groups)))
    s.save(reordered)
    assert [g.group for g in s.get(record.day).groups] == [g.group for g in reordered.groups]  # type: ignore[union-attr]


def test_group_rows_follow_their_day_when_it_is_deleted() -> None:
    s = store()
    s.save(day_record(date(2026, 12, 16)))
    s._conn.execute("DELETE FROM risk_score_days")
    assert s._conn.execute("SELECT COUNT(*) FROM risk_group_days").fetchone()[0] == 0
