"""Tests for banking_pipelines.atomic."""

import os
from pathlib import Path

import pytest

from banking_pipelines.atomic import write_atomic, write_new


def test_write_atomic_writes_the_bytes(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    write_atomic(path, b'{"USD": "1.0733"}')
    assert path.read_bytes() == b'{"USD": "1.0733"}'


def test_write_atomic_replaces_an_older_file(tmp_path: Path) -> None:
    path = tmp_path / "rates.json"
    path.write_bytes(b"old")
    write_atomic(path, b"new")
    assert path.read_bytes() == b"new"


def test_write_atomic_leaves_no_temporary_file(tmp_path: Path) -> None:
    write_atomic(tmp_path / "rates.json", b"new")
    assert [p.name for p in tmp_path.iterdir()] == ["rates.json"]


def test_a_failed_write_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "rates.json"
    path.write_bytes(b"old")

    def disk_full(handle: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", disk_full)
    with pytest.raises(OSError, match="No space left on device"):
        write_atomic(path, b"new")
    assert path.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["rates.json"]


def test_write_new_writes_the_bytes_in_new_folders(tmp_path: Path) -> None:
    path = tmp_path / "ecb" / "2026-12-21" / "changes.csv"
    write_new(path, b"KEY,ACTION\n")
    assert path.read_bytes() == b"KEY,ACTION\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["changes.csv"]


def test_write_new_never_replaces_a_file(tmp_path: Path) -> None:
    path = tmp_path / "changes.csv"
    path.write_bytes(b"first")
    with pytest.raises(FileExistsError):
        write_new(path, b"second")
    assert path.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["changes.csv"]


def test_a_failed_new_write_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def disk_full(handle: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", disk_full)
    with pytest.raises(OSError, match="No space left on device"):
        write_new(tmp_path / "changes.csv", b"new")
    assert list(tmp_path.iterdir()) == []
