"""離開許可的測試設施（ADR-0374）：對話、專用空間的專案、開關與名單、可以往前撥的時鐘.

全部離線：SQLite 與資料夾只在 ``tmp_path``，使用者清單是記憶體裡的假人。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest_asyncio
from src.models import away_permit as permit_models
from src.models.away_permit import AwayPermitOpenRequest
from src.services import away_permits as service_module
from src.services import live_account
from src.services.auto_reviewer import BreakerScope
from src.services.autonomy import AutonomyConfigHealth, autonomy_service
from src.services.away_permits import AwayPermitService
from src.services.isolation import profiles
from src.utils import async_db, away_permits_db
from src.utils.away_permit import AwayTurn, PermitUnknownError

from tests.support.session_scope import HUMAN, A, seed

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from src.models.away_permit import AwayPermitView, EndReason
    from src.models.user import User
    from src.utils.away_permit import PermitRules
    from src.utils.away_permits_db import PermitRecord

OWNER = HUMAN.agent_id
CHAT = "chat"
PROJECT = "game"
OTHER_PROJECT = "other-game"
GOAL = "把第三關做完，跑測試"
NOW = 1_800_000_000.0
LISTED: dict[str, Any] = {"enabled": True, "accounts": {OWNER: {"max_total_usd": 20}}}


async def execute(sql: str, *values: object) -> int:
    """直接改一列（測試沙盒的資料庫）；回改到幾列."""
    async with async_db.get_async_db() as db:
        cursor = await db.execute(sql, values)
        await db.commit()
        return cursor.rowcount


async def add_project(project_id: str, root: Path | str, owner: str = OWNER) -> None:
    await execute(
        "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt, scope_token, "
        "scope_root) VALUES (?, ?, ?, ?, 1, ?, ?)",
        *(project_id, project_id, str(root), owner, f"token-{project_id}", str(root)),
    )


async def permit_rows() -> list[dict[str, Any]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT * FROM away_permits ORDER BY session_id")
        return [dict(row) for row in await cursor.fetchall()]


def install_service(monkeypatch: pytest.MonkeyPatch, service: AwayPermitService) -> None:
    """每個匯入了 ``away_permits`` 的產品模組都換成這一份."""
    original = service_module.away_permits
    for module in list(sys.modules.values()):
        name = getattr(module, "__name__", None) or ""
        if name.startswith("src.") and getattr(module, "away_permits", None) is original:
            monkeypatch.setattr(module, "away_permits", service)


@dataclass
class Away:
    """一段可以開許可的對話；``now`` 往前撥就是時間過去."""

    monkeypatch: pytest.MonkeyPatch
    users: list[User]
    spaces: Path
    now: float = NOW
    service: AwayPermitService = field(default_factory=AwayPermitService)

    @property
    def owner(self) -> User:
        return next(user for user in self.users if user.id == OWNER)

    def clock(self) -> float:
        return self.now

    def configure(self, section: object) -> None:
        self.monkeypatch.setattr(autonomy_service, "config", {"away_permit": section})
        self.monkeypatch.setattr(autonomy_service, "_config_health", AutonomyConfigHealth())

    def config_unreadable(self) -> None:
        self.monkeypatch.setattr(autonomy_service, "config", {"away_permit": None})
        self.monkeypatch.setattr(
            autonomy_service, "_config_health", AutonomyConfigHealth(degraded=True, reason="x")
        )

    def restart(self) -> None:
        """行程重開：只剩資料庫."""
        self.service = AwayPermitService()

    async def open(self, session_id: str = CHAT, **changes: Any) -> PermitRecord:
        soul = changes.pop("soul", A)
        turn = changes.pop("turn", AwayTurn("Auto", BreakerScope(), soul.agent_id))
        person = changes.pop("person", HUMAN)
        request = AwayPermitOpenRequest(**{"goal": GOAL, "max_total_usd": 10, **changes})
        return await self.service.open_permit(session_id, person, request, turn)

    async def valid(self, session_id: str = CHAT, owner: str = OWNER) -> PermitRules | None:
        """現在有效的；不確定也回 None."""
        try:
            return await self.service.valid(session_id, owner)
        except PermitUnknownError:
            return None

    async def shown(self, session_id: str = CHAT) -> AwayPermitView | None:
        """主人的畫面看到的那一張."""
        return (await self.service.status(session_id, OWNER, None, replying=False)).permit

    async def ended(self, session_id: str = CHAT) -> tuple[bool, EndReason | None]:
        """（結束了嗎, 原因），直接看資料庫."""
        async with async_db.get_async_db() as db:
            state = await away_permits_db.read_state(db, session_id)
        assert state is not None and state.permit is not None
        return state.permit.ended_at is not None, state.permit.ended_reason


@pytest_asyncio.fixture
async def away(scope_db: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Away:
    """主人勾選過、開關開著、對話是 Auto、專案在專用空間."""
    spaces = tmp_path / "spaces"
    for name in (PROJECT, OTHER_PROJECT):
        (spaces / name).mkdir(parents=True)
    monkeypatch.setattr(profiles.settings, "TOUKA_PROJECTS_DIR", str(spaces))
    monkeypatch.setattr(live_account, "restore_running", lambda: False)
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-mark")
    made = Away(monkeypatch, scope_db.users, spaces)
    monkeypatch.setattr(service_module, "get_current_epoch", made.clock)
    monkeypatch.setattr(permit_models, "get_current_epoch", made.clock)  # 剩餘秒數
    monkeypatch.setattr(away_permits_db, "get_current_epoch_ms", lambda: int(made.now * 1000))
    made.configure(LISTED)
    await add_project(PROJECT, spaces / PROJECT)
    await add_project(OTHER_PROJECT, spaces / OTHER_PROJECT)
    await seed(CHAT, A, project_id=PROJECT, auth_level="Auto")
    return made
