from pathlib import Path

import pytest

from bearproof.settings import SettingsError, load_secrets, load_settings


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "settings.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BEARPROOF_SETTINGS_FILE", raising=False)
    s = load_settings()
    assert s.congress.enabled is False
    assert s.ai.daily_cost_cap_usd == 1.0
    assert s.ai.max_score_adjustment == 5
    assert s.alerts.daily_cap == 8
    assert s.connectors.edgar_max_requests_per_second == 10


def test_user_file_overrides_only_given_entries(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[alerts]\ndaily_cap = 3\n"))
    assert s.alerts.daily_cap == 3
    assert s.alerts.quiet_hours_start == "23:00"


def test_integer_accepted_for_float(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[ai]\ndaily_cost_cap_usd = 2\n"))
    assert s.ai.daily_cost_cap_usd == 2.0


def test_unknown_setting_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="alerts.daily_capp"):
        load_settings(write(tmp_path, "[alerts]\ndaily_capp = 3\n"))


def test_wrong_type_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="should be int"):
        load_settings(write(tmp_path, '[alerts]\ndaily_cap = "many"\n'))


def test_section_versus_value_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="must be a section"):
        load_settings(write(tmp_path, "alerts = 3\n"))


@pytest.mark.parametrize(
    "text",
    [
        "[ai]\nmax_score_adjustment = 6\n",
        "[ai]\ndaily_cost_cap_usd = -1.0\n",
        "[connectors]\nedgar_max_requests_per_second = 11\n",
        '[alerts]\nquiet_hours_start = "25:00"\n',
        '[alerts]\ndaily_wrap_time = "soon"\n',
        "[alerts]\ndaily_cap = -1\n",
    ],
)
def test_out_of_range_values_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(write(tmp_path, text))


def test_broken_toml_gives_plain_message(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(write(tmp_path, "[alerts\n"))


def test_missing_explicit_file(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="not found"):
        load_settings(tmp_path / "nope.toml")


def test_env_var_selects_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = write(tmp_path, "[congress]\nenabled = true\n")
    monkeypatch.setenv("BEARPROOF_SETTINGS_FILE", str(p))
    assert load_settings().congress.enabled is True


def test_secrets_come_from_environment_and_are_not_in_repr() -> None:
    secrets = load_secrets({"BEARPROOF_FINNHUB_API_KEY": "dummy-value", "OTHER": "x"})
    assert secrets.finnhub_api_key == "dummy-value"
    assert secrets.fred_api_key == ""
    assert "dummy-value" not in repr(secrets)
    assert secrets.database_url == "sqlite:///data/bearproof.db"


@pytest.mark.parametrize(
    "text",
    [
        "[connectors]\nstooq_max_requests_per_minute = 0\n",
        "[connectors]\nnbp_max_requests_per_minute = 0\n",
        "[fx]\nbackfill_days = 0\n",
        "[fx]\nstale_after_days = 0\n",
        "[fx]\nstale_after_days = 90\n",
        "[connectors]\nrequest_timeout_seconds = 0\n",
        "[connectors]\nmax_retries = 11\n",
        "[connectors]\nretry_backoff_seconds = 30.0\nretry_backoff_max_seconds = 5.0\n",
    ],
)
def test_connector_limits_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(write(tmp_path, text))


def test_connector_defaults() -> None:
    c = load_settings(None).connectors
    assert c.stooq_max_requests_per_minute == 20
    assert c.max_retries == 3


def test_fx_defaults() -> None:
    s = load_settings(None)
    assert s.connectors.nbp_max_requests_per_minute == 20
    assert s.fx.backfill_days == 90
    assert s.fx.stale_after_days == 5
