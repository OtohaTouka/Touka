"""回合卡片（ADR-0341 PR 3）：回合開始與結束各拍一次快照，送 ``turn_files``、存進 ``changedFiles``.

- 追蹤器在沙盒 tmp 用真的 git 建 repo（產品讀 ``.git``、不跑 git）。
- 串流泵與心跳的接法用假的追蹤器：正常結束與出錯時送，按停止時不比對、不送。
- 卡片不送給模型。
- 常數和前端 ``ToukaChat/src/lib/chat/turnFiles.ts`` 一字不差。
"""

from __future__ import annotations

import asyncio
import contextlib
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
    IncognitoStreamAdmission,
    PersistedStreamAdmission,
    SavedResult,
    UiGenerationStopped,
)
from src.models.souls import SoulConfig
from src.routers import heartbeat
from src.services import dispatcher as dispatcher_mod
from src.services import git_read, git_turn_changes
from src.services.git_turn_changes import TurnFilesTracker, turn_files_tracker
from src.services.hooks import stopping
from src.services.interjection_queue import InMemoryInterjectionQueue
from src.services.project_root_gate import ProjectRootVerdict
from src.services.soul_service import SoulService
from src.services.stream_buffer_service import StreamBufferService
from src.utils import turn_files
from src.utils.async_db import SessionSnapshot, init_db_async, session_service
from src.utils.history_manager import TreeMessageManager
from src.utils.tool_records import annotate_history
from src.utils.tool_step_collector import ToolStepCollector
from src.utils.touka_dirs import SCAN_LIMIT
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
    assert stored_turn_files(event) is not None


_QUIET = [git_read.NO_GIT, git_read.OUTSIDE, git_read.UNSUPPORTED, git_read.TOO_LARGE]


@pytest.mark.parametrize("state", _QUIET)
async def test_a_project_that_was_already_unreadable_gets_no_card(monkeypatch, state):
    """開始和結束時都是這些狀態：畫面的 git 區已經說明，每則回覆都出一張只會吵（不比對）."""
    found = AsyncMock(return_value=git_read.Snapshot(state))
    monkeypatch.setattr(git_turn_changes.git_read, "snapshot", found)
    compare = AsyncMock()
    monkeypatch.setattr(git_turn_changes.git_read, "compare_snapshots", compare)
    assert await _finished(TurnFilesTracker("p1", "/synthetic/root")) is None
    compare.assert_not_awaited()


@pytest.mark.parametrize("state", _QUIET)
async def test_breaking_the_repo_during_the_turn_does_not_hide_the_turn(repo, monkeypatch, state):
    """開始時好好的、回合中刪了 .git 或寫了不支援的設定：照送，不能用這招藏起一整回合."""
    _git, root = repo
    found = AsyncMock(return_value=git_read.TurnChanges(state))
    monkeypatch.setattr(git_turn_changes.git_read, "compare_snapshots", found)
    event = await _finished(TurnFilesTracker("p1", str(root)))
    assert event is not None and event["state"] == state
    assert stored_turn_files(event) is not None


async def test_fixing_the_repo_during_the_turn_does_not_hide_the_turn(repo):
    """上一回合留下 Touka 不支援的設定（真 git 照常能用），這一回合改檔、commit 再改回來：照送."""
    git, root = repo
    git(root, "config", "core.repositoryformatversion", "1")
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    assert tracker._before is not None and tracker._before.state == git_read.UNSUPPORTED
    (root / "a.txt").write_bytes(b"one\nTWO\n")
    git(root, "commit", "-q", "-am", "hidden edit")
    git(root, "config", "core.repositoryformatversion", "0")
    event = await tracker.finish()
    assert event is not None and event["state"] == git_read.UNSUPPORTED
    assert stored_turn_files(event) is not None


async def test_bringing_git_back_during_the_turn_does_not_hide_the_turn(repo):
    """上一回合把 .git 搬走，這一回合搬回來、改檔：照送「有一段時間讀不到」."""
    _git, root = repo
    (root / ".git").rename(root / ".gitx")
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    (root / ".gitx").rename(root / ".git")
    (root / "a.txt").write_bytes(b"changed\n")
    event = await tracker.finish()
    assert event is not None and event["state"] == git_read.NO_GIT


async def test_rechecking_an_unreadable_start_when_busy_says_busy(monkeypatch):
    """開始時讀不了、結束時要再拍一次但名額滿了：不知道有沒有修好，說忙碌（不無聲）."""
    found = AsyncMock(side_effect=[git_read.Snapshot(git_read.NO_GIT), git_read.GitBusyError()])
    monkeypatch.setattr(git_turn_changes.git_read, "snapshot", found)
    event = await _finished(TurnFilesTracker("p1", "/synthetic/root"))
    assert event is not None and event["state"] == turn_files.BUSY


async def test_a_project_that_stays_too_large_does_not_pop_a_card_on_a_slow_recheck(monkeypatch):
    """開始時太大、結束時再拍到時限（數不到上限）：還是當成讀不了，一直太大的專案不偶爾跳卡片."""
    found = AsyncMock(
        side_effect=[git_read.Snapshot(git_read.TOO_LARGE), git_read.Snapshot(git_read.TIMEOUT)]
    )
    monkeypatch.setattr(git_turn_changes.git_read, "snapshot", found)
    assert await _finished(TurnFilesTracker("p1", "/synthetic/root")) is None


async def test_a_turn_that_only_commits_earlier_edits_still_gets_a_card(repo):
    """回合前就改好的檔，回合中只 commit：沒有檔被碰，但多了一個 commit."""
    git, root = repo
    (root / "a.txt").write_bytes(b"one\nTWO\n")
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    git(root, "commit", "-q", "-am", "commit the earlier edit")
    event = await tracker.finish()
    assert event is not None and (event["commits"], event["files"]) == (1, [])


async def test_hiding_a_new_file_with_info_exclude_is_reported(repo):
    """回合中在 .git/info/exclude 加一行再建那個檔：檔不列，但卡片說設定改了."""
    _git, root = repo
    tracker = TurnFilesTracker("p1", str(root))
    await tracker.start()
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes(b"secret.txt\n")
    (root / "secret.txt").write_bytes(b"x\n")
    event = await tracker.finish()
    assert event is not None and event["config_changed"] is True and event["files"] == []


def test_a_card_always_fits_what_is_stored():
    """太長的路徑不列、數進 unlisted；太長的專案編號不帶：整張不見就是無聲藏東西."""
    long_path = "d/" * 2100 + "x.txt"
    changes = git_read.TurnChanges(
        git_read.OK, base=HEAD, head=HEAD, commits=0,
        files=(
            git_read.TurnFile(long_path, "unreadable", None, None, None),
            git_read.TurnFile("game.js", "modified", 1, 1, "b" * 40),
        ),
    )  # fmt: skip
    project = "p" * (turn_files.MAX_PROJECT_CHARS + 1)
    event = git_turn_changes.turn_files_event(project, changes)
    assert event is not None
    assert [f["path"] for f in event["files"]] == ["game.js"]
    # 沒列的數進 unlisted（畫面說「名稱不安全或太長」）；不標 approximate（「有不讀的設定」）
    assert (event["unlisted"], event["approximate"], event["project"]) == (1, False, None)
    assert stored_turn_files(event) is not None


@pytest.mark.parametrize(
    "state", [git_read.OK, turn_files.BUSY, turn_files.FAILED, git_read.TIMEOUT, *_QUIET]
)
def test_every_state_a_card_can_have_is_stored(state):
    file = git_read.TurnFile("a.txt", "added", 1, 0, "c" * 40)
    changes = git_read.TurnChanges(state, "r", files=(file,) if state == git_read.OK else ())
    event = git_turn_changes.turn_files_event("p1", changes)
    assert event is not None and stored_turn_files(event) is not None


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
    # 閘門的掃描還沒完（一般使用者的靈魂，前景只等一下）：結束時再問，放行了說沒有比對，還沒完不送
    found.return_value = "p1"
    gate.return_value = ProjectRootVerdict("/synthetic/root", True, SCAN_LIMIT)
    pending = await turn_files_tracker({}, "s1", soul)
    await pending.start()
    gate.return_value = ProjectRootVerdict("/synthetic/root", True, None)
    late = await pending.finish()
    assert late is not None and late["state"] == git_read.TIMEOUT and late["project"] == "p1"
    gate.return_value = ProjectRootVerdict("/synthetic/root", True, SCAN_LIMIT)
    assert await _finished(await turn_files_tracker({}, "s1", soul)) is None
    # 解析出錯（例如帳號檔讀不了）：這一輪沒有卡片，照常進行
    found.return_value = "p1"
    gate.side_effect = RuntimeError("synthetic users file")
    broken = await turn_files_tracker({}, "s1", soul)
    assert broken.root is None and await _finished(broken) is None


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


class _Tracker(TurnFilesTracker):
    def __init__(self, event: dict[str, Any] | None) -> None:
        super().__init__("p1", "/synthetic/root")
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


async def _admit(buffer, *, incognito: bool = False):
    if incognito:
        admission: Any = IncognitoStreamAdmission(
            mode="incognito", user_parent_id="user", assistant_node_id="assistant"
        )
    else:
        tree = {
            "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
            "currentId": "user",
        }
        assert await session_service.upsert_session(
            "s1", "UI", tree, owner_user_id=UI_OWNER.agent_id
        )
        snapshot = await session_service.read_persistence_snapshot("s1", UI_OWNER)
        admission = PersistedStreamAdmission(
            mode="persistent", revision=snapshot.revision, user_parent_id="user",
            assistant_node_id="assistant",
        )  # fmt: skip
    return admission, await buffer.create("s1", identity=UI_OWNER, admission=admission)


def _cards(entry: Any) -> list[dict[str, Any]]:
    sent = [json.loads(c[6:]) for c in entry.chunks if c.startswith("data: {")]
    return [event for event in sent if event.get("type") == TURN_FILES_EVENT]


async def _pump(buffer, tracker, *chunks: str, stop: BaseException | None = None, **admit: Any):
    admission, entry = await _admit(buffer, **admit)

    async def generation():
        for chunk in chunks:
            yield chunk
        if stop is not None:
            raise stop

    await dispatcher_mod._pump_ui_stream(
        generation(), "s1", entry.stream_id, "m", UI_OWNER, admission, turn_files=tracker
    )
    saved = await session_service.read_persistence_snapshot("s1", UI_OWNER)
    messages = saved.session["messages"]["messages"] if saved.session else {}
    return entry.terminal, messages.get("assistant", {}), _cards(entry)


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
async def test_a_card_that_fails_to_build_says_so_and_keeps_the_reply(ui, monkeypatch, broken):
    """拍快照或比對時意外出錯：卡片說比對出錯（不無聲，不然出錯就能藏掉一回合），回覆照存."""
    ok = AsyncMock(return_value=git_read.Snapshot(git_read.OK))
    monkeypatch.setattr(git_turn_changes.git_read, "snapshot", ok)
    monkeypatch.setattr(git_turn_changes.git_read, broken, AsyncMock(side_effect=OSError("x")))
    tracker = TurnFilesTracker("p1", "/synthetic/root")
    terminal, node, cards = await _pump(ui, tracker, _text("改好了"))
    assert terminal.persistence.status == "saved" and node["content"] == "改好了"
    assert [card["state"] for card in cards] == [turn_files.FAILED]
    assert node["changedFiles"]["state"] == turn_files.FAILED


async def test_a_card_that_fails_to_send_still_ends_the_turn(ui):
    tracker = _Tracker(EVENT)
    tracker.finish = AsyncMock(side_effect=RuntimeError("synthetic"))
    terminal, node, cards = await _pump(ui, tracker, _text("改好了"))
    assert terminal.persistence.status == "saved" and node["content"] == "改好了"
    assert cards == []


async def test_an_incognito_turn_shows_the_card_without_storing_it(ui):
    terminal, node, cards = await _pump(ui, _Tracker(EVENT), _text("改好了"), incognito=True)
    assert cards == [EVENT] and node == {}
    assert (terminal.persistence.status, terminal.persistence.reason) == ("skipped", "incognito")


async def test_the_real_stop_cancels_the_turn_without_comparing(ui):
    """網頁的停止是取消串流泵的工作（``stream_buffer_service.cancel``）：不比對、不送."""
    tracker = _Tracker(EVENT)
    admission, entry = await _admit(ui)
    release = asyncio.Event()

    async def generation():
        yield _text("halfway")
        await release.wait()

    task = asyncio.create_task(
        dispatcher_mod._pump_ui_stream(
            generation(), "s1", entry.stream_id, "m", UI_OWNER, admission, turn_files=tracker
        )
    )
    ui.attach_task("s1", task, stream_id=entry.stream_id)
    for _ in range(500):  # 等到已經在生成（最多 5 秒）
        if any("halfway" in chunk for chunk in entry.chunks):
            break
        await asyncio.sleep(0.01)
    assert await ui.cancel("s1", stream_id=entry.stream_id)
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert (tracker.started, tracker.finished, _cards(entry)) == (1, 0, [])
    assert entry.terminal.generation == "cancelled"


async def test_a_turn_cancelled_while_comparing_still_ends_its_stream(ui):
    """結束時的比對（最多 3 秒）中被取消：串流照取消收尾，不存那一輪，不留下沒收尾的串流."""
    comparing, never = asyncio.Event(), asyncio.Event()

    class _Slow(_Tracker):
        async def finish(self) -> dict[str, Any] | None:
            comparing.set()
            await never.wait()
            return None

    tracker = _Slow(EVENT)
    admission, entry = await _admit(ui)

    async def generation():
        yield _text("done")

    task = asyncio.create_task(
        dispatcher_mod._pump_ui_stream(
            generation(), "s1", entry.stream_id, "m", UI_OWNER, admission, turn_files=tracker
        )
    )
    await asyncio.wait_for(comparing.wait(), 5)
    task.cancel()  # 不經 stream_buffer_service.cancel（例如關機）：串流要自己收尾
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert entry.terminal is not None and entry.terminal.generation == "cancelled"
    saved = await session_service.read_persistence_snapshot("s1", UI_OWNER)
    assert "assistant" not in saved.session["messages"]["messages"]


async def test_a_failure_before_generating_does_not_compare(ui, monkeypatch):
    """還沒開始生成就失敗（例如讀不了對話）：沒有拍快照，也不送假的「忙碌」."""
    tracker = _Tracker(EVENT)
    admission, entry = await _admit(ui)
    broken = MagicMock(read_persistence_snapshot=AsyncMock(side_effect=RuntimeError("db")))
    monkeypatch.setattr(dispatcher_mod, "session_service", broken)

    async def generation():
        yield _text("不會到這裡")

    await dispatcher_mod._pump_ui_stream(
        generation(), "s1", entry.stream_id, "m", UI_OWNER, admission, turn_files=tracker
    )
    assert (tracker.started, tracker.finished, _cards(entry)) == (0, 0, [])
    assert entry.terminal.generation == "error"


# --- 心跳 ------------------------------------------------------------------------------------


async def _pulse(
    monkeypatch, tracker, *events: dict[str, Any], ctx: PipelineContext | None = None
) -> list[dict[str, Any]]:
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
        "s", identity, "claude-sonnet-4-6", ctx or PipelineContext(), 1, 0.0, ""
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


async def test_a_pulse_stopped_during_the_run_is_not_compared(monkeypatch):
    """停止後同一對話的下一則請求清掉旗標，迴圈看不到、不送中斷的小提示；這次執行的停止記錄照樣算."""
    monkeypatch.setattr(stopping.rhythm_service, "stop_count", lambda _session_id: 1)
    tracker = _Tracker(EVENT)
    ctx = PipelineContext()
    ctx[stopping.STOP_BASELINE_KEY] = 0
    text = {"choices": [{"delta": {"content": "做完了"}}]}
    assistants = await _pulse(monkeypatch, tracker, text, ctx=ctx)
    assert (tracker.started, tracker.finished) == (1, 0)
    assert all(CHANGED_FILES_FIELD not in n for n in assistants)
