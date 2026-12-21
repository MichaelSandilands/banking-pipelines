"""Fixtures shared by every test file."""

import copy
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

PROJECT_DATA = Path(__file__).parent.parent / "data"


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Return each file under folder with its size and modification time."""
    return {
        str(path): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.fixture(autouse=True, scope="session")
def project_data_untouched() -> Iterator[None]:
    """Fail the session if any test wrote to the project's real data/ folder."""
    before = _snapshot(PROJECT_DATA)
    yield
    after = _snapshot(PROJECT_DATA)
    changed = sorted(set(before.items()) ^ set(after.items()))
    assert not changed, f"tests changed the project's data/ folder: {changed[:5]}"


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


GleifPage = Callable[..., dict[str, Any]]
GLEIF_RECORDS = "https://api.gleif.org/api/v1/lei-records"


@pytest.fixture
def gleif_cursor_page(fixtures_dir: Path) -> GleifPage:
    """Return a builder of GLEIF cursor pages, shaped like the real first page.

    build(records, total, next_params=None) gives a page of those records that says
    total match, linking to the page asked for by next_params, or to none.
    """
    real = json.loads(
        (fixtures_dir / "gleif" / "gleif_ie_cursor_sorted_page1.json").read_text(
            encoding="utf-8"
        )
    )

    def build(
        records: list[dict[str, Any]],
        total: int,
        next_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        page: dict[str, Any] = copy.deepcopy(real)
        page["data"] = records
        page["meta"]["pagination"]["total"] = total
        if next_params is None:
            del page["links"]["next"]
        else:
            page["links"]["next"] = f"{GLEIF_RECORDS}?{urlencode(next_params)}"
        return page

    return build
