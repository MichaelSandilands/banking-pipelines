"""Land raw files exactly as received, named by when they were extracted, and list them.

A landed file is written once, read-only, and never changed:

    <root>/<source>/<YYYY-MM-DD>/<received_at>_<run_id>[_<part>].<ext>

The date is the day of extraction (UTC), not a business date, so a corrected file for
the same business date lands beside the first one. Each source keeps a JSON Lines
manifest, <root>/<source>/manifest.jsonl, with one entry per landed file. A file is
written before its manifest entry, and readers only use the manifest, so a crash
between the two leaves an unlisted file that nothing reads.
"""

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from banking_pipelines.atomic import write_atomic, write_new

MANIFEST = "manifest.jsonl"
SUFFIXES = {"csv": ".csv", "json": ".json", "xml": ".xml"}  # by Content-Type


class LandingError(RuntimeError):
    """A landed file that is not what its manifest says: it must not be parsed."""


@dataclass(frozen=True)
class LandedFile:
    """One raw file, as its manifest entry describes it."""

    run_id: str
    source: str
    file: str  # the path below the landing root, with forward slashes
    request: dict[str, Any]  # what was asked for: never headers, never secrets
    received_at: str  # ISO 8601, UTC
    http_status: int | None
    content_type: str | None
    last_modified: str | None
    size_bytes: int
    sha256: str


def manifest_path(root: Path, source: str) -> Path:
    """Return where a source's manifest lives."""
    return root / source / MANIFEST


def landed_name(
    received_at: datetime, run_id: str, suffix: str, part: str | None = None
) -> str:
    """Return a landed file's name: when it arrived, the run, an optional part."""
    stamp = received_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    tail = "" if part is None else "_" + re.sub(r"[^A-Za-z0-9._-]+", "-", part)
    return f"{stamp}_{run_id}{tail}{suffix}"


def land_bytes(
    root: Path,
    source: str,
    data: bytes,
    *,
    run_id: str,
    received_at: datetime,
    request: dict[str, Any],
    suffix: str,
    part: str | None = None,
    http_status: int | None = None,
    content_type: str | None = None,
    last_modified: str | None = None,
) -> LandedFile:
    """Write data as a new landed file, record it in the manifest, and describe it.

    Raises:
        ValueError: if received_at has no time zone.
        FileExistsError: if the name is taken. A landed file is never replaced.
    """
    if received_at.tzinfo is None:
        raise ValueError("received_at must be time-zone aware")
    moment = received_at.astimezone(UTC)
    relative = Path(source, moment.date().isoformat()) / landed_name(
        moment, run_id, suffix, part
    )
    write_new(root / relative, data, mode=0o444)  # read-only: never to be changed
    landed = LandedFile(
        run_id=run_id,
        source=source,
        file=relative.as_posix(),
        request=request,
        received_at=moment.isoformat(),
        http_status=http_status,
        content_type=content_type,
        last_modified=last_modified,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    _append(manifest_path(root, source), asdict(landed))
    return landed


def suffix_for(content_type: str | None) -> str:
    """Return the file extension for a Content-Type, such as .csv for text/csv."""
    kind = (content_type or "").split(";")[0].strip().lower()
    for name, suffix in SUFFIXES.items():
        if kind.endswith(name):  # text/csv, application/problem+json, ...
            return suffix
    return ".bin"


def land_response(
    root: Path,
    source: str,
    response: requests.Response,
    *,
    run_id: str,
    received_at: datetime,
    url: str,
    params: dict[str, str],
    part: str | None = None,
) -> LandedFile:
    """Land an HTTP response's body exactly as received, with its status and headers.

    url and params are recorded as the request. Never pass a secret in either.
    """
    content_type = response.headers.get("Content-Type")
    return land_bytes(
        root,
        source,
        response.content,
        run_id=run_id,
        received_at=received_at,
        request={"url": url, "params": params},
        suffix=suffix_for(content_type),
        part=part,
        http_status=response.status_code,
        content_type=content_type,
        last_modified=response.headers.get("Last-Modified"),
    )


def read_manifest(manifest: Path) -> list[dict[str, Any]]:
    """Return every entry in a JSON Lines manifest; an empty list if there is none yet."""
    if not manifest.exists():
        return []
    with manifest.open(encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def landed_files(root: Path, source: str) -> list[LandedFile]:
    """Return every file landed for a source, oldest first."""
    entries = [
        LandedFile(**entry) for entry in read_manifest(manifest_path(root, source))
    ]
    return sorted(entries, key=lambda landed: (landed.received_at, landed.file))


def read_landed(root: Path, landed: LandedFile) -> bytes:
    """Return a landed file's bytes, after checking they are the ones that landed.

    Raises:
        LandingError: if the file is missing, or its size or checksum has changed.
    """
    path = root / landed.file
    try:
        data = path.read_bytes()
    except FileNotFoundError as error:
        raise LandingError(f"{landed.file} is in the manifest but missing") from error
    if len(data) != landed.size_bytes or (
        hashlib.sha256(data).hexdigest() != landed.sha256
    ):
        raise LandingError(f"{landed.file} has changed since it landed")
    return data


def quarantine_landed(
    root: Path, landed: LandedFile, folder: Path, reason: str
) -> Path:
    """Copy a landed file into folder, with its reason beside it; return the copy.

    The landed file itself stays where it is, unchanged. Its name is unique to its
    extraction, so a later file can never overwrite the copy.
    """
    target = folder / Path(landed.file).name
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(target.with_name(f"{target.name}.reason.txt"), f"{reason}\n".encode())
    write_atomic(target, read_landed(root, landed))
    return target


def _append(manifest: Path, entry: dict[str, Any]) -> None:
    """Add one entry to a manifest, flushed to disk before returning."""
    with manifest.open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
        file.flush()
        os.fsync(file.fileno())
