"""Tests for banking_pipelines.settings.

Each test runs in its own empty folder, so it never reads the project's real .env.
"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from banking_pipelines.settings import Settings


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in an empty folder (conftest hides BANKING_ variables)."""
    monkeypatch.chdir(tmp_path)


def write_env(text: str) -> None:
    Path(".env").write_text(text, encoding="utf-8")


def test_defaults_without_a_file() -> None:
    settings = Settings()
    assert settings.landing_dir == Path("data/landing")
    assert settings.quarantine_dir == Path("data/quarantine")
    assert settings.api_token is None


def test_values_come_from_the_env_file() -> None:
    write_env("BANKING_LANDING_DIR=/srv/landing\nBANKING_API_TOKEN=test-token\n")
    settings = Settings()
    assert settings.landing_dir == Path("/srv/landing")
    assert settings.api_token is not None
    assert settings.api_token.get_secret_value() == "test-token"


def test_the_token_never_shows() -> None:
    write_env("BANKING_API_TOKEN=test-token\n")
    settings = Settings()
    for shown in (repr(settings), str(settings), settings.model_dump_json()):
        assert "test-token" not in shown


def test_ecb_defaults() -> None:
    settings = Settings()
    assert settings.ecb_look_back_days == 3
    assert settings.ecb_read_timeout == 300.0
    assert settings.max_retry_after == 300.0


@pytest.mark.parametrize(
    "line",
    [
        "BANKING_ECB_LOOK_BACK_DAYS=-1",
        "BANKING_ECB_READ_TIMEOUT=0",
        "BANKING_MAX_RETRY_AFTER=-5",
        "BANKING_ECB_START_DATE=1 November",
        "BANKING_GLEIF_PAGE_SIZE=201",
        "BANKING_GLEIF_PAGE_SIZE=0",
        "BANKING_GLEIF_COUNTRY=Ireland",
    ],
)
def test_impossible_values_are_refused(line: str) -> None:
    write_env(line + "\n")
    with pytest.raises(ValidationError):
        Settings()


def test_a_misspelt_setting_is_refused() -> None:
    write_env("BANKING_LANDNG_DIR=/srv/landing\n")
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Settings()


def test_an_environment_variable_beats_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_env("BANKING_LANDING_DIR=/srv/landing\n")
    monkeypatch.setenv("BANKING_LANDING_DIR", "/from/the/environment")
    assert Settings().landing_dir == Path("/from/the/environment")
