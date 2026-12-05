from datetime import date
from decimal import Decimal

import pytest

from bearproof.db import HoldingsRepository, connect, migrate
from bearproof.importer import build_holding, import_holdings, parse_holdings_csv

CSV = """ticker,exchange,quantity,avg_cost,purchase_date,notes
ABC,NYSE,10,12.50,2025-03-14,core
DEF.TO,,5,,,
GHI,NASDAQ,,,,watch this
"""


def test_parses_good_rows() -> None:
    preview = parse_holdings_csv(CSV)
    assert preview.problems == []
    abc, def_, ghi = preview.holdings
    assert (abc.ticker, abc.exchange, abc.currency) == ("ABC", "NYSE", "USD")
    assert abc.quantity == Decimal("10") and abc.avg_cost == Decimal("12.50")
    assert abc.purchase_date == date(2025, 3, 14) and abc.notes == "core"
    assert (def_.ticker, def_.exchange, def_.currency) == ("DEF", "TSX", "CAD")
    assert ghi.watch_only


def test_bad_rows_are_reported_with_line_numbers_and_good_rows_kept() -> None:
    text = (
        "Ticker,Exchange,Quantity,Avg_Cost,Purchase_Date\n"
        "ABC,NYSE,ten,,\n"
        "DEF,NYSE,1,2,not-a-date\n"
        "XYZ,,1,,\n"
        "QQQ,MARS,1,,\n"
        "OK,NYSE,1,,\n"
        "NEG,NYSE,-1,,\n"
        "NOQ,NYSE,,5,\n"
        "NAN,NYSE,NaN,,\n"
    )
    preview = parse_holdings_csv(text)
    assert [h.ticker for h in preview.holdings] == ["OK"]
    assert [p.line for p in preview.problems] == [2, 3, 4, 5, 7, 8, 9]
    messages = " ".join(p.message for p in preview.problems)
    assert "not a number" in messages and "year-month-day" in messages
    assert "Pick the exchange" in messages and "MARS" in messages


def test_duplicate_rows_in_file_and_blank_lines() -> None:
    preview = parse_holdings_csv("ticker,exchange\nABC,NYSE\n,\nABC,nyse\n")
    assert len(preview.holdings) == 1
    assert "already on line 2" in preview.problems[0].message


def test_header_problems() -> None:
    with pytest.raises(ValueError, match="empty"):
        parse_holdings_csv("")
    with pytest.raises(ValueError, match="no ticker column"):
        parse_holdings_csv("symbol,qty\nABC,1\n")


def test_suffix_must_match_exchange() -> None:
    with pytest.raises(ValueError, match="Fix one of them"):
        build_holding("ABC.TO", "NYSE")


def test_import_skips_existing_rows() -> None:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    repo = HoldingsRepository(conn)
    repo.add(build_holding("ABC", "NYSE", "1"))
    result = import_holdings(repo, parse_holdings_csv(CSV))
    assert [h.ticker for h in result.added] == ["DEF", "GHI"]
    assert len(result.skipped) == 1 and "already in your list" in result.skipped[0].message
    assert len(repo.list_all()) == 3
