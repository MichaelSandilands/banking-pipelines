"""Tests for banking_pipelines.landing, on real ECB answers saved in tests/fixtures."""

import hashlib
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
import responses

from banking_pipelines.landing import (
    LandedFile,
    LandingError,
    land_bytes,
    land_response,
    landed_files,
    landed_name,
    manifest_path,
    quarantine_landed,
    read_landed,
    read_manifest,
    suffix_for,
)

RUN = "6f1c1a52-0000-4000-8000-000000000001"
AT = datetime(2026, 12, 21, 17, 5, 9, 123456, tzinfo=UTC)
URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+GBP+JPY+CHF.EUR.SP00.A"
PARAMS = {"updatedAfter": "2026-12-10T13:30:13+00:00", "format": "csvdata"}


@pytest.fixture
def changes(fixtures_dir: Path) -> bytes:
    return (
        fixtures_dir / "ecb" / "ecb_exr_four_updated_after_week_ago.csv"
    ).read_bytes()


def land(root: Path, data: bytes, at: datetime = AT, **extra: str) -> LandedFile:
    return land_bytes(
        root,
        "ecb",
        data,
        run_id=RUN,
        received_at=at,
        request={"url": URL, "params": PARAMS},
        suffix=".csv",
        http_status=200,
        content_type="text/csv",
        **extra,
    )


def test_landed_name_says_when_and_which_run() -> None:
    assert landed_name(AT, RUN, ".csv") == f"20261221T170509123456Z_{RUN}.csv"


def test_landed_name_keeps_a_part_safe_for_a_file_name() -> None:
    name = landed_name(AT, RUN, ".xml", "camt 053/statement")
    assert name == f"20261221T170509123456Z_{RUN}_camt-053-statement.xml"


def test_a_file_lands_by_extraction_date_exactly_as_received(
    tmp_path: Path, changes: bytes
) -> None:
    landed = land(tmp_path, changes)
    assert landed.file == f"ecb/2026-12-21/20261221T170509123456Z_{RUN}.csv"
    assert (tmp_path / landed.file).read_bytes() == changes
    assert landed.size_bytes == len(changes)
    assert landed.sha256 == hashlib.sha256(changes).hexdigest()
    assert (tmp_path / landed.file).stat().st_mode & 0o777 == 0o444


def test_the_extraction_date_is_the_utc_date(tmp_path: Path, changes: bytes) -> None:
    berlin_morning = datetime(2026, 12, 22, 0, 30, tzinfo=timezone(timedelta(hours=1)))
    landed = land(tmp_path, changes, berlin_morning)
    assert landed.file.startswith("ecb/2026-12-21/20261221T233000")
    assert landed.received_at == "2026-12-21T23:30:00+00:00"


def test_a_corrected_file_for_the_same_business_date_lands_beside_the_first(
    tmp_path: Path, changes: bytes
) -> None:
    first = land(tmp_path, changes)
    corrected = changes.replace(b",1.082,", b",1.0821,")
    second = land(tmp_path, corrected, AT + timedelta(hours=1))
    assert first.file != second.file
    assert (tmp_path / first.file).read_bytes() == changes
    assert (tmp_path / second.file).read_bytes() == corrected


def test_a_landed_file_is_never_replaced(tmp_path: Path, changes: bytes) -> None:
    first = land(tmp_path, changes)
    with pytest.raises(FileExistsError):
        land(tmp_path, b"other bytes")
    assert (tmp_path / first.file).read_bytes() == changes
    assert len(read_manifest(manifest_path(tmp_path, "ecb"))) == 1


def test_received_at_needs_a_time_zone(tmp_path: Path, changes: bytes) -> None:
    with pytest.raises(ValueError, match="time-zone aware"):
        land(tmp_path, changes, datetime(2026, 12, 21, 17, 5))


def test_the_manifest_describes_each_file(tmp_path: Path, changes: bytes) -> None:
    landed = land(tmp_path, changes, last_modified="Thu, 17 Dec 2026 13:32:25 GMT")
    assert read_manifest(tmp_path / "ecb" / "manifest.jsonl") == [
        {
            "run_id": RUN,
            "source": "ecb",
            "file": landed.file,
            "request": {"url": URL, "params": PARAMS},
            "received_at": "2026-12-21T17:05:09.123456+00:00",
            "http_status": 200,
            "content_type": "text/csv",
            "last_modified": "Thu, 17 Dec 2026 13:32:25 GMT",
            "size_bytes": len(changes),
            "sha256": landed.sha256,
        }
    ]


def test_read_manifest_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert read_manifest(tmp_path / "manifest.jsonl") == []


def test_landed_files_come_oldest_first(tmp_path: Path, changes: bytes) -> None:
    later = land(tmp_path, changes, AT + timedelta(days=1))
    earlier = land(tmp_path, changes)
    assert landed_files(tmp_path, "ecb") == [earlier, later]
    assert landed_files(tmp_path, "gleif") == []


@pytest.mark.parametrize(
    ("content_type", "suffix"),
    [
        ("text/csv", ".csv"),
        ("application/vnd.sdmx.data+csv; version=1.0.0; charset=utf-8", ".csv"),
        ("application/problem+json", ".json"),
        ("application/vnd.api+json", ".json"),
        ("application/xml", ".xml"),
        ("text/html", ".bin"),
        (None, ".bin"),
    ],
)
def test_suffix_for(content_type: str | None, suffix: str) -> None:
    assert suffix_for(content_type) == suffix


@responses.activate
def test_a_response_lands_with_its_status_and_headers(
    tmp_path: Path, fixtures_dir: Path
) -> None:
    body = (fixtures_dir / "ecb" / "ecb_exr_four_updated_after_now.csv").read_bytes()
    responses.get(
        URL,
        status=404,
        body=body,
        content_type="application/problem+json",
        headers={"Last-Modified": "Thu, 17 Dec 2026 13:32:35 GMT"},
    )
    response = requests.get(URL, params=PARAMS, timeout=5)
    landed = land_response(
        tmp_path, "ecb", response, run_id=RUN, received_at=AT, url=URL, params=PARAMS
    )
    assert landed.file.endswith(".json")
    assert (tmp_path / landed.file).read_bytes() == body
    assert (landed.http_status, landed.content_type, landed.last_modified) == (
        404,
        "application/problem+json",
        "Thu, 17 Dec 2026 13:32:35 GMT",
    )
    assert landed.request == {"url": URL, "params": PARAMS}


def test_read_landed_returns_the_bytes(tmp_path: Path, changes: bytes) -> None:
    assert read_landed(tmp_path, land(tmp_path, changes)) == changes


def test_read_landed_refuses_a_changed_file(tmp_path: Path, changes: bytes) -> None:
    landed = land(tmp_path, changes)
    path = tmp_path / landed.file
    path.chmod(0o644)
    path.write_bytes(changes.replace(b"1.082", b"1.083"))
    with pytest.raises(LandingError, match="has changed since it landed"):
        read_landed(tmp_path, landed)


def test_read_landed_refuses_a_missing_file(tmp_path: Path, changes: bytes) -> None:
    landed = land(tmp_path, changes)
    (tmp_path / landed.file).unlink()
    with pytest.raises(LandingError, match="in the manifest but missing"):
        read_landed(tmp_path, landed)


def test_quarantine_copies_the_file_with_its_reason(
    tmp_path: Path, changes: bytes
) -> None:
    landed = land(tmp_path / "landing", changes)
    copy = quarantine_landed(
        tmp_path / "landing", landed, tmp_path / "quarantine", "two USD rates"
    )
    assert copy == tmp_path / "quarantine" / Path(landed.file).name
    assert copy.read_bytes() == changes
    reason = copy.with_name(copy.name + ".reason.txt")
    assert reason.read_text(encoding="utf-8") == "two USD rates\n"
    assert read_landed(tmp_path / "landing", landed) == changes
