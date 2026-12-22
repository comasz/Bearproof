import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from bearproof.db import connect, migrate
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.risk.profile import ProfileError, parse_profile
from bearproof.risk.readings import IndicatorReading, Score
from bearproof.score_now import main, run_score
from bearproof.settings import SettingsError, load_settings

# 10:00 in Warsaw (UTC+1 in winter) on 21 December.
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
GROUPS = list(load_settings().risk.weights)
PROFILE_TEXT = (
    "remove_indicators = ["
    + ", ".join(f'"{n}"' for n in ("hy_spread_change_20d", "vix_vs_vix3m"))
    + "]\n[weights]\n"
    + "\n".join(f"{g} = {50 if g in ('volatility', 'credit') else 0}" for g in GROUPS)
    + "\n"
)


def profile(extra: str = ""):
    text = PROFILE_TEXT + extra
    return lambda: parse_profile(text, "a test profile")


def reading(indicator_id: str, group: str, score: Score, as_of: datetime = NOW) -> IndicatorReading:
    return IndicatorReading(
        indicator_id=indicator_id,
        group=group,
        value=1.0,
        previous_value=None,
        as_of=as_of,
        score=score,
        note="A made-up reading.",
        source_name="Example source",
        source_url="https://example.com/data",
    )


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


def add(conn: sqlite3.Connection, *readings: IndicatorReading) -> None:
    store = ReadingStore(conn)
    for r in readings:
        store.record(r, NOW)


def score(conn: sqlite3.Connection, **kwargs):  # type: ignore[no-untyped-def]
    kwargs.setdefault("profile", profile())
    return run_score(conn, load_settings(), clock=lambda: NOW, **kwargs)


def test_scores_the_stored_readings_and_keeps_the_day(conn: sqlite3.Connection) -> None:
    add(conn, reading("vix_level", "volatility", 2), reading("hy_spread", "credit", 0))
    report = score(conn)
    assert report.day == date(2026, 12, 21)
    assert report.record.shown_total == 50
    assert report.record.band == "Elevated"
    assert report.saved is True
    kept = RiskHistoryStore(conn).get(date(2026, 12, 21))
    assert kept is not None and kept.shown_total == 50
    assert (kept.available, kept.expected) == (2, 2)


def test_the_text_says_score_band_groups_and_that_it_was_saved(
    conn: sqlite3.Connection,
) -> None:
    add(conn, reading("vix_level", "volatility", 2), reading("hy_spread", "credit", 0))
    text = score(conn).text(NOW)
    assert "Risk score for 21 Dec 2026: 50 out of 100, Elevated (as of 10:00)." in text
    assert "2 of 2 indicators available." in text
    assert "Volatility: 50 points of 50 (1 of 1 indicator)" in text
    assert "Credit: 0 points of 50 (1 of 1 indicator)" in text
    assert "Saved to the score history for 21 Dec 2026." in text
    assert "Left out" not in text


def test_the_day_follows_the_owners_time_zone(conn: sqlite3.Connection) -> None:
    late = datetime(2026, 12, 21, 23, 30, tzinfo=UTC)  # already 22 Dec in Warsaw
    add(conn, reading("vix_level", "volatility", 1, late), reading("hy_spread", "credit", 1, late))
    report = run_score(conn, load_settings(), clock=lambda: late, profile=profile())
    assert report.day == date(2026, 12, 22)


def test_a_dry_run_keeps_nothing(conn: sqlite3.Connection) -> None:
    add(conn, reading("vix_level", "volatility", 1), reading("hy_spread", "credit", 1))
    report = score(conn, save=False)
    assert report.saved is None
    assert RiskHistoryStore(conn).latest() is None
    assert "Nothing was saved (dry run)." in report.text(NOW)


def test_the_change_is_shown_against_the_last_earlier_day(conn: sqlite3.Connection) -> None:
    earlier = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    add(
        conn,
        reading("vix_level", "volatility", 2, earlier),
        reading("hy_spread", "credit", 1, earlier),
    )
    score_before = run_score(
        conn, load_settings(), clock=lambda: earlier, profile=profile(), save=True
    )
    assert score_before.previous is None
    assert "since" not in score_before.text(earlier)
    report = score(conn)
    assert report.previous == (date(2026, 12, 18), 75)
    assert "No change since 18 Dec." in report.text(NOW)
    add(conn, reading("hy_spread", "credit", 0, NOW + timedelta(minutes=1)))
    lower = score(conn, save=False)
    assert "Down 25 since 18 Dec (it was 75)." in lower.text(NOW)


def test_a_missing_indicator_is_listed_and_its_weight_is_carried_by_the_rest(
    conn: sqlite3.Connection,
) -> None:
    add(conn, reading("vix_level", "volatility", 1))
    text = score(conn).text(NOW)
    # The missing group's weight goes to volatility, so one indicator at "watch" gives 50.
    assert "Risk score for 21 Dec 2026: 50 out of 100, Elevated" in text
    assert "Credit: no current data (0 of 1 indicator); its weight went to the others" in text
    assert "High-yield bond spread: no reading yet" in text
    assert "1 of 2 indicators available." in text


def test_an_old_reading_is_left_out_with_the_reason(conn: sqlite3.Connection) -> None:
    old = NOW - timedelta(days=9)
    add(conn, reading("vix_level", "volatility", 1), reading("hy_spread", "credit", 2, old))
    text = score(conn).text(NOW)
    assert "High-yield bond spread: its latest reading is 9 days old" in text


def test_too_little_data_gives_no_total_but_the_day_is_kept_with_the_reason(
    conn: sqlite3.Connection,
) -> None:
    report = score(conn)
    assert report.record.shown_total is None
    text = report.text(NOW)
    assert "Risk score for 21 Dec 2026: not available (as of 10:00)." in text
    assert "The score is not available yet" in text
    assert "0 of 2 indicators available." in text
    kept = RiskHistoryStore(conn).get(date(2026, 12, 21))
    assert kept is not None and kept.total is None and kept.unavailable_reason


def test_indicators_without_levels_are_named(conn: sqlite3.Connection) -> None:
    extra = '[indicators.my_gauge]\ngroup = "credit"\nlabel = "My own gauge"\n'
    add(conn, reading("vix_level", "volatility", 1), reading("hy_spread", "credit", 1))
    text = score(conn, profile=profile(extra)).text(NOW)
    assert "No watch and danger levels are set for: My own gauge." in text


def test_a_later_result_already_kept_is_not_replaced(conn: sqlite3.Connection) -> None:
    add(conn, reading("vix_level", "volatility", 2), reading("hy_spread", "credit", 2))
    later = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    run_score(conn, load_settings(), clock=lambda: later, profile=profile())
    report = score(conn)  # worked out at 09:00, earlier than what is kept
    assert report.saved is False
    assert "already saved, so it was kept" in report.text(NOW)


def test_a_bad_profile_is_explained_and_nothing_is_saved(conn: sqlite3.Connection) -> None:
    with pytest.raises(ProfileError):
        score(conn, profile=profile('[thresholds.vix_levl]\ndirection = "higher_is_worse"\n'))
    assert RiskHistoryStore(conn).latest() is None


def test_a_bad_time_zone_is_a_plain_settings_error(conn: sqlite3.Connection) -> None:
    settings = load_settings()
    bad = replace(settings, general=replace(settings.general, timezone="Mars/Base"))
    with pytest.raises(SettingsError, match="not known"):
        run_score(conn, bad, clock=lambda: NOW, profile=profile())


def test_the_command_prints_a_summary_and_reports_problems_plainly(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BEARPROOF_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    (tmp_path / "settings.toml").write_text("", "utf-8")
    monkeypatch.setenv("BEARPROOF_SETTINGS_FILE", str(tmp_path / "settings.toml"))
    monkeypatch.setenv("BEARPROOF_PROFILE_FILE", str(tmp_path / "profile.toml"))
    assert main(["--dry-run"]) == 1  # the named profile does not exist
    err = capsys.readouterr().err
    assert "indicator profile could not be used" in err and "What to do:" in err

    (tmp_path / "profile.toml").write_text(PROFILE_TEXT, "utf-8")
    assert main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "not available" in out and "Nothing was saved (dry run)." in out


def test_the_summary_is_a_short_sentence_with_the_change_and_availability(
    conn: sqlite3.Connection,
) -> None:
    add(conn, reading("vix_level", "volatility", 2), reading("hy_spread", "credit", 0))
    first = score(conn).summary()
    assert (
        first == "Risk score for 21 Dec 2026: 50 out of 100, Elevated. 2 of 2 indicators available."
    )
    next_day = NOW + timedelta(days=1)
    add(conn, reading("vix_level", "volatility", 2, as_of=next_day))
    report = run_score(conn, load_settings(), clock=lambda: next_day, profile=profile())
    assert "Elevated. No change since 21 Dec." in report.summary()


def test_the_summary_gives_the_reason_when_there_is_no_total(conn: sqlite3.Connection) -> None:
    summary = score(conn).summary()
    assert summary.startswith(
        "Risk score for 21 Dec 2026: not available. The score is not available yet"
    )
    assert summary.endswith(".") and not summary.endswith("..")
