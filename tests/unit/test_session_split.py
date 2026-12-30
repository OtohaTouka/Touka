"""手動切分由後端做（ADR-0264 修訂）：較早的搬進舊對話庫，留下最近幾輪.

最重要的一件事是一則都不能少：切完後「存檔裡的＋舊對話庫裡的」等於切之前的全部；任何一種擋下或
失敗，存檔一個字都沒變。經 HTTP 打 router，對話資料庫與舊對話庫都是沙盒裡真的 SQLite。
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from memory_server.services.legacy_sync import LegacySyncService
from memory_server.services.manager import MemoryManager, VaultPathRefusedError
from memory_server.utils.zone_paths import is_zone_segment
from src.config import MAX_REQUEST_BODY_BYTES
from src.main import app as main_app
from src.models.identity import AgentIdentity
from src.models.session_persistence import SessionChanges, UnknownResult
from src.routers import ui_split
from src.services import (
    destructive_ops,
    home_handover,
    reply_in_flight,
    session_split,
    sliding_window_service,
)
from src.services.chat_trim_wait import closing_saves
from src.services.identity_router import get_verified_identity
from src.services.soul_prelude_service import prelude_agent, trim_note
from src.utils import async_db, turn_records_db
from src.utils.soul_prelude_db import list_live_segments
from src.utils.turn_records_db import TurnRecord

from tests.support.session_scope import ADMIN, DEBUG, HUMAN, A, B, C, raw_row, seed
from tests.support.session_scope import scope_db as scope_db
from tests.support.whole_messages import archived, expected_whole, whole_messages
from tests.unit.test_tree_cut import _tangled

pytestmark = pytest.mark.usefixtures("scope_db")

service = async_db.session_service
sliding = sliding_window_service.sliding_window_service
MIB = 1024 * 1024
_AT = 1_778_601_600_000
OUTSIDER = AgentIdentity.for_role("other-human", "normal", is_human=True, owned_agents=[C.agent_id])
ADMIN_ASSUMED = AgentIdentity(agent_id=A.agent_id, human_role="admin", is_human=False)
SOUL_TOKEN = AgentIdentity.for_role(agent_id=A.agent_id, role="Base")


@pytest.fixture(autouse=True)
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """真的歸檔，寫在 ``tmp_path/legacy/<靈魂>``；名字不能當資料夾時照真的那樣拒絕."""
    root = tmp_path / "legacy"

    def folder(identity: AgentIdentity, resource_proxy: Any = None) -> Path:
        if not is_zone_segment(identity.agent_id):
            raise VaultPathRefusedError
        return root / identity.agent_id

    memory = create_autospec(MemoryManager, instance=True)
    memory.get_legacy_dir.side_effect = folder
    manager = MagicMock()
    manager.get_legacy_sync_service.return_value = LegacySyncService(memory)
    monkeypatch.setattr(sliding_window_service, "get_manager", lambda: manager)
    # 別的測試跑完就關掉事件迴圈，等到一半的收尾保存還登記著，同名的對話會看起來一直在忙
    monkeypatch.setattr(closing_saves, "_waiting", {})
    return root


def _chat(
    rounds: int, *, size: int = 10, text: str = "x", versions: int = 0, big_versions: int = 0
) -> dict[str, Any]:
    """``rounds`` 輪；每則 ``size`` 個字；``versions`` 是最後一則另外幾個沒走的版本."""
    nodes: dict[str, Any] = {}
    last = None
    for index in range(rounds):
        for role in ("user", "assistant"):
            key = f"{role[0]}{index}"
            nodes[key] = {"id": key, "role": role, "content": text * size, "parentId": last,
                          "childrenIds": [], "timestamp": _AT + len(nodes)}
            if last:
                nodes[last]["childrenIds"].append(key)
            last = key
    for index in range(versions):
        key, parent = f"v{index}", nodes[last]["parentId"]
        nodes[key] = {"id": key, "role": "assistant", "content": text * big_versions,
                      "parentId": parent, "childrenIds": [], "timestamp": _AT + index}
        nodes[parent]["childrenIds"].append(key)
    return {"messages": nodes, "currentId": last}


def _client(identity: AgentIdentity | None) -> AsyncClient:
    app = FastAPI()
    app.include_router(ui_split.router, prefix="/v1")
    app.dependency_overrides[get_verified_identity] = lambda: identity
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _press(
    who: AgentIdentity | None = HUMAN, *, sid: str = "chat", **body: Any
) -> tuple[int, Any]:
    """按一次「切分」：成功回（200, 內容），擋下回（狀態, 代碼）."""
    async with _client(who) as client:
        response = await client.post(f"/v1/ui/sessions/{sid}/split", json=body)
    payload = response.json()
    assert "folder" not in response.text  # 不說出伺服器上的路徑
    assert "legacy" not in response.text
    if response.status_code == 200:
        return 200, payload
    return response.status_code, payload["detail"]["code"]


def _split(moved: int, kept: int) -> tuple[int, Any]:
    said = {"status": "split", "moved_rounds": moved, "kept_rounds": kept, "to_soul": True}
    return 200, said


async def _tree(sid: str = "chat") -> dict[str, Any]:
    row = await raw_row(sid)
    assert row is not None
    return json.loads(row["messages"])


def _moved(vault: Path, soul: str = A.agent_id) -> dict[str, dict[str, Any]]:
    database = vault / soul / "legacy_history.db"
    return archived(database) if database.exists() else {}


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


async def _refused(vault: Path, expected: tuple[int, str], **press: Any) -> None:
    """按下去回 ``expected``，而且存檔與舊對話庫都沒動."""
    before = await raw_row(press.get("sid", "chat"))
    assert await _press(**press) == expected
    assert await raw_row(press.get("sid", "chat")) == before
    assert list(vault.rglob("*.db")) == []


# ── 一則都不能少 ───────────────────────────────────────────────────────────────


async def test_after_a_split_every_message_is_still_somewhere(vault: Path) -> None:
    """照片、長的工具結果、改過的回覆原本寫的、分支、第二個起點、孤兒、繞圈的：兩邊合起來等於全部，一字不差."""
    tree = _chat(40)
    asked, reply = whole_messages()
    tree["messages"]["u0"].update(attachment=asked["attachment"], origin="touch")
    tree["messages"]["a0"].update(
        steps=[{**reply["steps"][0], "result": {"text": "長結果" * 20_000}}], thinking="想",
        replacedContent=reply["replacedContent"],
    )
    # 掛在搬走那段、留下那段的分支，和掛在哪裡都不是的
    for key, parent in (("old-version", "u1"), ("new-version", "u39"), ("root2", None),
                        ("orphan", "gone"), ("loop1", "loop2"), ("loop2", "loop1")):
        tree["messages"][key] = {"id": key, "role": "assistant", "content": key,
                                 "parentId": parent, "childrenIds": [], "timestamp": _AT}
    await seed(tree=tree)

    assert await _press() == _split(10, 30)

    kept, moved = (await _tree())["messages"], _moved(vault)
    assert sorted([*kept, *moved]) == sorted(tree["messages"])
    assert {"old-version", "root2", "orphan", "loop1", "loop2"} < set(moved)
    assert "new-version" in kept
    for key, stored in moved.items():
        assert stored == expected_whole(tree["messages"][key], archived_cut="split")
    for key, node in kept.items():
        was = tree["messages"][key]
        assert {**node, "parentId": was["parentId"], "childrenIds": None} == {
            **was, "childrenIds": None
        }
    assert (await _tree())["currentId"] == "a39"


async def test_what_a_split_moves_keeps_its_full_record_unmarked(vault: Path) -> None:
    """搬走的那幾則不是他刪的（ADR-0382）：完整紀錄留著、沒有移除標記."""
    await seed(tree=_chat(40))
    async with async_db.get_async_db() as db:
        await turn_records_db.add(
            db, [TurnRecord("chat", node, "step", None, "c", "t", 1, 1, b"x")
                 for node in ("a0", "a39")],
        )  # fmt: skip
        await db.commit()

    assert await _press() == _split(10, 30)

    assert "a0" in _moved(vault) and "a0" not in (await _tree())["messages"]
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT node_id, removed_at_ms FROM turn_records ORDER BY id")
        assert [tuple(row) for row in await cursor.fetchall()] == [("a0", None), ("a39", None)]


async def test_a_tangled_tree_loses_nothing(vault: Path) -> None:
    tree = _tangled()
    for node in tree["messages"].values():
        node["content"] = "x" * 700_000  # 整棵超過留得下的，只留最後幾輪
    await seed(tree=tree)

    status, body = await _press()

    assert (status, body["status"]) == (200, "split")
    assert sorted([*(await _tree())["messages"], *_moved(vault)]) == sorted(tree["messages"])


async def test_what_is_below_the_current_place_stays(vault: Path) -> None:
    """按箭頭停在中間：底下還沒走的整個跟著留下，切完還停在同一則."""
    tree = {**_chat(40), "currentId": "a34"}
    await seed(tree=tree)

    assert await _press() == _split(5, 30)

    now = await _tree()
    assert now["currentId"] == "a34"
    assert {"u35", "a39"} <= set(now["messages"])
    assert sorted([*now["messages"], *_moved(vault)]) == sorted(tree["messages"])


# ── 切多少 ─────────────────────────────────────────────────────────────────────


async def test_a_short_but_heavy_chat_can_be_split(vault: Path) -> None:
    """3 輪、每則一張 1.6 MB 的照片：以前「不到 30 則」切不動，現在切得動."""
    await seed(tree=_chat(3, size=1_600_000))
    assert await _press() == _split(1, 2)
    assert _json_bytes(await _tree()) <= 8 * MIB
    assert set(_moved(vault)) == {"u0", "a0"}


async def test_room_is_made_for_what_has_not_been_sent_yet() -> None:
    """存檔 7.5 MB、10 輪，網頁上還有 4 MB 沒送出去：留下的加上那 4 MB 要放得進上限."""
    await seed(tree=_chat(10, size=375_000))
    status, body = await _press(pending_bytes=4 * MIB)
    assert (status, body["status"]) == (200, "split")
    assert _json_bytes(await _tree()) + 4 * MIB <= MAX_REQUEST_BODY_BYTES


async def test_size_is_counted_in_bytes_not_characters() -> None:
    """全中文：380 萬字是 11 MB 多；照字數算會以為放得下."""
    await seed(tree=_chat(5, size=380_000, text="字"))
    status, body = await _press()
    assert (status, body["status"]) == (200, "split")
    assert _json_bytes(await _tree()) <= 8 * MIB


async def test_the_last_round_may_use_all_the_room_there_is() -> None:
    """最近一輪自己就 9 MB：比平常留的多，但放得進上限，還是切."""
    tree = _chat(3)
    tree["messages"]["a2"]["content"] = "x" * 9_000_000
    await seed(tree=tree)
    assert await _press() == _split(2, 1)


async def test_versions_not_taken_stay_when_they_still_fit(vault: Path) -> None:
    """最後一輪連同沒走的版本約 9 MB：比平常留的多，但放得進上限，版本都留著."""
    await seed(tree=_chat(3, versions=2, big_versions=4_500_000))
    assert await _press() == _split(2, 1)
    assert set((await _tree())["messages"]) == {"u2", "a2", "v0", "v1"}
    assert set(_moved(vault)) == {"u0", "a0", "u1", "a1"}


async def test_versions_not_taken_go_too_when_the_last_round_is_full_of_them(vault: Path) -> None:
    """最後一則重新產生了好幾次、每次都很大：只留走的那一版，其他版本搬走."""
    await seed(tree=_chat(2, versions=3, big_versions=4_000_000))
    assert await _press() == _split(1, 1)
    assert set((await _tree())["messages"]) == {"u1", "a1"}
    assert set(_moved(vault)) == {"u0", "a0", "v0", "v1", "v2"}


@pytest.mark.parametrize(
    ("tree", "pending"),
    [
        (_chat(3, size=5_200_000), 0),  # 最近一輪就放不下
        (_chat(3), MAX_REQUEST_BODY_BYTES),
        (_chat(3), MAX_REQUEST_BODY_BYTES * 50),
        (_chat(40), MAX_REQUEST_BODY_BYTES - 10),
        ({"messages": {"u": {"id": "u", "role": "user", "content": "x" * 11_000_000,
                             "parentId": None}}, "currentId": "u"}, 0),  # 一輪都還沒有
    ],
    ids=["last-round", "nothing-fits", "way-over", "almost-nothing-fits", "no-round"],
)
async def test_nothing_moves_when_it_would_not_fit_anyway(
    vault: Path, tree: dict[str, Any], pending: int
) -> None:
    await seed(tree=tree)
    before = await raw_row()
    status, body = await _press(pending_bytes=pending)
    assert (status, body["status"], body["moved_rounds"]) == (200, "too_large", 0)
    assert await raw_row() == before
    assert list(vault.rglob("*.db")) == []


@pytest.mark.parametrize(
    "tree",
    [
        _chat(30),
        _chat(1, size=4_500_000),  # 超過平常留的大小，但只有一輪、又放得下
        {"messages": {}, "currentId": None},
        {"messages": {"u": {"id": "u", "role": "user", "content": "x" * 9_000_000,
                            "parentId": None}}, "currentId": "u"},
    ],
    ids=["thirty", "one-round", "empty", "no-round"],
)
async def test_a_chat_that_does_not_need_it_is_left_alone(
    vault: Path, tree: dict[str, Any]
) -> None:
    await seed(tree=tree)
    before = await raw_row()
    status, body = await _press()
    assert (status, body["status"], body["moved_rounds"]) == (200, "not_needed", 0)
    assert await raw_row() == before
    assert list(vault.rglob("*.db")) == []


# ── 誰可以切、切進哪裡 ─────────────────────────────────────────────────────────


def test_route_registered_under_v1_and_root() -> None:
    routes = {
        (route.path, method)
        for route in main_app.routes
        for method in getattr(route, "methods", None) or ()
    }
    for prefix in ("/v1", ""):
        assert (f"{prefix}/ui/sessions/{{session_id}}/split", "POST") in routes
        assert (f"{prefix}/ui/sessions/legacy/export", "POST") not in routes


def test_without_a_login_it_is_401() -> None:
    """正式的 app、不替換身分：沒有登入卡就進不來（禁令 16）."""
    response = TestClient(main_app, client=("8.8.8.8", 1)).post(
        "/v1/ui/sessions/chat/split", json={}
    )
    assert response.status_code == 401


@pytest.mark.parametrize("who", [OUTSIDER, None, ADMIN_ASSUMED, SOUL_TOKEN, DEBUG])
async def test_others_and_agent_identities_are_403(
    vault: Path, who: AgentIdentity | None
) -> None:
    await seed(tree=_chat(40))
    await _refused(vault, (403, "AUTH_PERMISSION_DENIED"), who=who)


async def test_a_missing_chat_is_404_and_makes_no_lock(vault: Path) -> None:
    assert await _press(sid="nobody") == (404, "SESSION_NOT_FOUND")
    assert "nobody" not in async_db._trim_locks


async def test_the_owner_of_a_chat_whose_soul_went_to_someone_else(vault: Path) -> None:
    """對話還是他的，靈魂已經不是：不能往別人的舊對話庫寫東西."""
    await seed(identity=C, tree=_chat(40))
    await _refused(vault, (409, "SESSION_SPLIT_UNAVAILABLE"))


async def test_a_token_that_cannot_drive_the_soul_is_refused(vault: Path) -> None:
    """帳號清單說可以、這張登入卡說不行（剛轉走）：兩道都要過."""
    stale = HUMAN.model_copy(update={"owned_agents": [B.agent_id]})
    allowed = pytest.MonkeyPatch()
    allowed.setattr(session_split, "can_access_session", lambda *_a: True)
    try:
        await seed(tree=_chat(40))
        await _refused(vault, (409, "SESSION_SPLIT_UNAVAILABLE"), who=stale)
    finally:
        allowed.undo()


async def _seed_unbound(agent_id: str | None, tree: dict[str, Any]) -> None:
    await seed(tree=tree)
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = ? WHERE id = 'chat'", (agent_id,))
        await db.commit()


async def test_an_ordinary_model_can_still_be_split_by_an_admin(vault: Path) -> None:
    await _seed_unbound("plain-model", _chat(40))
    status, body = await _press(ADMIN)
    assert (status, body["status"]) == (200, "split")
    assert body["to_soul"] is False  # 一般模型不會自己查舊對話，網頁不能說「靈魂要查才看得到」
    assert len(_moved(vault, "plain-model")) == 20


async def test_a_model_the_owner_of_the_chat_may_not_use(vault: Path) -> None:
    """對話是他的，綁的模型不是他能用的（例如別人的自訂模型）：靈魂那道不會查，靠這一道."""
    await _seed_unbound("plain-model", _chat(40))
    await _refused(vault, (409, "SESSION_SPLIT_UNAVAILABLE"))


@pytest.mark.parametrize("bound", ["ollama/llama3:8b", None])
async def test_a_chat_with_no_folder_to_move_to(vault: Path, bound: str | None) -> None:
    await _seed_unbound(bound, _chat(40))
    await _refused(vault, (409, "SESSION_SPLIT_UNAVAILABLE"), who=ADMIN)


@pytest.mark.parametrize("body", [{"revision": "r"}, {"agent_id": "ScopeB"}, {"pending_bytes": -1}])
async def test_the_page_cannot_say_which_version_or_whose(
    vault: Path, body: dict[str, Any]
) -> None:
    await seed(tree=_chat(40))
    await _refused(vault, (422, "VALIDATION_ERROR"), **body)


async def test_it_goes_under_the_soul_the_chat_belongs_to(vault: Path) -> None:
    """舊寫法的編號（有前綴）也歸到正式編號底下."""
    await _seed_unbound(f"ToukaSoul{A.agent_id}", _chat(40))
    status, _ = await _press()
    assert status == 200
    assert [path.parent.name for path in vault.rglob("*.db")] == [A.agent_id]


# ── 擋：存檔與舊對話庫都沒動 ───────────────────────────────────────────────────


async def test_the_old_home_is_refused(vault: Path) -> None:
    await seed("chat", tree=_chat(40))
    await seed("next")
    assert await service.set_home("chat", A, True)
    await service.check_old_home("chat", mark_started=True, requester=None)
    assert await service.set_home("next", A, True)
    await _refused(vault, (409, "SESSION_OLD_HOME_READ_ONLY"))


async def test_a_soul_being_reset_is_refused(vault: Path) -> None:
    await seed(tree=_chat(40))
    destructive_ops.hold(A)
    try:
        await _refused(vault, (409, "AGENT_RESET_IN_PROGRESS"))
    finally:
        destructive_ops.release(A)


_TURN_RUNNING = (409, "SESSION_TURN_RUNNING")


async def test_a_running_web_reply_is_refused(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(tree=_chat(40))
    monkeypatch.setattr(
        home_handover.stream_buffer_service, "is_busy", lambda sid, **_: sid == "chat"
    )
    await _refused(vault, _TURN_RUNNING)


async def test_a_running_heartbeat_is_refused(vault: Path) -> None:
    await seed(tree=_chat(3))  # 短的也先說在忙，不說「不需要切」
    destructive_ops.start_heartbeat(A, "chat")
    try:
        await _refused(vault, _TURN_RUNNING)
    finally:
        destructive_ops.end_heartbeat(A, "chat")


async def test_a_running_bot_reply_is_refused(vault: Path) -> None:
    await seed(tree=_chat(40))
    with reply_in_flight.replying("chat"):
        await _refused(vault, _TURN_RUNNING)


async def test_a_closing_save_still_waiting_is_refused(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(tree=_chat(40))
    monkeypatch.setattr(closing_saves, "is_waiting", lambda sid: sid == "chat")
    await _refused(vault, _TURN_RUNNING)


async def test_it_does_not_queue_behind_a_trim(vault: Path) -> None:
    """剪家寫摘要可能要一分鐘：直接說在忙，不讓人等."""
    await seed(tree=_chat(40))
    async with sliding.hold("chat"):
        await _refused(vault, _TURN_RUNNING)


@pytest.mark.parametrize("begins", ["reset", "heartbeat"])
async def test_trouble_that_starts_while_choosing_archives_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch, begins: str
) -> None:
    """查過忙碌之後、歸檔之前才開始：不能先存一份，正在刪除的靈魂會又長出舊對話庫."""
    await seed(tree=_chat(40))
    real = session_split._choose

    def choose(*args: Any) -> Any:
        if begins == "reset":
            destructive_ops.stop_heartbeats(A)
        else:
            destructive_ops.start_heartbeat(A, "chat")
        return real(*args)

    monkeypatch.setattr(session_split, "_choose", choose)
    expected = (409, "AGENT_RESET_IN_PROGRESS") if begins == "reset" else _TURN_RUNNING
    try:
        await _refused(vault, expected)
    finally:
        destructive_ops.end_heartbeat(A, "chat")


@pytest.mark.parametrize(
    ("bound", "expected"),
    [(None, (409, "SESSION_SPLIT_UNAVAILABLE")), (B.agent_id, (403, "SESSION_SCOPE_MISMATCH"))],
)
async def test_a_home_whose_records_disagree_archives_nothing(
    vault: Path, bound: str | None, expected: tuple[int, str]
) -> None:
    """家的主人和對話綁的對象對不起來（資料壞了）：存回一定不成，就不要先搬一份."""
    await seed(tree=_chat(40))
    assert await service.set_home("chat", A, True)
    async with async_db.get_async_db() as db:
        await db.execute("UPDATE user_sessions SET agent_id = ? WHERE id = 'chat'", (bound,))
        await db.commit()
    await _refused(vault, expected)


# ── 歸檔之後、存回之前才出事 ───────────────────────────────────────────────────


@pytest.fixture
def after_archiving(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """歸檔做完、還沒存回時跑清單裡的事."""
    steps: list[Any] = []
    real = sliding_window_service.archive_cut

    def archive(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        for step in steps:
            step()
        return result

    monkeypatch.setattr(session_split, "archive_cut", archive)
    return steps


async def test_a_heartbeat_that_starts_meanwhile_keeps_the_chat(
    after_archiving: list[Any],
) -> None:
    await seed(tree=_chat(40))
    before = await raw_row()
    after_archiving.append(lambda: destructive_ops.start_heartbeat(A, "chat"))
    try:
        assert await _press() == _TURN_RUNNING
        assert await raw_row() == before
    finally:
        destructive_ops.end_heartbeat(A, "chat")


async def test_a_reply_that_starts_meanwhile_keeps_the_chat(
    after_archiving: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(tree=_chat(40))
    before = await raw_row()
    after_archiving.append(
        lambda: monkeypatch.setattr(
            home_handover.stream_buffer_service, "is_busy", lambda _sid, **_: True
        )
    )
    assert await _press() == _TURN_RUNNING
    assert await raw_row() == before


async def test_a_reset_that_starts_meanwhile_keeps_the_chat(after_archiving: list[Any]) -> None:
    await seed(tree=_chat(40))
    before = await raw_row()
    after_archiving.append(lambda: destructive_ops.stop_heartbeats(A))
    assert await _press() == (409, "AGENT_RESET_IN_PROGRESS")
    assert await raw_row() == before


async def _in_loop(after_archiving: list[Any], work: Any) -> None:
    loop = asyncio.get_running_loop()
    after_archiving.append(lambda: asyncio.run_coroutine_threadsafe(work(), loop).result(10))


@pytest.mark.parametrize("replaced", [False, True])
async def test_a_home_no_longer_home_keeps_the_chat(
    after_archiving: list[Any], replaced: bool
) -> None:
    """家標記不算進版本：歸檔之後才取消家、換了家，也不能照家的樣子存回去."""
    tree = _chat(40)
    await seed("chat", tree=tree)
    await seed("next")
    assert await service.set_home("chat", A, True)

    async def leave() -> None:
        if replaced:
            await service.check_old_home("chat", mark_started=True, requester=None)
        await service.set_home("next" if replaced else "chat", A, replaced)

    await _in_loop(after_archiving, leave)
    assert await _press() == (500, "SESSION_SAVE_FAILED")
    assert await _tree() == tree
    if replaced:
        assert await _press() == (409, "SESSION_OLD_HOME_READ_ONLY")  # 再按一次就說得出原因


async def test_when_the_save_may_have_happened_it_never_says_nothing_moved(
    after_archiving: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """結果不明又剛好有回合開始：只能說「沒有確認」，說「正在回覆」等於保證對話沒動."""
    await seed(tree=_chat(40))

    async def unsure(*_args: Any, **_kwargs: Any) -> UnknownResult:
        destructive_ops.start_heartbeat(A, "chat")
        return UnknownResult(status="unknown", error_code=1307)

    monkeypatch.setattr(service, "conditional_save_session", unsure)
    try:
        assert await _press() == (500, "SESSION_SAVE_FAILED")
    finally:
        destructive_ops.end_heartbeat(A, "chat")


async def test_a_save_meanwhile_wins_and_a_second_press_adds_no_copy(
    vault: Path, after_archiving: list[Any]
) -> None:
    """歸檔好了、存回時版本已經變了：對話是別人存的那份；再按一次成功、舊對話庫不多一份."""
    tree = _chat(40)
    await seed(tree=tree)

    async def rename() -> None:
        snapshot = await service.read_persistence_snapshot("chat", HUMAN)
        changes = SessionChanges(title="別頁改的")
        saved = await service.conditional_save_session("chat", snapshot.revision, changes, HUMAN)
        assert saved.status == "saved"

    await _in_loop(after_archiving, rename)
    assert await _press() == (500, "SESSION_SAVE_FAILED")
    assert await _tree() == tree
    first = _moved(vault)
    assert len(first) == 20

    after_archiving.clear()
    status, body = await _press()
    assert (status, body["status"]) == (200, "split")
    assert _moved(vault) == first
    assert (await raw_row())["title"] == "別頁改的"
    assert sorted([*(await _tree())["messages"], *first]) == sorted(tree["messages"])


@pytest.mark.parametrize("broken", ["raises", "one-short"])
async def test_an_archive_that_is_not_confirmed_keeps_the_chat(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    await seed(tree=_chat(40))
    before = await raw_row()

    def payload(_identity: Any, items: list[dict[str, Any]], _label: str) -> int:
        if broken == "raises":
            raise OSError("disk")
        return sum(len(item["messages"]) for item in items) - 1

    manager = MagicMock()
    manager.get_legacy_sync_service.return_value.archive_payload = payload
    monkeypatch.setattr(sliding_window_service, "get_manager", lambda: manager)
    assert await _press() == (500, "SYSTEM_ERROR")
    assert await raw_row() == before


async def test_an_unreadable_chat_is_an_error_the_page_can_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(tree=_chat(40))

    async def unreadable(_sid: str) -> bool:
        raise async_db.SessionPersistenceError

    monkeypatch.setattr(service, "is_old_home", unreadable)
    assert await _press() == (500, "SYSTEM_ERROR")


async def test_a_save_between_the_two_reads_is_not_overwritten(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """查權限讀一次、拿到鎖再讀一次：中間有人存了，就用不得第一份；新的那則還在、什麼都沒搬."""
    await seed(tree=_chat(40))
    newer = _chat(41)
    real = service.is_old_home

    async def someone_saves_first(sid: str) -> bool:
        snapshot = await service.read_persistence_snapshot(sid, HUMAN)
        saved = await service.conditional_save_session(
            sid, snapshot.revision, SessionChanges(messages=newer), HUMAN
        )
        assert saved.status == "saved"
        return await real(sid)

    monkeypatch.setattr(service, "is_old_home", someone_saves_first)
    assert await _press() == (500, "SESSION_SAVE_FAILED")
    assert await _tree() == newer
    assert list(vault.rglob("*.db")) == []


async def test_two_presses_at_once_move_it_once(vault: Path) -> None:
    tree = _chat(40)
    await seed(tree=tree)
    results = await asyncio.gather(_press(), _press())
    done = [body for status, body in results if status == 200 and body["status"] == "split"]
    assert len(done) == 1, results
    assert len((await _tree())["messages"]) == 60
    assert len(_moved(vault)) == 20


# ── 家：前情多一行 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("is_home", [True, False])
async def test_splitting_the_home_leaves_one_line_and_asks_no_model(
    monkeypatch: pytest.MonkeyPatch, is_home: bool
) -> None:
    summarize = MagicMock(side_effect=AssertionError("no model call"))
    monkeypatch.setattr(sliding_window_service, "summarize_dialogue", summarize)
    await seed(tree=_chat(40))
    if is_home:
        assert await service.set_home("chat", A, True)
    status, _ = await _press()
    assert status == 200
    lines = [
        (seg.kind, seg.source_session, seg.content)
        for seg in await list_live_segments(prelude_agent(A))
    ]
    assert lines == ([("home_trim", "chat", trim_note(20))] if is_home else [])
    summarize.assert_not_called()


async def test_moving_only_versions_out_of_the_home_adds_no_line(vault: Path) -> None:
    """走過的那條沒有變短：前情不說「較早的部分搬走了」."""
    await seed(tree=_chat(1, versions=3, big_versions=4_000_000))
    assert await service.set_home("chat", A, True)
    assert await _press() == _split(0, 1)
    assert set(_moved(vault)) == {"v0", "v1", "v2"}
    assert await list_live_segments(prelude_agent(A)) == []


async def test_a_home_whose_save_is_refused_gets_no_line(after_archiving: list[Any]) -> None:
    await seed(tree=_chat(40))
    assert await service.set_home("chat", A, True)
    after_archiving.append(lambda: destructive_ops.stop_heartbeats(A))
    assert await _press() == (409, "AGENT_RESET_IN_PROGRESS")
    assert await list_live_segments(prelude_agent(A)) == []


# ── 只有這個端點能切 ───────────────────────────────────────────────────────────


def test_only_the_route_calls_it() -> None:
    """心跳、工具、機器人都不能叫它切：只有人按的那個端點（禁令 28 的授權點不增加）."""
    root = Path(session_split.__file__).parents[1]
    callers = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if any(
            (isinstance(node, ast.ImportFrom)
             and any(alias.name in {"split_session", "session_split"} for alias in node.names))
            or (isinstance(node, ast.ImportFrom) and (node.module or "").endswith("session_split"))
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    ]
    assert callers == ["routers/ui_split.py"]
