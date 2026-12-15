"""ResourceManager 的 ``file_size`` 與 ``read_file_tail``（ADR-0355）：只讀尾端、有上限."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from src.services import resource_manager as rm_module
from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_file_size_of_missing_file_is_none(tmp_path: Path) -> None:
    assert resource_manager.file_size(tmp_path / "nope.csv") is None


def test_file_size(tmp_path: Path) -> None:
    target = tmp_path / "a.csv"
    target.write_bytes(b"12345")
    assert resource_manager.file_size(target) == 5


def test_tail_of_missing_file_is_empty_from_start(tmp_path: Path) -> None:
    assert resource_manager.read_file_tail(tmp_path / "nope.csv", 10) == (b"", True)


def test_small_file_is_read_from_start(tmp_path: Path) -> None:
    target = tmp_path / "a.csv"
    target.write_bytes(b"abc\n")
    assert resource_manager.read_file_tail(target, 10) == (b"abc\n", True)


def test_large_file_reads_only_the_tail(tmp_path: Path) -> None:
    target = tmp_path / "a.csv"
    target.write_bytes(b"0123456789")
    assert resource_manager.read_file_tail(target, 4) == (b"6789", False)


def test_exact_size_counts_as_from_start(tmp_path: Path) -> None:
    target = tmp_path / "a.csv"
    target.write_bytes(b"0123")
    assert resource_manager.read_file_tail(target, 4) == (b"0123", True)


def test_file_growing_after_the_size_check_still_reads_at_most_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取大小之後又有人寫進來（看到的大小比實際小）：仍只讀上限那麼多，不會整段讀完."""
    target = tmp_path / "a.csv"
    target.write_bytes(b"0123456789")
    real_fstat = os.fstat

    def stale_fstat(fd: int) -> os.stat_result:
        actual = real_fstat(fd)
        fields = list(actual)
        fields[6] = 6  # st_size：讀到的大小停在 6，之後才長到 10
        return os.stat_result(fields)

    monkeypatch.setattr(rm_module.os, "fstat", stale_fstat)
    data, from_start = resource_manager.read_file_tail(target, 4)
    assert data == b"2345"
    assert from_start is False
