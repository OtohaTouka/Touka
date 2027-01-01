"""靈魂記下的事放在它眼前（ADR-0402）的測試共用：走真的管線的每一種說話方式，看模型真的收到什麼."""

from __future__ import annotations

import contextlib
import json
import re
from typing import TYPE_CHECKING, Any, Final, NamedTuple

import pytest
from memory_server.services import front
from memory_server.services.front import InView
from memory_server.services.notes import is_hidden
from src.main import app
from src.models.context import PipelineContext
from src.models.sns import SNSIncomingEvent
from src.routers import heartbeat
from src.services import notes_in_view, sliding_window_config
from src.services.dispatchers import group
from src.services.sns_gateway import SNSGatewayService
from src.utils.async_db import session_service

from tests.support.recall import source
from tests.support.recall_web import MODEL
from tests.support.session_scope import HUMAN, A

if TYPE_CHECKING:
    from collections.abc import Iterator

    from memory_server.factual import FactualStore
    from memory_server.services.notes import Note

    from tests.support.recall_web import Web

DINNER: Final = "晚餐吃什麼"
ALLERGY: Final = "他對蝦子過敏，吃了嘴唇會腫"
_BLOCK: Final = re.compile("<own_notes>\n(.*?)\n</own_notes>", re.DOTALL)


class Line(NamedTuple):
    """眼前的一條：最新那段的編號與字、在哪段對話說的、是不是最上面那兩段的."""

    key: str
    text: str
    talk: str | None = "old"
    top: bool = False
    replaced: tuple[str, ...] = ()  # 同一條裡不算了的
    earlier: tuple[str, ...] = ()  # 同一條裡更早、還算數的


def in_view(*lines: Line, manner: str = "") -> InView:
    """照記憶那邊說好的樣子組一份."""
    parts = {
        key: (key not in one.replaced, one.talk)
        for one in lines for key in (*one.replaced, *one.earlier, one.key)
    }
    return InView(
        manner=f"# USER.md：關於這位主人\n{manner}",
        rest="".join(f"- {one.text}\n" for one in lines),
        shown=frozenset(key for key, (counts, _) in parts.items() if counts),
        top=frozenset(one.key for one in lines if one.top),
        parts=parts,
    )


def _listing(notes: list[Note], *, shared: bool, now_ms: int, room: int) -> InView:
    """真的排版還沒接上時用的：一件一行，收起來的只寫件數."""
    del shared, now_ms, room
    lines, away = [], 0
    for note in notes:
        if not note.current:
            away += 1
            continue
        *_, new = note.current
        lines.append(Line(
            new["id"], new["content"], (new["sources"] or [{}])[-1].get("session_id"),
            any(one["lasting"] in ("manner", "always") for one in note.current),
            tuple(one["id"] for one in note.parts if one["archived"] and not is_hidden(one)),
            tuple(one["id"] for one in note.current[:-1]),
        ))
    return in_view(*lines, manner=f"另外收起來 {away} 件\n" if away else "")


@pytest.fixture
def notes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """打開，從一份都沒有留開始."""
    monkeypatch.setattr(sliding_window_config, "NOTES_IN_VIEW_BY_DEFAULT", True)
    monkeypatch.setattr(front, "compose", _listing)
    notes_in_view._copies.clear()


def note(
    store: FactualStore, text: str, *, talk: str = "old", by: str | None = HUMAN.agent_id,
    **more: Any,
) -> str:
    """靈魂記下的一件；回那一段的編號."""
    saved = store.save_fact(
        A, text, origin="he_said", told_by=by, source=source(talk, said=text), **more
    )
    return saved["id"]


class _Channel:
    agent_id, retired = A.agent_id, False

    async def send_message(self, *_: Any) -> bool:
        return True

    async def show_typing(self, *_: Any) -> None:
        return None


async def page(web: Web, sid: str = "talk") -> None:
    """網頁."""
    await web.ask(sid, DINNER)


async def vscode(web: Web) -> None:
    """VS Code：挑了一段舊對話，只送這一句."""
    await web.post({
        "model": A.agent_id, "session_id": "talk", "max_tokens": 64,
        "messages": [{"role": "user", "content": DINNER}],
    }, path="/v1/messages")


async def api(web: Web) -> None:
    """``/v1``：沒有對話編號."""
    await web.post({
        "model": A.agent_id, "stream": True, "messages": [{"role": "user", "content": DINNER}],
    })


async def group_chat(web: Web) -> None:
    """群聊."""
    web.patch.setattr(group, "parse_group_roster", lambda *_: [{"name": "A", "id": A.agent_id}])
    web.patch.setattr(group, "get_active_brain", lambda _soul: MODEL)
    await web.ask("talk", f"@A {DINNER}", model="ToukaGroup")


async def incognito(web: Web) -> None:
    """無痕."""
    admission = {"mode": "incognito", "user_parent_id": "u", "assistant_node_id": "a"}
    await web.post({
        "model": A.agent_id, "session_id": "talk", "stream": True, "incognito": True,
        "messages": [{"role": "user", "content": DINNER}], "ui_persistence": admission,
    })


async def _from_outside(mode: str) -> None:
    gateway = SNSGatewayService()
    gateway.context = dict(app.state.context)
    event = SNSIncomingEvent(
        platform="discord", sender_id="u1", channel_id="c1", content=DINNER, is_verified=True
    )
    await gateway.on_event(_Channel(), event, session_mode=mode)


async def social_home(web: Web) -> None:
    """社群，寫進家裡（對話的主人就是真的主人）."""
    assert await session_service.set_home("talk", A, is_home=True)
    await _from_outside("home")


async def social_channel(web: Web) -> None:
    """社群，自己的頻道（對話沒有主人）."""
    await _from_outside("channel")


async def wakes(web: Web, sid: str = "talk", **more: Any) -> PipelineContext:
    """靈魂自己醒來；回那個脈衝的 ctx."""
    await web.write(sid, DINNER)
    ctx = PipelineContext(**app.state.context)
    ctx.update(more)
    await heartbeat._execute_single_pulse(sid, A, MODEL, ctx, 1, 0.0, "")
    return ctx


def system_of(sent: dict[str, Any]) -> str:
    """模型收到的系統提示."""
    system = sent.get("system") or ""
    return system if isinstance(system, str) else "".join(one["text"] for one in system)


def everything(sent: dict[str, Any]) -> str:
    """模型收到的每一個字."""
    return json.dumps(sent, ensure_ascii=False)


@contextlib.contextmanager
def locked(store: FactualStore) -> Iterator[None]:
    """別的程式正在寫這個靈魂的記憶庫、一直不放手."""
    with store.tracked_connection(
        str(store.db_path), isolation_level=None, commit_on_exit=False
    ) as held:
        held.execute("BEGIN EXCLUSIVE")
        try:
            yield
        finally:
            held.execute("ROLLBACK")


def notes_of(sent: dict[str, Any]) -> str | None:
    """系統提示裡它眼前的筆記；沒有那一段是 None."""
    found = _BLOCK.findall(system_of(sent))
    assert len(found) <= 1
    return found[0] if found else None
