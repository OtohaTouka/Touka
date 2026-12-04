"""回合卡片（ADR-0341 PR 3）：回合開始與結束各拍一次快照，送 ``turn_files``、存進 ``changedFiles``.

- 追蹤器在沙盒 tmp 用真的 git 建 repo（產品讀 ``.git``、不跑 git）。
- 串流泵與心跳的接法用假的追蹤器：正常結束與出錯時送，按停止時不比對、不送。
- 卡片不送給模型。
- 常數和前端 ``ToukaChat/src/lib/chat/turnFiles.ts`` 一字不差。
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    PersistedStreamAdmission,
    SavedResult,
    UiGenerationStopped,
)
from src.models.souls import SoulConfig
from src.routers import heartbeat
from src.services import dispatcher as dispatcher_mod
from src.services import git_read, git_turn_changes
from src.services.git_turn_changes import TurnFilesTracker, turn_files_tracker
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.project_root_gate import ProjectRootVerdict
from src.services.soul_service import SoulService
from src.services.stream_buffer_service import StreamBufferService
from src.utils import turn_files
from src.utils.async_db import SessionSnapshot, init_db_async, session_service
from src.utils.history_manager import TreeMessageManager
from src.utils.tool_records import annotate_history
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.turn_files import CHANGED_FILES_FIELD, TURN_FILES_EVENT, stored_turn_files

from tests.support.real_git import real_git

_FRONTEND = Path(__file__).resolve().parents[2] / "ToukaChat/src/lib/chat/turnFiles.ts"
_OID = re.compile(r"[0-9a-f]{40}")
HEAD = "a" * 40
EVENT: dict[str, Any] = {
    "type": TURN_FILES_EVENT, "project": "p1", "state": "ok", "base": HEAD, "head": HEAD,
    "commits": 0, "config_changed": False, "truncated": False, "approximate": False,
    "unlisted": 0,
    "files": [{"path": "game.js", "change": "modified", "additions": 2, "deletions": 1,
               "hash": "b" * 40}],
}  # fmt: skip


# --- 常數和前端一樣 --------------------------------------------------------------------------


def _frontend_value(name: str) -> Any:
    text = _FRONTEND.read_text("utf-8")
    found = re.search(rf"^(?:export )?const {name} = (.+?)(?: as const)?;", text, re.M)
    assert found, name
    raw = found.group(1).replace("'", '"')
    return json.loads(raw.replace("_", "") if raw[0].isdigit() else raw)


@pytest.mark.parametrize(
    "name",
    ["TURN_FILES_EVENT", "CHANGED_FILES_FIELD", "MAX_TURN_FILES", "MAX_TURN_COMMITS",
     "MAX_PATH_CHARS", "MAX_PROJECT_CHARS", "TURN_FILES_STATES", "FILE_CHANGES"],
)  # fmt: skip
def test_constants_are_identical_to_the_frontend(name):
    expected = getattr(turn_files, name)
    assert _frontend_value(name) == (list(expected) if isinstance(expected, tuple) else expected)


def test_git_read_uses_the_card_limits():
    assert (git_read.MAX_TURN_FILES, git_read.MAX_TURN_COMMITS) == (
        turn_files.MAX_TURN_FILES,
        turn_files.MAX_TURN_COMMITS,
    )


# --- 追蹤器（真的 git） ---------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path, monkeypatch):
    settings = ("init.defaultBranch=main", "core.autocrlf=false")
    git = real_git(monkeypatch, tmp_path / "home", settings)
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "a.txt").write_bytes(b"one\ntwo\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "base")
    return git, root


async def _finished(tracker: TurnFilesTracker) -> dict[str, Any] | None:
    await tracker.start()
    return await tracker.finish()


async def test_a_turn_that_changes_files_lists_them(repo):
    git, root = repo
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    (root / "a.txt").write_bytes(b"one\nTWO\nthree\n")
    (root / "new.txt").write_bytes(b"x\n")
    (root / ".env").write_bytes(b"TOKEN=hidden\n")
    event = await tracker.finish()
    head = git(root, "rev-parse", "HEAD").stdout.decode().strip()
    assert event is not None
    assert (event["type"], event["project"], event["state"]) == (TURN_FILES_EVENT, "p1", "ok")
    assert (event["base"], event["head"], event["commits"], event["config_changed"]) == (
        head,
        head,
        0,
        False,
    )
    shown = {f["path"]: (f["change"], f["additions"], f["deletions"]) for f in event["files"]}
    assert shown == {
        "a.txt": ("modified", 2, 1),
        "new.txt": ("added", 1, 0),
        ".env": ("added", None, None),
    }
    hashes = {f["path"]: f["hash"] for f in event["files"]}
    assert hashes[".env"] is None  # 隱藏檔沒有內容編號
    assert _OID.fullmatch(hashes["a.txt"]) and _OID.fullmatch(hashes["new.txt"])
    assert "reason" not in event
    assert stored_turn_files(event) == {k: v for k, v in event.items() if k != "type"}
    json.dumps(event, ensure_ascii=False, allow_nan=False).encode("utf-8")


async def test_a_turn_with_a_new_commit_counts_it(repo):
    git, root = repo
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    (root / "b.txt").write_bytes(b"b\n")
    git(root, "add", "b.txt")
    git(root, "commit", "-q", "-m", "during the turn")
    event = await tracker.finish()
    assert event is not None and event["commits"] == 1 and event["base"] != event["head"]


async def test_a_turn_that_changes_nothing_sends_no_card(repo):
    _git, root = repo
    assert await _finished(TurnFilesTracker("p1", str(root))) is None


async def test_no_project_and_no_git_send_no_card(tmp_path):
    assert await _finished(TurnFilesTracker()) is None
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "x.txt").write_bytes(b"x")
    assert await _finished(TurnFilesTracker("p1", str(plain))) is None


async def test_busy_at_either_end_says_so_instead_of_staying_silent(repo, monkeypatch):
    _git, root = repo
    full = git_read.MAX_PARALLEL_SNAPSHOTS
    monkeypatch.setitem(git_read._Slots.used, git_read.SNAPSHOTS, full)
    busy = await _finished(TurnFilesTracker("p1", str(root)))
    assert busy is not None
    assert (busy["state"], busy["commits"], busy["files"]) == (turn_files.BUSY, None, [])
    monkeypatch.setitem(git_read._Slots.used, git_read.SNAPSHOTS, 0)
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    monkeypatch.setitem(git_read._Slots.used, git_read.SNAPSHOTS, full)
    late = await tracker.finish()
    assert late is not None and late["state"] == turn_files.BUSY
    assert stored_turn_files(late) is not None


@pytest.mark.parametrize("state", [git_read.TOO_LARGE, git_read.TIMEOUT, git_read.UNSUPPORTED])
async def test_a_turn_that_could_not_be_compared_says_which_way(repo, monkeypatch, state):
    _git, root = repo
    found = AsyncMock(return_value=git_read.TurnChanges(state, "synthetic-reason"))
    monkeypatch.setattr(git_turn_changes.git_read, "compare_snapshots", found)
    event = await _finished(TurnFilesTracker("p1", str(root)))
    assert event is not None
    assert (event["state"], event["commits"], event["files"]) == (state, None, [])
    assert "synthetic-reason" not in json.dumps(event)


@pytest.mark.parametrize("state", [git_read.NO_GIT, git_read.OUTSIDE])
async def test_states_the_git_panel_already_explains_send_no_card(repo, monkeypatch, state):
    _git, root = repo
    found = AsyncMock(return_value=git_read.TurnChanges(state))
    monkeypatch.setattr(git_turn_changes.git_read, "compare_snapshots", found)
    assert await _finished(TurnFilesTracker("p1", str(root))) is None


async def test_the_tracker_uses_the_projects_shared_root_gate(monkeypatch):
    soul = AgentIdentity.for_role(agent_id="Alice", role="Owner")
    gate = AsyncMock(return_value=ProjectRootVerdict("/synthetic/root", True, None))
    monkeypatch.setattr(git_turn_changes, "check_project_root", gate)
    found = AsyncMock(return_value="p1")
    monkeypatch.setattr(git_turn_changes, "session_project_id", found)
    tracker = await turn_files_tracker({"project_id": "p1"}, "s1", soul)
    assert (tracker.project_id, tracker.root) == ("p1", "/synthetic/root")
    gate.assert_awaited_once_with("p1", soul, structural=True)
    gate.return_value = ProjectRootVerdict("/synthetic/root", True, "linked_root")
    assert (await turn_files_tracker({}, "s1", soul)).root is None
    found.return_value = None
    assert (await turn_files_tracker({}, "s1", soul)).root is None


# --- 存檔與驗證 ------------------------------------------------------------------------------


def test_the_collector_stores_the_card_on_the_reply():
    collector = ToolStepCollector()
    collector.feed(copy.deepcopy(EVENT))
    assert collector.node_fields() == {CHANGED_FILES_FIELD: stored_turn_files(EVENT)}
    assert not collector.stopped


def _bad_events() -> list[dict[str, Any]]:
    file = EVENT["files"][0]
    return [
        {**EVENT, "state": "weird"},
        {**EVENT, "base": "zz"},
        {**EVENT, "commits": -1},
        {**EVENT, "commits": True},
        {**EVENT, "commits": turn_files.MAX_TURN_COMMITS + 1},
        {**EVENT, "unlisted": "3"},
        {**EVENT, "truncated": "yes"},
        {**EVENT, "project": "p" * (turn_files.MAX_PROJECT_CHARS + 1)},
        {**EVENT, "files": "game.js"},
        {**EVENT, "files": [file] * (turn_files.MAX_TURN_FILES + 1)},
        {**EVENT, "files": [{**file, "path": 1}]},
        {**EVENT, "files": [{**file, "path": "x" * (turn_files.MAX_PATH_CHARS + 1)}]},
        {**EVENT, "files": [{**file, "change": "renamed"}]},
        {**EVENT, "files": [{**file, "additions": -1}]},
        {**EVENT, "files": [{**file, "hash": "B" * 40}]},
    ]


@pytest.mark.parametrize(
    "bad",
    _bad_events(),
    ids=lambda bad: next((key for key in bad if bad[key] != EVENT[key]), "files"),
)
def test_a_card_that_does_not_fit_the_shape_is_not_stored(bad):
    assert stored_turn_files(bad) is None
    collector = ToolStepCollector()
    collector.feed(bad)
    assert collector.node_fields() == {}


def test_the_card_never_reaches_the_model():
    node = {"role": "assistant", "content": "好了", CHANGED_FILES_FIELD: stored_turn_files(EVENT)}
    sent = annotate_history([{"role": "user", "content": "改一下"}, node])
    assert [m["content"] for m in sent] == ["改一下", "好了"]
    assert "game.js" not in json.dumps([m["content"] for m in sent], ensure_ascii=False)


# --- 網頁串流泵 ------------------------------------------------------------------------------


class _Tracker:
    def __init__(self, event: dict[str, Any] | None) -> None:
        self.event, self.started, self.finished = event, 0, 0

    async def start(self) -> None:
        self.started += 1

    async def finish(self) -> dict[str, Any] | None:
        self.finished += 1
        return copy.deepcopy(self.event)


UI_OWNER = AgentIdentity.for_role(agent_id="synthetic-owner", role="normal", is_human=True)


@pytest.fixture
async def ui(tmp_path, monkeypatch) -> StreamBufferService:
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: tmp_path / "test.db")
    await init_db_async()
    queue = InMemoryInterjectionQueue()
    monkeypatch.setattr(dispatcher_mod, "interjection_queue", queue)
    buffer = StreamBufferService(interjections=queue)
    monkeypatch.setattr(dispatcher_mod, "stream_buffer_service", buffer)
    monkeypatch.setattr(dispatcher_mod, "_maybe_trim_after_chat", AsyncMock())
    return buffer


async def _pump(buffer, tracker, *chunks: str, stop: BaseException | None = None):
    tree = {
        "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
        "currentId": "user",
    }
    assert await session_service.upsert_session("s1", "UI", tree, owner_user_id=UI_OWNER.agent_id)
    snapshot = await session_service.read_persistence_snapshot("s1", UI_OWNER)
    admission = PersistedStreamAdmission(
        mode="persistent",
        revision=snapshot.revision,
        user_parent_id="user",
        assistant_node_id="assistant",
    )
    entry = await buffer.create("s1", identity=UI_OWNER, admission=admission)

    async def generation():
        for chunk in chunks:
            yield chunk
        if stop is not None:
            raise stop

    await dispatcher_mod._pump_ui_stream(
        generation(), "s1", entry.stream_id, "m", UI_OWNER, admission, turn_files=tracker
    )
    saved = await session_service.read_persistence_snapshot("s1", UI_OWNER)
    sent = [json.loads(c[6:]) for c in entry.chunks if c.startswith("data: {")]
    cards = [event for event in sent if event.get("type") == TURN_FILES_EVENT]
    return entry.terminal, saved.session["messages"]["messages"].get("assistant", {}), cards


def _text(text: str) -> str:
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n"


async def test_the_stream_sends_the_card_and_saves_it_on_the_reply(ui):
    tracker = _Tracker(EVENT)
    terminal, node, cards = await _pump(ui, tracker, _text("改好了"))
    assert (tracker.started, tracker.finished) == (1, 1)
    assert cards == [EVENT]
    assert terminal.persistence.status == "saved"
    assert node[CHANGED_FILES_FIELD] == stored_turn_files(EVENT)


async def test_a_card_alone_still_saves_the_reply(ui):
    _terminal, node, cards = await _pump(ui, _Tracker(EVENT))
    assert cards == [EVENT] and node[CHANGED_FILES_FIELD] == stored_turn_files(EVENT)


async def test_no_card_when_nothing_changed(ui):
    _terminal, node, cards = await _pump(ui, _Tracker(None), _text("沒改"))
    assert cards == [] and CHANGED_FILES_FIELD not in node


@pytest.mark.parametrize("stop", [UiGenerationStopped("error"), RuntimeError("model broke")])
async def test_a_failed_generation_still_sends_the_card(ui, stop):
    tracker = _Tracker(EVENT)
    terminal, _node, cards = await _pump(ui, tracker, _text("改到一半"), stop=stop)
    assert terminal.generation == "error" and cards == [EVENT]


async def test_a_stopped_turn_is_not_compared(ui):
    tracker = _Tracker(EVENT)
    terminal, _node, cards = await _pump(
        ui, tracker, _text("停"), stop=UiGenerationStopped("cancelled")
    )
    assert terminal.generation == "cancelled"
    assert (tracker.started, tracker.finished, cards) == (1, 0, [])


@pytest.mark.parametrize("broken", ["snapshot", "compare_snapshots"])
async def test_a_card_that_fails_to_build_does_not_lose_the_reply(ui, monkeypatch, broken):
    ok = AsyncMock(return_value=git_read.Snapshot(git_read.OK))
    monkeypatch.setattr(git_turn_changes.git_read, "snapshot", ok)
    monkeypatch.setattr(git_turn_changes.git_read, broken, AsyncMock(side_effect=OSError("x")))
    tracker = TurnFilesTracker("p1", "/synthetic/root")
    terminal, node, cards = await _pump(ui, tracker, _text("改好了"))
    assert terminal.persistence.status == "saved" and node["content"] == "改好了"
    assert cards == []


# --- 心跳 ------------------------------------------------------------------------------------


async def _pulse(monkeypatch, tracker, *events: dict[str, Any]) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []

    async def _chunks():
        for event in events:
            yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

    async def _dispatch(**_kwargs: Any) -> Any:
        return MagicMock(body_iterator=_chunks())

    async def _save(_sid: str, _rev: str, changes: Any, _identity: Any) -> SavedResult:
        saved.append(copy.deepcopy(changes.messages))
        return SavedResult(status="saved", representation="full", revision="next")

    tree = TreeMessageManager.append_node(TreeMessageManager.create_empty_tree(), "user", "醒來")
    soul = object.__new__(SoulService)
    soul.get_soul_data = lambda _identity: ("靈魂", SoulConfig().model_dump())
    monkeypatch.setattr(
        heartbeat,
        "session_service",
        MagicMock(
            read_execution_snapshot=AsyncMock(
                return_value=SessionSnapshot({"id": "s", "title": "t", "messages": tree}, "rev")
            ),
            conditional_save_session=_save,
        ),
    )
    monkeypatch.setattr(heartbeat, "dispatch_request", _dispatch)
    monkeypatch.setattr(heartbeat, "autonomy_service", MagicMock())
    monkeypatch.setattr(heartbeat, "rhythm_service", MagicMock())
    monkeypatch.setattr(heartbeat, "soul_service", soul)
    monkeypatch.setattr(heartbeat, "turn_files_tracker", AsyncMock(return_value=tracker))
    identity = AgentIdentity.for_role(agent_id="Alice", role="Owner")
    await heartbeat._execute_single_pulse(
        "s", identity, "claude-sonnet-4-6", PipelineContext(), 1, 0.0, ""
    )
    return (
        []
        if not saved
        else [
            node
            for node in TreeMessageManager.get_linear_path(saved[-1])
            if node["role"] == "assistant"
        ]
    )


async def test_a_pulse_saves_its_card_on_its_reply(monkeypatch):
    tracker = _Tracker(EVENT)
    text = {"choices": [{"delta": {"content": "整理好了"}}]}
    assistants = await _pulse(monkeypatch, tracker, text)
    assert (tracker.started, tracker.finished) == (1, 1)
    assert [n[CHANGED_FILES_FIELD] for n in assistants] == [stored_turn_files(EVENT)]


async def test_a_stopped_pulse_is_not_compared(monkeypatch):
    tracker = _Tracker(EVENT)
    stopped = {"type": "turn_notice", "kind": "interrupted", "params": {}}
    assistants = await _pulse(monkeypatch, tracker, stopped)
    assert (tracker.started, tracker.finished) == (1, 0)
    assert all(CHANGED_FILES_FIELD not in n for n in assistants)
