from datetime import UTC, datetime, timedelta, timezone

import pytest

from bearproof.db import connect, migrate
from bearproof.db.status import CollectorRun, RunStatusStore

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def store() -> RunStatusStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return RunStatusStore(conn)


def run(collector="fx", minutes=0, outcome="ok", summary="done") -> CollectorRun:
    start = T0 + timedelta(minutes=minutes)
    return CollectorRun(collector, start, start + timedelta(seconds=5), outcome, summary)


def test_nothing_recorded_yet() -> None:
    s = store()
    assert s.last_run("fx") is None
    assert s.last_ok("fx") is None
    assert s.latest_runs() == []
    assert s.runs_since("fx", T0) == []


def test_record_and_read_back_keeps_times_and_text() -> None:
    s = store()
    s.record(run(summary="3 of 3 prices are up to date."))
    got = s.last_run("fx")
    assert got == run(summary="3 of 3 prices are up to date.")


def test_last_run_is_the_newest_and_last_ok_skips_problems() -> None:
    s = store()
    s.record(run(minutes=0, outcome="ok"))
    s.record(run(minutes=60, outcome="problem"))
    s.record(run(minutes=120, outcome="failed"))
    assert s.last_run("fx").outcome == "failed"
    assert s.last_ok("fx").started_at == T0


def test_collectors_are_kept_apart() -> None:
    s = store()
    s.record(run("prices:GPW", 0, "problem"))
    s.record(run("fx", 10, "ok"))
    s.record(run("prices:GPW", 20, "ok"))
    latest = s.latest_runs()
    assert [(r.collector, r.outcome) for r in latest] == [("fx", "ok"), ("prices:GPW", "ok")]
    assert s.last_run("prices:NYSE") is None


def test_runs_since_includes_the_boundary_and_is_oldest_first() -> None:
    s = store()
    for m in (0, 30, 60, 90):
        s.record(run(minutes=m))
    got = s.runs_since("fx", T0 + timedelta(minutes=30))
    assert [r.started_at for r in got] == [T0 + timedelta(minutes=m) for m in (30, 60, 90)]


def test_times_in_other_zones_are_stored_as_the_same_moment() -> None:
    s = store()
    plus_one = timezone(timedelta(hours=1))
    local = CollectorRun("fx", T0.astimezone(plus_one), T0.astimezone(plus_one), "ok", "x")
    s.record(local)
    assert s.last_run("fx").started_at == T0
    assert s.runs_since("fx", T0 - timedelta(seconds=1))


def test_bad_input_is_rejected() -> None:
    s = store()
    naive = CollectorRun("fx", datetime(2026, 1, 1), datetime(2026, 1, 1), "ok", "x")
    with pytest.raises(ValueError):
        s.record(naive)
    with pytest.raises(ValueError):
        s.record(run(outcome="great"))  # type: ignore[arg-type]
    backwards = CollectorRun("fx", T0, T0 - timedelta(seconds=1), "ok", "x")
    with pytest.raises(ValueError):
        s.record(backwards)
