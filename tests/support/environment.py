"""記設定變動的測試設施（ADR-0397）：真的通道、真的配對檔與名單檔、真的資料庫，時間自己撥.

全部離線：檔案與 SQLite 都在 ``tmp_path``；小幫手只有它送來的內容，不啟動任何程式。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from src.models.local_bridge import LocalLeaseReport, LocalNetworkReport
from src.routers import local_bridge as router_module
from src.services import (
    agent_leftovers,
    local_folder_access,
    local_folder_recheck,
    local_folder_settings,
    local_workspaces,
)
from src.services import environment_record as record_module
from src.services import local_bridge as bridge_module
from src.services.local_bridge import LocalBridge
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.local_folder_souls import LocalFolderSoulsStore, folder_key
from src.utils import environment_changes_db
from src.utils.async_db import get_async_db

from tests.support.local_turn import LEASE, PERSON, folder_report, lease_seen, place_of, run_report

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    import pytest
    from src.services.environment_record import EnvironmentRecord

START_MS: Final = 1_900_000_000_000
OLD, NEW = "0.18.0", "0.19.0"
SOUL_NAME: Final = "Tidy"


@dataclass
class Clock:
    """牆上的時間與單調的時間一起走；``wall`` 可以另外撥."""

    seconds: float = 1_000.0
    wall: int = START_MS

    def go(self, seconds: float) -> None:
        self.seconds += seconds
        self.wall += int(seconds * 1000)


@dataclass
class Computer:
    """一台配對好的電腦，和記它變動的那一份."""

    bridge: LocalBridge
    store: LocalPairingStore
    souls: LocalFolderSoulsStore
    clock: Clock
    owned: dict[str, list[str]]  # 帳號 → 它的靈魂
    record: EnvironmentRecord = field(default_factory=record_module.get_environment_record)
    revision: int = 0

    async def poll(
        self,
        *,
        lease: str | None = None,
        version: str = NEW,
        refused: bool = False,
        left: int = 3600,
    ) -> None:
        """小幫手來輪詢一次，接著比一次."""
        told = LocalLeaseReport(id=lease, remaining_seconds=left) if lease else None
        carried = {"refused_lease": told} if refused else {"lease": told}
        generation = self.store.generation()
        await self.bridge.poll(generation, version, hold=0, **carried)
        await self.look()

    async def folders(self, *names: str, may: str = "run", **changes: Any) -> None:
        """小幫手回報開放名單；``may`` 是這幾個都能做到哪裡，``online`` 是能上網的（沒寫不回報）."""
        online = changes.pop("online", None)
        usable = changes.pop("usable", True)
        self.revision += 1
        report = folder_report(*names, executable=may == "run", usable=usable)
        folders = [one.model_copy(update={"writable": may != "read"}) for one in report.folders]
        if online is not None:
            self.network(*names, online=online)
        told = {"revision": self.revision, "folders": folders} | changes
        self.bridge.accept_report(self.store.generation(), report.model_copy(update=told))
        await self.look()

    def network(self, *names: str, online: tuple[str, ...]) -> None:
        report = LocalNetworkReport(
            protocol=5, instance="I" * 22, revision=self.revision, workspace=None,
            folders=[{"path": place_of(one), "network": one in online} for one in names],
        )  # fmt: skip
        self.bridge.accept_network(self.store.generation(), report)

    async def lease(self, state: str, **changes: Any) -> None:
        """小幫手回報租約."""
        self.revision += 1
        report = run_report(revision=self.revision, lease=lease_seen(state, **changes))
        self.bridge.accept_run_report(self.store.generation(), report)
        await self.look()

    async def give(self, *names: str, soul: str = SOUL_NAME) -> None:
        for name in names:
            await self.souls.add(PERSON, folder_key(place_of(name)), name, [soul])
        await self.look()

    async def look(self) -> None:
        await self.record._look()

    def restart_touka(self) -> None:
        """Touka 重開：記憶體裡的都沒有了，檔案與資料庫還在."""
        self.bridge = LocalBridge(clock=lambda: self.clock.seconds)
        record_module.get_environment_record.cache_clear()
        self.record = record_module.get_environment_record()


def ended(reason: str, lease: str = LEASE) -> dict[str, Any]:
    """小幫手說剛結束的那個租約是怎麼結束的."""
    return {"last_end": {"id": lease, "reason": reason}}


async def changes(*kinds: str) -> list[dict[str, Any]]:
    """記下的每一筆，照號碼排；寫了種類就只看那幾種."""
    async with get_async_db() as db:
        rows = await db.execute_fetchall("SELECT * FROM environment_changes ORDER BY seq")
    return [
        dict(row) | {"told": json.loads(row["told"]) if row["told"] else None}
        for row in rows
        if not kinds or row["kind"] in kinds
    ]


async def said(*kinds: str) -> list[tuple[str, str, str, str]]:
    """（種類、以前、變成、誰）."""
    return [(row["kind"], row["before"], row["value"], row["by"]) for row in await changes(*kinds)]


@contextlib.asynccontextmanager
async def about_to_write(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Any, Any]]:
    """比完了、還沒開始寫就停住；交出「比完了」和「可以寫了」."""
    compared, go_on, real = asyncio.Event(), asyncio.Event(), record_module.guarded_db

    @contextlib.asynccontextmanager
    async def slow() -> AsyncIterator[Any]:
        compared.set()
        await go_on.wait()
        async with real() as db:
            yield db

    with monkeypatch.context() as slowly:
        slowly.setattr(record_module, "guarded_db", slow)
        async with asyncio.timeout(20):  # 一直沒有要寫的時候要失敗，不要停在那裡
            yield compared, go_on


async def computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Computer:
    """配對好、還沒有任何回報的一台."""
    clock = Clock()
    made = Computer(
        LocalBridge(clock=lambda: clock.seconds),
        LocalPairingStore(path=tmp_path / "pairing.json"),
        LocalFolderSoulsStore(path=tmp_path / "folder_souls.json"),
        clock,
        {PERSON: [SOUL_NAME, "Soul"], "other": []},
    )
    await made.store.create(PERSON)
    accounts = SimpleNamespace(
        get_all_users=lambda: [
            SimpleNamespace(id=who, owned_agents=souls) for who, souls in made.owned.items()
        ]
    )
    monkeypatch.setattr(record_module, "AuthService", lambda: accounts)
    wiring = {
        "get_local_bridge": lambda: made.bridge,
        "get_local_pairing_store": lambda: made.store,
        "get_local_folder_souls": lambda: made.souls,
    }
    for module in (
        record_module, router_module, local_folder_settings, local_folder_access,
        local_folder_recheck, local_workspaces, agent_leftovers,
    ):  # fmt: skip
        for name, value in wiring.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(record_module, "get_monotonic_ms", lambda: clock.seconds * 1000)
    for module in (record_module, bridge_module, environment_changes_db):
        monkeypatch.setattr(module, "get_current_epoch_ms", lambda: clock.wall)
    return made
