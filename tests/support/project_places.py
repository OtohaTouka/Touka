"""專案的資料夾在哪裡的測試設施（ADR-0378）：自己的資料庫、四個專案、兩段對話.

全部離線：SQLite 與資料夾只在 ``tmp_path``。工作區的位置由各測試檔自己換（共用設施不換 RM 的東西，
ADR-0293 決定 26）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest_asyncio
from src.models.identity import AgentIdentity
from src.models.project_local_folders import ProjectPlaceWish
from src.routers import ui_sessions
from src.services import project_workspaces
from src.utils import async_db, project_rules_db
from src.utils.async_db import get_async_db, init_db_async

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

PERSON = AgentIdentity.for_role(agent_id="placeOwner", role="Base", is_human=True, capabilities=[])
SOUL = AgentIdentity.for_role("PlaceSoul", "Owner", is_human=False, capabilities=[])
MAIN, MORE = "a" * 64, "b" * 64
IN_TOUKA, BLANK, LISTED, BOTH = "p_touka", "p_blank", "p_listed", "p_both"
HOME_BEFORE = "Disk/before/secret-place"  # 原本在 Touka 裡的位置：不能出現在任何說法裡


def folders_json(*items: tuple[str, str]) -> str:
    return json.dumps([{"key": key, "name": name} for key, name in items])


async def choose_folders(project_id: str, folders: str, main: str | None) -> None:
    async with get_async_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO project_local_folders "
            "(project_id, person, folders, main, touka_root, updated_at) VALUES (?, ?, ?, ?, ?, 1)",
            (project_id, PERSON.agent_id, folders, main, HOME_BEFORE),
        )
        await db.commit()


async def bind_chat(session_id: str, project_id: str | None) -> None:
    """一段對話，綁這個專案（``None`` 是沒有專案）."""
    async with get_async_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO user_sessions (id, title, agent_id, project_id, owner_user_id) "
            "VALUES (?, 'chat', ?, ?, ?)",
            (session_id, SOUL.agent_id, project_id, PERSON.agent_id),
        )
        await db.commit()


async def point_at_computer(
    monkeypatch: pytest.MonkeyPatch, project_id: str, who: AgentIdentity, *, key: str = MAIN
) -> None:
    """經存專案的端點把它指到電腦上（W1b-3 才打開的那條路；開著的資料夾是假的）."""
    monkeypatch.setattr(project_workspaces, "CAN_POINT_AT_COMPUTER", True)
    opened = project_workspaces.Opened({key: "Opened"})
    monkeypatch.setattr(project_workspaces, "opened_to", lambda _identity: opened)
    monkeypatch.setattr(ui_sessions, "require_fresh_now", AsyncMock())
    seen = (await ui_sessions.get_project_place(project_id, who)).seen
    place = ProjectPlaceWish(seen=seen, to="computer", folders=[key])
    body = ui_sessions.ProjectModel(id=project_id, name=project_id, root_path="", place=place)
    await ui_sessions.save_project(body, None, who)


def break_one_read(monkeypatch: pytest.MonkeyPatch, which: int) -> list[int]:
    """只有第 ``which`` 次開資料庫失敗（例如剛好有人在存很大的對話），其他都讀得到；回開了幾次."""
    real, opened = async_db.get_async_db, [0]

    def flaky() -> Any:
        opened[0] += 1
        if opened[0] == which:
            raise OSError
        return real()

    for module in (async_db, project_rules_db, ui_sessions):
        monkeypatch.setattr(module, "get_async_db", flaky)
    return opened


def break_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> Any:
        raise OSError

    monkeypatch.setattr(async_db, "get_async_db", unreadable)


@pytest_asyncio.fixture
async def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """四個專案：在 Touka 裡、空的、選過電腦上的資料夾、兩邊都有值."""
    path = tmp_path / "place.db"
    monkeypatch.setattr(async_db, "get_db_path", lambda: path)
    await init_db_async()
    workspace = (tmp_path / "workspace").resolve()
    (workspace / "plain").mkdir(parents=True)
    root = str(workspace / "plain")
    async with get_async_db() as db:
        for project_id, where in ((IN_TOUKA, root), (BLANK, ""), (LISTED, ""), (BOTH, root)):
            await db.execute(
                "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
                "VALUES (?, ?, ?, ?, 1)",
                (project_id, f"Name of {project_id}", where, PERSON.agent_id),
            )
        await db.commit()
    for project_id in (LISTED, BOTH):
        await choose_folders(project_id, folders_json((MAIN, "ComfyUI"), (MORE, "models")), MAIN)
    monkeypatch.setattr(ui_sessions, "_can_access_session", lambda _caller, _agent: False)
    return path
