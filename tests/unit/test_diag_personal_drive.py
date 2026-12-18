"""記憶診斷的「個人空間大小」用區內走訪加總，不進入連結（ADR-0293）；只看自己的資料。

連結另一端的大檔不算進去；個人空間根本身是連結時回 None（顯示不可用）。data 根換到
``zone_data_root``（``tmp_path``），不碰 ``data/``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from memory_server.services.manager import MemoryManager
from memory_server.tools import diag
from memory_server.tools.diag import personal_drive_bytes
from src.models.identity import AgentIdentity

from tests.support.links import LINK_FOLLOWED, make_dir_link
from tests.support.zone_records import expect_zone_refusal

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

MODEL = AgentIdentity(agent_id="M1")


def _outside(tmp_path: Path) -> Path:
    fake = tmp_path.resolve() / "fake_config"
    fake.mkdir()
    (fake / "big.bin").write_bytes(b"x" * 1000)
    return fake


def test_the_size_counts_only_files_inside_the_drive(zone_data_root: Path, tmp_path: Path) -> None:
    drive = zone_data_root / "custom" / "M1" / "drive"
    (drive / "sub").mkdir(parents=True)
    (drive / "a.txt").write_bytes(b"abc")
    (drive / "sub" / "b.txt").write_bytes(b"12345")
    make_dir_link(drive / "linked", _outside(tmp_path))

    assert personal_drive_bytes(MODEL, MemoryManager()) == 8, LINK_FOLLOWED


def test_a_linked_drive_root_has_no_size(zone_data_root: Path, tmp_path: Path) -> None:
    (zone_data_root / "custom" / "M1").mkdir(parents=True)
    make_dir_link(zone_data_root / "custom" / "M1" / "drive", _outside(tmp_path))

    with expect_zone_refusal("ZoneLinkRefusedError"):
        assert personal_drive_bytes(MODEL, MemoryManager()) is None, LINK_FOLLOWED


def test_a_missing_drive_is_empty(zone_data_root: Path) -> None:
    assert personal_drive_bytes(MODEL, MemoryManager()) == 0


async def test_the_report_is_about_the_caller_not_a_similar_name(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """以前先把名字換成登記表裡相近的名字：看到的是別的靈魂的資料大小與搜尋紀錄."""
    for name, size in (("mate", 3), ("ToukaSoulmate", 1)):
        folder = zone_data_root / "legacy" / name
        folder.mkdir(parents=True)
        (folder / "legacy_history.db").write_bytes(b"x" * size * 1024 * 1024)
    stats = zone_data_root / "stats"
    stats.mkdir()
    (stats / "mate_search_history.jsonl").write_text('{"query": "private"}\n', encoding="utf-8")
    manager = MemoryManager()
    monkeypatch.setattr(manager, "get_vector_store", MagicMock())
    monkeypatch.setattr(manager, "get_factual_store", MagicMock())

    reply = await diag.memory_diagnostics(AgentIdentity(agent_id="ToukaSoulmate"), manager)

    assert "[ ToukaSoulmate ]" in reply
    assert "Legacy Vault Size: 1.00 MB" in reply
    assert "private" not in reply
