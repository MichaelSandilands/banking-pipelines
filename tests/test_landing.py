"""Tests for banking_pipelines.landing."""

import hashlib
from pathlib import Path

import pytest

from banking_pipelines.landing import append_to_manifest, land_text, read_manifest

TEXT = "date,currency,rate\n2026-12-08,USD,1.0812\n"


def test_land_text_writes_the_text_under_its_standard_name(tmp_path: Path) -> None:
    landed = land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    assert landed.path == tmp_path / "ecb_2026-12-08.csv"
    assert landed.path.read_text(encoding="utf-8") == TEXT


def test_land_text_records_size_and_checksum(tmp_path: Path) -> None:
    landed = land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    data = TEXT.encode("utf-8")
    assert landed.size_bytes == len(data)
    assert landed.sha256 == hashlib.sha256(data).hexdigest()


def test_land_text_twice_with_the_same_text_is_safe(tmp_path: Path) -> None:
    first = land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    second = land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    assert first == second


def test_land_text_refuses_to_change_a_landed_file(tmp_path: Path) -> None:
    land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    with pytest.raises(FileExistsError, match="already landed"):
        land_text(tmp_path, "ecb", "2026-12-08", TEXT + "2026-12-08,JPY,162.53\n")


def test_append_to_manifest_records_each_file_once(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.jsonl"
    landed = land_text(tmp_path, "ecb", "2026-12-08", TEXT)
    assert append_to_manifest(manifest, landed) is True
    assert append_to_manifest(manifest, landed) is False
    assert read_manifest(manifest) == [
        {
            "source": "ecb",
            "business_date": "2026-12-08",
            "file": "ecb_2026-12-08.csv",
            "size_bytes": landed.size_bytes,
            "sha256": landed.sha256,
        }
    ]


def test_read_manifest_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert read_manifest(tmp_path / "manifest.jsonl") == []
