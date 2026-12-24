"""有人在場的網頁那一輪（C4，ADR-0370）的測試小工具.

串流緩衝換成新的一份：每個匯入了 ``stream_buffer_service`` 的產品模組都換，判斷「這一輪結束了沒」、
「卡片能不能長等」和端點看到的是同一份。網頁串流有擁有者、入場資料與 ctx 裡同一個時鐘。全部沙盒。
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.models.session_persistence import IncognitoStreamAdmission, PersistedStreamAdmission
from src.services import stream_buffer_service as buffer_mod
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.stream_buffer_service import StreamBufferService
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID

from tests.support.presence import fresh

if TYPE_CHECKING:
    import pytest
    from src.services.stream_buffer_service import StreamEntry
    from src.utils.away_permit import AwayTurn
    from src.utils.presence import TurnPresence

OWNER = AgentIdentity.for_role(agent_id="web-owner", role="normal", is_human=True)


def install_buffer(
    monkeypatch: pytest.MonkeyPatch, queue: InMemoryInterjectionQueue | None = None
) -> StreamBufferService:
    """換一份新的串流緩衝進所有用它的 ``src`` 模組（先記下原本那一份再比對）。"""
    original = buffer_mod.stream_buffer_service
    svc = StreamBufferService(interjections=queue or InMemoryInterjectionQueue())
    for module in list(sys.modules.values()):
        name = getattr(module, "__name__", None) or ""
        if name.startswith("src.") and getattr(module, "stream_buffer_service", None) is original:
            monkeypatch.setattr(module, "stream_buffer_service", svc)
    return svc


async def web_turn(
    buffer: StreamBufferService,
    *,
    session_id: str = "s-hook",
    owner: AgentIdentity = OWNER,
    clock: TurnPresence | None = None,
    persistent: bool = False,
    away: AwayTurn | None = None,
) -> tuple[StreamEntry, TurnPresence, dict[str, Any]]:
    """開一條網頁串流；回傳（串流、時鐘、要併進 ctx 的欄位）。``persistent``：會存檔的那種。
    ``away``：這一輪能不能用離開許可的事實（ADR-0374）。"""
    turn_clock = clock if clock is not None else fresh()
    admission = (
        PersistedStreamAdmission(
            mode="persistent", revision="r", user_parent_id="u", assistant_node_id="a"
        )
        if persistent
        else IncognitoStreamAdmission(mode="incognito", user_parent_id="u", assistant_node_id="a")
    )
    entry = await buffer.create(
        session_id, identity=owner, admission=admission, presence=turn_clock, away=away
    )
    extra = {
        "session_id": session_id,
        "resumable_stream": True,
        TURN_PRESENCE: turn_clock,
        TURN_STREAM_ID: entry.stream_id,
        "human_principal_id": owner.agent_id,
    }
    if persistent:  # 和 ``_authorize_ui_persistence`` 的持久分支寫的一樣
        extra |= {"incognito": False, "ui_persistent_turn": True}
    return entry, turn_clock, extra
