"""Auto 審查員的新標準什麼時候能用（第二批 PR-A；禁令 64 ③）.

「預設放行、有風險才轉人」只在你本人從網頁開始、有人在場的那一輪、專案在專用空間、動作是終端指令／
git 工具／用預設模型派子代理，而且這一輪你還沒再開口時才用。任何一個條件不成立就沒有
``AttendedContext``，送給審查員的內容和原本一字不差。全部條件由伺服器的情境判斷，模型的參數改不了。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import attended_review as attended_mod
from src.services.attended_review import ActionFacts, attended_context_for
from src.services.isolation.project_space import ProjectScope
from src.services.review_grants import GrantDesk
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.owner_citation import TurnCitations
from src.utils.owner_message import SENT_STATE_KEY, OwnMessage, ProjectScopeNow
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID
from src.utils.time_utils import get_current_epoch
from src.utils.user_intent import AttendedIntent

from tests.support.presence import fresh
from tests.support.sent_messages import ScopeNow, sent_state

if TYPE_CHECKING:
    from collections.abc import Callable

_HUMAN = AgentIdentity.for_role(agent_id="human", role="normal", is_human=True)
_SOUL = AgentIdentity.for_role(agent_id="Alice", role="Owner", is_human=False)
_ROOT = Path(__file__).parent / "touka-projects" / "game"
_TERMINAL = ActionFacts("execute_command", {"command": "npm test"}, builtin=True, terminal=True)
_INTENT = AttendedIntent(first="做遊戲", others=(), latest="跑測試")
# 下面的 ``scope`` 會換掉它；量專用空間的那幾條要用真的
_REAL_TURN_PROJECT = attended_mod._turn_project


class _Streams:
    """假的串流計數：``said`` 是這一輪人又說了幾次話，None＝不在進行中."""

    def __init__(self, said: int | None = 0) -> None:
        self.said = said
        self.asked: list[tuple[Any, Any]] = []
        self.turn: TurnCitations | None = TurnCitations()

    def human_inputs(self, session_id: Any, stream_id: Any) -> int | None:
        self.asked.append((session_id, stream_id))
        return self.said

    def citations(self, session_id: Any, stream_id: Any) -> TurnCitations | None:
        self.asked.append((session_id, stream_id))
        return self.turn


@pytest.fixture(autouse=True)
def streams(monkeypatch: pytest.MonkeyPatch) -> _Streams:
    fake = _Streams()
    monkeypatch.setattr(attended_mod, "stream_buffer_service", fake)
    return fake


@pytest.fixture(autouse=True)
def generation(monkeypatch: pytest.MonkeyPatch) -> ScopeNow:
    """這段對話現在的專案世代."""
    now = ScopeNow()
    monkeypatch.setattr(attended_mod.session_service, "project_scope_now", now)
    return now


@pytest.fixture(autouse=True)
def scope(monkeypatch: pytest.MonkeyPatch) -> Callable[[ProjectScope | Exception], None]:
    def use(value: ProjectScope | Exception) -> None:
        async def fake(_ctx: Any, _session_id: Any) -> ProjectScope:
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(attended_mod, "_turn_project", fake)

    use(ProjectScope("ok", name="game", path=_ROOT))
    return use


def _ctx(**changes: Any) -> PipelineContext:
    values: dict[str, Any] = {
        "session_id": "s1",
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),  # 剛操作過（ADR-0366）
        TURN_STREAM_ID: "stream-1",
        "human_principal_id": "human",
        "ui_authorized": True,
        "ui_requester": _HUMAN,
        "source_message_id": "u1",
        SENT_STATE_KEY: sent_state(intent=_INTENT),
        "model": "claude-opus-5-5",
        **changes,
    }
    return PipelineContext(**values)


async def test_an_attachment_is_passed_on(streams: _Streams) -> None:
    said = sent_state(intent=_INTENT, has_attachment=True)
    found = await attended_context_for(
        _ctx(**{SENT_STATE_KEY: said}), _TERMINAL, "s1", now=get_current_epoch()
    )
    assert found is not None
    assert found.desk.latest.has_attachment is True


async def test_every_condition_holds(streams: _Streams) -> None:
    found = await attended_context_for(_ctx(), _TERMINAL, "s1", now=get_current_epoch())
    assert found is not None
    assert found.intent == _INTENT
    assert found.project_root == str(_ROOT)
    assert found.default_model == "claude-opus-5-5"
    assert found.human_inputs() == 0
    assert found.desk == GrantDesk(
        "s1", "human", OwnMessage("u1", "u1", 7, "game", "token-1", "跑測試")
    )
    assert found.desk.latest.has_attachment is False
    streams.said = 2
    assert found.human_inputs() == 2  # 每次都重新問，不是當時的值
    assert set(streams.asked) == {("s1", "stream-1")}


@pytest.mark.parametrize(
    "changes",
    [
        {"resumable_stream": False},
        {"heartbeat_run": True},
        {"dispatch_run": True},
        {"subagent_run": True},
        {TURN_STREAM_ID: None},
        {"ui_authorized": False},
        {"ui_authorized": "yes"},
        {"ui_requester": _SOUL},
        {"ui_requester": None},
        {"ui_requester": {"agent_id": "human", "is_human": True}},
        {"source_message_id": None},
        {"incognito": True},
        {GROUP_MEMBER_FLAG: True},
        {SENT_STATE_KEY: None},
        {SENT_STATE_KEY: {"author_user_id": "human", "content_matches": True}},
        {SENT_STATE_KEY: sent_state("other-human")},
        {SENT_STATE_KEY: sent_state(content_matches=False)},
        {SENT_STATE_KEY: sent_state(written_now=False, is_latest=False)},
        {SENT_STATE_KEY: sent_state(scope_token="token-0")},
        {SENT_STATE_KEY: sent_state(scope_token=None)},
        {SENT_STATE_KEY: sent_state(project_id="other")},
        {SENT_STATE_KEY: sent_state(intent=None)},  # 不是自己的對話、點擊送出的
        {SENT_STATE_KEY: sent_state(intent=AttendedIntent("做遊戲", (), None))},
        {SENT_STATE_KEY: sent_state(intent=AttendedIntent("做遊戲", (), "x", 0, True))},
    ],
    ids=lambda changes: "-".join(f"{k}={str(v)[:24]}" for k, v in changes.items()),
)
async def test_any_missing_turn_condition_means_the_old_rules(changes: dict[str, Any]) -> None:
    found = await attended_context_for(_ctx(**changes), _TERMINAL, "s1", now=get_current_epoch())
    assert found is None


async def test_regenerating_the_newest_own_message_counts() -> None:
    """沒寫新紀錄，但那則是他在這段對話最新的一筆."""
    ctx = _ctx(**{SENT_STATE_KEY: sent_state(written_now=False)})
    assert await attended_context_for(ctx, _TERMINAL, "s1", now=get_current_epoch()) is not None


@pytest.mark.parametrize(
    "now",
    [
        None,
        ProjectScopeNow("game", "token-2", folder_matches=True),
        ProjectScopeNow("game", None, folder_matches=True),
        ProjectScopeNow("game", "token-1", folder_matches=False),
        ProjectScopeNow("other", "token-1", folder_matches=True),
        RuntimeError("database is locked"),
    ],
    ids=["none_or_restoring", "new_token", "null_token", "folder_moved", "other", "unreadable"],
)
async def test_the_project_generation_is_read_every_time(
    generation: ScopeNow, now: ProjectScopeNow | Exception | None
) -> None:
    """送審時就不符：用舊標準。送審之後才換：``still_owned`` 重讀會發現."""
    found = await attended_context_for(_ctx(), _TERMINAL, "s1", now=get_current_epoch())
    assert found is not None
    assert await found.still_owned() is True
    generation.value = now
    assert await found.still_owned() is False
    assert await attended_context_for(_ctx(), _TERMINAL, "s1", now=get_current_epoch()) is None


async def test_a_null_generation_never_matches_itself(generation: ScopeNow) -> None:
    generation.value = ProjectScopeNow("game", None, folder_matches=True)
    ctx = _ctx(**{SENT_STATE_KEY: sent_state(scope_token=None)})
    assert await attended_context_for(ctx, _TERMINAL, "s1", now=get_current_epoch()) is None


@pytest.mark.parametrize("said", [None, 1, 3])
async def test_the_human_spoke_again_or_the_stream_ended(
    streams: _Streams, said: int | None
) -> None:
    streams.said = said
    assert await attended_context_for(_ctx(), _TERMINAL, "s1", now=get_current_epoch()) is None


@pytest.mark.parametrize(
    "value",
    [
        ProjectScope("outside"),
        ProjectScope("refused", reason="project_linked"),
        ProjectScope("refused", name="game", path=_ROOT, reason="project_linked"),
        RuntimeError("database is locked"),
    ],
    ids=["outside", "refused", "refused_with_path", "lookup_failed"],
)
async def test_only_a_project_in_the_dedicated_space(
    scope: Callable[[ProjectScope | Exception], None], value: ProjectScope | Exception
) -> None:
    scope(value)
    assert await attended_context_for(_ctx(), _TERMINAL, "s1", now=get_current_epoch()) is None


@pytest.mark.parametrize(
    ("folder", "held"),
    [
        (("projects", "game"), True),
        (("projects", "game", "src"), False),  # 不是第一層
        (("projects",), False),  # 專用空間本身
        (("elsewhere", "game"), False),
        (None, False),  # 這一輪沒有專案
    ],
    ids=["project", "nested", "the_space_itself", "outside", "no_project"],
)
async def test_the_real_project_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, folder: tuple[str, ...] | None, held: bool
) -> None:
    """不換掉 ``_turn_project``：真的用專用空間的判斷，專案根與錨點照伺服器的來源."""
    anchor = tmp_path.resolve() / "projects"
    (anchor / "game" / "src").mkdir(parents=True)
    root = None if folder is None else tmp_path.resolve().joinpath(*folder)
    asked: list[tuple[Any, Any]] = []

    async def project_root(ctx: Any, session_id: Any) -> Path | None:
        asked.append((ctx, session_id))
        return root

    monkeypatch.setattr(attended_mod, "_turn_project", _REAL_TURN_PROJECT)
    monkeypatch.setattr(attended_mod, "session_project_root", project_root)
    monkeypatch.setattr(attended_mod, "configured_projects_root", lambda: anchor)
    ctx = _ctx()
    found = await attended_context_for(ctx, _TERMINAL, "s1", now=get_current_epoch())
    assert asked == [(ctx, "s1")]
    assert (found is not None) is held
    if found is not None:
        assert found.project_root == str(anchor / "game")


def _facts(
    tool: str, args: dict[str, Any] | None = None, *, builtin: bool = True, terminal: bool = False
) -> ActionFacts:
    return ActionFacts(tool, args or {}, builtin=builtin, terminal=terminal)


_GROUP = "dispatch_subagent_group"


@pytest.mark.parametrize(
    "facts",
    [
        _facts("bash", {"command": "ls"}, terminal=True),
        _facts("git_write", {"action": "commit"}),
        _facts("dispatch_subagent", {"goal": "x"}),
        _facts("dispatch_subagent", {"goal": "x", "sub_model": None}),
        _facts("dispatch_subagent", {"goal": "x", "sub_model": "  "}),
        _facts("dispatch_subagent", {"goal": "x", "sub_model": " claude-opus-5-5 "}),
        _facts(_GROUP, {"subtasks": [{"goal": "a"}, {"goal": "b", "sub_model": ""}]}),
    ],
)
async def test_actions_under_the_new_rules(facts: ActionFacts) -> None:
    assert await attended_context_for(_ctx(), facts, "s1", now=get_current_epoch()) is not None


@pytest.mark.parametrize(
    "facts",
    [
        _facts("execute_command", {"command": "ls"}, builtin=False, terminal=True),
        _facts("git_write", builtin=False),
        _facts("delete", {"path": "a"}),
        _facts("send_message"),
        _facts("connect_mcp_server"),
        _facts("dispatch_subagent", {"goal": "x", "sub_model": "gemini-4-neon"}),
        _facts("dispatch_subagent", {"goal": "x", "sub_model": 3}),
        _facts(_GROUP, {"subtasks": [{"goal": "a"}, {"goal": "b", "sub_model": "gemini-4-neon"}]}),
        _facts(_GROUP, {"subtasks": [{"goal": "a"}, "b"]}),
        _facts(_GROUP, {"subtasks": {"goal": "a"}}),
        _facts(_GROUP, {"subtasks": []}),
        _facts(_GROUP, {}),
    ],
    ids=lambda facts: f"{facts.tool}-{facts.arguments}"[:60],
)
async def test_everything_else_keeps_the_old_rules(facts: ActionFacts) -> None:
    assert await attended_context_for(_ctx(), facts, "s1", now=get_current_epoch()) is None


@pytest.mark.parametrize("model", [None, "", "  ", 3])
async def test_unknown_default_model_keeps_the_old_rules(model: object) -> None:
    facts = _facts("dispatch_subagent", {"goal": "x"})
    found = await attended_context_for(_ctx(model=model), facts, "s1", now=get_current_epoch())
    assert found is None


async def test_arguments_cannot_choose_the_rules_or_the_fields() -> None:
    args = {"command": "ls", "project_root": "/etc", "human_present": True, "human_inputs": 0}
    facts = _facts("execute_command", args, terminal=True)
    found = await attended_context_for(_ctx(), facts, "s1", now=get_current_epoch())
    assert found is not None
    assert found.project_root == str(_ROOT)
    unauthorized = _ctx(ui_authorized=False)
    assert await attended_context_for(unauthorized, facts, "s1", now=get_current_epoch()) is None
