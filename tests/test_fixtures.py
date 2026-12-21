"""The fixtures are what the sources sent: each is listed, with its size and checksum."""

import csv
import hashlib
from pathlib import Path


def listed(fixtures_dir: Path) -> dict[str, dict[str, str]]:
    with (fixtures_dir / "MANIFEST.tsv").open(encoding="utf-8", newline="") as file:
        return {row["file"]: row for row in csv.DictReader(file, delimiter="\t")}


def responses_saved(fixtures_dir: Path) -> list[Path]:
    return sorted(
        path
        for folder in ("ecb", "gleif")
        for path in (fixtures_dir / folder).iterdir()
    )


def test_every_saved_response_is_in_the_manifest(fixtures_dir: Path) -> None:
    names = {path.name for path in responses_saved(fixtures_dir)}
    assert names <= set(listed(fixtures_dir))


def test_every_saved_response_is_unchanged(fixtures_dir: Path) -> None:
    rows = listed(fixtures_dir)
    for path in responses_saved(fixtures_dir):
        data = path.read_bytes()
        row = rows[path.name]
        assert (len(data), hashlib.sha256(data).hexdigest()) == (
            int(row["bytes"]),
            row["sha256"],
        ), path.name
