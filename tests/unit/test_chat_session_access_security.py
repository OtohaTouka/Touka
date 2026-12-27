"""聊天帶的對話編號要是自己能用的；一起用對話，不等於能用別人的專案（ADR-0377 B 段）。

- 兩個聊天端點：編號（本文或兩個標頭）是別人的對話就 403，讀不到是誰的也不放行；有沒有無痕都一樣。
- 兩個人共同擁有一個靈魂時，乙可以在甲的對話裡聊天；這段對話綁的是甲的專案時，乙那一輪的檔案工具、
  終端、git、驗證指令與子代理都碰不到它，工具說得出原因，也不會改在靈魂的個人空間做。
- 專案是誰的每次用都重新核對：這一輪開始之後才綁上、才換主人的也一樣。
- 專案的「給審查員的規則」相反：只會讓審查變嚴，乙那一輪也照樣檢查（禁令 70）。

甲是 ``scope-human``，乙是 ``other-human``，共同擁有靈魂 ``ScopeA``；專案是甲的。一輪的 ctx 走真的
聊天端點與 ``MonitorLayer``（換成靈魂身分）取得，模型那一段換成記錄用的；指令只到交給執行器為止。
資料庫、專案資料夾與 data 根都在 ``tmp_path``；沒有模型呼叫，不碰 data/。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from src.core.exceptions import ErrorCode
from src.main import app
from src.middleware.layers.monitor import MonitorLayer
from src.models.identity import AgentIdentity
from src.routers import proxy as proxy_router
from src.services import approval_flow
from src.services import authorization_gateway as gateway
from src.services.approval_service import approval_service
from src.services.authorization_gateway import require_authenticated
from src.services.isolation import policy, profiles
from src.services.resource_manager import resource_manager
from src.services.review import review_loop
from src.tools import file_verbs, subagent_tools, terminal
from src.tools import mission_tools as mission_module
from src.tools.builtin import git_tool, git_write_tool
from src.tools.mission_tools import mission_tools
from src.utils import async_db
from src.utils.async_db import SessionPersistenceError
from src.utils.local_bridge_gate import LOCAL_TALK_KEY, Whose
from src.utils.project_rules_db import write_reviewer_rules

from tests.helpers.away_turn import _fake_executor
from tests.support.away import execute
from tests.support.hook_wiring import (
    WAIT_S,
    clean_approval_state,
    executor_with,
    use_reviewer,
)
from tests.support.presence import attended
from tests.support.review import REVIEW_ALLOW
from tests.support.session_scope import ADMIN, DEBUG, EMPTY, HUMAN, A, B, C
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

    from src.models.context import PipelineContext

GUEST = AgentIdentity.for_role(
    "other-human", "normal", is_human=True, owned_agents=[C.agent_id, A.agent_id]
)
CHAT = "chat-of-a"  # 甲的對話，綁甲的專案
FREE = "chat-free"  # 甲的對話，沒有專案
PRIVATE = "chat-private"  # 甲和靈魂 B 的對話：乙沒有 B
PROJECT = "game"
LEGACY = "legacy-game"  # 沒有主人的舊專案
NOTE = "only-in-the-project-of-a"
NOT_YOURS = "project_of_another_user"
UNREAD = "project_owner_unread"
PATHS = ["/v1/messages", "/v1/chat/completions"]


async def _seed(session_id: str, soul: AgentIdentity = A, **values: Any) -> None:
    owner = values.pop("owner_user_id", HUMAN.agent_id)
    saved = await async_db.session_service.upsert_session(
        session_id, "a chat", dict(EMPTY), identity=soul, owner_user_id=owner, updatedAt=1000,
        **values,
    )  # fmt: skip
    assert saved


async def _bind(session_id: str, project_id: str | None) -> None:
    sql = "UPDATE user_sessions SET project_id = ? WHERE id = ?"
    assert await execute(sql, project_id, session_id) == 1


class Chat:
    """送一輪聊天；``turns`` 是真的進了 pipeline 的那幾輪（ctx 已經換成靈魂身分）."""

    def __init__(self) -> None:
        self.turns: list[PipelineContext] = []

    async def pipeline(self, request: Any, ctx: PipelineContext, **_kwargs: Any) -> dict[str, bool]:
        await MonitorLayer().process(request, ctx)
        self.turns.append(ctx)
        return {"ok": True}

    async def post(
        self, who: AgentIdentity, session_id: str | None, *, path: str = PATHS[0],
        via: str = "body", model: str = A.agent_id, **extra: Any,
    ) -> httpx.Response:  # fmt: skip
        body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": "hi"}]}
        if path.endswith("/messages"):
            body["max_tokens"] = 64
        headers = {}
        if session_id is not None and via == "body":
            body["session_id"] = session_id
        elif session_id is not None:
            headers[via] = session_id
        app.dependency_overrides[require_authenticated] = lambda: who
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.post(path, json=body | extra, headers=headers)
        finally:
            app.dependency_overrides.pop(require_authenticated, None)

    async def turn(self, who: AgentIdentity, session_id: str, **extra: Any) -> PipelineContext:
        """這個人在這段對話的一輪：聊天要過，回那一輪的 ctx."""
        response = await self.post(who, session_id, **extra)
        assert response.status_code == 200, response.text
        ctx = self.turns[-1]
        assert (ctx["session_id"], ctx["identity"].agent_id) == (session_id, A.agent_id)
        return ctx


@pytest_asyncio.fixture
async def chat(scope_db, monkeypatch, tmp_path) -> Chat:
    """共同擁有的靈魂、甲的三段對話、甲在專用空間的專案、一個沒有主人的舊專案."""
    scope_db.users[1].owned_agents = list(GUEST.owned_agents)
    # 逐字比對擁有的靈魂：舊前綴的寫法要由聊天入口自己正規化
    monkeypatch.setattr(
        resource_manager,
        "is_owner",
        lambda target, caller: caller.is_human and target.agent_id in caller.owned_agents,
    )
    # 專案資料夾在不在工作區裡是另一條規則（ADR-0304），這裡當成都在
    monkeypatch.setattr(resource_manager, "is_within_workspace", AsyncMock(return_value=True))
    spaces = tmp_path / "spaces"
    monkeypatch.setattr(profiles.settings, "TOUKA_PROJECTS_DIR", str(spaces))
    for name, owner in ((PROJECT, HUMAN.agent_id), (LEGACY, None)):
        (spaces / name).mkdir(parents=True)
        (spaces / name / "note.txt").write_text(NOTE, encoding="utf-8")
        await execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, 1)",
            *(name, name, str(spaces / name), owner),
        )
    await _seed(CHAT, project_id=PROJECT)
    await _seed(FREE)
    await _seed(PRIVATE, B)
    made = Chat()
    monkeypatch.setattr(app.state, "context", {}, raising=False)
    monkeypatch.setattr(proxy_router, "process_proxy_request", made.pipeline)
    return made


def _code(response: httpx.Response) -> str | None:
    try:
        return response.json()["detail"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


# ── 對話編號 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("incognito", [False, True])
@pytest.mark.parametrize("via", ["body", "X-Touka-Session-ID", "X-ToukaChat-Session-ID"])
@pytest.mark.parametrize("path", PATHS)
async def test_someone_elses_conversation_is_refused(chat, path, via, incognito):
    extra = {"incognito": True} if incognito else {}
    response = await chat.post(GUEST, PRIVATE, path=path, via=via, **extra)
    assert (response.status_code, _code(response)) == (
        403,
        ErrorCode.AUTH_PERMISSION_DENIED.value,
    )
    assert chat.turns == []


@pytest.mark.parametrize("path", PATHS)
async def test_the_turn_knows_whose_conversation_it_is(chat, path):
    """電腦上的檔案只給自己的對話；不是網頁的持久模式就沒有專案那一種（ADR-0378）."""
    await _seed("nobody", owner_user_id=None)
    turns = [
        (HUMAN, CHAT, "body", Whose.OWN),
        (HUMAN, CHAT, "X-Touka-Session-ID", Whose.OWN),
        (GUEST, CHAT, "body", Whose.OTHER),
        (GUEST, CHAT, "X-ToukaChat-Session-ID", Whose.OTHER),
        (ADMIN, "nobody", "body", Whose.NOBODY),
        (HUMAN, "not saved yet", "body", Whose.UNSAVED),
    ]
    for who, session_id, via, whose in turns:
        response = await chat.post(who, session_id, path=path, via=via)
        assert response.status_code == 200, response.text
        talk = chat.turns[-1][LOCAL_TALK_KEY]
        assert (talk.whose, talk.web) == (whose, False), (who.agent_id, session_id, via)


@pytest.mark.parametrize("path", PATHS)
async def test_an_unreadable_conversation_is_not_let_through(chat, monkeypatch, path):
    monkeypatch.setattr(
        async_db.session_service,
        "session_binding",
        AsyncMock(side_effect=SessionPersistenceError),
    )
    response = await chat.post(HUMAN, FREE, path=path)
    assert _code(response) == ErrorCode.SESSION_SAVE_FAILED.value
    assert chat.turns == []


async def test_a_soul_cannot_use_a_conversation_of_another_soul(chat):
    """甲切成 ScopeA，帶自己和 ScopeB 的對話：身分裡只剩 ScopeA."""
    response = await chat.post(A, PRIVATE)
    assert (response.status_code, _code(response)) == (
        403,
        ErrorCode.AUTH_PERMISSION_DENIED.value,
    )
    assert chat.turns == []


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("who", "session_id"),
    [(HUMAN, CHAT), (GUEST, CHAT), (ADMIN, PRIVATE), (A, FREE), (GUEST, "new-one"), (GUEST, None)],
    ids=["own", "shared-soul", "admin", "the-soul-itself", "new", "none"],
)
async def test_conversations_one_can_use_still_work(chat, path, who, session_id):
    response = await chat.post(who, session_id, path=path)
    assert response.status_code == 200, response.text
    assert len(chat.turns) == 1


@pytest.mark.parametrize("who", [GUEST, A], ids=["co-owner", "the-soul-itself"])
async def test_the_old_spelling_of_a_soul_is_the_same_soul(chat, who):
    """舊對話綁的是 ``ToukaSoul<靈魂>``：正規化之後再比，不能把主人擋在外面."""
    old = f"ToukaSoul{A.agent_id}"
    assert await execute("UPDATE user_sessions SET agent_id = ? WHERE id = ?", old, FREE) == 1
    assert (await chat.post(who, FREE)).status_code == 200


# ── 那一輪拿到哪個專案 ───────────────────────────────────────────────────────
async def _projects(ctx: PipelineContext, session_id: str) -> tuple[Any, Any]:
    root = await policy.session_project_root(ctx, session_id)
    found = await policy.session_project_id(ctx, session_id)
    return found, None if root is None else root.name


_NONE = (None, None)


@pytest.mark.parametrize("extra", [{}, {"project_id": PROJECT}], ids=["without", "asking-for-it"])
@pytest.mark.parametrize("path", PATHS)
async def test_the_guest_does_not_get_the_project(chat, path, extra):
    ctx = await chat.turn(GUEST, CHAT, path=path, **extra)
    assert await _projects(ctx, CHAT) == _NONE
    assert await policy.project_refusal(ctx, CHAT) == NOT_YOURS


@pytest.mark.parametrize(
    ("who", "project"),
    [(HUMAN, PROJECT), (ADMIN, PROJECT), (GUEST, LEGACY), (GUEST, None)],
    ids=["its-owner", "admin", "nobodys-project", "no-project"],
)
async def test_everyone_else_keeps_what_they_had(chat, who, project):
    """對照組：專案主人、管理員、沒有主人的舊專案、沒綁專案."""
    await _bind(CHAT, project)
    ctx = await chat.turn(who, CHAT)
    assert await _projects(ctx, CHAT) == (project, project)


@pytest.mark.parametrize(
    ("who", "project"), [(HUMAN, PROJECT), (ADMIN, PROJECT), (GUEST, LEGACY), (GUEST, None)]
)
async def test_nothing_is_refused_for_them(chat, who, project):
    await _bind(CHAT, project)
    ctx = await chat.turn(who, CHAT)
    assert await policy.project_refusal(ctx, CHAT) is None
    assert await policy.project_error(ctx, CHAT) is None


async def test_the_owner_as_his_own_soul_cannot_use_it_either(chat):
    """切成靈魂之後看不出是哪一位主人：專案對不上任何人."""
    ctx = await chat.turn(A, CHAT)
    assert await _projects(ctx, CHAT) == _NONE


async def test_a_project_bound_after_the_turn_started_is_checked_too(chat):
    ctx = await chat.turn(GUEST, FREE)
    assert await _projects(ctx, FREE) == _NONE
    await _bind(FREE, PROJECT)
    assert await _projects(ctx, FREE) == _NONE
    assert await policy.project_refusal(ctx, FREE) == NOT_YOURS


async def test_a_conversation_created_after_the_turn_started_is_checked_too(chat):
    """編號一開始不存在：乙那一輪開始之後，甲才建立這段對話並綁上專案."""
    ctx = await chat.turn(GUEST, "later")
    await _seed("later", project_id=PROJECT)
    assert await _projects(ctx, "later") == _NONE
    assert await policy.project_refusal(ctx, "later") == NOT_YOURS


async def test_sub_agents_and_group_members_carry_the_same_check(chat):
    ctx = await chat.turn(GUEST, CHAT)
    scope = await subagent_tools._subagent_scope(ctx, A, False, "stream-1")
    assert (scope.project_id, scope.has_project, scope.read_only) == (None, False, True)
    child = subagent_tools._derive_context(ctx)
    subagent_tools._mark_subagent_run(child, ctx, "goal", scope)
    for copied in (child, ctx.model_copy()):
        assert await _projects(copied, CHAT) == _NONE


async def _owner_becomes_unreadable() -> None:
    """只有「專案是誰的」讀不到；對話綁哪個專案、專案在哪個資料夾都還讀得到."""
    await execute("ALTER TABLE projects RENAME COLUMN owner_user_id TO owner_gone")


async def test_an_unreadable_owner_is_not_taken_as_no_owner(chat):
    ctx = await chat.turn(GUEST, CHAT)
    await _owner_becomes_unreadable()
    assert await policy.session_project_id(ctx, CHAT) is None
    assert await policy.project_refusal(ctx, CHAT) == UNREAD
    assert await approval_flow.card_project(ctx, CHAT) is approval_flow.PROJECT_UNREAD


async def _give_the_project_to(who: AgentIdentity) -> None:
    sql = "UPDATE projects SET owner_user_id = ? WHERE id = ?"
    assert await execute(sql, who.agent_id, PROJECT) == 1


async def test_a_card_is_void_once_the_project_belongs_to_someone_else(chat):
    """等人按核准卡的時候換了主人：和跳卡那一刻比不一樣，核准不算數."""
    await _give_the_project_to(GUEST)
    ctx = await chat.turn(GUEST, CHAT)
    asked = await approval_flow.card_project(ctx, CHAT)
    assert asked is not None and asked == await approval_flow.card_project(ctx, CHAT)
    await _give_the_project_to(HUMAN)
    assert await approval_flow.card_project(ctx, CHAT) != asked


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        (ADMIN, None),
        (AgentIdentity(agent_id=A.agent_id, human_role="admin", is_human=False), None),
        (DEBUG, None),
        (GUEST, GUEST.agent_id),
        (A, ""),
    ],
    ids=["admin", "admin-as-a-soul", "debugger", "human", "soul"],
)
def test_who_is_compared_with_the_project_owner(caller, expected):
    assert gateway.project_requester(caller) == expected


# ── 真的跑工具 ───────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    yield from clean_approval_state(monkeypatch)


@pytest.fixture
def rig(chat, monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """專用空間的執行器；``started`` 是真的交出去的指令，``reviewer`` 記審查次數."""
    made = SimpleNamespace(
        away=SimpleNamespace(spaces=tmp_path / "spaces"), chat=chat, patch=monkeypatch,
        levels=[], started=[], gap=None, executor_up=True, reviewer=use_reviewer(monkeypatch),
    )  # fmt: skip
    _fake_executor(made, monkeypatch, tmp_path)
    return made


_COMMIT = {"action": "commit", "branch": "feature", "message": "m", "paths": ["note.txt"]}
_READ = {"scope": "project", "path": "note.txt"}


async def _contact(**_kwargs: Any) -> str:
    """和專案無關的工具：Auto 下由審查員決定."""
    return "SENT"


_TOOLS: dict[str, tuple[Any, dict[str, Any]]] = {
    "contact_someone": (_contact, {"to": "x"}),
    "execute_command": (terminal.execute_command, {"command": "make clean"}),
    "git_write": (git_write_tool.git_write, _COMMIT),
    "read": (file_verbs.verb_read, _READ),
    "list": (file_verbs.verb_list, {"scope": "project"}),
    "git": (git_tool.git, {"action": "status"}),
}


async def _use(rig: SimpleNamespace, ctx: PipelineContext, tool: str, mode: str) -> tuple[str, int]:
    """這一輪呼叫一次工具；跳卡就記下來並按拒絕。回（工具結果, 跳了幾張卡）."""
    handler, args = _TOOLS[tool]
    ctx["auth_level"] = mode
    executor = executor_with(rig.patch, {tool: handler})
    task = asyncio.create_task(
        executor.execute_to_queue(tool, dict(args), "req-1", ctx, asyncio.Queue())
    )
    cards: set[str] = set()
    async with asyncio.timeout(WAIT_S):
        while not task.done():
            for exec_id in set(approval_service._pending) - cards:
                cards.add(exec_id)
                await approval_service.resolve(exec_id, approved=False, resolver="tester")
            await asyncio.sleep(0.005)
    return str(task.result()), len(cards)


def _reason(result: str) -> str | None:
    try:
        return json.loads(result).get("reason")
    except ValueError:
        return None


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize("tool", ["execute_command", "git_write"])
async def test_commands_in_someone_elses_project_are_refused_outright(rig, tool, mode):
    ctx = await rig.chat.turn(GUEST, CHAT)
    result, cards = await _use(rig, ctx, tool, mode)
    assert NOT_YOURS in result
    assert "belongs to another user" in result
    assert (cards, rig.reviewer.calls, rig.started) == (0, 0, [])


@pytest.mark.parametrize("tool", ["read", "list", "git"])
async def test_files_and_git_say_why(rig, tool):
    ctx = await rig.chat.turn(GUEST, CHAT)
    result, _cards = await _use(rig, ctx, tool, "YOLO")
    assert _reason(result) == NOT_YOURS
    assert NOTE not in result and "note.txt" not in result


@pytest.mark.parametrize("who", [HUMAN, ADMIN], ids=["its-owner", "admin"])
async def test_the_owner_still_works_in_it(rig, who):
    """對照組：讀得到檔案，指令在專案裡開始."""
    ctx = await rig.chat.turn(who, CHAT)
    text, _cards = await _use(rig, ctx, "read", "YOLO")
    assert NOTE in text
    await _use(rig, ctx, "execute_command", "YOLO")
    (start,) = rig.started
    assert start["cwd"] == str((rig.away.spaces / PROJECT).resolve())


async def test_without_a_project_the_terminal_stays_in_the_personal_space(rig):
    """對照組：沒綁專案的對話，指令照舊在靈魂的個人空間跑."""
    ctx = await rig.chat.turn(GUEST, FREE)
    await _use(rig, ctx, "execute_command", "YOLO")
    (start,) = rig.started
    assert (start["kind"], start["owner"]) == ("agents", A.agent_id)


@pytest.mark.parametrize("who", [HUMAN, GUEST, ADMIN, A], ids=["owner", "guest", "admin", "soul"])
async def test_the_rules_of_the_project_apply_to_every_turn_in_the_chat(rig, who):
    """審查員放行之後照專案的規則再檢查一次，違反就轉人；開口的人用不到這個專案也一樣."""
    rules = "Never contact anyone."
    assert await write_reviewer_rules(PROJECT, rules)
    breaks_them = '{"verdict": "violates", "reason": "it contacts someone"}'
    rig.reviewer.answers = (REVIEW_ALLOW, breaks_them)
    ctx = await rig.chat.turn(who, CHAT)
    attended(ctx)
    result, cards = await _use(rig, ctx, "contact_someone", "Auto")
    assert (cards, rig.reviewer.calls, "SENT" in result) == (1, 2, False)
    assert rules in rig.reviewer.sent[1][1]


async def _run_approved(ctx: PipelineContext) -> str:
    """政策已經過了（人按了核准），現在真的要跑."""
    return await terminal.execute_command(
        "make clean", ctx["identity"], auth_level="YOLO", session_id=CHAT, _ctx=ctx,
        _call_id="call-1", _hitl_preapproved=True,
    )  # fmt: skip


async def test_the_owner_changing_before_it_runs_stops_the_command(rig):
    """政策那一刻還能用、要跑的時候專案已經是別人的：不跑，也不改在個人空間跑."""
    await execute("UPDATE projects SET owner_user_id = ? WHERE id = ?", GUEST.agent_id, PROJECT)
    ctx = await rig.chat.turn(GUEST, CHAT)
    args = {"command": "make clean", "env": "powershell"}
    level = await policy.policy_level(
        ctx["identity"], ctx, CHAT, "call-1", tool="execute_command", args=args
    )
    assert (level.level, level.refused) == ("executor", False)
    await execute("UPDATE projects SET owner_user_id = ? WHERE id = ?", HUMAN.agent_id, PROJECT)
    assert _reason(await _run_approved(ctx)) == NOT_YOURS
    assert rig.started == []


def _owner_changes_while_reading(patch: Any, module: Any) -> None:
    """讀完「哪個專案」、還沒讀資料夾的那一刻，專案變成甲的."""
    real = module.session_project_id

    async def read_then_change(*args: Any) -> str | None:
        found = await real(*args)
        sql = "UPDATE projects SET owner_user_id = ? WHERE id = ?"
        await execute(sql, HUMAN.agent_id, PROJECT)
        return found

    patch.setattr(module, "session_project_id", read_then_change)


async def test_the_owner_changing_while_it_is_read_stops_the_command(rig):
    """讀到一半才換主人：不能一半照專案、一半照個人空間."""
    await execute("UPDATE projects SET owner_user_id = ? WHERE id = ?", GUEST.agent_id, PROJECT)
    ctx = await rig.chat.turn(GUEST, CHAT)
    _owner_changes_while_reading(rig.patch, terminal)
    assert _reason(await _run_approved(ctx)) == NOT_YOURS
    assert rig.started == []


async def test_a_command_does_not_run_when_the_owner_cannot_be_read(rig):
    ctx = await rig.chat.turn(GUEST, CHAT)
    await _owner_becomes_unreadable()
    assert _reason(await _run_approved(ctx)) == UNREAD
    result, cards = await _use(rig, ctx, "execute_command", "YOLO")
    assert UNREAD in result
    assert (cards, rig.started) == (0, [])


# ── 任務審查 ─────────────────────────────────────────────────────────────────
@pytest.fixture
def review(monkeypatch) -> AsyncMock:
    """審查的那一輪換成替身：有沒有開始審、拿到哪個專案."""
    outcome = review_loop.ReviewOutcome("REVISING", None, "digest", "note")
    runner = AsyncMock(return_value=outcome)
    monkeypatch.setattr(review_loop, "run_review_round", runner)
    return runner


async def _review(ctx: PipelineContext, **task: Any) -> str:
    call = {"identity": ctx["identity"], "session_id": CHAT, "_ctx": ctx}
    tasks = [{"task_id": "t1", "description": "first", **task}]
    made = await mission_tools("initialize", goal="g", tasks=tasks, **call)
    assert "Mission Initialized" in str(made), made
    return str(await mission_tools("request_review", task_id="t1", **call))


async def test_a_review_with_a_verification_command_is_refused(rig, review):
    ctx = await rig.chat.turn(GUEST, CHAT)
    assert _reason(await _review(ctx, verification_cmd="pytest -q")) == NOT_YOURS
    review.assert_not_awaited()
    assert rig.started == []


async def test_the_owner_changing_while_it_is_read_stops_the_review(rig, review):
    await execute("UPDATE projects SET owner_user_id = ? WHERE id = ?", GUEST.agent_id, PROJECT)
    ctx = await rig.chat.turn(GUEST, CHAT)
    _owner_changes_while_reading(rig.patch, mission_module)
    assert _reason(await _review(ctx, verification_cmd="pytest -q")) == NOT_YOURS
    review.assert_not_awaited()


async def test_a_review_without_one_goes_on(rig, review):
    ctx = await rig.chat.turn(GUEST, CHAT)
    assert "REVISING" in await _review(ctx)
    assert review.await_args.kwargs["project_root"] is None


async def test_the_owner_still_gets_his_review(rig, review):
    ctx = await rig.chat.turn(HUMAN, CHAT)
    assert "REVISING" in await _review(ctx, verification_cmd="pytest -q")
    assert review.await_args.kwargs["project_root"].name == PROJECT
