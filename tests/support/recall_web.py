"""自動想起走真的管線（ADR-0385）：存這一句 → 真的聊天端點 → 整條管線 → 真的 Claude 轉接 → 假的模型.

``Web`` 像網頁那樣說話：先存自己這一則，再只送這一則（``stored_history``，ADR-0386），或像還沒重新
整理的舊分頁送整段歷史；``sent`` 是模型每次真的收到的請求。
"""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

import httpx
import pytest_asyncio
from anthropic.types import Message, TextBlock, Usage
from src.main import app
from src.middleware.layers import soul as soul_layer
from src.services import continuity_service, proxy_service
from src.services.authorization_gateway import require_authenticated
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service
from src.utils.history_manager import get_linear_messages_from_tree
from src.utils.tool_records import annotate_history

from tests.helpers.claude_stream import delegate_stream_to_create
from tests.support.recall import DAY, T0, settle
from tests.support.session_scope import EMPTY, HUMAN, A, ui_save

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    import pytest
    from src.models.context import PipelineContext
    from src.models.identity import AgentIdentity

MODEL = "claude-sonnet-4-6"
REPLY = "好，我知道了"
OPENED = "<recalled>"


class _Messages:
    """假的模型：記下收到的請求，回固定的一句；``during`` 在它回答的途中做（那一輪還在跑）."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.during: Callable[[], Awaitable[None]] | None = None

    async def create(self, **kwargs: Any) -> Message:
        self.sent.append(json.loads(json.dumps(kwargs, default=str)))
        if self.during is not None:
            await self.during()
        return Message(
            id="m", type="message", role="assistant", model=MODEL, stop_reason="end_turn",
            content=[TextBlock(type="text", text=REPLY)],
            usage=Usage(input_tokens=1, output_tokens=1),
        )


class _Client:
    api_key = "unused"

    def __init__(self) -> None:
        self.messages = _Messages()

    def with_options(self, **_options: Any) -> _Client:
        return self


def words(message: dict[str, Any]) -> str:
    """一則送給模型的訊息裡的文字."""
    content = message["content"]
    return content if isinstance(content, str) else "".join(one.get("text", "") for one in content)


def _with_photo(node: dict[str, Any]) -> str:
    """舊分頁送出的一則：附了圖的是一段 JSON 字串（前端 ``buildApiMessage.ts``）."""
    photo = node.get("attachment") or {}
    if photo.get("type") != "image":
        return node["content"]
    return json.dumps(
        [
            {"type": "text", "text": node["content"]},
            {"type": "image_url", "image_url": {"url": photo["url"]}},
        ]
    )


class Web:
    """一個人在網頁上說話."""

    def __init__(self, client: _Client, patch: pytest.MonkeyPatch) -> None:
        self.client, self.patch = client, patch
        self.contexts: list[PipelineContext] = []  # 每一輪走完管線的 ctx
        self.said = 0
        self.heard = ""  # 畫面最近一次收到的整條串流

    @property
    def sent(self) -> list[dict[str, Any]]:
        return self.client.messages.sent

    @property
    def notices(self) -> list[dict[str, Any]]:
        """畫面最近一次收到的「系統當時想起」小提示."""
        return self.shown("recalled")

    def shown(self, kind: str) -> list[dict[str, Any]]:
        """畫面最近一次收到的某一種小提示."""
        lines = [line.removeprefix("data: ") for line in self.heard.splitlines()
                 if line.startswith("data: {")]
        return [one for one in map(json.loads, lines) if one.get("kind") == kind]

    @property
    def last(self) -> str:
        """模型最近一次收到的最後一則."""
        return words(self.sent[-1]["messages"][-1])

    async def tree(self, sid: str, who: AgentIdentity = HUMAN) -> dict[str, Any]:
        """這段對話現在存著的樹."""
        session = (await session_service.read_persistence_snapshot(sid, who)).session
        assert session is not None
        return session["messages"]

    async def open(self, sid: str, soul: AgentIdentity = A) -> str:
        """開一段新的對話（真的端點函式）；回它的編號."""
        saved = await ui_save(sid, HUMAN, messages=EMPTY, agent_id=soul)
        assert saved.persistence.status == "saved"
        return sid

    async def save(self, sid: str, tree: dict[str, Any], who: AgentIdentity = HUMAN) -> None:
        """網頁存檔（真的端點函式）."""
        saved = await ui_save(sid, who, messages=tree)
        assert saved.persistence.status == "saved"
        await settle()

    async def write(self, sid: str, text: str, who: AgentIdentity = HUMAN) -> str:
        """把他這一則存進對話；回編號."""
        self.said += 1
        tree, key = await self.tree(sid, who), f"said-{self.said}"
        above = tree["currentId"]
        tree["messages"][key] = {
            "id": key, "role": "user", "content": text, "parentId": above, "childrenIds": [],
            "timestamp": T0 + 100 * DAY + self.said,
        }
        if above is not None:
            tree["messages"][above].setdefault("childrenIds", []).append(key)
        tree["currentId"] = key
        await self.save(sid, tree, who)
        return key

    async def post(
        self, body: dict[str, Any], *, who: AgentIdentity = HUMAN,
        path: str = "/v1/chat/completions",
    ) -> httpx.Response:
        """打真的聊天端點，等這一輪和背景的重讀都做完."""
        app.dependency_overrides[require_authenticated] = lambda: who
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(path, json=body, timeout=60)
        finally:
            app.dependency_overrides.pop(require_authenticated, None)
        await settle()
        self.heard = response.text
        return response

    async def ask(self, sid: str, text: str, *, who: AgentIdentity = HUMAN, **more: Any) -> str:
        """在一段對話裡說一句；回模型收到的最後一則."""
        return await self.answer(sid, await self.write(sid, text, who), who=who, **more)

    async def answer(
        self, sid: str, key: str, *, who: AgentIdentity = HUMAN, model: str = A.agent_id,
        whole: bool = False, **extra: Any,
    ) -> str:
        """讓靈魂回答已經存好的這一則（要是目前位置）；回模型收到的最後一則.

        ``whole``：像舊分頁一樣自己送整段歷史。
        """
        snapshot = await session_service.read_persistence_snapshot(sid, who)
        assert snapshot.session is not None
        path = get_linear_messages_from_tree(snapshot.session["messages"])
        history = [  # 網頁組的歷史和後端一字不差（``webHistory.golden.json``）
            {"role": one["role"], "content": _with_photo(one) if whole else one["content"]}
            for one in (annotate_history(path) if whole else path[-1:])
        ]
        admission = {
            "mode": "persistent", "revision": snapshot.revision, "user_parent_id": key,
            "assistant_node_id": f"reply-{self.said}", "typed": True,
        } | ({} if whole else {"stored_history": True})
        body = {"model": model, "session_id": sid, "stream": True, "messages": history,
                "ui_persistence": admission} | extra
        before = len(self.sent)
        response = await self.post({k: v for k, v in body.items() if v is not None}, who=who)
        assert response.status_code == 200, response.text
        assert len(self.sent) == before + 1, response.text
        return self.last


@pytest_asyncio.fixture
async def web(conversation_db, recall_on, monkeypatch) -> AsyncIterator[Web]:
    """靈魂 ``ScopeA`` 的人格與主要模型是假的，其餘（端點、管線、存檔、轉接）都是真的."""
    client = _Client()
    delegate_stream_to_create(client)
    made = Web(client, monkeypatch)
    real = proxy_service.pipeline.execute

    async def execute(request: Any, ctx: PipelineContext) -> None:
        made.contexts.append(ctx)
        await real(request, ctx)

    monkeypatch.setattr(proxy_service.pipeline, "execute", execute)
    monkeypatch.setattr(proxy_service, "log_payload", lambda *_: None)
    monkeypatch.setattr(app.state, "context", {"anthropic_client": client}, raising=False)
    monkeypatch.setattr(soul_layer, "get_active_brain", lambda _soul: MODEL)
    monkeypatch.setattr(
        soul_layer.soul_service, "get_soul_data", lambda _soul: ("你是一位圖書館員。", {})
    )
    monkeypatch.setattr(continuity_service, "_last_request_at", OrderedDict())
    stream_buffer_service._streams.clear()  # 別的測試留下的：同一個編號、別人的串流會被拒絕
    yield made
    stream_buffer_service._streams.clear()
