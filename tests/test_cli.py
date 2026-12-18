"""Tests for the banking-pipelines command. Each runs in an empty folder, away from .env."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from banking_pipelines.cli import ExitCode, app

runner = CliRunner()


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in an empty folder, with no BANKING_ environment variables."""
    monkeypatch.chdir(tmp_path)
    for name in ("LANDING_DIR", "QUARANTINE_DIR", "GLEIF_BASE_URL", "API_TOKEN"):
        monkeypatch.delenv(f"BANKING_{name}", raising=False)


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == ExitCode.USAGE
    assert "show-settings" in result.output


def test_show_settings_hides_the_token() -> None:
    Path(".env").write_text("BANKING_API_TOKEN=test-token\n", encoding="utf-8")
    result = runner.invoke(app, ["show-settings"])
    assert result.exit_code == ExitCode.OK
    assert json.loads(result.stdout)["api_token"] == "**********"
    assert "test-token" not in result.output
