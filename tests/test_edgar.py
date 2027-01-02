import json
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from bearproof.connectors.edgar import (
    FORMS_BIG_STAKE,
    FORMS_INSIDER_TRADES,
    SEC_MAX_REQUESTS_PER_SECOND,
    TICKERS_URL,
    EdgarClient,
    build_edgar_http,
    cik_text,
    declared_user_agent,
    filing_url,
)
from bearproof.connectors.http import ConnectorError, HttpClient, RateLimiter, RetryPolicy
from bearproof.settings import load_settings
from tests.fakes import FakeClock, FakeTransport, ok

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
# Made-up contact details, only for these tests.
NAME = "Test Owner"
EMAIL = "owner@example.test"
ACC1 = "0001234567-26-000001"
ACC2 = "0001234567-26-000002"
ACC3 = "0001234567-26-000003"


def http(transport: FakeTransport) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        transport,
        RateLimiter(1000, 1, clock=clock, sleep=clock.sleep),
        policy=RetryPolicy(0, 1.0, 1.0),
        sleep=clock.sleep,
    )


def client(
    transport: FakeTransport,
    sink: list[tuple[str, str, int, str]] | None = None,
    name: str = NAME,
    email: str = EMAIL,
) -> EdgarClient:
    def keep(source: str, request: str, status: int, text: str, at: datetime) -> None:
        assert sink is not None
        sink.append((source, request, status, text))

    return EdgarClient(http(transport), name, email, keep if sink is not None else None)


def tickers_body() -> str:
    return json.dumps(
        {
            "0": {"cik_str": 1234567, "ticker": "ABC", "title": "Abc Holdings Inc"},
            "1": {"cik_str": 7654321, "ticker": "def-b", "title": "Def Group"},
        }
    )


def submissions_body(**overrides: object) -> str:
    recent: dict[str, object] = {
        "accessionNumber": [ACC1, ACC2, ACC3],
        "filingDate": ["2026-12-10", "2026-12-15", "2026-11-01"],
        "reportDate": ["2026-12-08", "2026-12-11", ""],
        "acceptanceDateTime": [
            "2026-12-10T21:30:00.000Z",
            "2026-12-15T22:05:10.000Z",
            "2026-11-01T14:00:00.000Z",
        ],
        "form": ["4", "SCHEDULE 13D", "8-K"],
        "primaryDocument": ["xslF345X05/form4.xml", "sched13d.htm", "current.htm"],
    }
    recent.update(overrides)
    return json.dumps({"cik": "1234567", "name": "Abc Holdings Inc", "filings": {"recent": recent}})


# --- declared identity -----------------------------------------------------------------------


def test_every_request_declares_who_is_asking() -> None:
    transport = FakeTransport([ok(tickers_body())])
    client(transport).fetch_tickers(NOW)
    agent = transport.calls[0].headers["User-Agent"]
    assert NAME in agent and EMAIL in agent


def test_nothing_is_sent_without_a_contact_name_and_email() -> None:
    for name, email in [("", EMAIL), (NAME, ""), ("  ", " ")]:
        transport = FakeTransport([ok(tickers_body())])
        with pytest.raises(ConnectorError) as err:
            client(transport, name=name, email=email).fetch_tickers(NOW)
        assert err.value.systemic
        assert "BEARPROOF_EDGAR_CONTACT_NAME" in err.value.plain
        assert transport.calls == []


@pytest.mark.parametrize(
    ("name", "email"),
    [
        ("Test\r\nX-Evil: 1", EMAIL),
        (NAME, "owner@example.test\r\nX-Evil: 1"),
        (NAME, "not an address"),
        (NAME, "owner@nodot"),
        (NAME, "@example.test"),
        ("N" * 121, EMAIL),
        (NAME, "a" * 121 + "@example.test"),
    ],
)
def test_a_contact_that_could_break_the_header_is_refused(name: str, email: str) -> None:
    with pytest.raises(ConnectorError) as err:
        declared_user_agent(name, email)
    assert err.value.systemic
    assert email.strip() not in err.value.plain


def test_messages_and_raw_copies_never_contain_the_contact() -> None:
    sink: list[tuple[str, str, int, str]] = []
    transport = FakeTransport([ok(tickers_body()), ok("denied", 403)])
    edgar = client(transport, sink)
    edgar.fetch_tickers(NOW)
    with pytest.raises(ConnectorError) as err:
        edgar.fetch_filings(1234567, NOW)
    assert EMAIL not in err.value.plain and NAME not in err.value.plain
    assert all(EMAIL not in str(row) and NAME not in str(row) for row in sink)


# --- the request limit -----------------------------------------------------------------------


def test_the_limit_never_goes_above_the_sec_limit() -> None:
    settings = load_settings(None)
    too_fast = replace(settings.connectors, edgar_max_requests_per_second=50)
    clock = FakeClock()
    transport = FakeTransport([ok("{}") for _ in range(11)])
    limited = build_edgar_http(transport, too_fast, clock=clock, sleep=clock.sleep)
    for _ in range(SEC_MAX_REQUESTS_PER_SECOND + 1):
        limited.get("https://www.sec.gov/x")
    assert len(transport.calls) == 11
    # The eleventh request had to wait for the first second to pass.
    assert clock.slept and sum(clock.slept) >= 1.0 - 1e-9


def test_a_lower_setting_is_followed() -> None:
    settings = load_settings(None)
    slow = replace(settings.connectors, edgar_max_requests_per_second=2)
    clock = FakeClock()
    transport = FakeTransport([ok("{}") for _ in range(3)])
    limited = build_edgar_http(transport, slow, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        limited.get("https://www.sec.gov/x")
    assert clock.slept


# --- ticker list -----------------------------------------------------------------------------


def test_a_ticker_is_matched_to_its_company_number() -> None:
    transport = FakeTransport([ok(tickers_body())])
    directory = client(transport).fetch_tickers(NOW)
    assert transport.calls[0].url == TICKERS_URL
    found = directory.find(" abc ")
    assert found is not None
    assert (found.cik, found.ticker, found.name) == (1234567, "ABC", "Abc Holdings Inc")
    assert len(directory) == 2


def test_share_classes_match_with_a_dot_or_a_hyphen() -> None:
    directory = client(FakeTransport([ok(tickers_body())])).fetch_tickers(NOW)
    assert directory.find("DEF.B") == directory.find("def-b")
    assert directory.find("DEF.B") is not None


def test_an_unknown_ticker_is_none_not_a_guess() -> None:
    directory = client(FakeTransport([ok(tickers_body())])).fetch_tickers(NOW)
    assert directory.find("ZZZ") is None
    assert directory.find("") is None


@pytest.mark.parametrize(
    "body",
    [
        "<html>Request Rate Threshold Exceeded</html>",
        "[]",
        json.dumps({"0": "text"}),
        json.dumps({"0": {"cik_str": "1", "ticker": "ABC", "title": "x"}}),
        json.dumps({"0": {"cik_str": 0, "ticker": "ABC", "title": "x"}}),
        json.dumps({"0": {"cik_str": True, "ticker": "ABC", "title": "x"}}),
        json.dumps({"0": {"cik_str": 1, "ticker": "bad ticker!", "title": "x"}}),
        json.dumps({"0": {"cik_str": 1, "ticker": "ABC"}}),
    ],
)
def test_a_damaged_ticker_list_is_explained_not_half_used(body: str) -> None:
    with pytest.raises(ConnectorError, match="could not read"):
        client(FakeTransport([ok(body)])).fetch_tickers(NOW)


def test_the_first_company_listed_for_a_ticker_wins() -> None:
    body = json.dumps(
        {
            "0": {"cik_str": 1, "ticker": "ABC", "title": "First"},
            "1": {"cik_str": 2, "ticker": "abc", "title": "Second"},
        }
    )
    found = client(FakeTransport([ok(body)])).fetch_tickers(NOW).find("ABC")
    assert found is not None and found.cik == 1


# --- filing lists ----------------------------------------------------------------------------


def test_filings_come_back_newest_first_with_their_dates() -> None:
    transport = FakeTransport([ok(submissions_body())])
    result = client(transport).fetch_filings("1234567", NOW)
    assert transport.calls[0].url == "https://data.sec.gov/submissions/CIK0001234567.json"
    assert result.cik == 1234567 and result.name == "Abc Holdings Inc"
    assert [f.accession for f in result.filings] == [ACC2, ACC1, ACC3]
    first = result.filings[1]
    assert first.form == "4"
    assert first.filed_on == date(2026, 12, 10)
    assert first.report_date == date(2026, 12, 8)
    assert first.accepted_at == datetime(2026, 12, 10, 21, 30, tzinfo=UTC)
    assert first.document == "xslF345X05/form4.xml"
    assert result.filings[2].report_date is None
    assert not result.older_not_read


def test_only_the_asked_forms_and_days_are_kept() -> None:
    transport = FakeTransport([ok(submissions_body()), ok(submissions_body())])
    edgar = client(transport)
    trades = edgar.fetch_filings(1234567, NOW, forms=FORMS_INSIDER_TRADES)
    assert [f.accession for f in trades.filings] == [ACC1]
    recent_stakes = edgar.fetch_filings(
        1234567, NOW, forms=[f.lower() for f in FORMS_BIG_STAKE], since=date(2026, 12, 1)
    )
    assert [f.accession for f in recent_stakes.filings] == [ACC2]


def test_older_filings_in_extra_files_are_reported_not_read() -> None:
    body = json.loads(submissions_body())
    body["filings"]["files"] = [{"name": "CIK0001234567-submissions-001.json"}]
    result = client(FakeTransport([ok(json.dumps(body))])).fetch_filings(1234567, NOW)
    assert result.older_not_read


def test_a_company_with_no_filings_gives_an_empty_list() -> None:
    body = submissions_body(
        accessionNumber=[], filingDate=[], reportDate=[], acceptanceDateTime=[], form=[],
        primaryDocument=[],
    )  # fmt: skip
    assert client(FakeTransport([ok(body)])).fetch_filings(1234567, NOW).filings == ()


def test_the_optional_columns_may_be_missing() -> None:
    body = json.loads(submissions_body())
    del body["filings"]["recent"]["reportDate"]
    del body["filings"]["recent"]["acceptanceDateTime"]
    result = client(FakeTransport([ok(json.dumps(body))])).fetch_filings(1234567, NOW)
    assert len(result.filings) == 3
    assert all(f.report_date is None and f.accepted_at is None for f in result.filings)


@pytest.mark.parametrize(
    "overrides",
    [
        {"form": ["4", "8-K"]},  # columns of different length
        {"filingDate": ["2026-13-01", "2026-12-15", "2026-11-01"]},
        {"filingDate": ["soon", "2026-12-15", "2026-11-01"]},
        {"accessionNumber": [ACC1, "12345", ACC3]},
        {"form": ["4", "", "8-K"]},
        {"reportDate": ["2026-12-08", "later", ""]},
        {"acceptanceDateTime": ["x", "", ""]},
        {"primaryDocument": "form4.xml"},
        {"form": [4, 5, 6]},
    ],
)
def test_a_damaged_filing_list_is_refused_whole(overrides: dict[str, object]) -> None:
    with pytest.raises(ConnectorError, match="could not read"):
        client(FakeTransport([ok(submissions_body(**overrides))])).fetch_filings(1234567, NOW)


@pytest.mark.parametrize(
    "body", ["not json", "{}", '{"filings": []}', '{"filings": {"recent": 3}}']
)
def test_an_answer_of_the_wrong_shape_is_explained(body: str) -> None:
    with pytest.raises(ConnectorError, match="could not read"):
        client(FakeTransport([ok(body)])).fetch_filings(1234567, NOW)


@pytest.mark.parametrize("cik", ["", "abc", "-1", "0", "12345678901", "1 2", "../x"])
def test_a_bad_company_number_never_reaches_the_network(cik: str) -> None:
    transport = FakeTransport([])
    with pytest.raises(ValueError, match="company number"):
        client(transport).fetch_filings(cik, NOW)
    assert transport.calls == []


# --- the SEC's refusals ----------------------------------------------------------------------


@pytest.mark.parametrize("status", [403, 429])
def test_a_refusal_stops_further_requests_and_is_explained(status: int) -> None:
    with pytest.raises(ConnectorError) as err:
        client(FakeTransport([ok("<html>blocked</html>", status)])).fetch_filings(1234567, NOW)
    assert err.value.systemic and not err.value.retryable
    assert "ten minutes" in err.value.plain


def test_an_unknown_company_is_not_a_reason_to_stop() -> None:
    with pytest.raises(ConnectorError) as err:
        client(FakeTransport([ok("", 404)])).fetch_filings(1234567, NOW)
    assert not err.value.systemic
    assert "no such company" in err.value.plain


def test_a_server_problem_can_be_tried_again_later() -> None:
    with pytest.raises(ConnectorError) as err:
        client(FakeTransport([ok("", 503)])).fetch_filings(1234567, NOW)
    assert err.value.retryable and not err.value.systemic


def test_the_raw_answers_are_kept_with_a_short_request_name() -> None:
    sink: list[tuple[str, str, int, str]] = []
    transport = FakeTransport([ok(tickers_body()), ok(submissions_body())])
    edgar = client(transport, sink)
    edgar.fetch_tickers(NOW)
    edgar.fetch_filings(1234567, NOW)
    assert [(s, r, st) for s, r, st, _ in sink] == [
        ("SEC EDGAR", "tickers", 200),
        ("SEC EDGAR", "submissions CIK0001234567", 200),
    ]


# --- filing documents ------------------------------------------------------------------------


def test_a_filing_address_is_built_from_checked_parts() -> None:
    assert filing_url("1234567", ACC1, "form4.xml") == (
        "https://www.sec.gov/Archives/edgar/data/1234567/000123456726000001/form4.xml"
    )
    assert cik_text("0001234567") == "1234567"


@pytest.mark.parametrize(
    ("accession", "document"),
    [
        ("12345", "form4.xml"),
        (ACC1, ""),
        (ACC1, "../../other.xml"),
        (ACC1, "/absolute.xml"),
        (ACC1, "a//b.xml"),
        (ACC1, "https://evil.test/x.xml"),
        (ACC1, "form4.xml?x=1"),
        (ACC1, "a b.xml"),
    ],
)
def test_an_odd_filing_address_is_refused(accession: str, document: str) -> None:
    with pytest.raises(ValueError):
        filing_url(1234567, accession, document)


def test_a_document_is_downloaded_from_the_archive_only() -> None:
    url = filing_url(1234567, ACC1, "form4.xml")
    sink: list[tuple[str, str, int, str]] = []
    transport = FakeTransport([ok("<ownershipDocument/>")])
    text = client(transport, sink).fetch_document(url, NOW)
    assert text == "<ownershipDocument/>"
    assert transport.calls[0].url == url
    assert sink[0][1] == "document 1234567/000123456726000001/form4.xml"


def test_a_document_can_be_read_without_keeping_a_raw_copy() -> None:
    sink: list[tuple[str, str, int, str]] = []
    client(FakeTransport([ok("x")]), sink).fetch_document(
        filing_url(1, ACC1, "a.xml"), NOW, keep_raw=False
    )
    assert sink == []


@pytest.mark.parametrize(
    "url",
    [
        "http://www.sec.gov/Archives/edgar/data/1/2/a.xml",
        "https://evil.test/Archives/edgar/data/1/2/a.xml",
        "https://www.sec.gov.evil.test/Archives/edgar/data/1/2/a.xml",
        "https://user@www.sec.gov/Archives/edgar/data/1/2/a.xml",
        "https://www.sec.gov:444/Archives/edgar/data/1/2/a.xml",
        "https://www.sec.gov/Archives/edgar/data/1/../../../files/x",
        "https://www.sec.gov/files/company_tickers.json",
        "https://www.sec.gov/Archives/edgar/data/1/2/a.xml?x=1",
        "https://www.sec.gov/Archives/edgar/data/1/2/a.xml#top",
        "https://data.sec.gov/submissions/CIK0000000001.json",
        "file:///etc/passwd",
    ],
)
def test_a_document_address_outside_the_archive_is_refused(url: str) -> None:
    transport = FakeTransport([ok("x")])
    with pytest.raises(ValueError, match="www.sec.gov"):
        client(transport).fetch_document(url, NOW)
    assert transport.calls == []


def test_a_too_many_requests_answer_is_not_asked_again() -> None:
    settings = load_settings(None)
    clock = FakeClock()
    transport = FakeTransport([ok("slow down", 429), ok("{}")])
    limited = build_edgar_http(transport, settings.connectors, clock=clock, sleep=clock.sleep)
    assert limited.get("https://data.sec.gov/x").status == 429
    assert len(transport.calls) == 1


def test_a_server_error_is_still_tried_again() -> None:
    settings = load_settings(None)
    clock = FakeClock()
    transport = FakeTransport([ok("", 503), ok("{}")])
    limited = build_edgar_http(transport, settings.connectors, clock=clock, sleep=clock.sleep)
    assert limited.get("https://data.sec.gov/x").status == 200
    assert len(transport.calls) == 2
