from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from bearproof.db import connect, migrate
from bearproof.db.status import CollectorRun, RunStatusStore
from bearproof.schedule import (
    DueItem,
    due_collectors,
    exchange_of,
    latest_close_day,
    latest_slot,
    parse_clock,
    prices_collector,
)
from bearproof.settings import SettingsError, load_settings

SCHEDULE = load_settings().schedule
WARSAW = ZoneInfo("Europe/Warsaw")
NEW_YORK = ZoneInfo("America/New_York")
HALF_HOUR = timedelta(minutes=30)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def store() -> RunStatusStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return RunStatusStore(conn)


def record(s: RunStatusStore, collector: str, when: datetime, outcome: str = "ok") -> None:
    s.record(CollectorRun(collector, when, when + timedelta(seconds=20), outcome, "x"))  # type: ignore[arg-type]


def names(items: list[DueItem]) -> list[str]:
    return [i.collector for i in items]


# --- slots ---


def test_slot_is_today_once_the_time_has_passed() -> None:
    # Tuesday 8 Dec 2026, 17:10 UTC = 18:10 Warsaw; GPW slot is 17:30 Warsaw = 16:30 UTC.
    assert latest_slot(utc(2026, 12, 8, 17, 10), WARSAW, time(17, 0), HALF_HOUR) == utc(
        2026, 12, 8, 16, 30
    )


def test_slot_is_the_day_before_until_the_time_has_passed() -> None:
    assert latest_slot(utc(2026, 12, 8, 16, 29), WARSAW, time(17, 0), HALF_HOUR) == utc(
        2026, 12, 7, 16, 30
    )


def test_weekend_uses_friday() -> None:
    saturday = utc(2026, 12, 12, 10, 0)
    monday_early = utc(2026, 12, 14, 6, 0)
    friday_slot = utc(2026, 12, 11, 16, 30)
    assert latest_slot(saturday, WARSAW, time(17, 0), HALF_HOUR) == friday_slot
    assert latest_slot(monday_early, WARSAW, time(17, 0), HALF_HOUR) == friday_slot


def test_slot_follows_daylight_saving_in_the_exchange_zone() -> None:
    # New York closes 16:00 local: 21:00 UTC in winter, 20:00 UTC in summer.
    winter = latest_slot(utc(2026, 12, 8, 23, 0), NEW_YORK, time(16, 0), timedelta(0))
    summer = latest_slot(utc(2026, 7, 8, 23, 0), NEW_YORK, time(16, 0), timedelta(0))
    assert winter == utc(2026, 12, 8, 21, 0)
    assert summer == utc(2026, 7, 8, 20, 0)


def test_slot_uses_the_exchange_weekday_not_utc() -> None:
    # Monday 00:30 UTC is still Sunday evening in New York, so the slot is Friday's close.
    got = latest_slot(utc(2026, 12, 14, 0, 30), NEW_YORK, time(16, 0), timedelta(0))
    assert got == utc(2026, 12, 11, 21, 0)


def test_slot_needs_an_aware_time() -> None:
    with pytest.raises(ValueError):
        latest_slot(datetime(2026, 12, 8, 12, 0), WARSAW, time(17, 0), HALF_HOUR)


# --- due decisions ---


def test_everything_is_due_on_a_fresh_database() -> None:
    items = due_collectors(SCHEDULE, store(), utc(2026, 12, 8, 20, 0), ["GPW", "NASDAQ"])
    assert names(items) == ["prices:GPW", "prices:NASDAQ", "fx"]


def test_only_holding_exchanges_are_fetched_but_rates_always_are() -> None:
    assert names(due_collectors(SCHEDULE, store(), utc(2026, 12, 8, 20, 0), [])) == ["fx"]


def test_before_a_close_only_what_has_already_passed_is_due() -> None:
    # 14:00 UTC Tuesday: GPW (16:30 UTC) and NASDAQ (21:30 UTC) have not closed today. Their
    # slots are Monday's; with Monday's runs recorded nothing is due for them.
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 7, 16, 40))
    record(s, "prices:NASDAQ", utc(2026, 12, 7, 21, 40))
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 14, 0), ["GPW", "NASDAQ"]) == []


def test_exchange_rates_wait_for_the_check_time() -> None:
    s = store()
    record(s, "fx", utc(2026, 12, 7, 12, 5))
    # 12:30 UTC = 13:30 Warsaw, after the 13:00 check time -> due
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 8, 12, 30), [])) == ["fx"]
    # 11:30 UTC = 12:30 Warsaw, before it -> still yesterday's good run counts
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 11, 30), []) == []


def test_fred_is_only_scheduled_when_asked_for() -> None:
    now = utc(2026, 12, 8, 20, 0)
    assert "fred" not in names(due_collectors(SCHEDULE, store(), now, []))
    assert names(due_collectors(SCHEDULE, store(), now, [], fred=True)) == ["fx", "fred"]


def test_fred_waits_for_the_new_york_morning() -> None:
    s = store()
    record(s, "fred", utc(2026, 12, 7, 14, 5))
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    # 14:30 UTC = 09:30 New York in December, after the 09:00 check time -> due
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 8, 14, 30), [], fred=True)) == ["fred"]
    # 13:30 UTC = 08:30 New York, before it -> yesterday's good run counts
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 13, 30), [], fred=True) == []


def test_fred_follows_summer_time_and_skips_weekends() -> None:
    s = store()
    record(s, "fx", utc(2026, 7, 10, 12, 5))
    # In July New York is UTC-4: 09:00 is 13:00 UTC, so 12:30 UTC is still before it.
    assert due_collectors(SCHEDULE, s, utc(2026, 7, 10, 12, 30), [], fred=True) != []
    record(s, "fred", utc(2026, 7, 9, 13, 10))
    assert due_collectors(SCHEDULE, s, utc(2026, 7, 10, 12, 30), [], fred=True) == []
    assert names(due_collectors(SCHEDULE, s, utc(2026, 7, 10, 13, 30), [], fred=True)) == ["fred"]
    # Saturday and Sunday ask for nothing new after Friday's good run.
    record(s, "fred", utc(2026, 7, 10, 13, 40))
    assert due_collectors(SCHEDULE, s, utc(2026, 7, 12, 15, 0), [], fred=True) == []


def test_a_failed_fred_run_is_retried_then_given_up_until_the_next_morning() -> None:
    s = store()
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    for minute in (5, 10, 20):  # three attempts after the 14:00 UTC slot
        record(s, "fred", utc(2026, 12, 8, 14, minute), "failed")
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 23, 0), [], fred=True) == []
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 9, 14, 30), [], fred=True)) == [
        "fx",
        "fred",
    ]


def test_cboe_is_only_scheduled_when_asked_for() -> None:
    now = utc(2026, 12, 8, 23, 0)
    assert "cboe" not in names(due_collectors(SCHEDULE, store(), now, [], fred=True))
    assert names(due_collectors(SCHEDULE, store(), now, [], fred=True, cboe=True)) == [
        "fx",
        "fred",
        "cboe",
    ]


def test_cboe_waits_for_the_close_in_new_york() -> None:
    s = store()
    record(s, "cboe", utc(2026, 12, 7, 22, 40))
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    # 22:00 UTC = 17:00 New York in December, before the 17:30 check -> yesterday's run counts
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 22, 0), [], cboe=True) == []
    # 22:45 UTC = 17:45 New York, after it -> due
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 8, 22, 45), [], cboe=True)) == ["cboe"]
    record(s, "cboe", utc(2026, 12, 8, 22, 50))
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 23, 30), [], cboe=True) == []


def test_cboe_follows_summer_time_and_skips_weekends() -> None:
    s = store()
    record(s, "fx", utc(2026, 7, 10, 12, 5))
    record(s, "cboe", utc(2026, 7, 9, 21, 45))
    # In July New York is UTC-4: 17:30 is 21:30 UTC, so 21:15 UTC is still before it.
    assert due_collectors(SCHEDULE, s, utc(2026, 7, 10, 21, 15), [], cboe=True) == []
    assert names(due_collectors(SCHEDULE, s, utc(2026, 7, 10, 21, 45), [], cboe=True)) == ["cboe"]
    # Saturday and Sunday ask for nothing new after Friday's good run.
    record(s, "cboe", utc(2026, 7, 10, 21, 50))
    assert due_collectors(SCHEDULE, s, utc(2026, 7, 12, 15, 0), [], cboe=True) == []


def test_a_failed_cboe_run_is_retried_then_given_up_until_the_next_evening() -> None:
    s = store()
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    for minute in (35, 40, 50):  # three attempts after the 22:30 UTC slot
        record(s, "cboe", utc(2026, 12, 8, 22, minute), "failed")
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 9, 2, 0), [], cboe=True) == []
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 9, 22, 45), [], cboe=True)) == [
        "fx",
        "cboe",
    ]


def test_a_good_run_after_the_slot_means_not_due() -> None:
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 8, 16, 31))
    assert "prices:GPW" not in names(due_collectors(SCHEDULE, s, utc(2026, 12, 8, 18, 0), ["GPW"]))


def test_a_run_before_the_slot_does_not_count() -> None:
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 8, 16, 0))  # before 17:30 Warsaw
    assert "prices:GPW" in names(due_collectors(SCHEDULE, s, utc(2026, 12, 8, 16, 45), ["GPW"]))


def test_a_problem_run_is_retried_after_the_pause_only() -> None:
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 8, 16, 40), "problem")  # finishes 16:40:20
    too_soon = due_collectors(SCHEDULE, s, utc(2026, 12, 8, 17, 30), ["GPW"])
    assert "prices:GPW" not in names(too_soon)
    later = due_collectors(SCHEDULE, s, utc(2026, 12, 8, 17, 41), ["GPW"])
    assert "prices:GPW" in names(later)


def test_retries_stop_at_the_attempt_limit_and_resume_at_the_next_slot() -> None:
    s = store()
    for minute in (40, 50, 59):  # three attempts after the 16:30 UTC slot
        record(s, "prices:GPW", utc(2026, 12, 8, 16, minute), "failed")
    record(s, "fx", utc(2026, 12, 8, 12, 5))
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 8, 23, 0), ["GPW"]) == []
    # The next business day's slot starts fresh.
    assert names(due_collectors(SCHEDULE, s, utc(2026, 12, 9, 17, 0), ["GPW"])) == [
        "prices:GPW",
        "fx",
    ]


def test_a_missed_week_asks_for_one_run_not_one_per_day() -> None:
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 1, 16, 40))
    items = due_collectors(SCHEDULE, s, utc(2026, 12, 8, 20, 0), ["GPW"])
    assert names(items).count("prices:GPW") == 1


def test_weekend_with_good_friday_runs_has_nothing_due() -> None:
    s = store()
    record(s, "prices:GPW", utc(2026, 12, 11, 16, 40))
    record(s, "fx", utc(2026, 12, 11, 12, 10))
    assert due_collectors(SCHEDULE, s, utc(2026, 12, 13, 12, 0), ["GPW"]) == []


def test_unknown_exchange_is_a_plain_error() -> None:
    with pytest.raises(ValueError, match="do not support"):
        due_collectors(SCHEDULE, store(), utc(2026, 12, 8, 20, 0), ["MOON"])


# --- names and settings ---


def test_collector_names_round_trip() -> None:
    assert exchange_of(prices_collector("TSX")) == "TSX"
    assert exchange_of("fx") is None
    assert parse_clock("07:05") == time(7, 5)


@pytest.mark.parametrize(
    ("entry", "text"),
    [
        ("prices_after_close_minutes = -1", "schedule.prices_after_close_minutes"),
        ('fx_check_time = "9:00"', "schedule.fx_check_time"),
        ('fred_check_time = "25:00"', "schedule.fred_check_time"),
        ('cboe_check_time = "5pm"', "schedule.cboe_check_time"),
        ("retry_after_minutes = 0", "schedule.retry_after_minutes"),
        ("max_attempts = 0", "schedule.max_attempts"),
    ],
)
def test_bad_schedule_settings_are_explained(tmp_path, entry: str, text: str) -> None:
    path = tmp_path / "settings.toml"
    path.write_text(f"[schedule]\n{entry}\n")
    with pytest.raises(SettingsError, match=text):
        load_settings(path)


def test_latest_close_day_is_the_day_of_the_last_check_that_has_passed() -> None:
    # London closes 16:30 and the check runs 30 minutes later; 2026-12-08 is a Tuesday.
    assert latest_close_day("LSE", utc(2026, 12, 8, 16, 59), HALF_HOUR) == date(2026, 12, 7)
    assert latest_close_day("LSE", utc(2026, 12, 8, 17, 0), HALF_HOUR) == date(2026, 12, 8)
    # Over a weekend the newest close is Friday's.
    assert latest_close_day("LSE", utc(2026, 12, 13, 12, 0), HALF_HOUR) == date(2026, 12, 11)
    # Toronto follows its own clock: 16:30 in winter is 21:30 UTC.
    assert latest_close_day("TSX", utc(2026, 12, 8, 21, 29), HALF_HOUR) == date(2026, 12, 7)
    assert latest_close_day("TSX", utc(2026, 12, 8, 21, 30), HALF_HOUR) == date(2026, 12, 8)
    # The local date is used even when UTC has already moved on to the next day.
    assert latest_close_day("TSX", utc(2026, 12, 9, 1, 0), HALF_HOUR) == date(2026, 12, 8)
