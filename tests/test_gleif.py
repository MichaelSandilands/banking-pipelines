"""Tests for banking_pipelines.gleif, on real GLEIF records saved in tests/fixtures."""

import json
from pathlib import Path
from typing import Any

import pytest

from banking_pipelines.gleif import flatten_lei_record, is_valid_lei


@pytest.fixture
def records(fixtures_dir: Path) -> list[dict[str, Any]]:
    pages = ["gleif_ie_general_page1.json", "gleif_de_general_page1.json"]
    found: list[dict[str, Any]] = []
    for page in pages:
        text = (fixtures_dir / "gleif" / page).read_text(encoding="utf-8")
        found.extend(json.loads(text)["data"])
    return found


def by_lei(records: list[dict[str, Any]], lei: str) -> dict[str, Any]:
    return next(record for record in records if record["id"] == lei)


@pytest.mark.parametrize(
    ("lei", "expected"),
    [
        ("01TRDHWDCL69YP41S025", True),
        ("0SK1ILSPWNVBNQWU0W18", True),
        ("01TRDHWDCL69YP41S026", False),
        ("01trdhwdcl69yp41s025", False),
        ("01TRDHWDCL69YP41S0", False),
    ],
)
def test_is_valid_lei(lei: str, expected: bool) -> None:
    assert is_valid_lei(lei) is expected


def test_every_real_lei_is_valid(records: list[dict[str, Any]]) -> None:
    assert all(is_valid_lei(record["attributes"]["lei"]) for record in records)


def test_flatten_lei_record(records: list[dict[str, Any]]) -> None:
    flat = flatten_lei_record(by_lei(records, "01TRDHWDCL69YP41S025"))
    assert flat == {
        "lei": "01TRDHWDCL69YP41S025",
        "legal_name": "RGA INTERNATIONAL REINSURANCE COMPANY DESIGNATED ACTIVITY COMPANY",
        "legal_form": "LGWG",
        "entity_status": "ACTIVE",
        "registration_status": "ISSUED",
        "last_update": "2026-03-27T21:00:20Z",
        "address": "3RD FLOOR, BLOCK C, CENTRAL PARK, LEOPARDSTOWN, DUBLIN 18",
        "city": "DUBLIN",
        "postal_code": "D18 X5T1",
        "country": "IE",
        "bic": None,
    }


def test_flatten_keeps_accented_letters(records: list[dict[str, Any]]) -> None:
    flat = flatten_lei_record(by_lei(records, "0SK1ILSPWNVBNQWU0W18"))
    assert flat["legal_name"] == "Landeskreditbank Baden-Württemberg -Förderbank-"


def test_flatten_turns_a_list_of_bics_into_text(records: list[dict[str, Any]]) -> None:
    flat = flatten_lei_record(by_lei(records, "07F5H7W3ET8ZLWNMFP29"))
    assert flat["bic"] == "SSGAIE21XXX"
