"""心跳帶這段對話的專案說明與專案自己的 ``AGENTS.md``（ADR-0393）：誰的對話才帶、帶什麼.

- 說明：對話主人看得到那個專案、也還能用這個靈魂才帶；重新觸發時專案看按的那個人；對話沒有主人、
  主人不在或停權、讀不到都不帶，心跳照跑。佔位的編號不是專案。
- 規則：對話主人就是專案主人、而且擁有這個靈魂才帶；重新觸發要他本人按的；每個脈衝重讀。
- 要核對的人不寫進 ctx（檔案工具照舊）；有記是誰排的排程才寫，那些工具也照他核對（ADR-0398）。
- 沒人在場那句換掉，指令照舊不算有人在場。
全部離線：SQLite 與專案資料夾只在測試沙盒，模型是假的。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks
from src.middleware.layers import context as context_layer
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import heartbeat as hb
from src.services import continuity_service
from src.services import project_rules_context as rules_module
from src.services.after_turn import after_turn
from src.services.command_place import PROJECT_SPACE
from src.services.isolation.policy import PROJECT_NOT_YOURS, project_refusal
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.project_root_gate import ProjectRootVerdict
from src.services.project_rules_context import PROJECT_RULES_KEY, ProjectRules
from src.services.running_commands import RUNS_FOR_KEY
from src.utils import async_db
from src.utils.presence import commands_attended
from src.utils.time_utils import get_current_epoch

from tests.support.project_places import MAIN, folders_json
from tests.support.session_scope import ADMIN, HUMAN, A, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates
from tests.unit.test_heartbeat_session_scope_security import pulse_dependencies, request, text_body

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("scope_db", "heartbeat_gates")]
_real_continuity = continuity_service.inject_continuity
SCOPE_WITH_PROJECT = (
    "Heartbeat runs do not load chat skills; this conversation's project context is included. "
    "Otherwise only your persona, prelude and the listed tools."
)
NOBODY = (
    "Nobody is present in this run, so commands cannot run in this project; the file tools "
    'still work with scope "project".'
)


@pytest_asyncio.fixture
async def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """專案 ``p1``：主人是 HUMAN，在專用空間的第一層，有自己的 ``AGENTS.md``."""
    space = tmp_path.resolve() / "space"
    root = space / "game"
    root.mkdir(parents=True)
    (root / "AGENTS.md").write_text("ROOT-RULES-1", encoding="utf-8")
    monkeypatch.setattr(context_layer, "configured_projects_root", lambda: space)
    verdict = ProjectRootVerdict(str(root), agent=True, reason=None)
    monkeypatch.setattr(rules_module, "check_project_root", AsyncMock(return_value=verdict))
    await _project("p1", HUMAN.agent_id, str(root))
    return root


async def _project(project_id: str, owner: str | None, root: str) -> None:
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, 1)",
            (project_id, f"Name of {project_id}", root, owner),
        )
        await db.commit()


async def _set_session(**values: Any) -> None:
    async with async_db.get_async_db() as db:
        for column, value in values.items():
            await db.execute(f"UPDATE user_sessions SET {column} = ?", (value,))  # noqa: S608
        await db.commit()


def _ctx(**values: Any) -> PipelineContext:
    ctx = PipelineContext(identity=A)
    ctx["heartbeat_run"] = True
    for key, value in values.items():
        ctx[key] = value
    return ctx


async def _pulse(monkeypatch: pytest.MonkeyPatch, ctx: PipelineContext) -> tuple[str, str]:
    """跑一個脈衝，回送給模型的（system, 最後一則 user）."""
    dispatch = pulse_dependencies(monkeypatch, text_body)
    monkeypatch.setattr(hb, "inject_continuity", _real_continuity)
    assert await hb._execute_single_pulse("chat", A, None, ctx, 1, 0.0, "") == 1
    messages = dispatch.call_args.kwargs["request"].messages
    system = "".join(str(m.content) for m in messages if m.role == "system")
    return system, str(next(m for m in reversed(messages) if m.role == "user").content)


# --- 帶什麼 -----------------------------------------------------------------


async def test_the_owner_of_everything_gets_the_project_and_its_rules(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await seed(project_id="p1")
    ctx = _ctx()
    system, last = await _pulse(monkeypatch, ctx)
    parts = [system.index(part) for part in ("<project_context>", "Name of p1", "ROOT-RULES-1")]
    assert parts == sorted(parts) and system.count("ROOT-RULES-1") == 1
    assert NOBODY in system and "commands you run start" not in system.lower()
    assert "![what it shows](renders/round-3.png)" in system  # 它寫的回覆也在網頁上看（ADR-0392）
    assert ctx[PROJECT_SPACE].dedicated
    assert SCOPE_WITH_PROJECT in last
    assert continuity_service.HEARTBEAT_SCOPE_SOUL not in last
    assert ctx.get("session_project_requester") is None  # 檔案工具照舊，不多核對
    assert not commands_attended(ctx, get_current_epoch())


async def test_the_rules_are_read_again_every_pulse(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await seed(project_id="p1")
    ctx = _ctx()
    await _pulse(monkeypatch, ctx)
    first = ctx[PROJECT_RULES_KEY]
    (folder / "AGENTS.md").write_text("ROOT-RULES-2", encoding="utf-8")
    system, _last = await _pulse(monkeypatch, ctx)
    assert "ROOT-RULES-2" in system and "ROOT-RULES-1" not in system
    assert isinstance(ctx[PROJECT_RULES_KEY], ProjectRules) and ctx[PROJECT_RULES_KEY] is not first


async def test_a_project_unbound_between_pulses_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await seed(project_id="p1")
    ctx = _ctx()
    await _pulse(monkeypatch, ctx)
    await _set_session(project_id=None)
    system, last = await _pulse(monkeypatch, ctx)
    assert system == "" and continuity_service.HEARTBEAT_SCOPE_SOUL in last
    assert ctx["project_rules_allowed"] is False and ctx[PROJECT_RULES_KEY] is None
    assert ctx[PROJECT_SPACE] is None  # 技能的檔打不打得開看它：不能照上一個脈衝的專案


async def test_a_project_on_the_computer_says_so(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await _project("listed", HUMAN.agent_id, "")
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO project_local_folders "
            "(project_id, person, folders, main, touka_root, updated_at) VALUES (?, ?, ?, ?, ?, 1)",
            ("listed", HUMAN.agent_id, folders_json((MAIN, "ComfyUI")), MAIN, "before"),
        )
        await db.commit()
    await seed(project_id="listed")
    ctx = _ctx()
    system, _last = await _pulse(monkeypatch, ctx)
    assert "computer" in system and "Working Directory" not in system
    assert "ComfyUI" not in system  # 沒有人在場，名稱不說給誰聽（ADR-0378）
    assert ctx[PROJECT_ELSEWHERE] is True
    await _set_session(project_id=None)
    await _pulse(monkeypatch, ctx)
    assert ctx[PROJECT_ELSEWHERE] is False  # 下一個脈衝的工具清單不能照上一個


# --- 誰的對話才帶 -----------------------------------------------------------


@pytest.mark.parametrize(
    "change", ["no_owner", "owner_gone", "suspended", "soul_moved", "placeholder", "none"]
)
async def test_a_conversation_without_an_owner_or_a_project_gets_nothing(
    monkeypatch: pytest.MonkeyPatch, folder: Path, scope_db: Any, change: str
) -> None:
    """靈魂換給別人之後也一樣：前主人的專案名稱與位置不給現在屬於別人的靈魂."""
    await seed(project_id="p1")
    if change == "suspended":
        scope_db.users[0].status = "suspended"
    elif change == "soul_moved":
        scope_db.users[0].owned_agents = ["ScopeB"]
    else:
        placeholder = async_db.PLACEHOLDER_PROJECT_ID
        await _set_session(**{
            "no_owner": {"owner_user_id": None},
            "owner_gone": {"owner_user_id": "deleted-human"},
            "placeholder": {"project_id": placeholder},
            "none": {"project_id": None},
        }[change])
    ctx = _ctx()
    system, last = await _pulse(monkeypatch, ctx)
    assert system == "" and SCOPE_WITH_PROJECT not in last
    assert continuity_service.HEARTBEAT_SCOPE_SOUL in last
    assert ctx["project_rules_allowed"] is False


async def test_a_project_of_somebody_else_is_not_described(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await _project("theirs", "other-human", str(folder))
    await seed(project_id="theirs")
    system, last = await _pulse(monkeypatch, _ctx())
    assert "Name of theirs" not in system and "ROOT-RULES" not in system
    assert continuity_service.HEARTBEAT_SCOPE_SOUL in last


@pytest.mark.parametrize(
    "case", ["admins_conversation", "admins_project_only", "no_project_owner"]
)
async def test_the_rules_need_the_same_person_everywhere(
    monkeypatch: pytest.MonkeyPatch, folder: Path, scope_db: Any, case: str
) -> None:
    """說明看得到，規則不一定：管理員用別人的專案或別人的靈魂、沒有主人的專案都不帶規則."""
    project_id, user = "p1", scope_db.users[0]
    if case == "no_project_owner":
        project_id = "nobodys"
        await _project(project_id, None, str(folder))
    else:
        user = scope_db.users[1]
        user.role = "admin"
    if case == "admins_project_only":
        project_id = "admins"
        await _project(project_id, user.id, str(folder))
    await seed(project_id=project_id)
    await _set_session(owner_user_id=user.id)
    ctx = _ctx()
    system, _last = await _pulse(monkeypatch, ctx)
    assert f"Name of {project_id}" in system and "ROOT-RULES" not in system
    assert ctx["project_rules_allowed"] is False and ctx[PROJECT_RULES_KEY] is None


@pytest.mark.parametrize(
    ("pressed_by", "shown"), [(HUMAN.agent_id, True), ("other-human", False), (None, True)]
)
async def test_a_retrigger_looks_at_the_person_who_pressed(
    monkeypatch: pytest.MonkeyPatch, folder: Path, pressed_by: str | None, shown: bool
) -> None:
    await seed(project_id="p1")
    ctx = _ctx(session_project_requester=pressed_by, **{hb.RERUN_SESSION: "chat"})
    system, _last = await _pulse(monkeypatch, ctx)
    assert ("Name of p1" in system) is shown


@pytest.mark.parametrize(
    ("made_by", "asks_as", "project_id", "shown", "rules"),
    [
        (HUMAN.agent_id, HUMAN.agent_id, "p1", True, True),
        ("co-owner", "co-owner", "p1", False, False),  # 看不到對話主人的專案
        ("scope-admin", None, "p1", True, False),  # 管理員看得到，不帶別人寫的規則
        ("scope-admin", None, "theirs", False, False),  # 對話主人自己看不到的，管理員排的也不帶
    ],
)
async def test_a_schedule_looks_at_the_one_who_made_it_and_at_the_conversation_s_owner(
    monkeypatch: pytest.MonkeyPatch, folder: Path, made_by: str, asks_as: str | None,
    project_id: str, shown: bool, rules: bool,
) -> None:
    """有記是誰排的（ADR-0398）：兩個人都看得到才帶，只會比原本嚴."""
    await _project("theirs", "other-human", str(folder))
    await seed(project_id=project_id)
    ctx = _ctx(session_project_requester=asks_as, **{RUNS_FOR_KEY: made_by})
    system, _last = await _pulse(monkeypatch, ctx)
    assert (f"Name of {project_id}" in system, "ROOT-RULES-1" in system) == (shown, rules)


@pytest.mark.parametrize(
    ("asks_as", "refused"),
    [(HUMAN.agent_id, None), ("co-owner", PROJECT_NOT_YOURS), (None, None)],
    ids=["the project's owner", "another owner of the soul", "from before the update"],
)
async def test_the_file_tools_ask_the_one_who_made_the_schedule_too(
    folder: Path, asks_as: str | None, refused: str | None
) -> None:
    """排的人不是專案主人：檔案、git、指令這一輪也不能用；更新前就有的照舊不核對."""
    await seed(project_id="p1")
    assert await project_refusal(_ctx(session_project_requester=asks_as), "chat") == refused


async def _pressed(monkeypatch: pytest.MonkeyPatch, person: AgentIdentity) -> PipelineContext:
    """真的 ``/retrigger`` 替按的那個人組出來的 ctx."""
    loop = AsyncMock()
    monkeypatch.setattr(hb, "_process_heartbeat_loop", loop)
    http, tasks = request(), BackgroundTasks()
    http.state.human_principal_id = person.agent_id
    again = hb.HeartbeatRetriggerRequest(agent_id=A, session_id="chat")
    result = await hb.retrigger_heartbeat(again, http, tasks, person)
    assert result["status"] == "accepted"
    await tasks()
    after_turn.reload_all()
    return loop.await_args.args[3]


@pytest.mark.parametrize("case", ["the_owner", "an_admin", "an_admin_who_owns_it_all"])
async def test_a_retrigger_brings_the_rules_only_when_their_owner_pressed(
    monkeypatch: pytest.MonkeyPatch, folder: Path, scope_db: Any, case: str
) -> None:
    """管理員按別人的對話：說明照帶，不帶那個人寫的規則，和他在聊天裡用那個專案一樣（ADR-0363）."""
    await seed(project_id="p1")
    person = ADMIN if case == "an_admin" else HUMAN
    if case == "an_admin_who_owns_it_all":
        scope_db.users[0].role = "admin"
        person = AgentIdentity.for_role(
            HUMAN.agent_id, "admin", is_human=True, owned_agents=HUMAN.owned_agents
        )
    ctx = await _pressed(monkeypatch, person)
    system, _last = await _pulse(monkeypatch, ctx)
    assert "Name of p1" in system
    assert ("ROOT-RULES-1" in system) is (case != "an_admin")
    assert ctx["project_rules_allowed"] is (case != "an_admin")


async def test_a_retrigger_of_a_conversation_without_an_owner_gets_nothing(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    await seed(project_id="p1")
    await _set_session(owner_user_id=None)
    ctx = _ctx(session_project_requester=None, **{hb.RERUN_SESSION: "chat"})
    system, _last = await _pulse(monkeypatch, ctx)
    assert system == ""


# --- 讀不到 -----------------------------------------------------------------


@pytest.mark.parametrize("broken", ["owner", "describe", "accounts"])
async def test_a_project_that_cannot_be_read_does_not_stop_the_pulse(
    monkeypatch: pytest.MonkeyPatch, folder: Path, caplog: pytest.LogCaptureFixture, broken: str
) -> None:
    await seed(project_id="p1")
    failing = AsyncMock(side_effect=OSError)
    if broken == "owner":
        monkeypatch.setattr("src.services.isolation.policy.read_project_owner", failing)
    elif broken == "describe":
        monkeypatch.setattr(context_layer, "place_of", failing)
    else:

        def unreadable() -> Any:
            raise OSError

        monkeypatch.setattr(hb, "get_auth_service", unreadable)
    ctx = _ctx()
    system, last = await _pulse(monkeypatch, ctx)
    assert system == "" and continuity_service.HEARTBEAT_SCOPE_SOUL in last
    assert "could not be read" in caplog.text


async def test_the_minimal_block_says_it_too() -> None:
    """不是靈魂的代理人（例如 DebugAgent）用精簡版，同一句話少人格與前情."""
    with_project = continuity_service.build_heartbeat_minimal_continuity(None, project=True)
    without = continuity_service.build_heartbeat_minimal_continuity(None)
    assert "project context is included. Otherwise only the listed tools." in with_project
    assert continuity_service.HEARTBEAT_SCOPE_OTHER in without


async def test_a_chat_turn_still_hears_where_commands_start(
    monkeypatch: pytest.MonkeyPatch, folder: Path
) -> None:
    """有人在場的那一輪一字不動."""
    ctx = PipelineContext(identity=A, human_principal_id=HUMAN.agent_id, user_intent="hi")
    text = await context_layer.project_block("p1", ctx)
    assert context_layer.COMMANDS_START_HERE.strip() in text and NOBODY not in text
