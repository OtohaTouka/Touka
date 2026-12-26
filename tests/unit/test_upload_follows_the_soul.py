"""上傳的檔存進這段對話綁的靈魂的空間：它照提示的路徑讀得到，同名的不會蓋掉前一個。

檔案經真的 ``/v1/chat/upload`` 存，回答的身分走真的聊天端點與 ``MonitorLayer``，再用那個身分的
``read``（scope ``personal``）照提示的路徑讀。資料庫與 data 根都在 ``tmp_path``；沒有模型呼叫。

甲是 ``scope-human``（有靈魂 ``ScopeA``、``ScopeB``）。
乙是 ``other-human``（有 ``ScopeC``、``ScopeA``）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.middleware.layers.monitor import MonitorLayer
from src.models.identity import AgentIdentity
from src.routers import proxy as proxy_router
from src.services import upload_service
from src.services.authorization_gateway import require_authenticated
from src.services.resource_manager import resource_manager
from src.tools import file_verbs
from src.utils import async_db

from tests.support.session_scope import DEBUG, HUMAN, A, B, C, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

    from src.models.context import PipelineContext

GUEST = AgentIdentity.for_role(
    "other-human", "normal", is_human=True, owned_agents=[C.agent_id, A.agent_id]
)
ADMIN = AgentIdentity.for_role("scope-admin", "admin", is_human=True)
FORMER = AgentIdentity.for_role(  # 甲，已經不是 ScopeB 的擁有者；對話還是他的
    HUMAN.agent_id, "normal", is_human=True, owned_agents=[A.agent_id]
)
ADMIN_AS_A = AgentIdentity(agent_id=A.agent_id, human_role="admin")  # 管理員用 X-Agent-ID 代打
CHAT = "chat-of-a"  # 甲和 ScopeA 的對話
PRIVATE = "chat-of-b"  # 甲和 ScopeB 的對話：乙沒有 ScopeB
WORDS = "the number on page three is 47"
DENIED = (403, ErrorCode.AUTH_PERMISSION_DENIED.value)


class Web:
    """網頁做的兩件事：上傳一個檔、送出一輪（回那一輪的 ctx，身分已經換好）."""

    def __init__(self, data: Path) -> None:
        self.data = data
        self.turns: list[PipelineContext] = []

    async def pipeline(self, request: Any, ctx: PipelineContext, **_kwargs: Any) -> dict[str, bool]:
        await MonitorLayer().process(request, ctx)
        self.turns.append(ctx)
        return {"ok": True}

    async def _post(self, who: AgentIdentity, path: str, **kwargs: Any) -> httpx.Response:
        app.dependency_overrides[require_authenticated] = lambda: who
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.post(path, **kwargs)
        finally:
            app.dependency_overrides.pop(require_authenticated, None)

    async def upload(
        self, who: AgentIdentity, text: str = WORDS, name: str = "report.md", **data: str
    ) -> httpx.Response:
        files = {"file": (name, text.encode(), "text/markdown")}
        return await self._post(who, "/v1/chat/upload", files=files, data=data)

    async def turn(self, who: AgentIdentity, model: str, session_id: str) -> PipelineContext:
        message = {"role": "user", "content": "read it"}
        body = {"model": model, "messages": [message], "session_id": session_id, "max_tokens": 64}
        response = await self._post(who, "/v1/messages", json=body)
        assert response.status_code == 200, response.text
        return self.turns[-1]

    def kept(self) -> list[str]:
        """整個 data 根裡存下的上傳檔（相對路徑）."""
        found = self.data.rglob("uploads/*/*")
        return sorted(path.relative_to(self.data).as_posix() for path in found)


async def read_as(ctx: PipelineContext, relpath: str) -> str:
    """這一輪的身分照提示的路徑讀."""
    identity = ctx["identity"]
    return str(
        await file_verbs.verb_read(
            "personal", relpath, identity=identity, agent_id=identity.agent_id, _ctx=ctx
        )
    )


def _code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


@pytest_asyncio.fixture
async def web(scope_db, zone_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> Web:
    scope_db.users[1].owned_agents = list(GUEST.owned_agents)
    for soul in (A, B, C):
        folder = zone_data_root / "soul" / soul.agent_id
        folder.mkdir(parents=True)
        (folder / "config.json").write_text('{"is_toukasoul": true}', encoding="utf-8")
    made = Web(zone_data_root)
    monkeypatch.setattr(app.state, "context", {}, raising=False)
    monkeypatch.setattr(proxy_router, "process_proxy_request", made.pipeline)
    await seed(CHAT, A)
    await seed(PRIVATE, B)
    return made


# ── 存到哪裡 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who", [HUMAN, GUEST, ADMIN, A], ids=["own", "co-owner", "admin", "soul"])
async def test_the_soul_reads_what_was_uploaded(web, who):
    saved = await web.upload(who, session_id=CHAT)
    assert saved.status_code == 200, saved.text
    ctx = await web.turn(who, A.agent_id, CHAT)
    assert ctx["identity"].agent_id == A.agent_id
    assert WORDS in await read_as(ctx, saved.json()["relpath"])


async def test_the_conversation_decides_not_the_request(web):
    """請求裡另外指了別的靈魂：不看，照對話."""
    assert (await web.upload(HUMAN, session_id=CHAT, model=B.agent_id)).status_code == 200
    assert web.kept() == ["personal_drive/ScopeA/outputs/uploads/chat-of-a/report.md"]


@pytest.mark.parametrize("who", [GUEST, A], ids=["co-owner", "soul"])
async def test_the_old_spelling_of_a_soul_is_the_same_soul(web, who):
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = 'ToukaSoulScopeA'")
        await db.commit()
    assert (await web.upload(who, session_id=CHAT)).status_code == 200
    assert web.kept() == ["personal_drive/ScopeA/outputs/uploads/chat-of-a/report.md"]


async def test_a_conversation_the_server_does_not_have_reaches_no_soul(web):
    """無痕後端沒有存：就算請求指了靈魂，檔案也不進它的空間，之後它看不到（ADR-0086）."""
    saved = await web.upload(HUMAN, session_id="incognito", model=B.agent_id)
    assert saved.status_code == 200, saved.text
    assert web.kept() == ["custom/scope-human/drive/outputs/uploads/incognito/report.md"]


@pytest.mark.parametrize("model", ["some-model", "ToukaGroup", ""])
async def test_without_a_soul_it_stays_with_the_person(web, model):
    """一般模型、群聊、沒綁的照舊存登入者的空間；一般模型那一輪讀得到."""
    await seed("plain", AgentIdentity(agent_id=model))
    saved = await web.upload(HUMAN, session_id="plain")
    assert web.kept() == ["custom/scope-human/drive/outputs/uploads/plain/report.md"]
    if model == "some-model":
        ctx = await web.turn(HUMAN, model, "plain")
        assert ctx["identity"].agent_id == HUMAN.agent_id
        assert WORDS in await read_as(ctx, saved.json()["relpath"])


async def test_someone_who_is_not_a_person_does_not_change_places(web):
    """只有人類開口時才換成靈魂的身分：管理員代打、首裝的除錯身分那一輪用自己的空間."""
    for who, model in ((ADMIN_AS_A, B.agent_id), (DEBUG, A.agent_id)):
        saved = await web.upload(who, session_id=PRIVATE if who is ADMIN_AS_A else CHAT)
        assert saved.status_code == 200, saved.text
        ctx = await web.turn(who, model, PRIVATE if who is ADMIN_AS_A else CHAT)
        assert ctx["identity"].agent_id == who.agent_id
        assert WORDS in await read_as(ctx, saved.json()["relpath"])


# ── 不能用的對話與靈魂 ───────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("who", "session_id"),
    [(GUEST, PRIVATE), (A, PRIVATE), (GUEST, "plain"), (FORMER, PRIVATE)],
    ids=["chat", "soul-in-chat", "plain", "lost-the-soul"],
)
async def test_what_one_cannot_use_is_refused(web, who, session_id):
    await seed("plain", AgentIdentity(agent_id="some-model"))  # 甲的一般模型對話
    assert _code(await web.upload(who, session_id=session_id)) == DENIED
    assert web.kept() == []


async def test_an_unreadable_conversation_is_not_let_through(web, monkeypatch):
    broken = AsyncMock(side_effect=async_db.SessionPersistenceError)
    monkeypatch.setattr(async_db.session_service, "session_binding", broken)
    response = await web.upload(HUMAN, session_id=CHAT)
    assert response.json()["detail"]["code"] == ErrorCode.SESSION_SAVE_FAILED.value
    assert web.kept() == []


# ── 同名 ─────────────────────────────────────────────────────────────────────
async def test_the_same_name_keeps_every_file(web):
    ctx = await web.turn(HUMAN, A.agent_id, CHAT)
    for number, name in enumerate(["report.md", "report-2.md", "report-3.md"]):
        saved = (await web.upload(HUMAN, f"text {number}", session_id=CHAT)).json()
        folder = "outputs/uploads/chat-of-a"
        assert (saved["filename"], saved["relpath"]) == (name, f"{folder}/{name}")
    for number, name in enumerate(["report.md", "report-2.md", "report-3.md"]):
        assert f"text {number}" in await read_as(ctx, f"{folder}/{name}")


async def test_uploads_at_the_same_moment_do_not_share_a_name(zone_data_root):
    """真的同時存（不同執行緒）：每個檔都在，內容是自己的."""
    texts = [f"file {number}".encode() for number in range(8)]
    saved = await asyncio.gather(
        *(asyncio.to_thread(upload_service.save_upload, A, CHAT, "a.md", text) for text in texts)
    )
    base = resource_manager.uploads_dir(A)
    kept = [
        resource_manager.zone_read_binary(base.child(CHAT, str(one["filename"]))) for one in saved
    ]
    assert kept == texts


async def test_the_numbers_run_out(zone_data_root, monkeypatch):
    monkeypatch.setattr(upload_service, "MAX_SAME_NAME", 2)
    names = [upload_service.save_upload(A, CHAT, "a.md", b"x")["filename"] for _ in range(2)]
    assert names == ["a.md", "a-2.md"]
    with pytest.raises(ToukaException) as refused:
        upload_service.save_upload(A, CHAT, "a.md", b"x")
    assert refused.value.code is ErrorCode.UPLOAD_FAILED


# ── 放滿了 ───────────────────────────────────────────────────────────────────
async def test_the_soul_makes_room_by_deleting_an_upload(web, monkeypatch):
    """放滿了就請靈魂刪掉不要的上傳檔：``error.upload.too_large`` 這樣教，所以要真的有用."""
    monkeypatch.setattr(upload_service, "UPLOAD_AGENT_QUOTA_BYTES", 15)
    old = (await web.upload(HUMAN, "ten bytes.", name="old.md", session_id=CHAT)).json()
    full = (413, ErrorCode.UPLOAD_TOO_LARGE.value)
    assert _code(await web.upload(HUMAN, "ten bytes.", name="new.md", session_id=CHAT)) == full

    ctx = await web.turn(HUMAN, A.agent_id, CHAT)
    who = {"identity": ctx["identity"], "agent_id": ctx["identity"].agent_id, "_ctx": ctx}
    await file_verbs.verb_delete("personal", old["relpath"], **who)

    saved = await web.upload(HUMAN, "ten bytes.", name="new.md", session_id=CHAT)
    assert saved.status_code == 200, saved.text
    assert web.kept() == ["personal_drive/ScopeA/outputs/uploads/chat-of-a/new.md"]
