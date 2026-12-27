"""專案選的電腦資料夾真的給靈魂用的測試設施（ADR-0378）：一輪對話、自己的資料庫、真的查法.

全部離線：SQLite 只在 ``tmp_path``，小幫手是 ``local_turn`` 的假替身。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any, Final

from src.services import local_folder_access as access_module
from src.services.local_folder_souls import folder_key
from src.utils import async_db, soul_io
from src.utils import local_bridge_gate as gate_module
from src.utils.async_db import get_async_db, init_db_async
from src.utils.local_bridge_gate import Asker

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import FOLDER, PERSON, PLACE, SESSION, local_rig, place_of

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

    import pytest

    from tests.support.local_turn import LocalRig

PROJECT: Final = "p_games"
ASKER: Final = Asker(PERSON, SOUL.agent_id, SESSION)


async def change(sql: str, *values: Any) -> None:
    async with get_async_db() as db:
        await db.execute(sql, values)
        await db.commit()


async def add_project(
    project: str, *names: str, main: str | None = None, at: str | None = None
) -> None:
    """``PERSON`` 的專案，放在電腦上的這幾個開放資料夾；``at`` 是只有一個時它的完整路徑."""
    await change(
        "INSERT OR REPLACE INTO projects (id, name, root_path, owner_user_id, updatedAt) "
        "VALUES (?, ?, '', ?, 1)",
        project, f"Name of {project}", PERSON,
    )  # fmt: skip
    folders = json.dumps([{"key": folder_key(at or place_of(one)), "name": one} for one in names])
    await change(
        "INSERT OR REPLACE INTO project_local_folders "
        "(project_id, person, folders, main, touka_root, updated_at) VALUES (?, ?, ?, ?, '', 1)",
        project, PERSON, folders, folder_key(place_of(main)) if main else None,
    )  # fmt: skip


async def add_chat(session: str, project: str | None, owner: str | None = PERSON) -> None:
    await change(
        "INSERT OR REPLACE INTO user_sessions "
        "(id, title, messages, agent_id, project_id, owner_user_id, updatedAt, last_activity_at) "
        "VALUES (?, 'chat', ?, ?, ?, ?, 1, 1)",
        session, '{"messages": {}, "currentId": null}', SOUL.agent_id, project, owner,
    )  # fmt: skip


@contextlib.asynccontextmanager
async def busy_database() -> AsyncIterator[None]:
    """別的連線正在寫：讀的人馬上得到「忙」."""
    async with get_async_db() as db:
        await db.execute("BEGIN EXCLUSIVE")
        try:
            yield
        finally:
            await db.rollback()


@contextlib.asynccontextmanager
async def busy_when_looked_at(
    monkeypatch: pytest.MonkeyPatch, seconds: float
) -> AsyncIterator[list[str]]:
    """別的連線正在寫，從第一次查專案起再寫這麼久；交出的是查過的每一次（哪段對話）.

    寫的那邊也靠這個事件迴圈才寫得完，和產品一樣：查的人卡住迴圈的話，永遠等不到。
    """
    looks: list[str] = []
    writing, written = asyncio.Event(), asyncio.Event()

    def look(session: str) -> Any:
        if not looks:
            asyncio.get_running_loop().call_later(seconds, written.set)
        looks.append(session)
        return async_db.conversation_project(session)

    async def write() -> None:
        async with busy_database():
            writing.set()
            await written.wait()

    other = asyncio.create_task(write())
    await writing.wait()
    with monkeypatch.context() as patch:
        patch.setattr(access_module, "conversation_project", look)
        try:
            yield looks
        finally:
            written.set()
            await other


@contextlib.contextmanager
def cannot_look(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """只有「這段對話的專案」讀不到；執行器自己要讀的（標題等）照常，不用真的等鎖."""

    def unreadable(_session: str) -> Any:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(access_module, "conversation_project", unreadable)
        yield


def look_it_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """這段對話的專案真的從資料庫查；這個靈魂還在，沒有別的擁有者."""
    monkeypatch.setattr(access_module, "conversation_project", async_db.conversation_project)
    monkeypatch.setattr(access_module, "souls_of_others", lambda _person: frozenset())
    monkeypatch.setattr(soul_io, "list_soul_ids", lambda: [SOUL.agent_id])


@contextlib.asynccontextmanager
async def project_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **ctx: Any) -> Any:
    """``local_rig``，但這個靈魂不在名單上：開放的那個資料夾只有這段對話的專案有選."""
    path = tmp_path / "in_use.db"
    monkeypatch.setattr(async_db, "get_db_path", lambda: path)
    await init_db_async()
    await add_project(PROJECT, FOLDER, main=FOLDER)
    await add_chat(SESSION, PROJECT)
    async with local_rig(tmp_path, monkeypatch, **ctx) as rig:
        rig_: LocalRig = rig
        await rig_.souls.drop(PERSON, folder_key(PLACE), None)
        look_it_up(monkeypatch)
        monkeypatch.setattr(gate_module, "ASK_AGAIN_SECONDS", (0.02, 0.04, 0.08))
        yield rig_
