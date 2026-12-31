"""ADR-0110 — 使用者自助 GDPR 完整資料匯出（TDD）。

Covers:
  - ToukaMemory ``export_facts`` 動作：JSON 形狀、agent 範圍化、include_archived
  - ``_sanitize_user``：白名單脫敏（排除密碼雜湊/權杖）
  - ``create_encrypted_export``：加密 ZIP roundtrip（解密驗內容、僅本人對話、事實、
    個人硬碟檔、profile 無機密）、記憶不可用時優雅降級
  - 個人硬碟不跟隨連結（ADR-0293）：根是連結整個略過、裡面的連結不打包；data 根換到
    ``zone_data_root``（``tmp_path``），不碰 ``data/``
  - ``POST /auth/export-my-data`` 端點：需登入、密碼錯誤 401、密語過短 422、happy path
"""

from __future__ import annotations

import json
import shutil
import uuid

import memory_server.tools as mtmod
import pytest
import pyzipper
from fastapi.testclient import TestClient
from src.main import app
from src.models.environment import EnvironmentChange
from src.models.heartbeat_schedule import HeartbeatSchedule
from src.models.identity import AgentIdentity
from src.models.user import User
from src.routers.auth import get_current_user
from src.services import gdpr_export_service as gx
from src.services import schedule_book
from src.services.auth_service import AuthService
from src.utils import environment_changes_db, project_folders_db
from src.utils.async_db import get_async_db
from src.utils.time_utils import get_current_epoch_ms as get_epoch_ms

from tests.support.links import LINK_FOLLOWED, make_dir_link
from tests.support.project_places import (
    BLANK,
    BOTH,
    HOME_BEFORE,
    IN_TOUKA,
    LISTED,
    MAIN,
    MORE,
    PERSON,
    break_one_read,
)
from tests.support.project_places import projects as projects
from tests.support.session_db import empty_session_db as empty_session_db

_PHRASE = "passphrase-123456"  # ≥12 字


def _clear():
    app.dependency_overrides.clear()


async def _empty():
    return []


def _drive(zone_data_root, agent="A"):
    """沒有靈魂資料夾的 agent，個人硬碟在 ``custom/<id>/drive``（和 agent_drive 相同）。"""
    folder = zone_data_root / "custom" / agent / "drive"
    folder.mkdir(parents=True)
    return folder


def _outside(tmp_path):
    """連結的另一端：根外面的假設定資料夾。"""
    folder = tmp_path.resolve() / "fake_config"
    folder.mkdir()
    (folder / "users.json").write_text("TOUKA_AUTH_SECRET=leak", encoding="utf-8")
    return folder


# ── ToukaMemory: export_facts 動作 ─────────────────────────────────────────────

async def test_export_facts_action_scoped_and_archived(monkeypatch):
    captured = {}

    class FakeFactual:
        def query_facts(self, identity, include_archived=False, **_kw):
            captured["agent_id"] = identity.agent_id
            captured["archived"] = include_archived
            return [{"id": "f1", "content": "hello"}]

    class FakeManager:
        def get_factual_store(self):
            return FakeFactual()

    monkeypatch.setattr(mtmod, "get_manager", lambda: FakeManager())
    raw = await mtmod.memory_tools(action="export_facts", identity=AgentIdentity(agent_id="AgentX"))
    data = json.loads(raw)

    assert data["agent_id"] == "AgentX"
    assert data["count"] == 1
    assert data["facts"][0]["content"] == "hello"
    assert captured["agent_id"] == "AgentX"  # 嚴格範圍化到該 agent
    assert captured["archived"] is True  # 含已封存（完整匯出）


# ── service: 脫敏白名單 ─────────────────────────────────────────────────────────

def test_sanitize_user_excludes_secrets():
    user = User(
        id="U1", email="u1@touka.io", hashed_password="TOPSECRET",
        is_temp_password=True, refresh_token_jti="jti-123",
        previous_refresh_jti="old", owned_agents=["A"], display_name="Alice",
    )
    out = gx._sanitize_user(user)
    for leaked in (
        "hashed_password", "is_temp_password", "refresh_token_jti",
        "previous_refresh_jti", "refresh_jti_rotated_at", "refresh_token_exp",
    ):
        assert leaked not in out, f"機密欄位 {leaked} 不應出現在匯出"
    assert out["email"] == "u1@touka.io"
    assert out["owned_agents"] == ["A"]


# ── service: 加密 ZIP roundtrip ────────────────────────────────────────────────

async def test_create_encrypted_export_roundtrip(zone_data_root, monkeypatch):
    user = User(
        id="U1", email="u1@touka.io", hashed_password="secret-hash",
        owned_agents=["A"], display_name="Alice", bio="hi",
    )

    async def fake_sessions():
        return [
            {"id": "s1", "agent_id": "A", "title": "mine", "messages": {}},
            {"id": "s2", "agent_id": "B", "title": "other-user", "messages": {}},
        ]

    async def fake_projects():
        return [
            {"id": "p1", "owner_user_id": "U1", "name": "P1"},
            {"id": "p2", "owner_user_id": "OTHER", "name": "P2"},
        ]

    monkeypatch.setattr(gx.session_service, "get_all_sessions", fake_sessions)
    monkeypatch.setattr(gx.session_service, "get_all_projects", fake_projects)

    (_drive(zone_data_root) / "note.txt").write_text("agent A file", encoding="utf-8")
    (_drive(zone_data_root, "B") / "other.txt").write_text("not mine", encoding="utf-8")
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def fake_facts(identity):
        return {"agent_id": identity.agent_id, "count": 2,
                "facts": [{"content": "f1"}, {"content": "f2"}]}

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=fake_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            names = set(zf.namelist())
            assert {
                "profile.json", "conversations.json", "projects.json",
                "manifest.json", "README.txt", "agents/A/facts.json",
                "agents/A/files/note.txt",
            } <= names

            profile = json.loads(zf.read("profile.json"))
            assert "hashed_password" not in profile
            assert profile["email"] == "u1@touka.io"

            convs = json.loads(zf.read("conversations.json"))
            assert [c["id"] for c in convs] == ["s1"]  # 僅本人自有 agent，B 的對話被排除

            projs = json.loads(zf.read("projects.json"))
            assert [p["id"] for p in projs] == ["p1"]  # 僅本人擁有專案

            facts = json.loads(zf.read("agents/A/facts.json"))
            assert facts["count"] == 2

            assert zf.read("agents/A/files/note.txt").decode() == "agent A file"
            assert not any(name.startswith("agents/B/") for name in names)  # 別人的 agent

            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["conversations"] == 1
            assert manifest["counts"]["facts"] == 2
    finally:
        enc.unlink(missing_ok=True)


async def test_the_export_says_it_leaves_out_the_old_conversations(zone_data_root, monkeypatch):
    """舊對話庫（剪下、切出來的）不在匯出裡：檔案裡真的沒有，清單也照實寫."""
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    soul = AgentIdentity(agent_id=f"Alice{uuid.uuid4().hex[:6]}")
    payload = [{"id": "s1", "title": "old", "messages": [
        {"id": "m1", "role": "user", "content": "said long ago"}]}]
    sync = mtmod.get_manager().get_legacy_sync_service()
    assert sync.archive_payload(soul, payload, "x.json") == 1

    async def no_facts(_identity):
        return None

    user = User(id="U1", email="u1@touka.io", hashed_password="h", owned_agents=[soul.agent_id])
    export = await gx._collect(user, facts_fn=no_facts)

    assert "said long ago" not in str(export)
    assert "legacy_history" not in str(export)
    assert [item for item in export.manifest["excluded"] if item.startswith("legacy_conversations")]


async def _projects_exported(monkeypatch) -> tuple[list[dict], list[dict]]:
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    user = User(id=PERSON.agent_id, email="p@touka.io", hashed_password="h", owned_agents=[])

    async def no_facts(_identity):
        return None

    export = await gx._collect(user, facts_fn=no_facts)
    return json.loads(export.text_entries["projects.json"]), export.state["skipped"]


async def test_export_says_what_is_on_the_computer(projects, zone_data_root, monkeypatch):
    """本人的資料夾名稱要給；指紋、原本的位置、專案世代不給（ADR-0378）."""
    mine, skipped = await _projects_exported(monkeypatch)
    shown = {one["id"]: (one["on_computer"], one.get("computer_folders")) for one in mine}
    assert shown == {
        IN_TOUKA: (False, None), BLANK: (True, None), BOTH: (True, None),
        LISTED: (True, ["ComfyUI", "models"]),
    }
    assert not [one for one in (MAIN, MORE, HOME_BEFORE, "scope_") if one in json.dumps(mine)]
    assert "project_folders_unavailable" not in [one["reason"] for one in skipped]


@pytest.mark.parametrize("failing", [{1}, {2}, {1, 2}])
async def test_export_says_when_folders_are_unreadable(
    projects, zone_data_root, monkeypatch, failing
):
    """專案本身照樣給，不能變成一份空的卻不說；讀兩次，哪一次失敗都要說."""
    real, times = project_folders_db.listed_rows, []

    async def flaky(db):
        times.append(1)
        if len(times) in failing:
            raise OSError
        return await real(db)

    monkeypatch.setattr(project_folders_db, "listed_rows", flaky)
    mine, skipped = await _projects_exported(monkeypatch)
    assert len(mine) == 4 and len(times) == 2
    assert ("computer_folders" in json.dumps(mine)) == (2 not in failing)
    assert [one["reason"] for one in skipped].count("project_folders_unavailable") == 1


async def test_export_says_when_the_conversations_are_unreadable(
    zone_data_root, projects, monkeypatch
):
    """整份對話讀不到：不放一個空的檔，要說沒讀到，其他的照給."""
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    user = User(id=PERSON.agent_id, email="p@touka.io", hashed_password="h", owned_agents=[])

    async def no_facts(_identity):
        return None

    with monkeypatch.context() as patch:
        break_one_read(patch, 1)
        export = await gx._collect(user, facts_fn=no_facts)
    assert "conversations.json" not in export.text_entries
    assert [one["reason"] for one in export.manifest["skipped"]] == ["conversations_unavailable"]
    assert len(json.loads(export.text_entries["projects.json"])) == 4
    whole = await gx._collect(user, facts_fn=no_facts)
    assert json.loads(whole.text_entries["conversations.json"]) == []
    assert whole.manifest["skipped"] == []


async def test_export_says_when_the_projects_are_unreadable(projects, zone_data_root, monkeypatch):
    """整份專案讀不到：不能看起來像 Touka 沒有存他的專案."""
    with monkeypatch.context() as patch:
        break_one_read(patch, 2)  # 第一次是對話，第二次是專案
        mine, skipped = await _projects_exported(monkeypatch)
    assert mine == [] and [one["reason"] for one in skipped] == ["projects_unavailable"]


async def test_export_includes_owner_user_id_bare_model_conversations(zone_data_root, monkeypatch):
    """G-2（ADR-0110 × ADR-0132）：使用者「擁有」的裸模型對話（owner_user_id==user.id 且
    agent_id 非 owned agent，如與 gemini-2.5-flash 直聊）必須納入 GDPR 匯出；他人擁有的
    （owner_user_id 不符）仍排除。防回歸：匯出過濾須是 agent_id∈owned ∪ owner_user_id==user.id。"""
    user = User(id="U1", email="u1@touka.io", hashed_password="h", owned_agents=["A"])

    async def fake_sessions():
        return [
            {"id": "s1", "agent_id": "A", "title": "owned-agent"},
            {"id": "s2", "agent_id": "B", "title": "other-user-agent"},
            {"id": "s3", "agent_id": "gemini-2.5-flash", "owner_user_id": "U1"},
            {"id": "s4", "agent_id": "gemini-2.5-flash", "owner_user_id": "OTHER"},
        ]

    monkeypatch.setattr(gx.session_service, "get_all_sessions", fake_sessions)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_i):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            convs = json.loads(zf.read("conversations.json"))
            ids = [c["id"] for c in convs]
            # s1=自有 agent、s3=本人擁有的裸模型對話 → 納入；s2/s4=非本人 → 排除
            assert ids == ["s1", "s3"], f"expected owned-agent + owner-scoped bare-model, got {ids}"
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["conversations"] == 2
    finally:
        enc.unlink(missing_ok=True)


async def test_export_skips_symlink_escape(zone_data_root, tmp_path, monkeypatch):
    """複審 High：個人硬碟內指向外部機密的連結不得被打包（防 .env/users.db 外洩；ADR-0293）。"""
    pdir = _drive(zone_data_root)
    (pdir / "ok.txt").write_text("safe-content", encoding="utf-8")
    make_dir_link(pdir / "leak", _outside(tmp_path))

    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_identity):
        return None

    user = User(id="U3", email="u3@touka.io", hashed_password="h", owned_agents=["A"])
    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            names = set(zf.namelist())
            assert not any("users.json" in name for name in names), LINK_FOLLOWED
            assert "agents/A/files/ok.txt" in names  # 正常檔仍匯出
            manifest = json.loads(zf.read("manifest.json"))
            skipped = {"agent": "A", "vault": "files", "reason": "symlink_escape", "count": 1}
            assert skipped in manifest["skipped"]
    finally:
        enc.unlink(missing_ok=True)


async def test_export_skips_a_linked_drive_root(zone_data_root, tmp_path, monkeypatch):
    """個人硬碟根本身是連結：整個略過、記入 manifest，連結另一端一個檔都不打包（ADR-0293）。"""
    (zone_data_root / "custom" / "A").mkdir(parents=True)
    make_dir_link(zone_data_root / "custom" / "A" / "drive", _outside(tmp_path))
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_i):
        return None

    user = User(id="U4", email="u4@touka.io", hashed_password="h", owned_agents=["A"])
    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            names = set(zf.namelist())
            assert not any(name.startswith("agents/A/files/") for name in names), LINK_FOLLOWED
            manifest = json.loads(zf.read("manifest.json"))
            skipped = {"agent": "A", "vault": "files", "reason": "root_escapes_app_data"}
            assert skipped in manifest["skipped"]
    finally:
        enc.unlink(missing_ok=True)


async def test_a_folder_swapped_for_a_link_after_collection_is_not_packed(
    zone_data_root, tmp_path, monkeypatch
):
    """收集之後、寫 zip 之前把資料夾換成連結：另一端的檔案不打包（ADR-0293；舊版會跟隨）。"""
    pdir = _drive(zone_data_root)
    (pdir / "sub").mkdir()
    (pdir / "sub" / "a.txt").write_text("mine", encoding="utf-8")
    fake = _outside(tmp_path)
    (fake / "a.txt").write_text("TOUKA_AUTH_SECRET=leak", encoding="utf-8")
    write_zip = gx._write_plaintext_zip

    def swap_then_write(*args):
        shutil.rmtree(pdir / "sub")
        make_dir_link(pdir / "sub", fake)
        return write_zip(*args)

    monkeypatch.setattr(gx, "_write_plaintext_zip", swap_then_write)
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_i):
        return None

    user = User(id="U6", email="u6@touka.io", hashed_password="h", owned_agents=["A"])
    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            packed = [zf.read(name) for name in zf.namelist()]
    finally:
        enc.unlink(missing_ok=True)
    assert not any(b"leak" in content for content in packed), LINK_FOLLOWED


async def test_export_skips_oversize_file(zone_data_root, monkeypatch):
    """複審 Med（防 OOM DoS）：超過單檔上限者略過、記入 manifest（不入包）。"""
    pdir = _drive(zone_data_root)
    (pdir / "small.txt").write_text("ok", encoding="utf-8")
    (pdir / "big.bin").write_bytes(b"x" * 50)

    monkeypatch.setattr(gx, "_MAX_FILE_BYTES", 10)  # 縮小上限以測試
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_i):
        return None

    user = User(id="U5", email="u5@touka.io", hashed_password="h", owned_agents=["A"])
    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            names = set(zf.namelist())
            assert "agents/A/files/small.txt" in names
            assert "agents/A/files/big.bin" not in names  # 超限被略過
            manifest = json.loads(zf.read("manifest.json"))
            assert any(s.get("reason") == "file_too_large" for s in manifest.get("skipped", []))
    finally:
        enc.unlink(missing_ok=True)


async def test_export_facts_unavailable_is_graceful(zone_data_root, monkeypatch):
    user = User(id="U2", email="u2@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def no_facts(_identity):
        return None  # 模擬記憶系統未連結

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            names = set(zf.namelist())
            assert "agents/A/facts.json" not in names  # 無事實時不產生該檔
            assert "profile.json" in names  # 其餘照常匯出
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["facts"] == 0
    finally:
        enc.unlink(missing_ok=True)


async def test_export_includes_the_activity_timeline_of_owned_agents(zone_data_root, monkeypatch):
    """活動時間軸（只有時間與識別碼）跟著自有 agent 匯出；別人的不在包裡。"""
    user = User(id="U3", email="u3@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    seen: list[str] = []

    async def fake_timeline(identity):
        seen.append(identity.agent_id)
        return [{"event_id": "user_turn:A:m1", "kind": "user_turn", "occurred_at": 5,
                 "session_id": "s1", "subject": "m1", "trust": "system", "metadata": {}}]

    monkeypatch.setattr(gx, "list_agent_events", fake_timeline)

    async def no_facts(_identity):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            timeline = json.loads(zf.read("agents/A/activity_timeline.json"))
            assert timeline["agent_id"] == "A" and timeline["count"] == 1
            assert timeline["events"][0]["event_id"] == "user_turn:A:m1"
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["activity_events"] == 1
            assert "agent_activity_timeline" in manifest["included"]
            assert "activity_timeline.json" in zf.read("README.txt").decode()
    finally:
        enc.unlink(missing_ok=True)
    assert seen == ["A"]  # 只查自有 agent


async def test_export_lists_an_unreadable_timeline_in_skipped(zone_data_root, monkeypatch):
    user = User(id="U4", email="u4@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def broken_timeline(_identity):
        raise RuntimeError("synthetic timeline failure")

    monkeypatch.setattr(gx, "list_agent_events", broken_timeline)

    async def no_facts(_identity):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            assert "agents/A/activity_timeline.json" not in set(zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            assert {"agent": "A", "reason": "activity_timeline_unavailable"} in manifest["skipped"]
            assert manifest["counts"]["activity_events"] == 0
    finally:
        enc.unlink(missing_ok=True)


async def test_export_includes_the_soul_prelude_of_owned_agents(zone_data_root, monkeypatch):
    """前情段落（ADR-0305）跟著自有 agent 匯出（含失效、已合併的）；別人的不在包裡."""
    user = User(id="U5", email="u5@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    seen: list[str] = []

    async def fake_prelude(identity):
        seen.append(identity.agent_id)
        return [{"id": 1, "kind": "home_trim", "content": "前情", "scope_version": 1}]

    monkeypatch.setattr(gx, "list_agent_segments", fake_prelude)

    async def no_facts(_identity):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            prelude = json.loads(zf.read("agents/A/soul_prelude.json"))
            assert prelude["agent_id"] == "A" and prelude["count"] == 1
            assert prelude["segments"][0]["content"] == "前情"
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["prelude_segments"] == 1
            assert "agent_soul_prelude" in manifest["included"]
            assert "soul_prelude.json" in zf.read("README.txt").decode()
    finally:
        enc.unlink(missing_ok=True)
    assert seen == ["A"]


async def test_export_includes_home_handover_records(zone_data_root, monkeypatch):
    """換家紀錄（ADR-0306）跟著自有 agent 匯出；形象來源另外整份匯出自己設的（ADR-0351）."""
    user = User(id="U7", email="u7@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    seen: list[str] = []

    async def fake_records(identity):
        seen.append(identity.agent_id)
        return {
            "soul_home_transitions": [{"id": 1, "old_session": "h1", "status": "pending"}],
            "soul_child_report_marks": [],
            "avatar_sources": [
                {"agent_id": "A", "owner_user_id": "U7", "project_id": "p_mine"},
                {"agent_id": "A", "owner_user_id": "an-admin", "project_id": "p_theirs"},
            ],
        }

    monkeypatch.setattr(gx.session_service, "list_agent_home_records", fake_records)
    asked: list[str] = []

    async def own_sources(user_id):
        asked.append(user_id)
        return [
            {"agent_id": "A", "project_id": "p_mine", "scope_version": 1, "updated_at": 1},
            {"agent_id": "NotMine", "project_id": "p_mine", "scope_version": 0, "updated_at": 2},
        ]

    monkeypatch.setattr(gx, "list_person_sources", own_sources)

    async def no_facts(_identity):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            records = json.loads(zf.read("agents/A/home_handover.json"))
            assert records["agent_id"] == "A"
            assert records["soul_home_transitions"][0]["old_session"] == "h1"
            assert "avatar_sources" not in records  # 別人設的列不跟著靈魂匯出
            sources = json.loads(zf.read("avatar_sources.json"))
            assert [s["agent_id"] for s in sources] == ["A", "NotMine"]
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["counts"]["home_handover_records"] == 1
            assert manifest["counts"]["avatar_sources"] == 2
            assert "avatar_sources" in manifest["included"]
            assert "agent_home_handover" in manifest["included"]
            assert "home_handover.json" in zf.read("README.txt").decode()
            assert "avatar_sources.json" in zf.read("README.txt").decode()
    finally:
        enc.unlink(missing_ok=True)
    assert seen == ["A"]
    assert asked == ["U7"]


@pytest.mark.parametrize("readable", [True, False])
async def test_export_includes_grants_made_from_my_words(zone_data_root, monkeypatch, readable):
    """授權清單（ADR-0357）的原話是這位人類說的；讀不到（例如還原還沒收尾）要寫進略過清單."""
    user = User(id="U9", email="u9@touka.io", hashed_password="h", owned_agents=[])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    asked: list[str] = []

    async def said_by(user_id):
        asked.append(user_id)
        if not readable:
            raise RuntimeError("synthetic restore in progress")
        return [{"project_id": "p1", "quote": "以後 npm test 不用問", "scope_text": "跑 npm test"}]

    monkeypatch.setattr(gx.session_service, "review_grants_said_by", said_by)
    enc = await gx.create_encrypted_export(user, _PHRASE)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            manifest = json.loads(zf.read("manifest.json"))
            assert "review_grants.json" in zf.read("README.txt").decode()
            assert "review_grants" in manifest["included"]
            assert manifest["counts"]["review_grants"] == int(readable)
            missing = {"reason": "review_grants_unavailable"}
            assert (missing in manifest["skipped"]) is not readable
            assert ("review_grants.json" in zf.namelist()) is readable
            if readable:
                (item,) = json.loads(zf.read("review_grants.json"))
                assert item["quote"] == "以後 npm test 不用問"
    finally:
        enc.unlink(missing_ok=True)
    assert asked == ["U9"]


@pytest.mark.parametrize("readable", [True, False])
async def test_export_includes_when_my_computer_settings_changed(
    zone_data_root, monkeypatch, empty_session_db, readable
):
    """設定變動（ADR-0397）只有本人的，不含資料夾的指紋和要告訴哪些靈魂；上次的樣子列在不匯出的."""
    user = User(id="U11", email="u11@touka.io", hashed_password="h", owned_agents=[])
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    changed = {
        "kind": "folder", "subject": "a" * 64, "name": "Games", "before": "run", "value": "read",
        "told": {"souls": ["Tidy"], "projects": []}, "by": "user", "since_ms": get_epoch_ms(),
    }  # fmt: skip
    rows = [EnvironmentChange(person=who, **changed) for who in ("U11", "somebody else")]
    async with get_async_db() as db:
        await environment_changes_db.save(db, {}, rows)
        if not readable:
            await db.execute("DROP TABLE environment_changes")
        await db.commit()
    enc = await gx.create_encrypted_export(user, _PHRASE)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            manifest = json.loads(zf.read("manifest.json"))
            assert "setting_changes.json" in zf.read("README.txt").decode()
            assert "setting_changes" in manifest["included"]
            assert any(one.startswith("environment_seen") for one in manifest["excluded"])
            assert manifest["counts"]["setting_changes"] == int(readable)
            missing = {"reason": "setting_changes_unavailable"}
            assert (missing in manifest["skipped"]) is not readable
            assert ("setting_changes.json" in zf.namelist()) is readable
            if readable:
                (item,) = json.loads(zf.read("setting_changes.json"))
                assert (item["name"], item["before"], item["value"]) == ("Games", "run", "read")
                assert not {"subject", "told", "person", "seq"} & set(item)
    finally:
        enc.unlink(missing_ok=True)


@pytest.mark.parametrize("readable", [True, False])
async def test_export_includes_what_i_scheduled(
    zone_data_root, monkeypatch, empty_session_db, readable
):
    """他排的排程和跑過哪幾次（ADR-0400）；要靈魂做的事在 Heartbeat，README 寫明不在這裡."""
    user = User(id="U12", email="u12@touka.io", hashed_password="h", owned_agents=[])
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)
    mine = HeartbeatSchedule(id="mine", agent_id="Tidy", init_prompt="只在 Heartbeat")
    await schedule_book.begin(mine, user.id, stop=False)
    await schedule_book.settle("mine", active=True)
    assert await schedule_book.admit(schedule_book.content_of(mine), 5)
    if not readable:
        async with get_async_db() as db:
            await db.execute("DROP TABLE schedule_runs")
            await db.commit()
    enc = await gx.create_encrypted_export(user, _PHRASE)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            manifest = json.loads(zf.read("manifest.json"))
            assert "schedules.json" in zf.read("README.txt").decode()
            assert "schedules" in manifest["included"]
            assert manifest["counts"]["schedules"] == int(readable)
            missing = {"reason": "schedules_unavailable"}
            assert (missing in manifest["skipped"]) is not readable
            assert ("schedules.json" in zf.namelist()) is readable
            if readable:
                found = json.loads(zf.read("schedules.json"))
                assert [row["schedule_id"] for row in found["orders"]] == ["mine"]
                assert [row["due_at"] for row in found["runs"]] == [5]
    finally:
        enc.unlink(missing_ok=True)


async def test_export_lists_an_unreadable_prelude_in_skipped(zone_data_root, monkeypatch):
    user = User(id="U6", email="u6@touka.io", hashed_password="h", owned_agents=["A"])
    monkeypatch.setattr(gx.session_service, "get_all_sessions", _empty)
    monkeypatch.setattr(gx.session_service, "get_all_projects", _empty)
    monkeypatch.setattr(gx, "find_avatar", lambda _uid: None)

    async def broken(_identity):
        raise RuntimeError("synthetic prelude failure")

    monkeypatch.setattr(gx, "list_agent_segments", broken)

    async def no_facts(_identity):
        return None

    enc = await gx.create_encrypted_export(user, _PHRASE, facts_fn=no_facts)
    try:
        with pyzipper.AESZipFile(str(enc)) as zf:
            zf.setpassword(_PHRASE.encode())
            assert "agents/A/soul_prelude.json" not in set(zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            assert {"agent": "A", "reason": "soul_prelude_unavailable"} in manifest["skipped"]
            assert manifest["counts"]["prelude_segments"] == 0
    finally:
        enc.unlink(missing_ok=True)


# ── endpoint: 需登入 + 密碼閘 + 密語驗證 + happy path ───────────────────────────

def test_export_my_data_requires_auth():
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/export-my-data",
                  json={"current_password": "x", "passphrase": _PHRASE})
    assert resp.status_code in (401, 403), f"got {resp.status_code}"


def test_export_my_data_wrong_password():
    user = AuthService().create_user("gdpr_wrong@touka.io", "correct_pw_123", role="normal")
    app.dependency_overrides[get_current_user] = lambda: user
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/export-my-data",
                  json={"current_password": "WRONG", "passphrase": _PHRASE})
    _clear()
    assert resp.status_code == 403, f"got {resp.status_code}"  # 401 會被前端續期重送
    assert resp.json()["detail"]["code"] == "AUTH_REAUTH_FAILED"


def test_export_my_data_short_passphrase_422():
    user = AuthService().create_user("gdpr_short@touka.io", "correct_pw_123", role="normal")
    app.dependency_overrides[get_current_user] = lambda: user
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/export-my-data",
                  json={"current_password": "correct_pw_123", "passphrase": "short"})
    _clear()
    assert resp.status_code == 422, f"got {resp.status_code}"


def test_export_my_data_happy_path(monkeypatch, tmp_path):
    user = AuthService().create_user("gdpr_ok@touka.io", "correct_pw_123", role="normal")
    enc = tmp_path / "out.zip"
    enc.write_bytes(b"PK\x05\x06" + b"\x00" * 18)  # 最小空 ZIP（EOCD）

    async def fake_export(u, pw, **_kw):
        assert u.id == user.id
        assert pw == _PHRASE
        return enc

    monkeypatch.setattr("src.routers.auth.create_encrypted_export", fake_export)
    app.dependency_overrides[get_current_user] = lambda: user
    c = TestClient(app, raise_server_exceptions=False)
    resp = c.post("/auth/export-my-data",
                  json={"current_password": "correct_pw_123", "passphrase": _PHRASE})
    _clear()
    assert resp.status_code == 200, f"got {resp.status_code}: {resp.text[:200]}"
    assert resp.headers["content-type"] == "application/zip"
    assert "touka_export" in resp.headers.get("content-disposition", "")
