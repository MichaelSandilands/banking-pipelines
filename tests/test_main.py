"""Tests for the banking-pipelines command."""

import pytest

from banking_pipelines import main


def test_main_greets(capsys: pytest.CaptureFixture[str]) -> None:
    main()
    assert capsys.readouterr().out == "Hello from banking-pipelines!\n"
