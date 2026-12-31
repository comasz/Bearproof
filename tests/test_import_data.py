import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.prices import PriceStore
from bearproof.db.themes import ThemeStore
from bearproof.import_data import (
    MAX_FILE_BYTES,
    clean_pasted,
    main,
    read_csv,
    run_import,
    today_for,
)
from bearproof.manual_prices import build_manual_quote, record_manual_price
from bearproof.settings import load_settings

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
SETTINGS = load_settings()

HOLDINGS_CSV = (
    "ticker,exchange,quantity,avg_cost,themes\n"
    "ABC,NYSE,10,12.50,semiconductors; growth\n"
    "DEF.WA,,,,\n"
    "XYZ,,5,,\n"  # no exchange: skipped on line 4
)


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def add_holding(conn: sqlite3.Connection, ticker: str = "ABC", exchange: str = "NYSE") -> None:
    HoldingsRepository(conn).add(
        Holding(ticker=ticker, exchange=exchange, currency="USD", quantity=Decimal(1))
    )


def test_a_preview_keeps_nothing_and_says_so(conn: sqlite3.Connection) -> None:
    report = run_import("holdings", HOLDINGS_CSV, conn, SETTINGS, NOW, save=False)
    assert count(conn, "holdings") == 0
    assert count(conn, "holding_themes") == 0
    text = report.text()
    assert "2 rows are fine, 1 skipped." in text
    assert "Would be saved:" in text
    assert "ABC on NYSE: quantity 10, themes: semiconductors, growth" in text
    assert "DEF on GPW: watch only" in text
    assert "Line 4:" in text and "XYZ" in text
    assert "Nothing was saved. Run the same command with --save" in text


def test_saving_keeps_the_good_rows_and_their_tags(conn: sqlite3.Connection) -> None:
    report = run_import("holdings", HOLDINGS_CSV, conn, SETTINGS, NOW, save=True)
    assert count(conn, "holdings") == 2
    holding = next(h for h in HoldingsRepository(conn).list_all() if h.ticker == "ABC")
    assert holding.id is not None
    assert ThemeStore(conn).tags(holding.id) == ("semiconductors", "growth")
    text = report.text()
    assert "2 rows saved, 1 skipped." in text
    assert "Saved:" in text and text.rstrip().endswith("Done.")


def test_a_holding_already_listed_is_skipped_in_the_preview_just_as_when_saving(
    conn: sqlite3.Connection,
) -> None:
    add_holding(conn)
    preview = run_import("holdings", "ticker,exchange\nABC,NYSE\n", conn, SETTINGS, NOW, save=False)
    saved = run_import("holdings", "ticker,exchange\nABC,NYSE\n", conn, SETTINGS, NOW, save=True)
    assert preview.skipped == saved.skipped
    assert "already in your list" in preview.text()
    assert preview.fine == saved.fine == ()
    assert "Nothing was saved" in saved.text() and "Done." not in saved.text()
    assert "Fix the file" in preview.text()


def test_prices_are_previewed_then_saved(conn: sqlite3.Connection) -> None:
    csv = "ticker,exchange,price,date\nDEF,GPW,24.10,2026-12-29\nGHI,LSE,1250,2026-12-29\n"
    report = run_import("prices", csv, conn, SETTINGS, NOW, save=False)
    assert count(conn, "latest_prices") == 0
    assert "DEF on GPW: 24.10 dated 2026-12-29" in report.text()
    assert "GHI on LSE: 1250 pence dated 2026-12-29" in report.text()
    run_import("prices", csv, conn, SETTINGS, NOW, save=True)
    latest = PriceStore(conn).latest("DEF", "GPW")
    assert latest is not None and latest.price == Decimal("24.10")


def test_a_price_is_never_older_than_the_saved_one(conn: sqlite3.Connection) -> None:
    record_manual_price(
        PriceStore(conn),
        build_manual_quote("DEF", "GPW", "30", "2026-12-29", today=date(2026, 12, 30)),
        NOW,
    )
    csv = "ticker,exchange,price,date\nDEF,GPW,24.10,2026-12-01\n"
    report = run_import("prices", csv, conn, SETTINGS, NOW, save=False)
    assert report.fine == ()
    assert "newer price for DEF on GPW is already saved" in report.text()


def test_the_date_is_checked_against_today_in_the_owners_time_zone(
    conn: sqlite3.Connection,
) -> None:
    # 23:30 UTC on 30 December is already 31 December in Warsaw.
    late = datetime(2026, 12, 30, 23, 30, tzinfo=UTC)
    csv = "ticker,exchange,price,date\nDEF,GPW,24.10,2026-12-31\n"
    assert run_import("prices", csv, conn, SETTINGS, late, save=False).fine
    assert not run_import("prices", csv, conn, SETTINGS, NOW, save=False).fine


def test_stops_need_the_holding_to_be_listed(conn: sqlite3.Connection) -> None:
    csv = "ticker,exchange,trigger,limit,date\nABC,NYSE,39.30,37.34,2026-12-29\n"
    report = run_import("stops", csv, conn, SETTINGS, NOW, save=False)
    assert report.fine == ()
    assert "not in your holdings list" in report.text()
    add_holding(conn)
    report = run_import("stops", csv, conn, SETTINGS, NOW, save=False)
    assert count(conn, "holding_stops") == 0
    assert "ABC on NYSE: trigger 39.30, limit 37.34, set 2026-12-29" in report.text()
    run_import("stops", csv, conn, SETTINGS, NOW, save=True)
    assert count(conn, "holding_stops") == 1


def test_a_stop_market_row_and_a_removed_stop_are_described(conn: sqlite3.Connection) -> None:
    add_holding(conn)
    run_import("stops", "ticker,exchange,trigger\nABC,NYSE,39\n", conn, SETTINGS, NOW, save=True)
    csv = "ticker,exchange,trigger,set\nABC,NYSE,,no\n"
    report = run_import("stops", csv, conn, SETTINGS, NOW, save=False)
    assert "ABC on NYSE: stop removed" in report.text()
    assert count(conn, "holding_stops") == 1  # the preview did not remove it
    run_import("stops", csv, conn, SETTINGS, NOW, save=True)
    assert count(conn, "holding_stops") == 0
    no_limit = run_import(
        "stops", "ticker,exchange,trigger\nABC,NYSE,39\n", conn, SETTINGS, NOW, save=False
    )
    assert "no limit (stop market)" in no_limit.text()


def test_a_header_only_file_says_so(conn: sqlite3.Connection) -> None:
    text = run_import("stops", "ticker,trigger\n", conn, SETTINGS, NOW, save=False).text()
    assert "header row but no rows" in text


def test_a_file_without_the_needed_column_is_refused_in_plain_words(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValueError, match="no price column"):
        run_import("prices", "ticker,exchange\nABC,NYSE\n", conn, SETTINGS, NOW, save=False)
    with pytest.raises(ValueError, match="Unknown import"):
        run_import("orders", "a,b\n", conn, SETTINGS, NOW, save=False)


def test_an_unknown_time_zone_is_explained() -> None:
    settings = replace(SETTINGS, general=replace(SETTINGS.general, timezone="Mars/Base"))
    with pytest.raises(ValueError, match="Mars/Base"):
        today_for(settings, NOW)


def test_reading_a_file(tmp_path: Path) -> None:
    good = tmp_path / "a.csv"
    good.write_bytes(b"\xef\xbb\xbfticker\nABC\n")
    assert read_csv(good) == "ticker\nABC\n"
    with pytest.raises(ValueError, match="was not found"):
        read_csv(tmp_path / "missing.csv")
    with pytest.raises(ValueError, match="is not a file"):
        read_csv(tmp_path)
    binary = tmp_path / "b.csv"
    binary.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(ValueError, match="not plain text"):
        read_csv(binary)
    big = tmp_path / "c.csv"
    big.write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="too big"):
        read_csv(big)


def test_the_command_previews_by_default_and_saves_with_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "test.db"
    monkeypatch.setenv("BEARPROOF_DATABASE_URL", f"sqlite:///{db}")
    csv = tmp_path / "holdings.csv"
    csv.write_text(HOLDINGS_CSV)

    assert main(["holdings", str(csv)]) == 0
    assert "Nothing was saved" in capsys.readouterr().out
    check = connect(f"sqlite:///{db}")
    migrate(check)
    assert count(check, "holdings") == 0

    assert main(["holdings", str(csv), "--save"]) == 0
    assert "Done." in capsys.readouterr().out
    assert count(check, "holdings") == 2


def test_the_command_explains_a_missing_file_and_exits_with_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BEARPROOF_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    assert main(["stops", str(tmp_path / "nope.csv")]) == 1
    err = capsys.readouterr().err
    assert "could not be imported" in err and "was not found" in err


def test_the_web_wording_does_not_mention_a_command(conn: sqlite3.Connection) -> None:
    report = run_import("holdings", HOLDINGS_CSV, conn, SETTINGS, NOW, save=False)
    text = report.text(web=True)
    assert "Press Save these rows to keep them." in text
    assert "--save" not in text
    empty = run_import("holdings", "ticker,exchange\n", conn, SETTINGS, NOW, save=False)
    assert "Fix the text and paste it again." in empty.text(web=True)
    assert "Fix the file and run the command again." in empty.text()


def test_pasted_text_loses_a_byte_order_mark_and_must_have_content() -> None:
    assert clean_pasted("\ufeffticker,exchange\n") == "ticker,exchange\n"
    for blank in ("", "  \r\n\t", "\ufeff"):
        with pytest.raises(ValueError, match="Nothing was pasted"):
            clean_pasted(blank)


def test_pasted_text_over_the_size_cap_is_refused() -> None:
    assert clean_pasted("a" * MAX_FILE_BYTES) == "a" * MAX_FILE_BYTES
    with pytest.raises(ValueError, match="too big"):
        clean_pasted("a" * (MAX_FILE_BYTES + 1))
    # a character that takes three bytes counts as three
    with pytest.raises(ValueError, match="too big"):
        clean_pasted("€" * (MAX_FILE_BYTES // 3 + 1))


def test_a_table_the_csv_reader_cannot_read_is_explained(conn: sqlite3.Connection) -> None:
    huge_cell = "ticker,exchange,notes\nABC,NYSE," + "x" * 200_000 + "\n"
    for save in (False, True):
        with pytest.raises(ValueError, match="could not be read as a CSV table"):
            run_import("holdings", huge_cell, conn, SETTINGS, NOW, save=save)
    assert count(conn, "holdings") == 0
