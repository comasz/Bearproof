from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bearproof.db import (
    MIGRATIONS,
    DatabaseError,
    Holding,
    HoldingsRepository,
    connect,
    current_version,
    migrate,
    path_from_url,
)


@pytest.fixture
def repo() -> HoldingsRepository:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return HoldingsRepository(conn)


def test_path_from_url() -> None:
    assert path_from_url("sqlite:///data/x.db") == "data/x.db"
    with pytest.raises(DatabaseError, match="SQLite"):
        path_from_url("postgresql://host/db")
    with pytest.raises(DatabaseError, match="file name"):
        path_from_url("sqlite:///")


def test_connect_creates_folder(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "b.db"
    connect(f"sqlite:///{target}").close()
    assert target.exists()


def test_migrate_is_idempotent() -> None:
    conn = connect("sqlite:///:memory:")
    assert current_version(conn) == 0
    assert migrate(conn) == MIGRATIONS[-1][0]
    assert migrate(conn) == MIGRATIONS[-1][0]
    count = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    assert count == len(MIGRATIONS)


def test_add_normalises_and_reads_back(repo: HoldingsRepository) -> None:
    saved = repo.add(
        Holding(
            " abc ",
            "nyse",
            "usd",
            Decimal("10.5"),
            Decimal("12.3456"),
            date(2025, 1, 2),
            "core",
        )
    )
    got = repo.get(saved.id or 0)
    assert got == saved
    assert got is not None
    assert (got.ticker, got.exchange, got.currency) == ("ABC", "NYSE", "USD")
    assert got.avg_cost == Decimal("12.3456")
    assert not got.watch_only


def test_watch_only(repo: HoldingsRepository) -> None:
    saved = repo.add(Holding("DEF", "TSX", "CAD"))
    assert saved.watch_only
    assert repo.list_all()[0].quantity is None


def test_duplicate_listing_rejected_but_other_exchange_allowed(repo: HoldingsRepository) -> None:
    repo.add(Holding("ABC", "NYSE", "USD"))
    with pytest.raises(ValueError, match="already in your list"):
        repo.add(Holding("abc", "nyse", "USD"))
    repo.add(Holding("ABC", "TSX", "CAD"))
    assert [h.exchange for h in repo.list_all()] == ["NYSE", "TSX"]


@pytest.mark.parametrize(
    ("holding", "message"),
    [
        (Holding("", "NYSE", "USD"), "ticker"),
        (Holding("ABC", " ", "USD"), "exchange"),
        (Holding("ABC", "NYSE", "US"), "currency"),
        (Holding("ABC", "NYSE", "USD", Decimal("-1")), "quantity"),
        (Holding("ABC", "NYSE", "USD", Decimal("1"), Decimal("-1")), "cost"),
    ],
)
def test_validation_messages(repo: HoldingsRepository, holding: Holding, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        repo.add(holding)


def test_update_and_history(repo: HoldingsRepository) -> None:
    saved = repo.add(Holding("ABC", "NYSE", "USD", Decimal("5")))
    changed = repo.update(Holding("ABC", "NYSE", "USD", Decimal("8"), id=saved.id))
    assert changed.quantity == Decimal("8")
    repo.delete(saved.id or 0)
    assert repo.get(saved.id or 0) is None
    history = repo.history(saved.id or 0)
    assert [h.action for h in history] == ["create", "update", "delete"]
    assert history[0].snapshot["quantity"] == "5"
    assert history[1].snapshot["quantity"] == "8"


def test_update_unknown_or_unsaved(repo: HoldingsRepository) -> None:
    with pytest.raises(ValueError, match="not been added"):
        repo.update(Holding("ABC", "NYSE", "USD"))
    with pytest.raises(LookupError):
        repo.update(Holding("ABC", "NYSE", "USD", id=99))
    with pytest.raises(LookupError):
        repo.delete(99)


def test_update_to_existing_listing_rejected(repo: HoldingsRepository) -> None:
    repo.add(Holding("ABC", "NYSE", "USD"))
    other = repo.add(Holding("DEF", "NYSE", "USD"))
    with pytest.raises(ValueError, match="already in your list"):
        repo.update(Holding("ABC", "NYSE", "USD", id=other.id))
