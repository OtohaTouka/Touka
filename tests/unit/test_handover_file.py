"""ADR-0340 第 2 題甲：換靈魂存對話時不再寫 ``.touka_handover.md``，已經有的不刪。

交班檔寫在專案根，內容有所有靈魂的名字與最近 10 筆專案紀錄；專案是 git repo 時終端的
``git add -A`` 會把它一起 commit。現在換靈魂不寫，舊檔照原樣留著（不改使用者資料）。
"""

from __future__ import annotations

import asyncio
import importlib.util
from typing import TYPE_CHECKING

import pytest
from src.utils import async_db

from tests.support.session_scope import HUMAN, A, B, seed, ui_save
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("scope_db")]

_HANDOVER = ".touka_handover.md"
_PROJECT = "proj-handover"


async def _project(root: Path) -> None:
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, ?)",
            (_PROJECT, "game", str(root), HUMAN.agent_id, 1),
        )
        await db.commit()


async def _save_switching_soul() -> None:
    """存對話把靈魂從 A 換成 B，並等存檔順手排的背景工作跑完。"""
    before = asyncio.all_tasks()
    result = await ui_save(agent_id=B)
    assert result.persistence.status == "saved"
    started = asyncio.all_tasks() - before - {asyncio.current_task()}
    if started:
        await asyncio.wait(started, timeout=5)


async def test_switching_soul_does_not_write_handover_file(tmp_path: Path):
    root = tmp_path / "game"
    root.mkdir()
    await _project(root)
    await seed(project_id=_PROJECT, identity=A)
    await _save_switching_soul()
    assert not (root / _HANDOVER).exists()
    assert sorted(p.name for p in root.iterdir()) == []


async def test_existing_handover_file_is_left_alone(tmp_path: Path):
    root = tmp_path / "game"
    root.mkdir()
    old = root / _HANDOVER
    old.write_text("# old handover\n", encoding="utf-8")
    await _project(root)
    await seed(project_id=_PROJECT, identity=A)
    await _save_switching_soul()
    assert old.read_text(encoding="utf-8") == "# old handover\n"


async def test_handover_service_is_gone():
    """寫交班檔的服務整個拿掉，不留沒有人呼叫的程式（禁令 46）。"""
    assert importlib.util.find_spec("src.services.handover_service") is None
