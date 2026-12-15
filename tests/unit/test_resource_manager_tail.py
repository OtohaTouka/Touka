"""ResourceManager 的 ``file_size`` 與 ``read_file_tail``（ADR-0355）：只讀尾端、有上限."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from pathlib import Path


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
