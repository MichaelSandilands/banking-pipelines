"""Write files atomically: a reader sees the old file or the new one, never half of one."""

import os
import tempfile
from pathlib import Path


def write_atomic(path: Path, data: bytes) -> None:
    """Write data to path in one step.

    The bytes go to a temporary file in the same folder, which is flushed to disk and
    then renamed over path. If anything fails, path is unchanged and the temporary file
    is removed.
    """
    handle, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_new(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write data to a new file at path in one step; never replace a file already there.

    The bytes go to a temporary file in the same folder, which is flushed to disk and
    then hard-linked to path. Linking fails if path exists, so two writers can never
    overwrite each other. The folder is flushed too, so the new name survives a crash.
    The file gets permissions mode, such as 0o444 for read-only.

    Raises:
        FileExistsError: if path already exists. Nothing is changed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
