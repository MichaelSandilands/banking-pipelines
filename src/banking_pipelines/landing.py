"""Land raw files exactly as received, and describe what was landed."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from banking_pipelines.atomic import write_atomic
from banking_pipelines.naming import raw_file_name


@dataclass(frozen=True)
class LandedFile:
    """One raw file, written to the landing folder exactly as received."""

    source: str
    business_date: str
    path: Path
    size_bytes: int
    sha256: str


def land_text(folder: Path, source: str, business_date: str, text: str) -> LandedFile:
    """Write text to the landing folder under its standard name, and describe the file.

    Landing the same text twice is safe. Landing different text under a name that is
    already used raises FileExistsError, because a landed file is never changed.
    """
    path = folder / raw_file_name(source, business_date)
    data = text.encode("utf-8")
    if path.exists() and path.read_bytes() != data:
        raise FileExistsError(f"{path.name} was already landed with different content")
    write_atomic(path, data)
    return LandedFile(
        source=source,
        business_date=business_date,
        path=path,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def append_to_manifest(manifest: Path, landed: LandedFile) -> bool:
    """Record a landed file as one JSON line in the manifest.

    Returns False, and writes nothing, if the same entry is already there, so running
    a load twice never records a file twice.
    """
    entry = {
        "source": landed.source,
        "business_date": landed.business_date,
        "file": landed.path.name,
        "size_bytes": landed.size_bytes,
        "sha256": landed.sha256,
    }
    if entry in read_manifest(manifest):
        return False
    with manifest.open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry, sort_keys=True) + "\n")
    return True


def read_manifest(manifest: Path) -> list[dict[str, Any]]:
    """Return every entry in a JSON Lines manifest; an empty list if there is none yet."""
    if not manifest.exists():
        return []
    with manifest.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]
