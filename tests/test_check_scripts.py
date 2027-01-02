from scripts.check_data import find_banned
from scripts.check_licences import is_compatible
from scripts.check_secrets import scan_text


def test_data_files_are_flagged() -> None:
    paths = ["src/bearproof/risk/__init__.py", "prices.csv", "data/x.txt", "a/b/app.sqlite"]
    assert find_banned(paths) == ["prices.csv", "data/x.txt", "a/b/app.sqlite"]


def test_clean_paths_pass() -> None:
    assert find_banned(["README.md", "docs/images/chart.png", "tests/test_x.py"]) == []


def test_secret_patterns_detected() -> None:
    fake_key = "sk-" + "a" * 30
    findings = scan_text(f"line one\nkey = '{fake_key}'\n")
    assert findings and findings[0][0] == 2


def test_assigned_secret_detected_but_empty_placeholder_is_not() -> None:
    assert scan_text("BEARPROOF_FRED_API_KEY=abcdefghijklmnop1234")
    assert not scan_text("BEARPROOF_FRED_API_KEY=")


def test_licence_rules() -> None:
    assert is_compatible("MIT")
    assert is_compatible("License :: OSI Approved :: BSD License")
    assert is_compatible("Mozilla Public License 2.0 (MPL 2.0)")
    assert not is_compatible("GNU General Public License v3 (GPLv3)")
    assert not is_compatible("GNU Affero General Public License v3")
    assert not is_compatible("")


def test_spreadsheet_files_are_flagged() -> None:
    assert find_banned(["archive.xls", "a/b/prices.XLSX"]) == ["archive.xls", "a/b/prices.XLSX"]
