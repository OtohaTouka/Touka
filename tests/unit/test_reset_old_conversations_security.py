"""重置靈魂時「連舊對話也清掉」（ADR-0390）：沒勾就一則都不少，勾了整個舊對話庫資料夾刪掉.

經 HTTP 打重置端點；對話資料庫與舊對話庫都是沙盒裡真的 SQLite，切分跑真的程式，只有快照是假的。
最重要的兩件事：沒勾就和以前一樣；沒刪完時說得出來，其他項目照樣重置，再做一次就接著清。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import threading
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from memory_server.utils.memory_worker import in_memory_worker
from src.core.exceptions import ErrorCode, ToukaException
from src.models.agent_reset import LastResetStatus
from src.models.identity import AgentIdentity
from src.models.system_restore import RestoreStatus
from src.models.user import User
from src.routers import admin
from src.routers import heartbeat as hb
from src.routers import system as system_router
from src.routers.auth import get_auth_service, get_current_user
from src.services import destructive_ops, home_handover, system_backup
from src.services.after_turn import after_turn
from src.services.agent_reset import last_result, orchestrator, primitives
from src.services.autonomy import autonomy_service
from src.services.identity_router import get_verified_identity
from src.services.password_work import sign_in_card
from src.services.stream_buffer_service import stream_buffer_service
from src.utils import async_db, soul_io

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.conversation_search import search, success
from tests.support.links import make_dir_link
from tests.support.session_scope import ADMIN, HUMAN, A, B, raw_row, seed
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_delete_soul_copy_security import (
    _one_round_and_a_fake_summary as _one_round_and_a_fake_summary,
)
from tests.unit.test_delete_soul_copy_security import (
    keep,
    old_home,
    rows,
    saved_checkpoints,
    split_chat,
)
from tests.unit.test_delete_soul_copy_security import souls as souls
from tests.unit.test_heartbeat_session_scope_security import awaken, pulse_dependencies, text_body
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates
from tests.unit.test_reused_session_numbers import NEW, _above, _discord, _split, _start_of, _talk

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.conversation_search import ConversationDB

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("conversation_db", "souls", "sandbox")]

ACTING = AgentIdentity.for_role(ADMIN.agent_id, "admin")  # X-Agent-ID 代打的形狀
USER = SimpleNamespace(role="admin", hashed_password="h", id=ADMIN.agent_id)
BACKUP = {"status": "success", "message": "ok", "filename": "Touka_Backup_r.zip"}
CLEARED = {"name": "legacy", "purged": 1, "remaining": 0, "error": ""}
WAIT_S = 30


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """真的重置，只跑對話資料庫那幾項；快照換成假的，記下做快照那一刻還有幾則舊對話."""
    kept = {"sessions", "prelude", "home_records"}
    talks = tuple(one for one in orchestrator.ALL_STORES if one.name in kept)
    assert len(talks) == len(kept)
    state = SimpleNamespace(
        backups=[], before_backup=lambda: None, passwords=Mock(return_value=True)
    )

    def backup(**_kwargs: Any) -> dict[str, str]:
        state.backups.append(state.before_backup())
        return dict(BACKUP)

    monkeypatch.setattr(orchestrator, "ALL_STORES", talks)
    monkeypatch.setattr(system_backup, "backup_execution_lock", asyncio.Lock())
    monkeypatch.setattr(system_backup, "create_backup", backup)
    monkeypatch.setattr(system_router, "_last_restore", RestoreStatus(state="idle"))
    monkeypatch.setattr(last_result, "_last", LastResetStatus(state="idle"))
    return state


async def reset(
    sandbox: SimpleNamespace, who: AgentIdentity = ADMIN, soul: AgentIdentity = A, **more: Any
) -> tuple[int, Any]:
    """按下「確認重置」：（狀態, 報告或錯誤碼）."""
    app = FastAPI()
    app.include_router(admin.router, prefix="/v1")
    auth = Mock(verify_password=sandbox.passwords)
    auth.get_user_by_id.side_effect = lambda user_id: User(
        id=user_id, email="admin@example.com", role="admin", hashed_password="h"
    )
    auth.get_all_users.return_value = []
    app.dependency_overrides |= {
        get_verified_identity: lambda: who,
        get_current_user: lambda: USER,
        get_auth_service: lambda: auth,
        sign_in_card: lambda: {},
    }
    body = {"confirm": True, "confirm_agent_id": soul.agent_id, "current_password": "pw", **more}
    transport = ASGITransport(app=app, raise_app_exceptions=True)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/v1/admin/agents/{soul.agent_id}/reset", json=body)
    answer = response.json()
    if response.status_code in {200, 422}:
        return response.status_code, answer
    return response.status_code, answer["detail"]["code"]


def about(report: dict[str, Any], name: str = "legacy") -> dict[str, Any] | None:
    return next((one for one in report["stores"] if one["name"] == name), None)


def folder(data: Path, name: str = A.agent_id) -> Path:
    return data / "legacy" / name


def an_import(data: Path) -> Path:
    """他自己放進去匯入的對話檔."""
    file = folder(data) / "talks.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    talk = {"id": "imported", "title": "T", "messages": [
        {"id": "i1", "role": "user", "content": "imported words", "timestamp": 1}
    ]}  # fmt: skip
    file.write_text(json.dumps([talk]), encoding="utf-8")
    return file


# ── 沒勾：和以前一樣 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("sent", [{}, {"clear_old_conversations": False}])
async def test_unticked_keeps_every_old_talk(
    sandbox: SimpleNamespace, tmp_path: Path, sent: dict[str, bool]
) -> None:
    """舊的分頁不會送這個欄位，也是沒勾."""
    await split_chat()
    file = an_import(tmp_path)
    before = rows(tmp_path)
    assert before
    status, report = await reset(sandbox, **sent)
    assert (status, report["clean"]) == (200, True)
    assert rows(tmp_path) == before
    assert file.exists()
    assert about(report) is None
    assert "legacy" in {one["name"] for one in report["retained"]}
    assert await raw_row() is None  # 其他的照樣清了
    success(await search(query="said u0", source="legacy"), 1)


# ── 勾了：整個資料夾刪掉 ─────────────────────────────────────────────────────────────


async def test_ticked_removes_the_whole_folder(sandbox: SimpleNamespace, tmp_path: Path) -> None:
    await split_chat()
    an_import(tmp_path)
    (folder(tmp_path) / "copies").mkdir()
    (folder(tmp_path) / "copies" / "old.json").write_text("{}", encoding="utf-8")
    keep(tmp_path, "b1", soul=B)
    status, report = await reset(sandbox, clear_old_conversations=True)
    assert (status, report["clean"]) == (200, True)
    assert not folder(tmp_path).exists()
    assert rows(tmp_path, B) == [("chat", "b1")]
    assert about(report) == CLEARED
    assert "legacy" not in {one["name"] for one in report["retained"]}  # 不說「刻意保留」
    assert "project_audit" in {one["name"] for one in report["retained"]}
    assert await raw_row() is None
    last = last_result.last_reset().report  # 之後按「查看結果」也看得到
    assert last is not None and CLEARED in [one.model_dump() for one in last.stores]


async def test_the_soul_finds_nothing_afterwards(
    sandbox: SimpleNamespace, conversation_db: ConversationDB, tmp_path: Path
) -> None:
    """留著匯入用的檔，下次按「同步」又會匯進來."""
    await split_chat()
    an_import(tmp_path)
    sync = conversation_db.manager.get_legacy_sync_service()
    assert sync.sync_all_json_to_db(A)["synced"] == 1
    success(await search(query="imported words", source="legacy"), 1)
    assert (await reset(sandbox, clear_old_conversations=True))[1]["clean"]
    success(await search(query="imported words", source="legacy"), 0)
    success(await search(query="said", source="legacy"), 0)
    assert sync.sync_all_json_to_db(A)["synced"] == 0
    assert rows(tmp_path) == []


async def test_an_old_home_goes_with_its_summary(sandbox: SimpleNamespace, tmp_path: Path) -> None:
    await old_home()
    assert rows(tmp_path)
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert report["clean"]
    assert not folder(tmp_path).exists()
    assert about(report, "prelude")["purged"] >= 1


async def test_the_old_spelling_of_the_name_goes_too(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    keep(tmp_path, "m1")
    keep(tmp_path, "m2", soul=AgentIdentity(agent_id=f"ToukaSoul{A.agent_id}"))
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert about(report) == {**CLEARED, "purged": 2}
    assert not list((tmp_path / "legacy").iterdir())


async def test_a_soul_without_any_is_not_an_error(sandbox: SimpleNamespace, tmp_path: Path) -> None:
    await seed()
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert report["clean"]
    assert about(report) == {**CLEARED, "purged": 0}
    assert not folder(tmp_path).exists()  # 只看，不建


async def test_the_empty_folder_a_new_soul_starts_with_is_not_called_cleared(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    """建立靈魂時就先建好空的資料夾：刪掉它不算清掉了什麼，不然畫面會說備份裡還有."""
    folder(tmp_path).mkdir(parents=True)
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert report["clean"]
    assert about(report) == {**CLEARED, "purged": 0}
    assert not folder(tmp_path).exists()


async def test_it_can_keep_moving_talks_after_the_reset(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    await split_chat()
    assert (await reset(sandbox, clear_old_conversations=True))[1]["clean"]
    await split_chat("after")
    assert {sid for sid, _key in rows(tmp_path)} == {"after", "after~branches"}


async def test_a_channel_made_again_during_the_reset_starts_over(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重建的頻道記著「之前搬到第幾列」；舊對話庫要先清，不然之後新搬走的會被當成以前的."""
    sid = await _discord()
    await _talk(sid, "old1", "old2")
    await _split(sid)
    real = async_db.session_service.purge_agent_sessions

    async def then_someone_writes(identity: AgentIdentity) -> int:
        purged = await real(identity)
        assert await _discord() == sid
        return purged

    with monkeypatch.context() as patch:
        patch.setattr(async_db.session_service, "purge_agent_sessions", then_someone_writes)
        await reset(sandbox, clear_old_conversations=True)
    assert await _start_of(sid) == 0
    await _talk(sid, "new1", "new2")
    await _split(sid)
    assert await _above(sid) == NEW


# ── 誰能勾、怎麼算勾了 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sent",
    [
        {"clear_old_conversations": "true"},
        {"clear_old_conversations": 1},
        {"clear_old_conversations": None},
        {"clear_old_conversation": True},
    ],
)
async def test_only_a_real_yes_counts(
    sandbox: SimpleNamespace, tmp_path: Path, sent: dict[str, Any]
) -> None:
    keep(tmp_path, "m1")
    status, _answer = await reset(sandbox, **sent)
    assert (status, sandbox.backups) == (422, [])
    assert rows(tmp_path) == [("chat", "m1")]


async def test_only_an_admin_in_person_can_tick_it(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    """和刪除靈魂同一個門檻；代打的在問密碼之前就擋."""
    await seed()
    keep(tmp_path, "m1")
    refused = await reset(sandbox, ACTING, clear_old_conversations=True)
    assert refused == (403, "AUTH_ADMIN_REQUIRED")
    sandbox.passwords.assert_not_called()
    assert (rows(tmp_path), sandbox.backups) == ([("chat", "m1")], [])
    assert await raw_row() is not None
    with pytest.raises(ToukaException) as exc:  # 不只靠路由
        await orchestrator.reset_agent_data(A.agent_id, ACTING, clear_old_conversations=True)
    assert exc.value.code is ErrorCode.AUTH_ADMIN_REQUIRED
    assert rows(tmp_path) == [("chat", "m1")]
    assert (await reset(sandbox, ACTING))[0] == 200  # 沒勾的照舊


async def test_a_wrong_password_deletes_nothing(sandbox: SimpleNamespace, tmp_path: Path) -> None:
    keep(tmp_path, "m1")
    sandbox.passwords.return_value = False
    status, code = await reset(sandbox, clear_old_conversations=True)
    assert (status, code) == (403, "AUTH_REAUTH_FAILED")
    assert (rows(tmp_path), sandbox.backups) == ([("chat", "m1")], [])


async def test_a_reset_without_a_choice_never_includes_it() -> None:
    """DebugAgent 重置也走同一份清單；看原本的那一份，sandbox 把 orchestrator 的換短了."""
    assert "legacy" not in {one.name for one in primitives.ALL_STORES}
    assert "legacy" in {name for name, _reason in primitives.RETAINED_STORES}


async def test_the_debug_agent_reset_keeps_its_old_talks(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    """它的重置沒有這個勾：真的跑一次，一則都不少."""
    debug = AgentIdentity(agent_id="DebugAgent")
    keep(tmp_path, "d1", soul=debug)
    report = (await orchestrator.reset_debug_agent_data()).to_dict()
    assert (len(sandbox.backups), report["clean"]) == (1, True)
    assert rows(tmp_path, debug) == [("chat", "d1")]
    assert about(report) is None
    assert "legacy" in {one["name"] for one in report["retained"]}


# ── 先備份、留紀錄 ──────────────────────────────────────────────────────────────


async def test_the_backup_is_made_while_they_are_still_there(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    keep(tmp_path, "m1", "m2")
    sandbox.before_backup = lambda: len(rows(tmp_path))
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert sandbox.backups == [2]
    assert report["backup"]["filename"] == BACKUP["filename"]


async def test_nothing_is_deleted_without_a_backup(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_kwargs: Any) -> None:
        raise ToukaException(ErrorCode.SYSTEM_BACKUP_FAILED)

    monkeypatch.setattr(system_backup, "create_backup", refuse)
    keep(tmp_path, "m1")
    since = destructive_ops.generation(A)
    status, code = await reset(sandbox, clear_old_conversations=True)
    assert (status, code) == (500, "SYSTEM_BACKUP_FAILED")
    assert rows(tmp_path) == [("chat", "m1")]
    # 備份之前就叫停了：在等的心跳不跑（ADR-0393 限制）
    assert destructive_ops.generation(A) != since


@pytest.mark.parametrize("ticked", [True, False])
async def test_what_was_asked_is_on_record(
    sandbox: SimpleNamespace, tmp_path: Path, caplog: pytest.LogCaptureFixture, ticked: bool
) -> None:
    keep(tmp_path, "secret words")
    with caplog.at_level(logging.WARNING):
        await reset(sandbox, clear_old_conversations=ticked)
    asked = [line for line in caplog.messages if "agent-reset requested" in line]
    assert len(asked) == 1
    assert f"old_talks={ticked}" in asked[0]
    done = [line for line in caplog.messages if "old conversations of 'ScopeA'" in line]
    assert len(done) == ticked
    assert "secret words" not in caplog.text


# ── 沒刪成：說得出來，其他照樣重置，再做一次就接著清 ─────────────────────────────────────────


async def _rest_is_reset_and_a_second_try_finishes(
    sandbox: SimpleNamespace, tmp_path: Path, report: dict[str, Any]
) -> None:
    assert report["clean"] is False
    left = about(report)
    assert left is not None and left["remaining"] == 1
    assert "legacy" not in {one["name"] for one in report["retained"]}  # 不是「刻意保留」
    assert about(report, "sessions") == {**CLEARED, "name": "sessions"}
    assert await raw_row() is None
    assert folder(tmp_path).exists()
    _status, again = await reset(sandbox, clear_old_conversations=True)
    assert (again["clean"], about(again)) == (True, CLEARED)
    assert not folder(tmp_path).exists()


async def test_a_folder_in_use_is_said_out_loud(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪到一半：對話庫已經沒了，匯入的檔還在（Windows 上別的程式開著就會這樣）."""
    await split_chat()
    file = an_import(tmp_path)

    def halfway(target: Path) -> None:
        (target / "legacy_history.db").unlink()
        raise PermissionError(13, "in use", str(target))

    with monkeypatch.context() as patch:
        patch.setattr(soul_io, "shutil", SimpleNamespace(rmtree=halfway))
        status, report = await reset(sandbox, clear_old_conversations=True)
    assert status == 200
    assert about(report)["error"] == "purge_failed"
    assert str(tmp_path) not in json.dumps(report)
    assert file.exists()
    await _rest_is_reset_and_a_second_try_finishes(sandbox, tmp_path, report)


async def test_one_that_lands_during_the_reset_is_not_called_clean(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重置前就在搬的那一批，刪完才寫進來."""
    await seed()
    keep(tmp_path, "m1")
    real = async_db.session_service.purge_agent_sessions

    async def late(identity: AgentIdentity) -> int:
        keep(tmp_path, "late")
        return await real(identity)

    with monkeypatch.context() as patch:
        patch.setattr(async_db.session_service, "purge_agent_sessions", late)
        _status, report = await reset(sandbox, clear_old_conversations=True)
    assert rows(tmp_path) == [("chat", "late")]
    assert about(report) == {**CLEARED, "remaining": 1}
    await _rest_is_reset_and_a_second_try_finishes(sandbox, tmp_path, report)


@pytest.mark.parametrize("inside", [True, False])
async def test_a_linked_folder_is_not_followed(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    inside: bool,
) -> None:
    """有人把這個資料夾連到別處（或別的靈魂的）：另一頭的不動，也不說清好了."""
    elsewhere = folder(tmp_path, "ScopeB") if inside else tmp_path_factory.mktemp("elsewhere")
    elsewhere.mkdir(parents=True, exist_ok=True)
    (elsewhere / "legacy_history.db").write_bytes(b"someone else's")
    (tmp_path / "legacy").mkdir(exist_ok=True)
    make_dir_link(folder(tmp_path), elsewhere)
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert (elsewhere / "legacy_history.db").read_bytes() == b"someone else's"
    assert (report["clean"], about(report)["remaining"]) == (False, 1)


@pytest.mark.parametrize("away", [True, False])
async def test_a_disk_that_is_away_is_not_called_clean(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    away: bool,
) -> None:
    """整個舊對話庫可以連到別的磁碟：接著就照清，沒接上時看不到不等於清好了."""
    disk = tmp_path_factory.mktemp("disk") / "legacy"
    disk.mkdir()
    make_dir_link(tmp_path / "legacy", disk)
    keep(tmp_path, "m1")
    unplugged = disk.with_name("unplugged")
    if away:
        disk.rename(unplugged)
    _status, report = await reset(sandbox, clear_old_conversations=True)
    if away:
        assert (report["clean"], about(report)["error"]) == (False, "verify_failed")
        assert (unplugged / A.agent_id / "legacy_history.db").exists()
    else:
        assert (report["clean"], about(report)) == (True, CLEARED)
        assert not (disk / A.agent_id).exists()


async def test_a_name_that_differs_only_in_case_is_left_alone(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    """只差大小寫的是另一個代理人；Windows 上會指到同一個資料夾，所以和刪除靈魂一樣不刪."""
    other = AgentIdentity(agent_id=A.agent_id.lower())
    keep(tmp_path, "theirs", soul=other)
    same_folder = folder(tmp_path).exists()
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert rows(tmp_path, other) == [("chat", "theirs")]
    assert report["clean"] is not same_folder


async def test_the_old_name_is_checked_before_anything_goes(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    """兩種寫法都查過才開始刪：不會刪了一個才發現另一個不能刪."""
    keep(tmp_path, "m1")
    keep(tmp_path, "theirs", soul=AgentIdentity(agent_id=f"toukasoul{A.agent_id}"))
    if not folder(tmp_path, f"ToukaSoul{A.agent_id}").exists():
        pytest.skip("this file system tells the two names apart")
    _status, report = await reset(sandbox, clear_old_conversations=True)
    assert (report["clean"], rows(tmp_path)) == (False, [("chat", "m1")])


# ── 和別的讀寫排隊、中途取消 ────────────────────────────────────────────────────────


@contextlib.contextmanager
def held_removal(monkeypatch: pytest.MonkeyPatch) -> Any:
    """讓刪資料夾停在開始那一刻；結束時放開."""
    held = SimpleNamespace(
        started=threading.Event(), go=threading.Event(), on_worker=None, done=threading.Event()
    )

    def slow(target: Path) -> None:
        held.on_worker = in_memory_worker()
        held.started.set()
        held.go.wait(WAIT_S)
        shutil.rmtree(target)
        held.done.set()

    with monkeypatch.context() as patch:
        patch.setattr(soul_io, "shutil", SimpleNamespace(rmtree=slow))
        try:
            yield held
        finally:
            held.go.set()


async def _wait_for(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, WAIT_S)


async def test_it_takes_turns_with_searches_and_imports(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """靈魂的搜尋、手動同步都排在那一條上；在別條上刪會剛好撞在一起，也會卡住所有對話."""
    keep(tmp_path, "m1")
    with held_removal(monkeypatch) as held:
        running = asyncio.create_task(reset(sandbox, clear_old_conversations=True))
        await _wait_for(held.started)
        held.go.set()
        _status, report = await asyncio.wait_for(running, WAIT_S)
    assert held.on_worker is True
    assert report["clean"]


async def test_cancelled_halfway_still_finishes_before_the_next_one(
    sandbox: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """請求中途斷線：刪完之前別的重置、還原都進不來."""
    keep(tmp_path, "m1")
    with held_removal(monkeypatch) as held:
        running = asyncio.create_task(
            orchestrator.reset_agent_data(A.agent_id, ADMIN, clear_old_conversations=True)
        )
        await _wait_for(held.started)
        running.cancel()
        await asyncio.sleep(0.05)
        assert orchestrator.reset_in_progress()
        assert destructive_ops.is_held(A)
        held.go.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, WAIT_S)
        assert held.done.is_set()
    assert not orchestrator.reset_in_progress()
    assert not folder(tmp_path).exists()
    assert last_result.last_reset().state == "interrupted"


# ── 心跳做到一半、或在等的時候重置（ADR-0393）──────────────────────────────────────────


async def its_own_channel() -> str:
    """靈魂自己醒來用的那段（編號固定，下次醒來會再建），切分過一次."""
    sid = (await awaken(A))[0]["session_id"]
    await _talk(sid, "q1", "q2")
    await _split(sid)
    return sid


@pytest.mark.parametrize("ticked", [False, True])
async def test_a_heartbeat_half_way_through_brings_nothing_back(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    heartbeat_gates: Any,
    ticked: bool,
) -> None:
    """第二個脈衝寫到一半時重置：剩下的不跑，寫的那段不會再出現；勾了的話搬走的也不會."""
    sid = await its_own_channel()
    kept = rows(tmp_path)
    pulses: list[int] = []

    async def body() -> AsyncIterator[str]:
        async for frame in text_body():
            yield frame
        pulses.append(len(pulses) + 1)
        if len(pulses) == 2:
            status, report = await reset(sandbox, clear_old_conversations=ticked)
            assert (status, report["clean"]) == (200, True)

    pulse_dependencies(monkeypatch, body)
    monkeypatch.setattr(hb, "asyncio", SimpleNamespace(sleep=AsyncMock()))  # 脈衝之間的 3 秒
    result, tasks = await awaken(A, pulse_count=3)
    assert result["status"] == "accepted"
    await tasks()
    await home_handover.maintain(A)
    assert pulses == [1, 2] and await raw_row(sid) is None
    assert rows(tmp_path) == ([] if ticked else kept) and kept
    assert await saved_checkpoints() == []


async def test_what_a_reset_soul_left_unfinished_is_not_listed(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「上次沒做完的事」不再列它的（大小寫不同也算同一個）；別的靈魂的、看不懂的留著."""
    others = [{"session_id": "b", "agent": B.agent_id}, {"raw": "?"}]
    mine = [{"session_id": f"s{i}", "agent": name, "total": 3}
            for i, name in enumerate((A.agent_id, A.agent_id.upper()))]  # fmt: skip
    monkeypatch.setattr(autonomy_service, "_interrupted_runs", [*mine, *others])

    def broken(**_kwargs: Any) -> None:
        raise ToukaException(ErrorCode.SYSTEM_BACKUP_FAILED)

    with monkeypatch.context() as no_backup:
        no_backup.setattr(system_backup, "create_backup", broken)
        with contextlib.suppress(ToukaException):
            await reset(sandbox)
    assert autonomy_service.get_interrupted_runs() == [*mine, *others]  # 備份失敗：什麼都沒重置
    assert (await reset(sandbox))[1]["clean"]
    assert autonomy_service.get_interrupted_runs() == others


@pytest.mark.parametrize("ticked", [False, True])
async def test_a_heartbeat_that_waits_is_dropped(
    sandbox: SimpleNamespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    heartbeat_gates: Any,
    ticked: bool,
) -> None:
    """在等的那一次不會在重置之後開跑，也不把對話建回來."""
    sid = await its_own_channel()
    dispatch = pulse_dependencies(monkeypatch, text_body)
    after_turn.bind(partial(home_handover.conversation_busy, incognito=False))
    with stream_buffer_service.pending_request(sid, HUMAN):
        result, tasks = await awaken(A)
        await tasks()
        assert result["status"] == "deferred" and after_turn.counts() == 1
        assert (await reset(sandbox, clear_old_conversations=ticked))[1]["clean"]
    after_turn.turn_ended(sid)
    await asyncio.sleep(0.05)
    assert after_turn.counts() == 0
    after_turn.reload_all()
    assert dispatch.await_count == 0 and await raw_row(sid) is None
    assert (rows(tmp_path) == []) is ticked
