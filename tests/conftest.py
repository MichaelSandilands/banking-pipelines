"""Fixtures shared by every test file."""

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_banking_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide every BANKING_ environment variable, so no test reads the real settings."""
    for name in os.environ:
        if name.startswith("BANKING_"):
            monkeypatch.delenv(name)


@pytest.fixture
def good_record() -> dict[str, str]:
    """Return a new, valid raw record for each test that asks for one."""
    return {"date": "2026-12-08", "currency": "USD", "rate": "1.0812"}


@pytest.fixture
def fixtures_dir() -> Path:
    """Return the folder of real responses saved for the tests."""
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def samples_dir() -> Path:
    """Return the folder of invented sample messages."""
    return Path(__file__).parent / "samples"


@pytest.fixture
def iso20022_dir() -> Path:
    """Return the folder of official ISO 20022 XML schemas."""
    return Path(__file__).parent.parent / "schemas" / "iso20022"
