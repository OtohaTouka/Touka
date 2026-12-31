"""設定的變動真的說給靈魂聽（ADR-0397 第 2 步）：真的聊天端點與存檔、真的記錄，配對的是同一個人.

模型與小幫手是假的。時鐘自己撥：``pc.clock.go(秒)``，記變動、這則什麼時候送出、資料夾那一行都看它。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

import pytest_asyncio
from src.middleware.layers import environment_notice as layer_module
from src.middleware.layers import tool as tool_module
from src.routers import proxy as proxy_module
from src.services import local_execution
from src.services.local_folder_souls import folder_key
from src.services.running_commands import TURN_MARK_KEY
from src.utils import sent_messages_db
from src.utils.async_db import get_async_db

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.environment import computer
from tests.support.local_turn import LEASE, MARK, place_of
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import web as web
from tests.support.recall_web import words
from tests.support.session_scope import HUMAN, A, B
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from tests.support.environment import Computer
    from tests.support.recall_web import Web

SAID: Final = "<environment_changes>"
KEPT: Final = "〔系統當時告知（系統附加，回覆時不要寫這段）："
FIXED: Final = "Touka adds an environment_changes block"
GAMES: Final = folder_key(place_of("Games"))


async def computer_of_his(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Computer:
    """``HUMAN`` 的電腦：可以跑程式、可以上網的「Games」給了靈魂 ``A``，有租約，看過一次了."""
    made = await computer(tmp_path, monkeypatch)
    made.owned.clear()
    made.owned[HUMAN.agent_id] = [A.agent_id, B.agent_id]
    await made.store.create(HUMAN.agent_id)
    for module in (tool_module, local_execution):
        monkeypatch.setattr(module, "get_local_bridge", lambda: made.bridge)
        monkeypatch.setattr(module, "get_local_pairing_store", lambda: made.store)
    for module in (layer_module, sent_messages_db):
        monkeypatch.setattr(module, "get_current_epoch_ms", lambda: made.clock.wall)
    monkeypatch.setattr(local_execution, "paired_account_now", lambda _who: MARK)
    begin = proxy_module.begin_local_turn

    async def signed_in(ctx: Any, *args: Any) -> None:
        ctx[TURN_MARK_KEY] = 0  # 測試換掉了驗登入卡那一步，記號由它留下
        await begin(ctx, *args)

    monkeypatch.setattr(proxy_module, "begin_local_turn", signed_in)
    await made.poll(lease=LEASE)
    await made.folders("Games", online=("Games",))
    await made.souls.add(HUMAN.agent_id, GAMES, "Games", [A.agent_id])
    await made.look()
    async with get_async_db() as db:
        await db.execute("DELETE FROM environment_changes")
        await db.commit()
    return made


@pytest_asyncio.fixture
async def pc(
    web: Web, real_environment_record: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Computer:
    """真的比對、真的寫的一台，和網頁上的人是同一個."""
    return await computer_of_his(tmp_path, monkeypatch)


async def internet(pc: Computer, *, on: bool, after: float = 60) -> None:
    """過了一會兒，這個資料夾能不能上網變了."""
    pc.clock.go(after)
    await pc.poll(lease=LEASE)
    await pc.folders("Games", online=("Games",) if on else ())


def told(text: str) -> list[str]:
    """送給模型的一則裡，尾端那一段的每一項；沒有那一段是空的."""
    assert text.count(SAID) == text.count("</environment_changes>") <= 1
    found = re.search(r"<environment_changes>\n(.*)\n</environment_changes>$", text, re.DOTALL)
    assert (found is None) == (SAID not in text), "the block is not at the very end"
    return [one[2:] for one in found[1].splitlines()[1:]] if found else []


def system_of(sent: dict[str, Any]) -> str:
    system = sent["system"]
    return system if isinstance(system, str) else "".join(one["text"] for one in system)


def history_of(sent: dict[str, Any]) -> list[str]:
    """最後一則以前的每一則寫了什麼."""
    return [words(one) for one in sent["messages"][:-1]]
