"""Land raw files exactly as received, and describe what was landed."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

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
    path.write_bytes(data)
    return LandedFile(
        source=source,
        business_date=business_date,
        path=path,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
