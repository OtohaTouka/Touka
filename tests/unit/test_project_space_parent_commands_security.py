"""登記在專用空間上層（或專用空間本身）的專案：指令只有人能核准（ADR-0332 補記）.

- 沒有執行器、用本機 Landlock 的部署：這種專案的層級是 ``none``，Auto 不送審查員、YOLO 不直接跑，
  沒人在場就拒絕；原因是 ``contains_project_space``。
- 有執行器的部署、沒設專用空間、專用空間裡的專案、和專用空間無關的專案都照舊。
- 判斷用 ``ProjectSpace``（和檔案工具同一套）：解析後的位置，加上檔案身分。
- 執行前再看一次：政策當下還不在專用空間上層、之後才變的，不沿用當時的層級。
- 人核准後照卡片寫的在本機 Landlock 裡跑，整個專案資料夾都碰得到（ADR 的限制寫明）。
- 工作區根本身不一樣：它本來就是受保護位置（``protected_location``），核准後是未隔離。

版面都在 ``tmp_path``，鏡像根用真的 ``current_layout`` 算；不起行程、不碰 ``data/``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.utils import zone_paths
from memory_server.utils.zone_paths import ProjectSpace, ZoneRoots
from src.models.safety import AuthPoliciesConfig, PolicyContext, SafetyRules, ToolRiskConfig
from src.services import approval_flow
from src.services.evolution_security import EvolutionPathGuard
from src.services.isolation import agent_command, profiles
from src.services.isolation import policy as isolation_policy
from src.services.isolation.consent import Consent, ConsentKey, ExecutionGrant, consent_ledger
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.profiles import settings
from src.services.isolation.project_space import CONTAINS_PROJECT_SPACE
from src.services.isolation.runners import RunnerBroker, runner_broker
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.resource_manager import resource_manager
from src.services.review import evidence
from src.tools import terminal
from src.utils.presence import TURN_PRESENCE
from src.utils.touka_dirs import PROTECTED_LOCATION

from tests.support.isolation import MONITOR_METHODS, fixed_interpreter
from tests.support.links import make_dir_link
from tests.support.presence import never_lapses
from tests.support.zone_roots import point_zone_roots
from tests.unit.test_executor_runner_security import ALICE, REAL_COMMAND_PROFILE, _DoneProc
from tests.unit.test_isolation_status import _Executor, _executor_monitor, _monitor, _status_layout

if TYPE_CHECKING:
    from src.services.approval_flow import CardIsolation
    from src.services.isolation.profiles import SandboxLayout
    from src.services.isolation.status import IsolationMonitor

LANDLOCK = LevelDecision("landlock")
CONTAINS = LevelDecision("none", CONTAINS_PROJECT_SPACE)
COMMAND = {"command": "ls"}
_LOCALES = Path(__file__).resolve().parents[2] / "ToukaChat" / "src" / "locales"


class World:
    """裝 Touka 的資料夾，旁邊是工作區；工作區裡的 ``around`` 把專用空間包在裡面."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.touka = base / "touka"
        self.root = base / "work"
        self.around = self.root / "group" / "all"
        self.space = self.around / PROJECT_ROOT_NAME

    def options(self, **overrides: Any) -> dict[str, Any]:
        """版面的選項；鏡像根（含工作區根）用真的 ``current_layout`` 算."""
        mirrors = profiles.current_layout().mirror_roots
        values = {"in_container": False, "projects_root": self.space, "mirror_roots": mirrors}
        return {**values, **overrides}

    def layout(self, **overrides: Any) -> SandboxLayout:
        return _status_layout(self.touka, **self.options(**overrides))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    made = World(tmp_path.resolve())
    for folder in (
        made.space / "mine", made.space / "theirs", made.around / "other",
        made.around / f"{PROJECT_ROOT_NAME}-old", made.base / "elsewhere" / "app", made.touka,
    ):
        folder.mkdir(parents=True)
    point_zone_roots(monkeypatch, made.touka / "data", made.touka / "state")
    monkeypatch.setattr(profiles, "is_container_runtime", lambda: False)
    monkeypatch.setattr(profiles, "HOST_WORKSPACE_ROOT", str(made.root))
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.setattr(resource_manager, "_workspace_root_cached", made.root)
    return made


async def _level(monitor: IsolationMonitor, root: Path | None) -> LevelDecision:
    await monitor.ensure_ready()
    return await monitor.level_for(ALICE, root, attended=True)


# --- ProjectSpace：專用空間在不在這個資料夾底下 -------------------------------------------------


@pytest.mark.parametrize("made", [True, False])
@pytest.mark.parametrize(
    ("path", "under"),
    [
        ("", True), ("in", True), ("in/space", True), ("in/x/../space", True),
        ("in/space/one", False), ("in/space/one/sub", False), ("in/other", False),
        ("in/space-old", False), ("in/spac", False), ("other", False),
    ],
)
def test_the_space_is_under_its_parents_and_itself(
    tmp_path: Path, path: str, under: bool, made: bool
) -> None:
    base = tmp_path.resolve()
    if made:
        (base / "in" / "space" / "one" / "sub").mkdir(parents=True)
        (base / "in" / "other").mkdir()
    assert ProjectSpace(ZoneRoots(base / "data", None, base / "in" / "space")).is_under(
        base / path
    ) is under
    assert not ProjectSpace(ZoneRoots(base / "data", None)).is_under(base / path)


def test_a_link_on_either_side_is_followed(tmp_path: Path) -> None:
    base = tmp_path.resolve()
    (base / "real" / "in" / "space").mkdir(parents=True)
    (base / "far").mkdir()
    make_dir_link(base / "far" / "link", base / "real")
    for where in (base / "real" / "in" / "space", base / "far" / "link" / "in" / "space"):
        space = ProjectSpace(ZoneRoots(base / "data", None, where))
        assert space.is_under(base / "real") and space.is_under(base / "far" / "link")
        assert space.is_under(base / "far" / "link" / "in")
        # 只放著連結的資料夾：東西不在它底下
        assert not space.is_under(base / "far")


def test_a_link_is_followed_when_the_file_identity_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有些檔案系統不給檔案身分：只看解析後的位置."""
    base = tmp_path.resolve()
    (base / "real" / "space").mkdir(parents=True)
    make_dir_link(base / "link", base / "real")
    monkeypatch.setattr(zone_paths, "_stat_or_none", lambda _path: None)
    space = ProjectSpace(ZoneRoots(base / "data", None, base / "real" / "space"))
    assert space.is_under(base / "link") and not space.is_under(base / "data")


def _same_folder(monkeypatch: pytest.MonkeyPatch, other: Path, folder: Path) -> None:
    """``other`` 是 ``folder`` 的另一個掛載點：位置不同、檔案身分相同."""
    real = zone_paths._stat_or_none
    monkeypatch.setattr(
        zone_paths,
        "_stat_or_none",
        lambda path: real(str(folder)) if Path(path) == other else real(path),
    )


@pytest.mark.parametrize("folder", ["in", "in/space"])
def test_another_mount_of_the_same_folder_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    base = tmp_path.resolve()
    (base / "in" / "space").mkdir(parents=True)
    (base / "mounted").mkdir()
    space = ProjectSpace(ZoneRoots(base / "data", None, base / "in" / "space"))
    assert not space.is_under(base / "mounted")
    _same_folder(monkeypatch, base / "mounted", base / folder)
    assert space.is_under(base / "mounted")


# --- 層級 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("made", [True, False])
async def test_a_project_around_the_space_is_not_isolated(world: World, made: bool) -> None:
    """包住專用空間的專案（專用空間還沒建立也一樣）：層級 none，有自己的原因."""
    layout = world.layout() if made else world.layout(projects_root=world.around / "later")
    for folder in (world.around, world.around.parent):
        assert await _level(_monitor(layout), folder) == CONTAINS


async def test_the_space_under_another_mount_is_not_isolated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """登記的是同一個資料夾的另一個掛載點：路徑看不出來，靠檔案身分."""
    app = world.base / "elsewhere" / "app"
    monitor = _monitor(world.layout())
    assert await _level(monitor, app) == LANDLOCK
    for folder in (world.space, world.around):
        with monkeypatch.context() as patched:
            _same_folder(patched, app, folder)
            assert await _level(monitor, app) == CONTAINS


async def test_other_projects_keep_their_level(world: World) -> None:
    monitor = _monitor(world.layout())
    for folder in (
        world.around / "other", world.around / f"{PROJECT_ROOT_NAME}-old",
        world.base / "elsewhere" / "app", None,
    ):
        assert await _level(monitor, folder) == LANDLOCK, folder


async def test_projects_in_the_space_are_judged_as_before(world: World) -> None:
    """專用空間裡的專案與專用空間本身：照舊由專用空間的規則直接拒絕（沒有執行器）."""
    monitor = _monitor(world.layout())
    mine = await _level(monitor, world.space / "mine")
    assert (mine.level, mine.refused) == ("none", True)
    assert mine.reason != CONTAINS_PROJECT_SPACE
    assert await _level(monitor, world.space) == LevelDecision(
        "none", "project_space_root", refused=True
    )


async def test_without_a_project_space_nothing_changes(world: World) -> None:
    monitor = _monitor(world.layout(projects_root=None))
    for folder in (world.around, world.around.parent, world.around / "other"):
        assert await _level(monitor, folder) == LANDLOCK


@pytest.mark.parametrize("down", [False, True])
async def test_the_executor_deployment_keeps_its_reason(world: World, down: bool) -> None:
    """有執行器的部署本來就是 none（不在執行器範圍），執行器連不上時也一樣：原因不變."""
    monitor, _executor, _layout = _executor_monitor(
        world.touka, executor=_Executor(reason="executor_unreachable") if down else None,
        **world.options(),
    )
    for folder in (world.root, world.around, world.around / "other"):
        assert await _level(monitor, folder) == LevelDecision("none", "project_not_in_executor")


async def test_a_reason_from_the_project_check_still_comes_first(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本來就放不進隔離的（受保護位置、掃描超過上限）：原因照舊."""

    async def _verdict(_path: Path, _layout: SandboxLayout) -> str:
        return "scan_limit"

    monkeypatch.setattr(profiles, "touka_directory_verdict", _verdict)
    assert await _level(_monitor(world.layout()), world.around) == LevelDecision(
        "none", "scan_limit"
    )


@pytest.mark.parametrize("setting", ["host", "admin"])
async def test_the_workspace_root_itself_stays_a_protected_location(
    world: World, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """工作區根（部署設定的、管理員改的）本來就只有人能核准，原因是受保護位置，不是新的原因."""
    elsewhere = str(world.base / "elsewhere")
    if setting == "host":
        monkeypatch.setattr(resource_manager, "_workspace_root_cached", Path(elsewhere))
    else:
        monkeypatch.setattr(profiles, "HOST_WORKSPACE_ROOT", elsewhere)
    monitor = _monitor(world.layout())
    assert await _level(monitor, world.root) == LevelDecision("none", PROTECTED_LOCATION)
    assert await _level(monitor, world.around) == CONTAINS


# --- 政策、審批卡、核准後怎麼跑 -----------------------------------------------------------------


class Session:
    """一個綁了專案的對話：monitor、版面與 broker 都是真的邏輯，自測與起行程是假的."""

    def __init__(self) -> None:
        self.root: Path | None = None
        self.started: list[tuple[str, ...]] = []

    async def project(self, *_args: Any, **_kwargs: Any) -> Path | None:
        return self.root

    async def spawn(self, *argv: Any, **_kwargs: Any) -> Any:
        self.started.append(tuple(map(str, argv)))
        return _DoneProc(b"ok\n", 0)


@pytest.fixture
async def session(
    world: World, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Session:
    """預設是沒有執行器的部署；間接參數 ``executor`` 換成有執行器的."""
    if getattr(request, "param", None) == "executor":
        monitor, _executor, layout = _executor_monitor(world.touka, **world.options())
    else:
        layout = world.layout()
        monitor = _monitor(layout)
    (layout.data_root / "personal_drive" / "Alice").mkdir(parents=True)
    await monitor.ensure_ready()
    for name in MONITOR_METHODS:
        monkeypatch.setattr(isolation_monitor, name, getattr(monitor, name))
    monkeypatch.setattr(agent_command, "build_command_profile", REAL_COMMAND_PROFILE)
    for module in (agent_command, approval_flow):
        monkeypatch.setattr(module, "current_layout", lambda: layout)
    monkeypatch.setattr(settings, "TOUKA_PROJECTS_DIR", str(world.space))
    broker = RunnerBroker(
        monitor=monitor, layout_provider=lambda: layout, interpreter=fixed_interpreter
    )
    made = Session()
    monkeypatch.setattr(runner_broker, "acquire", broker.acquire)
    monkeypatch.setattr(terminal, "spawn_exec", made.spawn)
    monkeypatch.setattr(evidence, "spawn_exec", made.spawn)
    monkeypatch.setattr(EvolutionPathGuard, "get_clean_env", lambda: {"PATH": "/usr/bin"})

    async def _nothing_refused(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(isolation_policy, "project_refusal", _nothing_refused)
    monkeypatch.setattr(isolation_policy, "session_project_root", made.project)
    monkeypatch.setattr(terminal, "session_project_root", made.project)
    return made


def _effect(mode: str, level: str, *, present: bool = True) -> str:
    """決策表對一條要核准的指令怎麼判."""
    config = AuthPoliciesConfig(
        policies=SafetyRules(critical_blacklist=[]),
        tool_risk=ToolRiskConfig(default="dangerous", tools={}),
    )
    environment = {"auth_level": mode, "isolation": level, "human_present": present}
    return config.evaluate(
        PolicyContext(
            actor=ALICE, resource="pytest -q", action="terminal_execute", environment=environment
        )
    ).effect


def _context(*, present: bool = True) -> dict[str, Any]:
    here = {"resumable_stream": True, TURN_PRESENCE: never_lapses()} if present else {}
    return {"identity": ALICE, "session_id": "s1", **here}


async def _policy(call_id: str, tool: str = "execute_command") -> LevelDecision:
    return await isolation_policy.policy_level(
        ALICE, _context(), "s1", call_id, tool=tool, args=COMMAND
    )


@pytest.mark.parametrize("tool", ["execute_command", "verify"])
async def test_only_a_person_can_approve_these_commands(
    session: Session, world: World, tool: str
) -> None:
    session.root = world.around / "other"
    before = await _policy("c0", tool)
    assert [_effect(mode, before.level) for mode in ("Auto", "YOLO")] == ["REVIEW", "ALLOW"]
    session.root = world.around
    decision = await _policy("c1", tool)
    assert decision == CONTAINS
    assert [_effect(mode, decision.level) for mode in ("Manual", "Auto", "YOLO")] == [
        "CONFIRM", "HUMAN_ONLY", "HUMAN_ONLY",
    ]
    assert _effect("YOLO", decision.level, present=False) == "HUMAN_ONLY"


async def _approve_and_run(session: Session) -> tuple[CardIsolation, bool]:
    """跳卡、人照卡片核准、跑一條：回卡片，和那一條有沒有經過隔離的啟動器."""
    await _policy("c1")
    key = ConsentKey.of(ALICE, "s1", "c1")
    card = await approval_flow.card_isolation(key, "execute_command")
    assert card is not None and card.fallback is not None
    assert consent_ledger.grant(key, fallback=card.fallback, features=card.features)
    result = await terminal.execute_command(
        "ls", ALICE, auth_level="YOLO", _hitl_preapproved=True, session_id="s1",
        _call_id="c1", _ctx=_context(),
    )
    assert "[EXIT_CODE: 0]" in result, result
    ((*argv,),) = session.started
    return card, any(part.endswith("launcher.py") for part in argv)


async def test_the_card_says_why_and_the_approved_command_stays_in_landlock(
    session: Session, world: World
) -> None:
    """卡片寫原因與降級去處；核准的那一條照卡片在本機 Landlock 裡跑，專案資料夾整個給它."""
    session.root = world.around
    card, isolated = await _approve_and_run(session)
    assert (card.level, card.fallback, card.reason) == ("none", "landlock", CONTAINS_PROJECT_SPACE)
    assert "fs" in card.features and isolated
    scope = await agent_command.command_scope(
        ALICE, session.root, ExecutionGrant("none", Consent("x", "landlock", card.features))
    )
    drive = world.touka / "data" / "personal_drive" / "Alice"
    profile = await REAL_COMMAND_PROFILE(scope, drive)
    assert profile.ungranted == ()
    assert [rule.access for rule in profile.rules if rule.path == world.around] == ["rwx"]


@pytest.mark.parametrize(
    ("session", "reason"),
    [("landlock", PROTECTED_LOCATION), ("executor", "project_not_in_executor")],
    indirect=["session"],
)
async def test_the_workspace_root_runs_without_isolation_once_approved(
    session: Session, world: World, reason: str
) -> None:
    """登記工作區根本身的：卡片寫未隔離，核准的那一條用 Touka 自己的權限跑（文件照這個寫）."""
    session.root = world.root
    card, isolated = await _approve_and_run(session)
    assert (card.level, card.fallback, card.reason) == ("none", "direct", reason)
    assert not card.features and not isolated


@pytest.mark.parametrize("language", ["zh-TW", "en"])
def test_the_reason_has_wording_on_the_card(language: str) -> None:
    """後端的原因代碼在審批卡有說明：改了一邊的名字，另一邊要跟著改."""
    catalog = json.loads((_LOCALES / language / "translation.json").read_text(encoding="utf-8"))
    assert CONTAINS_PROJECT_SPACE in catalog["chat"]["tool_approval_card"]["isolation"]["reasons"]


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_a_command_nobody_approved_does_not_run(
    session: Session, world: World, mode: str
) -> None:
    """沒有政策的紀錄時照現在的層級：不跑、不落到舊的核准通道."""
    session.root = world.around
    result = await terminal.execute_command(
        "pytest -q", ALICE, auth_level=mode, session_id="s1", _call_id="c9", _ctx=_context()
    )
    assert "[EXIT_CODE" not in result and "error" in result
    assert session.started == []


# --- 執行前再看一次 ------------------------------------------------------------------------------


async def _grant_after(root: Path, grant: ExecutionGrant) -> ExecutionGrant:
    return (await agent_command.command_scope(ALICE, root, grant, attended=True)).grant


async def test_a_level_recorded_before_the_project_changed_is_not_reused(
    session: Session, world: World
) -> None:
    """審查員想的時候專案換到專用空間上層：不沿用政策當下的 landlock."""
    before = ExecutionGrant("landlock")
    assert (await _grant_after(world.around, before)).policy_level == "none"
    for folder in (world.around / "other", world.base / "elsewhere" / "app"):
        assert await _grant_after(folder, before) is before
    approved = ExecutionGrant("none", Consent("x", "landlock"))
    assert await _grant_after(world.around, approved) is approved


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
async def test_a_command_checked_for_another_project_does_not_run_here(
    session: Session, world: World, mode: str
) -> None:
    session.root = world.around / "other"
    assert await _policy("c2") == LANDLOCK
    session.root = world.around
    result = await terminal.execute_command(
        "ls", ALICE, auth_level=mode, _approved_by="auto_reviewer", session_id="s1",
        _call_id="c2", _ctx=_context(),
    )
    assert "[EXIT_CODE" not in result and "error" in result
    assert session.started == []


async def test_a_verification_command_checked_for_another_project_does_not_run(
    session: Session, world: World
) -> None:
    async def _allow(_cmd: str) -> None:
        return None

    async def _verify(root: Path) -> Any:
        bundle = await evidence.collect_evidence(
            artifact_refs=[], verification_cmd="pytest -q", test_log=None,
            artifact_root=isolation_policy.resource_manager.agent_drive(ALICE),
            command_gate=_allow, identity=ALICE, project_root=root,
            consent=lambda _cmd: ExecutionGrant("landlock"), still_attended=lambda: True,
        )
        return bundle.cmd_results[0]

    assert (await _verify(world.around / "other")).exit_code == 0
    assert (await _verify(world.around)).rejected_reason == evidence.NO_ISOLATED_ENVIRONMENT
    assert len(session.started) == 1
