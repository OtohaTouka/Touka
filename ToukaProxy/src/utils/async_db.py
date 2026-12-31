"""非同步資料庫管理模組.

負責對話 Session、專案審計與系統設定的持久化。
所有公開 API 均強制使用 AgentIdentity 物件 (Identity SSOT)。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import sqlite3
import uuid
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

import aiosqlite
from memory_server.models.conversation_search import ConversationPage, ConversationSearchError
from memory_server.tools import get_manager

from src.core.exceptions import ErrorCode, ToukaException, raise_error
from src.models.history import TreeHistory
from src.models.identity import AgentIdentity
from src.models.session_persistence import (
    FailedResult,
    PersistedStreamAdmission,
    SavedResult,
    SessionChanges,
    UnknownResult,
)
from src.services.agent_service import agent_service
from src.services.authorization_gateway import can_access_session, can_drive_soul
from src.services.resource_manager import resource_manager
from src.services.soul_service import soul_service
from src.services.ui_conversation_reader import (
    conversation_page,
    like_patterns,
    look_in,
)

from . import (
    away_permits_db,
    environment_changes_db,
    folder_owners_db,
    home_transitions,
    project_folders_db,
    review_grants_db,
    schedules_db,
    sent_messages_db,
    turn_checkpoints_db,
    turn_records_db,
    waiting_items_db,
)
from .agent_spellings import LEGACY_SOUL_PREFIX, legacy_spellings
from .auth_mode import normalize_auth_mode
from .history_manager import (
    TreeMessageManager,
    count_rounds_from_linear,
    get_linear_messages_from_tree,
)
from .interrupted_turn import (
    CONTINUE_ORIGIN,
    CONTINUE_PROMPT,
    continuable,
    interrupted_node_fields,
    is_continue_prompt,
)
from .mcp_request_identity import is_group_model
from .session_scope import (
    MADE_HERE,
    can_be_home,
    can_rebind_session,
    channel_session_id,
    is_empty_draft,
    is_heartbeat_channel,
    is_searchable_session,
    is_sns_channel,
    is_ui_turn_base,
    made_here,
    require_conversation_actor,
    require_session_scope,
)
from .time_utils import get_current_epoch, get_current_epoch_ms
from .tool_records import RECORD_BRIEF, annotate_history
from .user_intent import SYSTEM_SPEAKER

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

    from src.models.review_grants import ReviewGrantView
    from src.models.session_persistence import SaveResult
    from src.models.waiting_list import WaitingItem, WaitingReason

    from .grant_evidence import GrantState
    from .owner_message import OwnMessage, ProjectScopeNow, SentState
    from .turn_checkpoints_db import CheckpointRow

    # 和對話列同一個交易裡的額外寫入（剪裁寫前情段落，ADR-0305）
    type AfterWrite = Callable[[aiosqlite.Connection], Awaitable[object]]

logger = logging.getLogger(__name__)

# 可信活動紀錄的起點（system_settings 的鍵）：第一次建活動事件表時寫入，之後不改。
TRUSTED_TIMELINE_EPOCH_KEY = "trusted_timeline_epoch"

# 編號會重用的對話：舊對話庫裡哪一列之後的才是它的（ADR-0385；system_settings 的鍵，後面接編號）。
# 沒記的全部都算；建立時讀不到舊對話庫，記成比任何列號都大的（SQLite 整數上限），一列都不算。
ARCHIVE_START_KEY = "archive_start:"
_UNKNOWN_START = 2**63 - 1
_GET_SETTING = "SELECT value FROM system_settings WHERE key = ?"
_FORGET_SETTING = "DELETE FROM system_settings WHERE key = ?"
_SET_SETTING = (
    "INSERT INTO system_settings (key, value) VALUES (?, ?) "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)

# 心跳建家時對話綁的佔位專案編號：沒有真的專案。聊天請求與檔案工具一律當成沒有專案，
# 專案頁也不能建立或刪除它（搶建的列不會被使用；ADR-0304 2026-11-16 補記）。
PLACEHOLDER_PROJECT_ID = "default"


def get_db_dir() -> Path:
    """獲取資料庫目錄 (SSOT)。"""
    path = Path(resource_manager.get_base_path())
    path.mkdir(parents=True, exist_ok=True)
    return path


# 別人正在存時最多等多久。整段對話每次都重寫，在 Docker 掛進來的 Windows 資料夾上約每 MB 半秒
# （12/30 實測：10 MB 5.2 秒、20 MB 10.5 秒）；SQLite 預設的 5 秒會讓別段對話存不進去（ADR-0387）
DATABASE_WAIT_SECONDS: Final = 30


def get_db_path() -> Path:
    """獲取資料庫實體路徑 (SSOT)。"""
    return Path(resource_manager.get_base_path()) / "ui_sessions.db"


def get_restore_pending_path() -> Path:
    """持久還原標記與對話庫共用 Proxy 當次的資料根。"""
    return Path(resource_manager.get_base_path()) / ".session-restore-pending"


def _require_no_pending_restore() -> None:
    if resource_manager.exists(get_restore_pending_path()):
        raise ConversationSearchError("internal_error")


def refuse_during_restore() -> None:
    """還原還沒收尾時丟 409：資料庫可能正被換掉，讀到的不能當真（ADR-0304）."""
    if resource_manager.exists(get_restore_pending_path()):
        raise ToukaException(ErrorCode.SYSTEM_RESTORE_IN_PROGRESS)


class ReleasingConnection(sqlite3.Connection):
    """關閉時把還沒讀完的查詢一起收掉，鎖才會馬上放開.

    讀到一半被取消的那一輪（按停止）不會馬上從記憶體消失，它的例外還抓著查詢；sqlite 要等查詢
    不見才真的關閉，這段時間誰都存不進去，多久不一定（要等 Python 回收）。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """記得開過、還在的查詢."""
        super().__init__(*args, **kwargs)
        self._cursors: weakref.WeakSet[sqlite3.Cursor] = weakref.WeakSet()

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        """開一個查詢，記下來."""
        cursor = super().cursor(*args, **kwargs)
        self._cursors.add(cursor)
        return cursor

    def execute(self, *args: Any) -> Any:
        """原本的 ``execute`` 自己開查詢，不經過 ``cursor``，會漏記."""
        return self.cursor().execute(*args)

    def close(self) -> None:
        """先收查詢，再關；再關一次也沒事."""
        try:
            for cursor in list(self._cursors):
                cursor.close()
            self._cursors.clear()
        finally:
            super().close()


@asynccontextmanager
async def get_async_db() -> AsyncIterator[aiosqlite.Connection]:
    """提供 aiosqlite 的非同步連線內容管理器。"""
    get_db_dir()
    db = await aiosqlite.connect(
        str(get_db_path()), timeout=DATABASE_WAIT_SECONDS, factory=ReleasingConnection
    )
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()


@asynccontextmanager
async def guarded_db() -> AsyncIterator[aiosqlite.Connection]:
    """授權清單、「等你回來」清單與離開許可的讀寫都走這裡：還原還沒收尾時丟例外，不當成沒有.

    前後各看一次標記：前面擋還原到一半，後面擋做到一半資料庫被換掉（寫進去的可能被備份蓋掉）。
    """
    refuse_during_restore()
    async with get_async_db() as db:
        yield db
    refuse_during_restore()


_session_locks: dict[str, asyncio.Lock] = {}
_trim_locks: dict[str, asyncio.Lock] = {}
# 每段對話最後一次網頁存檔（單一行程，ADR-0207）；開始一輪時核對「這則是他剛存的」
_fresh_saves: dict[str, sent_messages_db.FreshSave] = {}
_persistence_epoch = uuid.uuid4().hex
_persistence_generations: dict[str, int] = {}


def trim_lock(session_id: str) -> asyncio.Lock:
    """往舊對話庫搬這一段的（剪裁、切分、換家），和重建它的，輪流做；順序見 ``soul_locks``."""
    return _trim_locks.setdefault(session_id, asyncio.Lock())


def session_generation(session_id: str) -> int:
    """這個編號的對話建立、刪除過幾次（這次啟動以來）；變了就不是原來那一段."""
    return _persistence_generations.get(session_id, 0)


class SessionPersistenceError(RuntimeError):
    """strict 讀取失敗；不得把不明狀態降級為 absence 或洩漏資料。"""

    def __init__(self) -> None:
        super().__init__("Session persistence could not be confirmed")


@dataclass(frozen=True)
class ReleasedSessions:
    """解除綁定的結果（筆數，只記 log）：刪掉的頻道、解除綁定的對話."""

    channels: int
    sessions: int


@dataclass(frozen=True)
class SessionSnapshot:
    """內部快照保留 owner 供既有授權判斷；公開路由須移除該欄。

    ``sent``：只有開始一輪（``admit_ui_stream``）時有，這一輪那則的送出紀錄狀態。
    ``checkpoint``：同上，這一輪存檔點的 token（ADR-0364）；沒建就是 None。
    ``continued``：同上，這一輪那則是「繼續」的提示（ADR-0367）；這時 ``sent`` 一定是 None。
    """

    session: dict[str, Any] | None
    revision: str
    sent: SentState | None = None
    checkpoint: str | None = None
    continued: bool = False


@dataclass(frozen=True)
class SessionBinding:
    """對話存在、綁的代理人（存檔原文，可能是 None）與擁有者；不含內容（任務清單用，ADR-0343）."""

    agent_id: str | None
    owner_user_id: str | None = None


def _reject_json_constant(_value: str) -> None:
    raise SessionPersistenceError


async def _strict_session_row(db: aiosqlite.Connection, session_id: str) -> dict[str, Any] | None:
    cursor = await db.execute("SELECT * FROM user_sessions WHERE id = ?", (session_id,))
    raw = await cursor.fetchone()
    if raw is None:
        return None
    return _parse_session_row(raw)


def _parse_session_row(raw: aiosqlite.Row) -> dict[str, Any]:
    row = dict(raw)
    row["auth_level"] = normalize_auth_mode(row["auth_level"])  # 舊值讀取時對照（ADR-0246）
    for field in ("messages", "active_mcp_servers", "active_skills"):
        row[field] = json.loads(row[field], parse_constant=_reject_json_constant)
    if not isinstance(row["messages"], dict):
        # Legacy 列表可由舊 API 顯示；本 conditional 路徑不能以轉換後的值背書原列。
        raise SessionPersistenceError
    TreeHistory.model_validate(row["messages"])
    if row["is_home"] not in (0, 1):
        raise SessionPersistenceError
    for field in ("updatedAt", "last_activity_at"):
        if type(row[field]) is not int:
            raise SessionPersistenceError
    for field in ("active_mcp_servers", "active_skills"):
        if not isinstance(row[field], list) or any(
            not isinstance(item, str) for item in row[field]
        ):
            raise SessionPersistenceError
    json.dumps(row, allow_nan=False)
    return row


def _session_revision(
    session_id: str, row: dict[str, Any] | None, identity: AgentIdentity | None
) -> str:
    # 家的兩欄不算（ADR-0301）：只有設家改它、存檔不寫它，設家不能讓別處手上的版本失效；
    # 主人打開舊對話（ADR-0277）也一樣，開著的分頁照樣存得進去
    content = (
        {k: v for k, v in row.items() if k not in {"is_home", "home_for_agent"}}
        | {"session_scope_version": made_here(row)}
        if row is not None
        else None
    )
    canonical = json.dumps(
        [
            _persistence_epoch,
            session_id,
            identity.agent_id if identity else None,
            identity.is_human if identity else False,
            _persistence_generations.get(session_id, 0),
            content,
        ],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _persistence_unknown() -> UnknownResult:
    return UnknownResult(
        status="unknown", error_code=ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id
    )


def _persistence_rejected(code: ErrorCode = ErrorCode.SESSION_SAVE_FAILED) -> FailedResult:
    return FailedResult(status="failed", error_code=ToukaException(code).error_id)


async def _delete_refused(
    db: aiosqlite.Connection, session_id: str, expected_revision: str, identity: AgentIdentity
) -> FailedResult | None:
    """這段對話現在不能刪的原因；可以刪回 None."""
    row = await _strict_session_row(db, session_id)
    if row is None:
        return _persistence_rejected(ErrorCode.SESSION_NOT_FOUND)
    if not expected_revision or expected_revision != _session_revision(session_id, row, identity):
        return _persistence_rejected()
    if row["is_home"]:
        return _persistence_rejected(ErrorCode.AUTH_PERMISSION_DENIED)
    if await home_transitions.blocks_delete(db, session_id):  # ADR-0306
        return _persistence_rejected(ErrorCode.SESSION_OLD_HOME_NOT_DELETABLE)
    return None


async def _write_session_row(db: aiosqlite.Connection, row: dict[str, Any]) -> None:
    """同一 BEGIN IMMEDIATE 交易內寫入；不開第二條連線，也不吞提交錯誤。"""
    await db.execute(
        """INSERT INTO user_sessions (
            id, title, messages, updatedAt, is_home, home_for_agent, agent_id, project_id,
            auth_level, active_mcp_servers, active_skills, last_activity_at,
            context_summary, owner_user_id, session_scope_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title=excluded.title, messages=excluded.messages, updatedAt=excluded.updatedAt,
            is_home=excluded.is_home, home_for_agent=excluded.home_for_agent,
            agent_id=excluded.agent_id,
            project_id=excluded.project_id, auth_level=excluded.auth_level,
            active_mcp_servers=excluded.active_mcp_servers, active_skills=excluded.active_skills,
            last_activity_at=excluded.last_activity_at, context_summary=excluded.context_summary,
            session_scope_version=excluded.session_scope_version""",
        (
            row["id"],
            row["title"],
            json.dumps(row["messages"], ensure_ascii=False, allow_nan=False),
            row["updatedAt"],
            row["is_home"],
            row["home_for_agent"],
            row["agent_id"],
            row["project_id"],
            row["auth_level"],
            json.dumps(row["active_mcp_servers"], ensure_ascii=False),
            json.dumps(row["active_skills"], ensure_ascii=False),
            row["last_activity_at"],
            row["context_summary"],
            row["owner_user_id"],
            row["session_scope_version"],
        ),
    )
    await away_permits_db.end_if_changed(db, row)  # 離開許可（ADR-0374）：改回來也不復活


def _apply_session_changes(
    session_id: str,
    existing: dict[str, Any] | None,
    changes: SessionChanges,
    identity: AgentIdentity | None,
) -> dict[str, Any]:
    now = int(get_current_epoch() * 1000)
    row = (
        dict(existing)
        if existing is not None
        else {
            "id": session_id,
            "title": "",
            "messages": TreeMessageManager.create_empty_tree(),
            "updatedAt": now,
            "is_home": 0,
            "home_for_agent": None,
            "agent_id": None,
            "project_id": None,
            "auth_level": "Manual",
            "active_mcp_servers": [],
            "active_skills": [],
            "last_activity_at": now,
            "context_summary": None,
            "owner_user_id": identity.agent_id if identity and identity.is_human else None,
            "session_scope_version": 1,
            # 讀出來的整列一定有這欄：新列少了它，第一次存檔回的版本號會和之後讀的對不上
            "former_agent_id": None,
        }
    )
    for field in changes.model_fields_set:
        value = getattr(changes, field)
        if field in {"agent_id", "home_for_agent"}:
            value = value.agent_id if value is not None else None
        elif field == "is_home":
            value = int(value)
        row[field] = value
    row["last_activity_at"] = now
    return row


def _canonical_session_agent(value: str | None) -> str | None:
    passport = agent_service.identify_agent(value) if value else None
    return passport["agent_id"] if passport and passport["is_toukasoul"] else value


async def _move_report_mark(
    db: aiosqlite.Connection, session: dict[str, Any], node: str | None
) -> None:
    """對話換了靈魂：回報位置同一個交易移到 ``node``，換之前的內容不會報給新靈魂（ADR-0307）."""
    await home_transitions.set_report_mark(
        db,
        session["id"],
        _canonical_session_agent(session["agent_id"]),
        node,
        get_current_epoch_ms(),
    )
    # 記的是原本那個靈魂的列號，在新的這個裡沒有意義
    await db.execute(_FORGET_SETTING, (ARCHIVE_START_KEY + session["id"],))


def canonical_agent_id(identity: AgentIdentity) -> str:
    """靈魂的正式 ID（別名換成註冊名）；和對話歸屬、家歸屬同一條規則."""
    return _canonical_session_agent(identity.agent_id) or identity.agent_id


def _last_archived_row(session_id: str, identity: AgentIdentity) -> int:
    """舊對話庫裡這個編號現在的最後一列；讀不到是「不知道」，不當成沒有."""
    try:
        soul = AgentIdentity(agent_id=canonical_agent_id(identity))
        store = get_manager().get_legacy_sync_service().get_store(soul)
        path = Path(store.db_path)
        # 連到別處、另一頭不在（磁碟沒接上）的，也是讀不到：往上第一個還在的要走得通
        there = next(p for p in (path, *path.parents) if p.exists(follow_symlinks=False))
        there.resolve(strict=True)
        return store.last_row(session_id)
    except Exception:
        logger.warning("Archived rows of %s are unknown for now", session_id, exc_info=True)
        return _UNKNOWN_START


async def archive_start(db: aiosqlite.Connection, session_id: str) -> int:
    """舊對話庫裡這個列號之後的才是這段對話的；讀取失敗往上拋，不當成沒記."""
    cursor = await db.execute(_GET_SETTING, (ARCHIVE_START_KEY + session_id,))
    row = await cursor.fetchone()
    return int(row["value"]) if row else 0


def _session_agent_candidates(identity: AgentIdentity) -> tuple[str, str]:
    return legacy_spellings(_canonical_session_agent(identity.agent_id) or identity.agent_id)


def soul_session_agents(identity: AgentIdentity) -> tuple[str, str]:
    """對話列裡這個靈魂可能的兩種寫法（正式 ID、舊前綴 ID）."""
    return _session_agent_candidates(identity)


def _check_session_write(
    existing: dict[str, Any] | None,
    row: dict[str, Any],
    identity: AgentIdentity | None,
    *,
    ui: bool = False,
    channel_id: str | None = None,
) -> None:
    bound = _canonical_session_agent(row["agent_id"])
    require_session_scope(row, bound, bound, _canonical_session_agent(row["home_for_agent"]))
    if existing is None and row["id"].startswith("touka.") and row["id"] != channel_id:
        raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
    if identity and identity.is_human:
        if existing and not can_access_session(
            identity, existing["agent_id"], existing["owner_user_id"]
        ):
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        for value in (existing["agent_id"] if existing else None, bound):
            if not value:
                continue
            passport = agent_service.identify_agent(value)
            is_soul = bool(passport and passport["is_toukasoul"])
            # 設定檔壞掉時暫時不算靈魂、甚至認不出來，但資料夾還在就照樣查，修好後才不會多出
            # 別人的對話（ADR-0361）
            name = passport["agent_id"] if is_soul else value.removeprefix(LEGACY_SOUL_PREFIX)
            agent = AgentIdentity(agent_id=name)
            if (is_soul or soul_service.has_soul_folder(agent)) and not can_drive_soul(
                identity, agent
            ):
                raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    elif bound != (_canonical_session_agent(identity.agent_id) if identity else None):
        raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
    if existing:
        old = _canonical_session_agent(existing["agent_id"])
        require_session_scope(
            existing, old, old, _canonical_session_agent(existing["home_for_agent"])
        )
        if old != bound:
            if not can_rebind_session(
                existing, human_ui=bool(ui and identity and identity.is_human), target=bound
            ):
                raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
            if not (is_empty_draft(existing) and is_empty_draft(row)):
                row["session_scope_version"] = 0
        else:
            row["agent_id"] = existing["agent_id"]


async def _session_access(
    db: aiosqlite.Connection, session_id: str, requester: AgentIdentity
) -> Literal["save", "soul"] | None:
    """請求者能不能在這段對話開新的一輪；不丟權限錯誤.

    - ``"save"``：通過和存檔同一套檢查，這一輪存得進去。
    - ``"soul"``：只是能驅動這段對話（前綴正規化後）的靈魂：舊前綴的列擁有者逐字比對會失敗，
      後面各層卻會正規化前綴後放行（第 2 輪審查 K5）；DebugAgent、代打別的靈魂也是這種。
    - ``None``：都不行。
    """
    row = await _strict_session_row(db, session_id)
    if row is None:
        return None
    try:
        _check_session_write(row, dict(row), requester)
    except ToukaException:
        bound = _canonical_session_agent(row["agent_id"])
        passport = agent_service.identify_agent(bound) if bound else None
        drives = bool(
            passport
            and passport["is_toukasoul"]
            and can_drive_soul(requester, AgentIdentity(agent_id=passport["agent_id"]))
        )
        return "soul" if drives else None
    return "save"


async def _has_table(db: aiosqlite.Connection, name: str) -> bool:
    """表在不在（還原或升級前的資料庫可能還沒建）."""
    cursor = await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    )
    return await cursor.fetchone() is not None


# 跟著對話一起失效的靈魂資料表（範圍版本 1 → 0；前情 ADR-0305、換家 ADR-0306）。
# 每句都是固定字面量（禁令 24）
_INVALIDATE_AGENT_SQL = {
    "soul_prelude_segments": (
        "UPDATE soul_prelude_segments SET scope_version = 0 WHERE agent_id IN (?, ?)"
    ),
    "soul_home_transitions": (
        "UPDATE soul_home_transitions SET scope_version = 0 WHERE agent_id IN (?, ?)"
    ),
    "soul_child_report_marks": (
        "UPDATE soul_child_report_marks SET scope_version = 0 WHERE agent_id IN (?, ?)"
    ),
    # 形象來源（ADR-0351）：同名的新靈魂、還原後都要重新設
    "avatar_sources": "UPDATE avatar_sources SET scope_version = 0 WHERE agent_id IN (?, ?)",
    # 離開許可（ADR-0374）：同名的新靈魂不接手；還原後另外整張表清空
    "away_permits": "DELETE FROM away_permits WHERE agent_id IN (?, ?)",
}
# 形象來源跟著專案走：刪專案、刪使用者的專案時刪列（ADR-0351）
_FORGET_PROJECT_AVATAR_SQL = "DELETE FROM avatar_sources WHERE project_id = ?"
_FORGET_AGENT_AVATAR_SQL = "DELETE FROM avatar_sources WHERE agent_id IN (?, ?)"
# 刪帳號（刪使用者的專案）時，那位人類設的列全部刪，連指到別人專案的孤兒列
_FORGET_PERSON_AVATAR_SQL = "DELETE FROM avatar_sources WHERE owner_user_id = ?"
# 解除綁定（ADR-0326 決定 10）：刪掉的代理人的對話只留給 owner_user_id 那位人類與管理員。
# 每句都是固定字面量（禁令 24）；名字的兩種寫法固定兩個值
_AGENT_ROW_IDS_SQL = "SELECT id FROM user_sessions WHERE agent_id IN (?, ?)"
_DELETE_CHANNEL_SQL = "DELETE FROM user_sessions WHERE id = ?"
_RELEASE_SESSIONS_SQL = (
    # 只靠家的標記對上、其實綁著別的代理人的列（舊版本的矛盾資料）：只清家的標記，綁定不動
    "UPDATE user_sessions SET "
    "former_agent_id = CASE WHEN agent_id IS NULL OR agent_id IN (?, ?) "
    "THEN COALESCE(agent_id, home_for_agent) ELSE former_agent_id END, "
    "agent_id = CASE WHEN agent_id IN (?, ?) THEN NULL ELSE agent_id END, "
    "is_home = 0, home_for_agent = NULL, session_scope_version = 0 "
    "WHERE agent_id IN (?, ?) OR home_for_agent IN (?, ?)"
)
_FORGET_AGENT_MARKS_SQL = "DELETE FROM soul_child_report_marks WHERE agent_id IN (?, ?)"
_INVALIDATE_ALL_SQL = {
    "soul_prelude_segments": "UPDATE soul_prelude_segments SET scope_version = 0",
    "soul_home_transitions": "UPDATE soul_home_transitions SET scope_version = 0",
    "soul_child_report_marks": "UPDATE soul_child_report_marks SET scope_version = 0",
    "avatar_sources": "UPDATE avatar_sources SET scope_version = 0",
}
# 刪靈魂前與重置後的計數不含形象來源（ADR-0351）：列可能是別人（共同擁有者、人類管理員）設的，
# 不該擋主人刪靈魂；刪靈魂的解除綁定會刪這些列，同名重建時失效，不留給新靈魂
_COUNT_HOME_RECORDS_SQL = {
    "soul_home_transitions": "SELECT COUNT(*) FROM soul_home_transitions WHERE agent_id IN (?, ?)",
    "soul_child_report_marks": (
        "SELECT COUNT(*) FROM soul_child_report_marks WHERE agent_id IN (?, ?)"
    ),
}
_PURGE_HOME_RECORDS_SQL = {
    "soul_home_transitions": "DELETE FROM soul_home_transitions WHERE agent_id IN (?, ?)",
    "soul_child_report_marks": "DELETE FROM soul_child_report_marks WHERE agent_id IN (?, ?)",
    "avatar_sources": _FORGET_AGENT_AVATAR_SQL,
}
_LIST_HOME_RECORDS_SQL = {
    "soul_home_transitions": (
        "SELECT * FROM soul_home_transitions WHERE agent_id IN (?, ?) ORDER BY id"
    ),
    "soul_child_report_marks": (
        "SELECT * FROM soul_child_report_marks WHERE agent_id IN (?, ?) ORDER BY session_id"
    ),
    "avatar_sources": (
        "SELECT * FROM avatar_sources WHERE agent_id IN (?, ?) ORDER BY owner_user_id"
    ),
}
_SCOPED_SOUL_TABLES = tuple(_INVALIDATE_ALL_SQL)
_HOME_RECORD_TABLES = tuple(_PURGE_HOME_RECORDS_SQL)
_CREATE_AVATAR_SOURCES_SQL = (
    "CREATE TABLE IF NOT EXISTS avatar_sources ("
    "agent_id TEXT NOT NULL, owner_user_id TEXT NOT NULL, project_id TEXT NOT NULL, "
    "scope_version INTEGER NOT NULL DEFAULT 1, updated_at INTEGER NOT NULL, "
    "PRIMARY KEY (agent_id, owner_user_id))"
)


async def forget_project_avatar_sources(db: aiosqlite.Connection, project_id: str) -> None:
    """專案刪了：指到它的形象來源一起刪（ADR-0351）；呼叫端負責 commit."""
    if await _has_table(db, "avatar_sources"):
        await db.execute(_FORGET_PROJECT_AVATAR_SQL, (project_id,))


async def _homes_of(db: aiosqlite.Connection, agent_id: str) -> list[str]:
    cursor = await db.execute(
        "SELECT id FROM user_sessions WHERE is_home = 1 AND home_for_agent IN (?, ?) ORDER BY id",
        (agent_id, f"ToukaSoul{agent_id}"),
    )
    return [row[0] for row in await cursor.fetchall()]


def new_home_after_write(identity: AgentIdentity, session_id: str) -> AfterWrite:
    """心跳建家：新列寫入的同一個交易裡確認沒有別的家，再照狀態對照表改交接紀錄（ADR-0306）."""
    agent_id = _canonical_session_agent(identity.agent_id) or identity.agent_id

    async def _after_write(db: aiosqlite.Connection) -> None:
        if [sid for sid in await _homes_of(db, agent_id) if sid != session_id]:
            # 讀家之後有人設了家：整筆退回，不做出兩個家
            raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
        await home_transitions.apply_home_change(
            db, agent_id, session_id, make_home=True, homes=[], now=get_current_epoch_ms()
        )

    return _after_write


def _owned_by(row: dict[str, Any] | None, requester: AgentIdentity) -> dict[str, Any]:
    """這段對話存在、而且是請求者本人的（「繼續」只限主人，ADR-0367）；否則 404／403.

    沒有主人的（心跳自己建的家與頻道）看綁的靈魂是不是他自己的，不看管理員身分（ADR-0372）。
    """
    if row is None:
        raise ToukaException(ErrorCode.SESSION_NOT_FOUND)
    owner, soul = row["owner_user_id"], _canonical_session_agent(row["agent_id"])
    if owner != requester.agent_id and (owner or soul not in requester.owned_agents):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return row


async def _on_a_computer(db: aiosqlite.Connection) -> set[str] | None:
    """選過電腦上資料夾的專案；讀不到是 ``None``，專案清單照樣列得出來."""
    try:
        return {row["project_id"] for row in await project_folders_db.listed_rows(db)}
    except Exception:
        logger.exception("Could not read which projects are on a computer")
        return None


def _said_where(row: aiosqlite.Row, listed: set[str] | None) -> dict[str, bool]:
    if listed is None and (row["root_path"] or "").strip():
        return {}  # 可能兩邊都有值：不確定就不說
    there = project_folders_db.on_computer(row["root_path"], listed=row["id"] in (listed or ()))
    return {"on_computer": there}


def _get_session_lock(session_id: str) -> asyncio.Lock:
    if session_id not in _session_locks:
        _session_locks[session_id] = asyncio.Lock()
    return _session_locks[session_id]


def _remember_ui_save(
    before: dict[str, Any] | None,
    after: dict[str, Any],
    saver: AgentIdentity | None,
    revision: str,
) -> None:
    """在存檔的鎖裡記下最後一次網頁存檔（``saver`` 是 ``None``：不是網頁存的，不記）."""
    if saver is not None and saver.is_human:
        _fresh_saves[after["id"]] = sent_messages_db.fresh_save(
            before, after, saver.agent_id, revision
        )


async def _open_turn_checkpoint(
    db: aiosqlite.Connection,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
    requester_id: str,
    turn_model: str | None,
) -> str | None:
    """開始一輪時建存檔點（ADR-0364）：沒帶模型（舊呼叫端）或還原還沒收尾時不建.

    還原收尾前建的列會在重開後被合併進還原回來的對話，所以不建。
    """
    if turn_model is None or resource_manager.exists(get_restore_pending_path()):
        return None
    return await turn_checkpoints_db.open_checkpoint(
        db, session, admission, requester_id, turn_model
    )


async def _checkpoint_write(write: Callable[[aiosqlite.Connection], Awaitable[object]]) -> None:
    """存檔點的一次寫入；失敗只記 log，這一輪照常（ADR-0364）."""
    try:
        async with get_async_db() as db:
            await write(db)
            await db.commit()
    except Exception:
        logger.warning("A turn checkpoint write failed; the turn goes on", exc_info=True)


def _same_scope(session: dict[str, Any], row: CheckpointRow) -> bool:
    """擁有者、綁的靈魂與範圍版本都和開始那一輪時一樣（換綁、解除綁定、失效都不合併）."""
    return (
        session["owner_user_id"] == row.owner_user_id
        and session["agent_id"] == row.agent_id
        and made_here(session) == (row.scope_version == MADE_HERE)
    )


async def _merged_session(db: aiosqlite.Connection, row: CheckpointRow) -> dict[str, Any] | None:
    """存檔點接回原本那段對話之後的整列；不該合併（或合併後讀不了）回 None.

    那則問題還是目前這一則時接在最後；後面已經有人說話就插在中間；已經有別的回覆（重新產生）就
    當成另一個版本。後兩種目前位置都不動。
    """
    if not row.began or row.node_fields is None:
        return None
    session = await _strict_session_row(db, row.session_id)
    if (
        session is None
        or not _same_scope(session, row)
        or await home_transitions.is_old_home(db, row.session_id)
        or await home_transitions.handover_started(db, row.session_id)
    ):
        return None
    tree = session["messages"]
    here, asked = tree.get("currentId"), row.user_parent_id
    if (
        tree["messages"].get(asked, {}).get("role") != "user"
        or row.assistant_node_id in tree["messages"]
    ):
        return None
    line = TreeMessageManager.get_linear_path(tree)
    later = next((node for node in line if node.get("parentId") == asked), None)
    tree = TreeMessageManager.append_node(
        tree,
        "assistant",
        row.content,
        name=row.model_name,
        parent_id=asked,
        node_id=row.assistant_node_id,
    )
    # 寫那一輪開始的時間，不是接回的時間：隔天才重開，問「那天做了什麼」才找得到
    tree["messages"][row.assistant_node_id]["timestamp"] = row.started_at
    if here != asked:
        tree["currentId"] = here
        if later is not None and later["role"] == "user":
            TreeMessageManager.move_before(tree, row.assistant_node_id, later["id"])
    fields = dict(row.node_fields)
    settled = fields.pop(turn_checkpoints_db.SETTLED, False)
    TreeMessageManager.add_new_fields(
        tree, row.assistant_node_id, fields if settled else interrupted_node_fields(fields)
    )
    try:
        TreeHistory.model_validate(tree)
    except ValueError:
        logger.warning("A turn checkpoint would make the conversation unreadable; dropped")
        return None
    return {**session, "messages": tree, "updatedAt": get_current_epoch_ms()}


class SessionService:
    """統一管理對話 Session 的服務類別 (SSOT)。"""

    @staticmethod
    async def searchable(
        db: aiosqlite.Connection,
        identity: AgentIdentity,
        patterns: tuple[str, str, str] = ("%", "%", "%"),
        only: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """這個靈魂現在查得到的對話；誰看得到只在這裡判斷（ADR-0277）.

        存檔裡沒有 ``patterns`` 的照樣核對歸屬，``messages`` 給 None。``only``：只看這一段。
        """
        _require_no_pending_restore()
        require_conversation_actor(identity, agent_service.identify_agent(identity.agent_id))
        target, alias = _session_agent_candidates(identity)
        homes = [
            dict(home)
            for home in await db.execute_fetchall(
                "SELECT id, agent_id, is_home, home_for_agent, session_scope_version "
                "FROM user_sessions WHERE is_home = 1 AND home_for_agent IN (?, ?)",
                (target, f"ToukaSoul{target}"),
            )
        ]
        if len(homes) > 1:
            raise_error(ErrorCode.SESSION_SCOPE_MISMATCH)
        for home in homes:
            SessionService.require_scope(home, identity)
        cursor = await db.execute(
            "SELECT id, agent_id, is_home, home_for_agent, session_scope_version, title, "
            "owner_user_id, CASE WHEN ifnull(messages, '') LIKE ? ESCAPE '\\' "
            "OR ifnull(messages, '') LIKE ? ESCAPE '\\' OR ifnull(messages, '') LIKE ? ESCAPE '\\' "
            "THEN ifnull(messages, '') END AS messages FROM user_sessions "
            "WHERE agent_id IN (?, ?) AND session_scope_version IN (1, 2) "
            "AND (? IS NULL OR id = ?)",
            (*patterns, target, alias, only, only),
        )
        async for raw in cursor:
            if is_searchable_session(row := dict(raw)):
                SessionService.require_scope(row, identity)
                yield row

    @staticmethod
    async def query_ui_conversations(
        identity: AgentIdentity,
        query: str,
        role: str | None,
        date_start: int | None,
        date_end: int | None,
        oldest_first: bool,
        limit: int,
        offset: int,
        ref: str | None = None,
    ) -> ConversationPage:
        """家候選先於內容讀取，全部查詢及切頁共用一個普通讀取交易。

        ``ref``：只要這一則，沒走的分支也算；解開與比對都在工作執行緒做。
        """
        try:
            _require_no_pending_restore()
            require_conversation_actor(identity, agent_service.identify_agent(identity.agent_id))
            if not resource_manager.exists(get_db_path()):
                return ConversationPage(0, [])
            async with get_async_db() as db:
                await db.execute("BEGIN")
                rows, beside, asked = [], [], (query, role, date_start, date_end)
                talks = SessionService.searchable(db, identity, like_patterns(query))
                async for talk in talks:
                    if talk["messages"] is None:  # 存檔裡沒有這串字
                        continue
                    found, near = await asyncio.to_thread(look_in, talk, *asked, ref)
                    rows += found
                    beside += near
                page = await asyncio.to_thread(
                    conversation_page, rows, *asked, oldest_first, limit, offset
                )
                await db.commit()
                return replace(page, beside=tuple(beside))
        except ConversationSearchError:
            raise
        except ToukaException as exc:
            reason = (
                "permission_denied"
                if exc.code == ErrorCode.SESSION_SCOPE_MISMATCH
                else "internal_error"
            )
            raise ConversationSearchError(reason) from None
        except Exception:
            raise ConversationSearchError("internal_error") from None

    @staticmethod
    def require_scope(row: dict[str, Any], identity: AgentIdentity) -> None:
        """讀取歷史前核對可信執行身分；與交易內寫入共用純規則。"""
        require_session_scope(
            row,
            _canonical_session_agent(row["agent_id"]),
            _canonical_session_agent(identity.agent_id),
            _canonical_session_agent(row["home_for_agent"]),
        )

    @staticmethod
    async def read_execution_snapshot(
        session_id: str, identity: AgentIdentity
    ) -> SessionSnapshot:
        """缺席可供建立；壞列與外靈魂不得當作空對話。"""
        snapshot = await SessionService.read_persistence_snapshot(session_id, identity)
        if snapshot.session is not None:
            SessionService.require_scope(snapshot.session, identity)
        return snapshot

    @staticmethod
    async def open_channel_session(
        kind: str, identity: AgentIdentity, *coordinates: str, title: str
    ) -> str:
        """內部頻道只能建立由可信身分與完整座標計算出的 ID。"""
        sid = channel_session_id(kind, _canonical_session_agent(identity.agent_id), *coordinates)
        changes = SessionChanges(
            title=title, messages=TreeMessageManager.create_empty_tree(), agent_id=identity
        )
        await SessionService.open_reused_session(sid, changes, identity, channel_id=sid)
        return sid

    @staticmethod
    async def open_reused_session(
        sid: str, changes: SessionChanges, identity: AgentIdentity, *, channel_id: str | None = None
    ) -> None:
        """編號會重用的對話：不在就建，同一個交易記下舊對話庫裡以前的到哪一列（ADR-0385）."""
        key = ARCHIVE_START_KEY + sid
        found = await SessionService.read_execution_snapshot(sid, identity)
        if found.session is not None and await get_system_setting(key) != str(_UNKNOWN_START):
            return
        # 切分先存進舊對話庫才存回：等它做完再看最後一列，不然以前的會排在後面、算成新的
        async with trim_lock(sid):
            found = await SessionService.read_execution_snapshot(sid, identity)
            last = str(await asyncio.to_thread(_last_archived_row, sid, identity))
            if found.session is not None:  # 建的時候讀不到：到現在為止的都不算，之後的照常
                await set_system_setting(key, last)
                return
            result = await SessionService._save_session(
                sid,
                changes,
                identity,
                expected_revision=found.revision,
                channel_id=channel_id,
                after_write=lambda db: db.execute(_SET_SETTING, (key, last)),
            )
        if not isinstance(result, SavedResult):
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)

    @staticmethod
    async def admit_ui_stream(
        session_id: str,
        admission: PersistedStreamAdmission,
        requester: AgentIdentity,
        target: AgentIdentity | None,
        *,
        turn_model: str | None = None,
    ) -> SessionSnapshot | SaveResult:
        """同一交易驗證生成基底與換綁，回傳提交的精確快照。

        ``turn_model``：帶了就在同一個交易建這一輪的存檔點（ADR-0364），快照帶它的 token。
        """
        if not requester.is_human:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        try:
            async with _get_session_lock(session_id), get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                row = await _strict_session_row(db, session_id)
                if (
                    row is None
                    or admission.revision != _session_revision(session_id, row, requester)
                    or not is_ui_turn_base(
                        row, admission.user_parent_id, admission.assistant_node_id
                    )
                ):
                    return _persistence_rejected()
                # 舊家不能開新的一輪（最後判定，ADR-0306）；新家第一次開始用記在同一個交易
                if await home_transitions.is_old_home(db, session_id):
                    return _persistence_rejected(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
                await home_transitions.mark_started(db, session_id, get_current_epoch_ms())
                changes = SessionChanges(agent_id=target) if target else SessionChanges()
                updated = _apply_session_changes(session_id, row, changes, requester)
                _check_session_write(row, updated, requester, ui=True)
                if row["agent_id"] != updated["agent_id"]:
                    await _write_session_row(db, updated)
                    # 位置放在這一輪使用者那則之前：對新靈魂說的第一句要算新內容
                    turn = updated["messages"]["messages"][admission.user_parent_id]
                    await _move_report_mark(db, updated, turn.get("parentId"))
                else:
                    updated = row
                continued = is_continue_prompt(updated["messages"], admission.user_parent_id)
                # 「繼續」的提示不是人打的：一律不寫送出紀錄；沒有紀錄的一輪照舊記開過口
                # （模型看到的這一則的字是瀏覽器送的，伺服器不核對，ADR-0367）
                plain = (
                    admission.model_copy(update={"typed": False, "edited_from": None})
                    if continued
                    else admission
                )
                sent = await sent_messages_db.record_turn(
                    db, updated, plain, requester.agent_id, _fresh_saves.get(session_id)
                )
                checkpoint = await _open_turn_checkpoint(
                    db, updated, admission, requester.agent_id, turn_model
                )
                result = SessionSnapshot(
                    updated,
                    _session_revision(session_id, updated, requester),
                    None if continued else sent,
                    checkpoint,
                    continued=continued,
                )
                await db.commit()
                return result
        except ToukaException:
            raise
        except Exception:
            logger.exception("A turn could not be started")
            return _persistence_unknown()

    @staticmethod
    async def continue_interrupted_turn(
        session_id: str, expected_revision: str, node_id: str, requester: AgentIdentity
    ) -> SessionSnapshot | SaveResult:
        """在被打斷那則底下接「繼續」的提示（ADR-0367）；只限對話主人本人，同一交易驗基底.

        擁有權先判（不給版本對不對的提示）；版本、目前位置、群聊不符回 failed（409），舊家回唯讀。
        不記成網頁存檔、不建存檔點：那一輪照一般網頁串流開始，``admit_ui_stream`` 認得出這則。
        """
        if not requester.is_human:
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        try:
            async with _get_session_lock(session_id), get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                row = _owned_by(await _strict_session_row(db, session_id), requester)
                if (
                    expected_revision != _session_revision(session_id, row, requester)
                    or is_group_model(row["agent_id"])
                    or not continuable(row["messages"], node_id)
                ):
                    return _persistence_rejected()
                if await home_transitions.is_old_home(db, session_id):
                    return _persistence_rejected(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
                tree = TreeMessageManager.append_node(
                    copy.deepcopy(row["messages"]),
                    "user",
                    CONTINUE_PROMPT,
                    name=SYSTEM_SPEAKER,
                    parent_id=node_id,
                    node_id=str(uuid.uuid4()),
                )
                TreeMessageManager.add_new_fields(
                    tree, tree["currentId"], {"origin": CONTINUE_ORIGIN}
                )
                TreeHistory.model_validate(tree)
                updated = {**row, "messages": tree, "updatedAt": get_current_epoch_ms()}
                _check_session_write(row, updated, requester, ui=True)
                await _write_session_row(db, updated)
                result = SessionSnapshot(
                    updated, _session_revision(session_id, updated, requester)
                )
                await db.commit()
                return result
        except ToukaException:
            raise
        except Exception:
            logger.exception("The continue prompt could not be confirmed")
            return _persistence_unknown()

    @staticmethod
    async def open_pulse_checkpoint(
        session_id: str, user_id: str, reply_id: str, identity: AgentIdentity
    ) -> str | None:
        """心跳的一個脈衝開始跑：建一列、直接標成開始了（ADR-0364）；建不成回 None、照跑."""
        base = PersistedStreamAdmission(
            mode="persistent", revision="pulse", user_parent_id=user_id, assistant_node_id=reply_id
        )
        token: str | None = None

        async def write(db: aiosqlite.Connection) -> None:
            nonlocal token
            await db.execute("BEGIN IMMEDIATE")
            session = await _strict_session_row(db, session_id)
            if session is not None:
                me = identity.agent_id
                token = await _open_turn_checkpoint(db, session, base, me, me)
            if token is not None:
                await turn_checkpoints_db.mark_began(db, session_id, reply_id, token)

        await _checkpoint_write(write)
        return token

    @staticmethod
    async def mark_turn_began(session_id: str, node_id: str, token: str) -> None:
        """這一輪開始生成了（ADR-0364）；失敗只記 log."""
        await _checkpoint_write(
            lambda db: turn_checkpoints_db.mark_began(db, session_id, node_id, token)
        )

    @staticmethod
    async def save_turn_progress(
        session_id: str, node_id: str, token: str, content: str, node_fields: dict[str, Any]
    ) -> None:
        """寫這一輪到目前的內容（ADR-0364）；失敗只記 log."""
        await _checkpoint_write(
            lambda db: turn_checkpoints_db.save_progress(
                db, session_id, node_id, token, content, node_fields
            )
        )

    @staticmethod
    async def discard_turn_checkpoint(session_id: str, node_id: str, token: str) -> None:
        """刪掉這一輪的存檔點（ADR-0364）；失敗只記 log，留到重開時由合併條件處理."""
        await _checkpoint_write(
            lambda db: turn_checkpoints_db.discard(db, session_id, node_id, token)
        )

    @staticmethod
    async def turn_checkpoints() -> list[CheckpointRow]:
        """重開時要合併的存檔點，新的先；還原還沒收尾或沒有資料庫時是空的."""
        if resource_manager.exists(get_restore_pending_path()) or not resource_manager.exists(
            get_db_path()
        ):
            return []
        async with get_async_db() as db:
            return await turn_checkpoints_db.all_checkpoints(db)

    @staticmethod
    async def merge_turn_checkpoint(row: CheckpointRow) -> bool:
        """把重開前沒做完的一輪接回原本那段對話（ADR-0364），回傳有沒有寫.

        對話鎖底下、一個交易：重開後版本號全換了，改成在交易裡核對內容（擁有者、靈魂、範圍版本、
        基底、舊家）；不合的就丟。寫入和刪列一起提交，啟動兩次也只合一次。對話列本身讀不了（strict
        讀取的 ``SessionPersistenceError``、JSON 或驗證錯誤）也丟，記一句固定的 warning、不附例外
        （驗證錯誤的字串會帶對話內容片段）；其他讀寫錯誤（資料庫鎖住、磁碟）列留著，下次啟動再試。
        不剪裁、不排交接、不寫活動事件。
        """
        try:
            async with _get_session_lock(row.session_id), get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                try:
                    merged = await _merged_session(db, row)
                except (SessionPersistenceError, ValueError):
                    logger.warning("A turn checkpoint's conversation could not be read; dropped")
                    merged = None
                if merged is not None:
                    await _write_session_row(db, merged)
                await turn_checkpoints_db.discard(
                    db, row.session_id, row.assistant_node_id, row.token
                )
                await db.commit()
                return merged is not None
        except Exception:
            logger.warning("A turn checkpoint could not be merged; it stays", exc_info=True)
            return False

    @staticmethod
    async def read_persistence_snapshot(
        session_id: str, identity: AgentIdentity
    ) -> SessionSnapshot:
        """只從成功 strict 讀取核發 token；呼叫端仍須既有 owner/agent 授權。"""
        try:
            async with _get_session_lock(session_id), get_async_db() as db:
                row = await _strict_session_row(db, session_id)
                return SessionSnapshot(row, _session_revision(session_id, row, identity))
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def conditional_save_session(
        session_id: str,
        expected_revision: str,
        changes: SessionChanges,
        identity: AgentIdentity,
        *,
        representation: str = "full",
        require_home: bool = False,
        after_write: AfterWrite | None = None,
    ) -> SaveResult:
        """SQLite 層 compare+write 原子化，任何不明讀取／提交錯誤皆 unknown。

        ``require_home``：剪裁用，交易內那一列已經不是家就不寫（家標記不算進版本，ADR-0301）。
        ``after_write``：剪裁用，在同一個交易裡寫前情段落（ADR-0305）；樹沒寫它就不跑，它失敗
        樹也不寫。
        """
        return await SessionService._save_session(
            session_id,
            changes,
            identity,
            expected_revision=expected_revision,
            representation=representation,
            require_home=require_home,
            after_write=after_write,
        )

    @staticmethod
    async def save_ui_session(
        session_id: str,
        expected_revision: str,
        changes: SessionChanges,
        requester: AgentIdentity,
        target: AgentIdentity | None,
    ) -> SaveResult:
        """UI 換綁專用入口；只採伺服器解析的目標，權限在交易內重驗。"""
        return await SessionService._save_session(
            session_id,
            changes.model_copy(update={"agent_id": target}),
            requester,
            expected_revision=expected_revision,
            ui=True,
        )

    @staticmethod
    async def downgrade_ui_session(session_id: str, requester: AgentIdentity) -> SaveResult:
        """把對話切回 Manual（ADR-0352 PR 2a D7-2）：和 UI 存檔同一條路（同一把鎖、``ui=True``）.

        不收前端的版本（同一處的竊賊不能一直改版本讓人切不回 Manual）；權限在交易內重驗，
        不通過時直接丟出（403）。回傳的版本用請求者本人的身分算。
        """
        return await SessionService._save_session(
            session_id, SessionChanges(auth_level="Manual"), requester, ui=True
        )

    @staticmethod
    async def _save_session(
        session_id: str,
        changes: SessionChanges,
        identity: AgentIdentity | None,
        *,
        expected_revision: str | None = None,
        representation: str = "full",
        ui: bool = False,
        message: tuple[str, str, str | None] | None = None,
        message_fields: dict[str, Any] | None = None,
        reply_id: str | None = None,
        owner_user_id: str | None = None,
        channel_id: str | None = None,
        require_home: bool = False,
        after_write: AfterWrite | None = None,
    ) -> SaveResult:
        """所有內容寫入共用鎖、嚴格讀取與同一個 IMMEDIATE 交易。"""
        try:
            async with _get_session_lock(session_id), get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                row = await _strict_session_row(db, session_id)
                if expected_revision is not None and expected_revision != _session_revision(
                    session_id, row, identity
                ):
                    return _persistence_rejected()
                if require_home and not (row and row["is_home"]):
                    return _persistence_rejected()
                # 已存在的對話，家標記只由 set_home 改（它先清掉同一個靈魂的舊家）；
                # 版本不含它（ADR-0301），帶版本的存檔改它一律擋下
                if (
                    expected_revision is not None
                    and row is not None
                    and {"is_home", "home_for_agent"} & changes.model_fields_set
                ):
                    return _persistence_rejected()
                if row is None and not {"title", "messages"}.issubset(changes.model_fields_set):
                    return _persistence_rejected()
                # 交接開始後舊家唯讀（第二段，看最新一筆有效紀錄）：內容寫入都擋（ADR-0306）
                if row is not None and await home_transitions.handover_started(db, session_id):
                    return _persistence_rejected(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
                updated = _apply_session_changes(session_id, row, changes, identity)
                _check_session_write(row, updated, identity, ui=ui, channel_id=channel_id)
                if (
                    row is not None
                    and updated["agent_id"] != row["agent_id"]
                    and await home_transitions.is_old_home(db, session_id)
                ):  # 舊家不能換靈魂
                    return _persistence_rejected(ErrorCode.SESSION_OLD_HOME_READ_ONLY)
                if message:
                    role, content, name = message
                    updated["messages"] = TreeMessageManager.append_node(
                        updated["messages"], role, content, name=name, reply_id=reply_id
                    )
                    if message_fields:  # 例如後端收集的工具步驟（ADR-0319 PR 2）
                        tree = updated["messages"]
                        TreeMessageManager.add_new_fields(
                            tree, tree["currentId"], message_fields
                        )
                    updated["updatedAt"] = int(get_current_epoch() * 1000)
                if row is None and owner_user_id is not None:
                    updated["owner_user_id"] = owner_user_id
                await _write_session_row(db, updated)
                await turn_records_db.follow_save(db, row, updated, by_hand=ui)
                await turn_checkpoints_db.follow_save(db, updated)
                if row is not None and updated["agent_id"] != row["agent_id"]:
                    # 同一個靈魂時字串不會變
                    await _move_report_mark(db, updated, updated["messages"].get("currentId"))
                if after_write is not None:
                    await after_write(db)
                if row is None:
                    _persistence_generations[session_id] = (
                        _persistence_generations.get(session_id, 0) + 1
                    )
                # 先建立回覆值，確保後續型別／序列化錯誤不會發生於提交之後。
                result = SavedResult(
                    status="saved",
                    representation=representation,
                    revision=_session_revision(session_id, updated, identity),
                )
                await db.commit()
                _remember_ui_save(row, updated, identity if ui else None, result.revision)
                return result
        except ToukaException as exc:
            if expected_revision is None:
                raise
            return _persistence_rejected(exc.code)
        except Exception:
            logger.exception("Session persistence could not be confirmed")
            return _persistence_unknown()

    @staticmethod
    async def conditional_delete_session(
        session_id: str,
        expected_revision: str,
        identity: AgentIdentity,
        *,
        erase_copy: Callable[[], Awaitable[None]] | None = None,
        after_delete: Callable[[aiosqlite.Connection], Awaitable[None]] | None = None,
    ) -> SaveResult:
        """刪除也持同一把鎖；已缺席不能冒充刪除成功，home 保護保持。

        ``erase_copy``：刪靈魂那份（``soul_copies``；呼叫端拿著 ``trim_lock``）。確定對話刪得掉才叫
        它，它丟例外對話就不刪；叫完再檢查一次才刪對話。``after_delete`` 在刪對話的同一個交易裡叫。
        """
        try:
            async with _get_session_lock(session_id):
                if erase_copy is not None:
                    async with get_async_db() as db:
                        refused = await _delete_refused(db, session_id, expected_revision, identity)
                    if refused is not None:
                        return refused
                    await erase_copy()
                async with get_async_db() as db:
                    await db.execute("BEGIN IMMEDIATE")
                    refused = await _delete_refused(db, session_id, expected_revision, identity)
                    if refused is not None:
                        return refused
                    await db.execute("DELETE FROM user_sessions WHERE id = ?", (session_id,))
                    await turn_records_db.forget_session(db, session_id)
                    await environment_changes_db.forget_strays(db)
                    await schedules_db.stop_strays(db)
                    await home_transitions.forget_session(db, session_id)  # ADR-0306
                    if after_delete is not None:
                        await after_delete(db)
                    # 保守先撤銷舊 generation；即使 commit outcome unknown 也不可重播旧 token。
                    _persistence_generations[session_id] = (
                        _persistence_generations.get(session_id, 0) + 1
                    )
                    await db.commit()
                    return SavedResult(
                        status="saved",
                        representation="full",
                        revision=_session_revision(session_id, None, identity),
                    )
        except Exception as exc:  # 只記種類：讀壞的對話時，例外的字裡有對話內容
            name = type(exc).__name__
            logger.warning("Delete of %s could not be confirmed (%s)", session_id, name)
            return _persistence_unknown()

    @staticmethod
    async def get_all_sessions() -> list[dict[str, Any]]:
        """獲取所有對話，按更新時間排序；讀不到丟 ``SessionPersistenceError``，不回空清單."""
        try:
            async with get_async_db() as db:
                cursor = await db.execute("SELECT * FROM user_sessions ORDER BY updatedAt DESC")
                rows = await cursor.fetchall()
                try:  # 只是清單上的標記：讀不到時清單照常，擋寫入的各閘照舊失敗（ADR-0306）
                    old_homes = await home_transitions.all_old_homes(db)
                except Exception:
                    logger.warning("Old homes are unreadable; the list shows none", exc_info=True)
                    old_homes = set()

            sessions = []
            for row in rows:
                s = dict(row)
                try:
                    messages = json.loads(s["messages"])
                    s["messages"] = messages

                    # 計算對話圈數 (Round Count) - 以 User 訊息數量為基準
                    path = get_linear_messages_from_tree(messages)
                    s["round_count"] = count_rounds_from_linear(path)
                except Exception:
                    logger.exception("Error parsing messages for session %s", s.get("id"))
                    s["messages"] = TreeMessageManager.create_empty_tree()
                    s["round_count"] = 0

                s["is_home"] = bool(s["is_home"])
                s["is_old_home"] = s["id"] in old_homes  # 舊家（唯讀，ADR-0306）
                s["auth_level"] = normalize_auth_mode(s.get("auth_level"))
                try:
                    s["active_mcp_servers"] = json.loads(s.get("active_mcp_servers", "[]"))
                except Exception:
                    s["active_mcp_servers"] = []
                try:
                    s["active_skills"] = json.loads(s.get("active_skills", "[]"))
                except Exception:
                    s["active_skills"] = []
                sessions.append(s)
        except Exception:
            logger.exception("Error listing sessions")
            raise SessionPersistenceError from None
        else:
            return sessions

    @staticmethod
    async def session_binding(session_id: str) -> SessionBinding | None:
        """這段對話存不存在、綁誰、誰的；只讀兩個欄位，不解析對話樹（每輪、每次啟動都會用）.

        不存在回 ``None``；讀不到丟 ``SessionPersistenceError``，不把不明狀態當成不存在。
        """
        try:
            async with get_async_db() as db:
                cursor = await db.execute(
                    "SELECT agent_id, owner_user_id FROM user_sessions WHERE id = ?", (session_id,)
                )
                row = await cursor.fetchone()
        except Exception:
            raise SessionPersistenceError from None
        return None if row is None else SessionBinding(row["agent_id"], row["owner_user_id"])

    @staticmethod
    async def has_any_session() -> bool:
        """資料庫裡有沒有任何一段對話；讀不到丟 ``SessionPersistenceError``."""
        try:
            async with get_async_db() as db:
                cursor = await db.execute("SELECT 1 FROM user_sessions LIMIT 1")
                row = await cursor.fetchone()
        except Exception:
            raise SessionPersistenceError from None
        return row is not None

    @staticmethod
    async def get_session_by_id(session_id: str) -> dict[str, Any] | None:
        """根據 ID 獲取單一對話。"""
        try:
            async with (
                get_async_db() as db,
                db.execute("SELECT * FROM user_sessions WHERE id = ?", (session_id,)) as cursor,
            ):
                row = await cursor.fetchone()

            if row:
                s = dict(row)
                try:
                    messages = json.loads(s["messages"])
                    s["messages"] = messages

                    path = get_linear_messages_from_tree(messages)
                    s["round_count"] = count_rounds_from_linear(path)
                except Exception:
                    logger.exception("Error parsing messages for session %s", session_id)
                    s["messages"] = TreeMessageManager.create_empty_tree()
                    s["round_count"] = 0

                s["is_home"] = bool(s["is_home"])
                s["auth_level"] = normalize_auth_mode(s.get("auth_level"))
                try:
                    s["active_mcp_servers"] = json.loads(s.get("active_mcp_servers", "[]"))
                except Exception:
                    s["active_mcp_servers"] = []
                try:
                    s["active_skills"] = json.loads(s.get("active_skills", "[]"))
                except Exception:
                    s["active_skills"] = []
                return s
        except Exception:
            logger.exception("Error getting session %s", session_id)
            return None
        else:
            return None

    @staticmethod
    async def project_scope_now(session_id: str | None) -> ProjectScopeNow | None:
        """這段對話現在的專案世代（每次用到都重讀）；沒有專案、還原還沒收尾都回 ``None``.

        先讀再看標記：讀到還原進來的內容時，標記一定已經在了。讀不到時丟例外，由呼叫端當成不能用。
        """
        if not session_id:
            return None
        async with get_async_db() as db:
            scope = await sent_messages_db.scope_of_session(db, session_id)
        return None if resource_manager.exists(get_restore_pending_path()) else scope

    @staticmethod
    async def still_sent(session_id: str, author_id: str, message: OwnMessage) -> bool:
        """這一則的送出紀錄還在，也沒有還沒收尾的還原（先讀再看標記）；讀不到時丟例外."""
        async with get_async_db() as db:
            found = await sent_messages_db.still_sent(db, session_id, author_id, message)
        return found and not resource_manager.exists(get_restore_pending_path())

    @staticmethod
    async def current_review_grants(project_id: str) -> list[ReviewGrantView]:
        """這個專案現在有效的授權清單（ADR-0357）."""
        async with guarded_db() as db:
            return await review_grants_db.list_current(db, project_id)

    @staticmethod
    async def review_grants_said_by(user_id: str) -> list[dict[str, Any]]:
        """依這個人說的話記下的授權（個人資料匯出）."""
        async with guarded_db() as db:
            return await review_grants_db.said_by(db, user_id)

    @staticmethod
    async def revoke_review_grant(project_id: str, grant_id: str, revoked_by: str) -> bool:
        """撤銷一筆；沒有這一筆回 False."""
        async with guarded_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            found = await review_grants_db.revoke_one(
                db, project_id, grant_id, revoked_by, by_human=True
            )
            await db.commit()
            return found

    @staticmethod
    async def note_waiting(
        session_id: str, tool: str, preview: str, reason_code: WaitingReason
    ) -> None:
        """「等你回來」清單記一列（ADR-0374）；沒有這段對話、或它沒有主人時不寫."""
        async with guarded_db() as db:
            await waiting_items_db.add_item(db, session_id, tool, preview, reason_code)
            await db.commit()

    @staticmethod
    async def waiting_items(session_id: str, owner_user_id: str) -> list[WaitingItem]:
        """這個人的這段對話的「等你回來」清單，新的在前；過期的順手刪掉.

        讀不到丟 ``SessionPersistenceError``；還原還沒收尾照樣丟 ``SYSTEM_RESTORE_IN_PROGRESS``。
        """
        try:
            async with guarded_db() as db:
                items = await waiting_items_db.list_items(db, session_id, owner_user_id)
                await waiting_items_db.drop_expired(db)
                return items
        except aiosqlite.Error:
            raise SessionPersistenceError from None

    @staticmethod
    async def clear_waiting(session_id: str, owner_user_id: str, through_id: int) -> int:
        """主人清掉看過的（編號到 ``through_id`` 為止），回清了幾列；例外同 ``waiting_items``."""
        try:
            async with guarded_db() as db:
                cleared = await waiting_items_db.clear_items(
                    db, session_id, owner_user_id, through_id
                )
                await db.commit()
                return cleared
        except aiosqlite.Error:
            raise SessionPersistenceError from None

    @staticmethod
    async def any_review_grant_revoked(session_id: str) -> bool:
        """這段對話的話記下的授權，有沒有被撤銷過的."""
        async with guarded_db() as db:
            return await review_grants_db.any_revoked(db, session_id)

    @staticmethod
    async def review_grant_state(session_id: str, latest_node_id: str) -> GrantState | None:
        """審查員送審前看的：這段對話的專案世代、有效的清單與撤銷，同一個讀交易."""
        async with guarded_db() as db:
            await db.execute("BEGIN")
            return await review_grants_db.read_state(db, session_id, latest_node_id)

    @staticmethod
    async def note_human_spoke(session_id: str, speaker_id: str | None = None) -> None:
        """人開了口、對話裡沒有紀錄：這之前的話不能再被引用（ADR-0357）.

        呼叫端還不知道說話的是不是這段對話的主人時給 ``speaker_id``，不是就不記。
        """
        async with guarded_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            if speaker_id is None or await sent_messages_db.owns(db, session_id, speaker_id):
                await sent_messages_db.note_spoke(db, session_id)
            await db.commit()

    @staticmethod
    async def settle_review_grants(
        project_id: str,
        session_id: str,
        owner_id: str,
        latest_node_id: str,
        revoke: Sequence[str],
        new: review_grants_db.NewGrant | None,
    ) -> tuple[list[str], str | None]:
        """審查員的撤銷與建立，同一個交易；回（真的撤銷的, 新的編號，沒建立是 None）."""
        async with guarded_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            done = await review_grants_db.settle(
                db, project_id, session_id, owner_id, latest_node_id, revoke, new
            )
            await db.commit()
            return done

    @staticmethod
    async def get_all_projects() -> list[dict[str, Any]] | None:
        """獲取所有專案（依更新時間排序），讀不到是 ``None``；專案世代的欄位只給伺服器用，不帶出去。

        ``on_computer``：資料夾在專案主人的電腦上（ADR-0378）；不確定時沒有這一欄。
        """
        internal = sent_messages_db.PROJECT_INTERNAL_COLUMNS
        try:
            async with (
                get_async_db() as db,
                db.execute("SELECT * FROM projects ORDER BY updatedAt DESC") as cursor,
            ):
                rows = await cursor.fetchall()
                listed = await _on_a_computer(db)
            return [
                {k: v for k, v in dict(row).items() if k not in internal}
                | _said_where(row, listed)
                for row in rows
            ]
        except Exception:
            logger.exception("Error listing projects")
            return None

    @staticmethod
    async def get_project_agent_ids(project_id: str) -> list[str]:
        """獲取某專案下所有會話的 agent_id（擁有權判定 SSOT）。"""
        try:
            async with (
                get_async_db() as db,
                db.execute(
                    "SELECT DISTINCT agent_id FROM user_sessions WHERE project_id = ?",
                    (project_id,),
                ) as cursor,
            ):
                rows = await cursor.fetchall()
            return [row["agent_id"] for row in rows if row["agent_id"]]
        except Exception:
            logger.exception("Error getting project agents for %s", project_id)
            return []

    @staticmethod
    async def get_project_owner(project_id: str) -> str | None:
        """ADR-0107：取得專案的明確擁有者 user_id（無 owner 或查詢失敗 → None）。"""
        if not project_id:
            return None
        try:
            async with (
                get_async_db() as db,
                db.execute(
                    "SELECT owner_user_id FROM projects WHERE id = ?", (project_id,)
                ) as cursor,
            ):
                row = await cursor.fetchone()
            return row["owner_user_id"] if row else None
        except Exception:
            logger.exception("Error getting project owner for %s", project_id)
            return None

    @staticmethod
    async def project_exists(project_id: str) -> bool:
        """專案登記列是否已存在於 DB（E-fix）。

        用於區分「建立新專案」(id 尚未持久化) 與「操作既有孤兒專案」(無 owner、無
        session 的遺留列)——後者不可由非 admin 修改/刪除。get_project_owner 回 None
        無法區分此二者 (無列 vs 列存在但 owner 為 NULL)，故另設此述詞。讀不到時丟
        ``SYSTEM_ERROR``：當成新專案的話，一次讀取失敗就能讓別人刪掉遺留列。
        """
        if not project_id:
            return False
        try:
            async with (
                get_async_db() as db,
                db.execute("SELECT 1 FROM projects WHERE id = ? LIMIT 1", (project_id,)) as cursor,
            ):
                return await cursor.fetchone() is not None
        except Exception as exc:
            logger.exception("Error checking project existence for %s", project_id)
            raise ToukaException(ErrorCode.SYSTEM_ERROR) from exc

    @staticmethod
    async def clear_projects_owned_by(user_id: str, *, account_gone: bool = False) -> int:
        """ADR-0107：刪除某使用者擁有專案的「設定列」，回傳清除的專案數。

        其底下 sessions 的 project_id 置 NULL（**保留對話內容**，只解除專案標籤）。
        ⚠️**不刪除實體 root_path 資料夾**——僅移除 Touka 的專案登記。
        帳號已經刪掉的（``account_gone``），「上一位主人」的記錄也不留他的編號（ADR-0332）。
        """
        if not user_id:
            return 0
        async with get_async_db() as db:
            async with db.execute(
                "SELECT id FROM projects WHERE owner_user_id = ?", (user_id,)
            ) as cursor:
                pids = [row["id"] for row in await cursor.fetchall()]
            for pid in pids:
                # 解除對話與此專案的關聯（保留對話本身）。佔位編號是所有人的家對話共用的，
                # 只刪搶建的列、不動對話（ADR-0304 2026-11-16 補記）
                if pid != PLACEHOLDER_PROJECT_ID:
                    await db.execute(
                        "UPDATE user_sessions SET project_id = NULL WHERE project_id = ?", (pid,)
                    )
                # 刪除專案設定列（不觸碰 root_path 實體資料夾，記下是誰留的，ADR-0332）
                await folder_owners_db.note(db, pid)
                await db.execute("DELETE FROM projects WHERE id = ?", (pid,))
                await forget_project_avatar_sources(db, pid)
                await project_folders_db.forget(db, pid)
                await review_grants_db.revoke_project(db, pid, review_grants_db.PROJECT_DELETED)
                await away_permits_db.forget_project(db, pid)  # 離開許可（ADR-0374）
            if await _has_table(db, "avatar_sources"):  # ADR-0351：這位人類設的形象來源
                await db.execute(_FORGET_PERSON_AVATAR_SQL, (user_id,))
            if account_gone:
                await folder_owners_db.forget_person(db, user_id)
            await db.commit()
        return len(pids)

    @staticmethod
    async def read_home_snapshot(identity: AgentIdentity) -> SessionSnapshot | None:
        """一次讀出全部候選與樹；absence、歸屬拒絕和儲存失敗不可混同。"""
        try:
            agent_id = _canonical_session_agent(identity.agent_id)
            async with get_async_db() as db:
                cursor = await db.execute(
                    "SELECT * FROM user_sessions WHERE is_home = 1 AND home_for_agent IN (?, ?)",
                    (agent_id, f"ToukaSoul{agent_id}"),
                )
                rows = await cursor.fetchall()
            if not rows:
                return None
            if len(rows) != 1:
                raise_error(ErrorCode.SESSION_SCOPE_MISMATCH)
            row = _parse_session_row(rows[0])
            require_session_scope(
                row,
                _canonical_session_agent(row["agent_id"]),
                agent_id,
                _canonical_session_agent(row["home_for_agent"]),
            )
            return SessionSnapshot(row, _session_revision(row["id"], row, identity))
        except ToukaException:
            raise
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def home_session_ids(identity: AgentIdentity) -> list[str]:
        """標成這個靈魂的家的對話編號（只讀編號、不讀內容；正常只有一個）."""
        async with get_async_db() as db:
            return await _homes_of(db, canonical_agent_id(identity))

    @staticmethod
    async def get_home_session_id(identity: AgentIdentity) -> str | None:
        """顯示入口不回傳矛盾家；執行入口應使用嚴格快照。"""
        try:
            snapshot = await SessionService.read_home_snapshot(identity)
            return snapshot.session["id"] if snapshot else None
        except ToukaException:
            logger.warning("SESSION_SCOPE_MISMATCH")
            return None

    @staticmethod
    async def upsert_session(
        session_id: str,
        title: str,
        messages: dict | list,
        identity: AgentIdentity | None = None,
        project_id: str | None = None,
        auth_level: str | None = None,
        active_mcp_servers: list[str] | None = None,
        active_skills: list[str] | None = None,
        is_home: bool | None = None,
        home_for_agent: str | None = None,
        updatedAt: int | None = None,
        context_summary: str | None = None,
        owner_user_id: str | None = None,
    ) -> bool:
        """新增或更新對話 (Identity SSOT)。

        內容寫入交由共用交易取得 session 鎖並驗證最新綁定。

        ADR-0092 Phase D：``context_summary`` 為 session 級摘要欄位（None=保留舊值）。

        ``identity`` 語意固定為「session 所屬 agent」；``owner_user_id`` 為明確人類
        歸屬（僅 INSERT 時寫入、UPDATE 永不改——比照 ADR-0107 projects）。
        """
        return await SessionService._upsert_session_unlocked(
            session_id=session_id,
            title=title,
            messages=messages,
            identity=identity,
            project_id=project_id,
            auth_level=auth_level,
            active_mcp_servers=active_mcp_servers,
            active_skills=active_skills,
            is_home=is_home,
            home_for_agent=home_for_agent,
            updatedAt=updatedAt,
            context_summary=context_summary,
            owner_user_id=owner_user_id,
        )

    @staticmethod
    async def _upsert_session_unlocked(
        session_id: str,
        title: str,
        messages: dict | list,
        identity: AgentIdentity | None = None,
        project_id: str | None = None,
        auth_level: str | None = None,
        active_mcp_servers: list[str] | None = None,
        active_skills: list[str] | None = None,
        is_home: bool | None = None,
        home_for_agent: str | None = None,
        updatedAt: int | None = None,
        context_summary: str | None = None,
        owner_user_id: str | None = None,
    ) -> bool:
        """整理舊式 upsert 參數；由共用保存交易取得鎖。"""
        values = {
            "title": title,
            "messages": messages,
            "updatedAt": updatedAt or int(get_current_epoch() * 1000),
            "project_id": project_id or None,
            "auth_level": auth_level,
            "active_mcp_servers": active_mcp_servers,
            "active_skills": active_skills,
            "is_home": is_home,
            "context_summary": context_summary,
            "agent_id": identity if identity and not identity.is_human else None,
            "home_for_agent": AgentIdentity(agent_id=home_for_agent) if home_for_agent else None,
        }
        if isinstance(messages, list):
            values["messages"] = TreeHistory.from_flat_list(messages).model_dump(mode="json")
        try:
            result = await SessionService._save_session(
                session_id,
                SessionChanges(**{k: v for k, v in values.items() if v is not None}),
                identity,
                owner_user_id=owner_user_id,
            )
        except ToukaException:
            raise
        except Exception:
            logger.exception("Error upserting session %s", session_id)
            return False
        else:
            return result.status == "saved"

    @staticmethod
    async def append_message_to_session(
        session_id: str,
        role: str,
        content: str,
        name: str | None = None,
        identity: AgentIdentity | None = None,
        extra_fields: dict[str, Any] | None = None,
        reply_id: str | None = None,
    ) -> bool:
        """向現有對話追加訊息 (Identity SSOT)；``extra_fields`` 一併存進新節點（如工具步驟）。"""
        result = await SessionService._save_session(
            session_id,
            SessionChanges(),
            identity,
            message=(role, content, name),
            message_fields=extra_fields,
            reply_id=reply_id,
        )
        return result.status == "saved"

    @staticmethod
    async def delete_session(session_id: str) -> bool:
        """刪除對話。家對話禁止刪除。"""
        session = await SessionService.get_session_by_id(session_id)
        if not session:
            return False
        if session["is_home"]:
            msg = "Home session cannot be deleted"
            raise ValueError(msg)

        try:
            async with get_async_db() as db:
                await db.execute("DELETE FROM user_sessions WHERE id = ?", (session_id,))
                await turn_records_db.forget_session(db, session_id)
                await environment_changes_db.forget_strays(db)
                await schedules_db.stop_strays(db)
                await db.commit()
        except Exception:
            logger.exception("Error deleting session %s", session_id)
            raise
        else:
            return True

    @staticmethod
    async def invalidate_agent_sessions(identity: AgentIdentity) -> None:
        """新靈魂可用前撤銷舊列來源標記；不修改內容、綁定或人類歸屬。"""
        try:
            target, alias = _session_agent_candidates(identity)
            async with get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute(
                    "UPDATE user_sessions SET session_scope_version = 0 "
                    "WHERE agent_id IN (?, ?) OR home_for_agent IN (?, ?)",
                    (target, alias, target, alias),
                )
                # 舊前情與換家紀錄不給同名的新靈魂看（ADR-0305、0306）
                for table, sql in _INVALIDATE_AGENT_SQL.items():
                    if await _has_table(db, table):
                        await db.execute(sql, (target, alias))
                await db.commit()
        except Exception:
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None

    @staticmethod
    async def release_agent_sessions(identity: AgentIdentity) -> ReleasedSessions:
        """名字被刪掉或要給新代理人用時：舊對話不再綁著這個名字（ADR-0326 決定 10）.

        一個交易：這個靈魂自己的心跳、SNS 頻道刪掉（和重置一致；編號是算出來的，同名新靈魂會
        算出同一個）；其他對話與家的標記解除綁定，``former_agent_id`` 記原本綁的名字，只剩
        ``owner_user_id`` 那位人類與管理員看得到；回報位置刪掉（失效的位置永遠改不回來）；
        前情與換家紀錄設失效（自訂模型的路不會呼叫 ``invalidate_agent_sessions``）。

        資料庫檔不存在或沒有表回 0 筆、不建檔。任何錯誤丟 ``SESSION_SAVE_FAILED``，整個交易不寫。
        """
        try:
            if not resource_manager.exists(get_db_path()):
                return ReleasedSessions(channels=0, sessions=0)
            target, alias = _session_agent_candidates(identity)
            async with get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                if not await _has_table(db, "user_sessions"):
                    await db.rollback()
                    return ReleasedSessions(channels=0, sessions=0)
                cursor = await db.execute(_AGENT_ROW_IDS_SQL, (target, alias))
                channels = [
                    row["id"]
                    for row in await cursor.fetchall()
                    if is_heartbeat_channel(row["id"]) or is_sns_channel(row["id"])
                ]
                for sid in channels:
                    await db.execute(_DELETE_CHANNEL_SQL, (sid,))
                    await turn_records_db.forget_session(db, sid)
                cursor = await db.execute(_RELEASE_SESSIONS_SQL, (target, alias) * 4)
                released = cursor.rowcount or 0
                if await _has_table(db, "soul_child_report_marks"):
                    await db.execute(_FORGET_AGENT_MARKS_SQL, (target, alias))
                if await _has_table(db, "environment_changes"):  # 只說給它聽的設定變動
                    await environment_changes_db.forget_strays(db)
                    await environment_changes_db.forget_soul(db, (target, alias), gone=True)
                if await _has_table(db, "schedule_orders"):  # 同名的新靈魂不接手舊排程（ADR-0398）
                    await schedules_db.stop_strays(db)
                    await schedules_db.forget_soul(db, (target, alias))
                if await _has_table(db, "avatar_sources"):  # 靈魂刪掉了，形象來源不留
                    await db.execute(_FORGET_AGENT_AVATAR_SQL, (target, alias))
                for table in ("soul_prelude_segments", "soul_home_transitions", "away_permits"):
                    if await _has_table(db, table):
                        await db.execute(_INVALIDATE_AGENT_SQL[table], (target, alias))
                await db.commit()
        except Exception:
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None
        return ReleasedSessions(channels=len(channels), sessions=released)

    @staticmethod
    def mark_restore_pending() -> None:
        """子程序覆蓋資料前先原子寫入，讓中斷後的啟動仍能補降標記。"""
        resource_manager.write_file_text(get_restore_pending_path(), "pending\n")

    @staticmethod
    async def invalidate_restored_sessions() -> None:
        """撤銷全部列的來源標記，成功後才解除持久搜尋封鎖；送出紀錄與專案世代一起失效。"""
        try:
            if resource_manager.exists(get_db_path()):
                async with get_async_db() as db:
                    await db.execute("BEGIN IMMEDIATE")
                    await sent_messages_db.drop_foreign_schema(db)  # 在任何寫入之前
                    cursor = await db.execute("PRAGMA table_xinfo(user_sessions)")
                    columns = {row["name"] for row in await cursor.fetchall()}
                    # 缺表或欄位留給正常啟動 migration，新增標記預設即為 0。
                    if "session_scope_version" in columns:
                        await db.execute("UPDATE user_sessions SET session_scope_version = 0")
                    # 還原的對話來源不可信，前情與換家紀錄一起失效
                    for table in _SCOPED_SOUL_TABLES:
                        if await _has_table(db, table):
                            await db.execute(_INVALIDATE_ALL_SQL[table])
                    await sent_messages_db.forget_all(db)
                    await review_grants_db.forget_all(db)  # 存了序號，要跟序號一起重來
                    await turn_checkpoints_db.forget_all(db)  # 備份帶回來的半截內容不信
                    await waiting_items_db.forget_all(db)  # 「等你回來」清單也不信
                    await away_permits_db.forget_all(db)  # 備份帶回來的離開許可一律不算
                    await turn_records_db.create_table(db)  # 內容跟著回來；形狀不對的不用
                    await environment_changes_db.create_table(db)  # 一樣
                    await schedules_db.forget_all(db)  # 備份說的「誰排的」不算，每個都要人確認
                    await db.commit()
            resource_manager.remove_file(get_restore_pending_path())
        except Exception as exc:
            # 失敗後搜尋會一直被擋：日誌要看得出是哪一種；只記固定的原因或例外類別，不記內容
            known = isinstance(exc, sent_messages_db.SentRecordError)
            reason = str(exc) if known else type(exc).__name__
            logger.warning("SESSION_RESTORE_INVALIDATION_FAILED (%s)", reason)
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED) from None

    @staticmethod
    async def recover_pending_restore() -> None:
        """啟動補降失敗時繼續服務，但保留持久標記讓搜尋維持拒絕。"""
        try:
            if resource_manager.exists(get_restore_pending_path()):
                await SessionService.invalidate_restored_sessions()
        except Exception:
            logger.warning("SESSION_RESTORE_RECOVERY_FAILED")

    @staticmethod
    async def purge_agent_sessions(identity: AgentIdentity) -> int:
        """刪除某 agent 的**全部**會話（含 home；破壞性重置 Batch 6 用）。回刪除筆數。"""
        async with get_async_db() as db:
            await turn_records_db.forget_agent(db, *_session_agent_candidates(identity))
            cur = await db.execute(
                "DELETE FROM user_sessions WHERE agent_id IN (?, ?)",
                _session_agent_candidates(identity),
            )
            await environment_changes_db.forget_strays(db)
            await schedules_db.stop_strays(db)
            await db.commit()
            return cur.rowcount or 0

    @staticmethod
    async def count_agent_sessions(identity: AgentIdentity) -> int:
        """某 agent 的會話筆數（完整性自檢用）。"""
        async with (
            get_async_db() as db,
            db.execute(
                "SELECT COUNT(*) FROM user_sessions WHERE agent_id IN (?, ?)",
                _session_agent_candidates(identity),
            ) as cur,
        ):
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    @staticmethod
    async def set_home(session_id: str, identity: AgentIdentity, is_home: bool) -> bool:
        """設定或取消家對話 (Identity SSOT)；同一個交易裡照狀態對照表改交接紀錄（ADR-0306）.

        取消家只對現任家有作用；換家時舊家留下紀錄（之後是唯讀的舊家），還沒開始用的新家
        改回去或改設別段時當沒換過。
        """
        agent_id = _canonical_session_agent(identity.agent_id) or identity.agent_id
        if is_home and not can_be_home(session_id):
            raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
        try:
            async with _get_session_lock(session_id), get_async_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                row = await _strict_session_row(db, session_id)
                if row is None:
                    raise_error(ErrorCode.SESSION_NOT_FOUND)
                _check_session_write(row, dict(row), identity)
                homes = await _homes_of(db, agent_id)
                await home_transitions.apply_home_change(
                    db,
                    agent_id,
                    session_id,
                    make_home=is_home,
                    homes=homes,
                    now=get_current_epoch_ms(),
                )
                if is_home:
                    await db.execute(
                        "UPDATE user_sessions SET is_home = 0, home_for_agent = NULL "
                        "WHERE home_for_agent IN (?, ?) AND id != ?",
                        (agent_id, f"ToukaSoul{agent_id}", session_id),
                    )
                    await db.execute(
                        "UPDATE user_sessions SET is_home = 1, home_for_agent = ? WHERE id = ?",
                        (agent_id, session_id),
                    )
                elif session_id in homes:
                    await db.execute(
                        "UPDATE user_sessions SET is_home = 0, home_for_agent = NULL WHERE id = ?",
                        (session_id,),
                    )
                await db.commit()
        except ToukaException:
            raise
        except Exception:
            logger.exception("Error setting home for %s", agent_id)
            return False
        else:
            return True

    @staticmethod
    async def is_old_home(session_id: str) -> bool:
        """舊家（唯讀）：由交接紀錄推導；讀不到時丟 SessionPersistenceError（ADR-0306）."""
        try:
            async with get_async_db() as db:
                return await home_transitions.is_old_home(db, session_id)
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def old_home_blocks_delete(session_id: str) -> bool:
        """舊家交接完成前不能刪；讀不到時丟 SessionPersistenceError."""
        try:
            async with get_async_db() as db:
                return await home_transitions.blocks_delete(db, session_id)
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def check_old_home(
        session_id: str, *, mark_started: bool, requester: AgentIdentity | None
    ) -> bool:
        """開新的一輪之前的檢查：舊家回 True（要擋）；``mark_started`` 時順便記新家開始用.

        ``requester``（已驗證的請求者）要能用這段對話（和存檔同一套歸屬與權限規則）；不能用時
        什麼都不寫、回 False（不透露是不是舊家），由後面的層照原樣拒絕。沒有身分的內部路徑
        （SNS 閘道）照舊。只有真的是還沒開始用的新家才開寫入交易；讀寫不到時丟
        SessionPersistenceError。
        """
        try:
            async with get_async_db() as db:
                old = await home_transitions.is_old_home(db, session_id)
                fresh = (
                    not old
                    and mark_started
                    and await home_transitions.is_unused_new_home(db, session_id)
                )
                if not (old or fresh):
                    return False
                if requester is not None:
                    access = await _session_access(db, session_id, requester)
                    if access is None:
                        return False
                    # 存不進新家的（DebugAgent、代打別的靈魂的非人類身分）不記開始用：
                    # 不是事實，人工測試也不該改到別的靈魂的紀錄（第 3 輪審查 L6）
                    fresh = fresh and (access == "save" or requester.is_human)
                if fresh:
                    await db.execute("BEGIN IMMEDIATE")
                    await home_transitions.mark_started(db, session_id, get_current_epoch_ms())
                    await db.commit()
                return old
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def read_handover_source(session_id: str) -> dict[str, Any] | None:
        """交接與回報讀對話（背景，沒有請求者）；不存在回 None，讀不到丟 SessionPersistenceError."""
        try:
            async with get_async_db() as db:
                return await _strict_session_row(db, session_id)
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def read_unfinished_old_homes(identity: AgentIdentity) -> list[dict[str, Any]]:
        """還沒交接完的舊家（依紀錄順序、不含現任家）；主線帶它們的原文（ADR-0306）."""
        try:
            agent_id = _canonical_session_agent(identity.agent_id) or identity.agent_id
            async with get_async_db() as db:
                sessions = []
                for sid in await home_transitions.unfinished_old_homes(db, agent_id):
                    try:
                        row = await _strict_session_row(db, sid)
                    except (SessionPersistenceError, ValueError, TypeError):
                        # 一段舊家壞掉不能讓整個靈魂每一輪都失敗：跳過、記下來
                        logger.warning("Old home %s is unreadable; not sent", sid)
                        continue
                    if row is None:
                        continue
                    try:
                        require_session_scope(
                            row,
                            _canonical_session_agent(row["agent_id"]),
                            agent_id,
                            _canonical_session_agent(row["home_for_agent"]),
                        )
                    except ToukaException:
                        logger.warning("Old home %s is out of scope; not sent", sid)
                        continue
                    sessions.append(row)
                return sessions
        except Exception:
            raise SessionPersistenceError from None

    @staticmethod
    async def count_agent_home_records(identity: AgentIdentity) -> int:
        """某靈魂的換家紀錄與回報位置筆數（重置殘留自檢、刪靈魂前檢查用；不含形象來源）."""
        async with get_async_db() as db:
            total = 0
            for table in _COUNT_HOME_RECORDS_SQL:
                cursor = await db.execute(
                    _COUNT_HOME_RECORDS_SQL[table], _session_agent_candidates(identity)
                )
                row = await cursor.fetchone()
                total += int(row[0]) if row else 0
            return total

    @staticmethod
    async def purge_agent_home_records(identity: AgentIdentity) -> int:
        """刪除某靈魂的換家紀錄、回報位置與形象來源（破壞性重置用）；回刪除筆數."""
        async with get_async_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            total = 0
            for table in _HOME_RECORD_TABLES:
                cursor = await db.execute(
                    _PURGE_HOME_RECORDS_SQL[table], _session_agent_candidates(identity)
                )
                total += cursor.rowcount or 0
            await db.commit()
            return total

    @staticmethod
    async def list_agent_home_records(identity: AgentIdentity) -> dict[str, list[dict[str, Any]]]:
        """某靈魂的換家紀錄、回報位置與形象來源（GDPR 匯出用；只有編號與狀態，沒有內容）."""
        async with get_async_db() as db:
            result: dict[str, list[dict[str, Any]]] = {}
            for table in _HOME_RECORD_TABLES:
                cursor = await db.execute(
                    _LIST_HOME_RECORDS_SQL[table], _session_agent_candidates(identity)
                )
                result[table] = [dict(row) for row in await cursor.fetchall()]
            return result


session_service = SessionService()

# --- Helpers ---


def home_messages_of(
    session: dict[str, Any], current_session_id: str | None = None
) -> list[dict[str, Any]]:
    """已讀到的家對話要送的訊息（不含 system）；它就是目前這段對話時回空（ADR-0305 審查 F16）.

    插話放回那一則 AI 回覆（ADR-0249）；工具只帶簡短紀錄，名稱與固定的成敗，不帶參數與結果
    （ADR-0319 PR 3）；內容裡假的紀錄標記換掉。
    """
    if session["id"] == current_session_id:
        return []
    linear = TreeMessageManager.get_linear_path(session["messages"])
    dialogue = [m for m in linear if m.get("role") != "system"]
    return annotate_history(dialogue, level=RECORD_BRIEF)


async def get_project_context(project_id: str) -> str:
    """獲取專案上下文描述。"""
    if not project_id or not get_db_path().exists():
        return ""
    try:
        async with (
            get_async_db() as db,
            db.execute(
                "SELECT name, root_path FROM projects WHERE id = ?",
                (project_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
            if row:
                return (
                    f"\n\n[Project Context: 📁 {row['name']}]\n"
                    f"Working Directory: {row['root_path']}\n"
                    "Note: You have CRUD permissions within this directory."
                )
    except Exception:
        logger.exception("Error fetching project context for %s", project_id)
        return ""
    else:
        return ""


async def read_project_place(project_id: str) -> aiosqlite.Row | None:
    """專案的名稱、根目錄，和它在使用者電腦上的資料夾（ADR-0378）；讀不到時丟例外.

    解讀只在 ``services/project_place.py``。``listed`` 是 NULL＝沒有選過電腦上的資料夾。
    """
    if not get_db_path().exists():
        return None
    async with get_async_db() as db:
        return await project_folders_db.read_place(db, project_id)


def conversation_project(session_id: str) -> sqlite3.Row | None:
    """這段對話、它的專案和專案選的電腦資料夾，直接讀一次；沒有選過的專案是 ``None``（ADR-0378）.

    開始跑程式前的最後一次確認中間不能等別的，所以是同步的，也不等鎖：寫的那邊要靠同一個事件迴圈才
    寫得完。讀不到（忙、還原中、索引或表還沒建）一律丟例外，呼叫端當成不知道。
    """
    db = sqlite3.connect(f"{get_db_path().resolve().as_uri()}?mode=ro", uri=True, timeout=0)
    try:
        db.row_factory = sqlite3.Row
        row = db.execute(project_folders_db.OF_CONVERSATION, (session_id,)).fetchone()
    finally:
        db.close()
    refuse_during_restore()  # 讀完才看：讀的時候資料庫可能正被換掉
    return row


async def get_project_root_path(project_id: str) -> str | None:
    """獲取特定專案的物理根目錄路徑 (SSOT)；資料夾在使用者電腦上的專案沒有（ADR-0378）。"""
    if not project_id:
        return None
    try:
        row = await read_project_place(project_id)
    except Exception:
        logger.exception("Error fetching project root path for %s", project_id)
        return None
    if row is None or row["listed"] is not None:
        return None
    return row["root_path"] if (row["root_path"] or "").strip() else ""


async def list_project_root_paths() -> list[str]:
    """所有專案的根目錄（ADR-0292 hook 路徑界線）；讀不到時丟例外，不回空清單（fail-closed）。"""
    if not get_db_path().exists():
        return []
    async with (
        get_async_db() as db,
        db.execute("SELECT root_path FROM projects") as cursor,
    ):
        rows = await cursor.fetchall()
    return [row["root_path"] for row in rows if row["root_path"]]


async def add_project_event(
    project_id: str, identity: AgentIdentity, action: str, summary: str
) -> None:
    """記錄專案審計事件 (Identity SSOT)。"""
    if not project_id:
        return
    agent_id = identity.agent_id
    try:
        # H-fix: store milliseconds to match every sibling timestamp (save_project /
        # upsert_session / ProjectModel.updatedAt all use get_current_epoch()*1000).
        now = int(get_current_epoch() * 1000)
        async with get_async_db() as db:
            await db.execute(
                "INSERT INTO project_audit "
                "(project_id, agent_id, action, summary, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (project_id, agent_id, action, summary, now),
            )
            await db.commit()
    except Exception:
        logger.exception("Error recording project event")


async def get_system_setting(key: str, default: Any = None) -> Any:
    """獲取系統設定。"""
    if not get_db_path().exists():
        return default
    try:
        async with (
            get_async_db() as db,
            db.execute(_GET_SETTING, (key,)) as cursor,
        ):
            row = await cursor.fetchone()
            return row["value"] if row else default
    except Exception:
        return default


async def set_system_setting(key: str, value: str) -> bool:
    """設置系統設定；寫不進去時記 log、回 False。"""
    try:
        async with get_async_db() as db:
            await db.execute(_SET_SETTING, (key, value))
            await db.commit()
    except Exception:
        logger.exception("Error setting system setting %s", key)
        return False
    return True


# 升級時既有子對話的回報位置：只取字串的目前節點（不是字串、內容壞掉都當沒有），
# 由 SQLite 取值，不把整份對話讀進記憶體
_INITIAL_REPORT_MARKS_SQL = (
    "SELECT id, agent_id, CASE WHEN json_valid(messages) THEN "
    "CASE WHEN json_type(messages, '$.currentId') = 'text' "
    "THEN json_extract(messages, '$.currentId') END END "
    "FROM user_sessions WHERE is_home = 0 AND agent_id IS NOT NULL"
)


async def _initial_report_marks(db: aiosqlite.Connection) -> list[tuple[str, str, str | None]]:
    cursor = await db.execute(_INITIAL_REPORT_MARKS_SQL)
    return [
        (sid, _canonical_session_agent(agent) or agent, node)
        for sid, agent, node in await cursor.fetchall()
    ]


async def init_db_async() -> None:
    """初始化資料庫表結構並執行遷移。"""
    async with get_async_db() as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_sessions (
                id TEXT PRIMARY KEY,
                title TEXT,
                messages TEXT,
                updatedAt INTEGER,
                is_home INTEGER DEFAULT 0,
                home_for_agent TEXT,
                agent_id TEXT,
                project_id TEXT,
                auth_level TEXT DEFAULT 'Manual',
                active_mcp_servers TEXT DEFAULT '[]',
                active_skills TEXT DEFAULT '[]',
                last_activity_at INTEGER,
                context_summary TEXT,
                owner_user_id TEXT,
                session_scope_version INTEGER NOT NULL DEFAULT 0,
                former_agent_id TEXT
            )
        """
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS projects ("
            "id TEXT PRIMARY KEY, name TEXT NOT NULL, "
            "root_path TEXT NOT NULL, description TEXT, "
            "owner_user_id TEXT, "  # ADR-0107: explicit human owner (set on create by humans)
            "updatedAt INTEGER NOT NULL, "
            "reviewer_rules TEXT)"  # ADR-0340 E3：給 Auto 審查員的專案規則
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS project_audit ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "project_id TEXT NOT NULL, agent_id TEXT NOT NULL, "
            "action TEXT NOT NULL, summary TEXT, "
            "timestamp INTEGER NOT NULL)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        # 可信活動事件：只有 id、計數與固定列舉值，不存內容；只由 continuity_events 的 recorder
        # 寫（trust 一律 'system'），讀寫在 utils/continuity_events_db.py。
        await db.execute(
            "CREATE TABLE IF NOT EXISTS continuity_events ("
            "event_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, kind TEXT NOT NULL, "
            "occurred_at INTEGER NOT NULL, session_id TEXT, subject TEXT NOT NULL, "
            "trust TEXT NOT NULL DEFAULT 'system', metadata TEXT NOT NULL DEFAULT '{}')"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_continuity_events_agent_kind_time "
            "ON continuity_events (agent_id, kind, occurred_at)"
        )
        await db.execute(
            "INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)",
            (TRUSTED_TIMELINE_EPOCH_KEY, str(get_current_epoch_ms())),
        )
        # 靈魂前情段落（3d，ADR-0305）：讀寫在 utils/soul_prelude_db.py；範圍版本和對話一起失效
        await db.execute(
            "CREATE TABLE IF NOT EXISTS soul_prelude_segments ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id TEXT NOT NULL, "
            "scope_version INTEGER NOT NULL DEFAULT 1, kind TEXT NOT NULL, "
            "source_session TEXT NOT NULL, dedupe_key TEXT NOT NULL, "
            "covers_from INTEGER, covers_to INTEGER, content TEXT NOT NULL, "
            "created_at INTEGER NOT NULL, merged_into INTEGER)"
        )
        # 只有有效列（範圍版本 1）要唯一：失效列可以重複，失效兩次才不會撞（審查 F1）
        await db.execute("DROP INDEX IF EXISTS idx_soul_prelude_unique")
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_soul_prelude_live_unique "
            "ON soul_prelude_segments (agent_id, kind, source_session, dedupe_key) "
            "WHERE scope_version = 1"
        )
        # 靈魂的形象來源（ADR-0351）：讀寫在 utils/avatar_sources_db.py；範圍版本和對話一起失效
        await db.execute(_CREATE_AVATAR_SOURCES_SQL)
        # 專案在使用者電腦上的資料夾（ADR-0378）
        await project_folders_db.prepare(db)
        await db.commit()

        # Migration: Add missing columns
        cursor = await db.execute("PRAGMA table_info(user_sessions)")
        columns = [row[1] for row in await cursor.fetchall()]
        if "agent_id" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN agent_id TEXT")
        if "project_id" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN project_id TEXT")
        if "auth_level" not in columns:
            await db.execute(
                "ALTER TABLE user_sessions ADD COLUMN auth_level TEXT DEFAULT 'Manual'"
            )
        if "active_mcp_servers" not in columns:
            await db.execute(
                "ALTER TABLE user_sessions ADD COLUMN active_mcp_servers TEXT DEFAULT '[]'"
            )
        if "active_skills" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN active_skills TEXT DEFAULT '[]'")
        if "last_activity_at" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN last_activity_at INTEGER")
        if "context_summary" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN context_summary TEXT")
        # Session 明確人類歸屬：owner_user_id（比照 ADR-0107 projects 遷移 pattern；
        # human 建立時記錄、UPDATE 永不改；NULL＝legacy 沿用 agent-derived 判定）。
        if "owner_user_id" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN owner_user_id TEXT")
        if "session_scope_version" not in columns:
            await db.execute(
                "ALTER TABLE user_sessions ADD COLUMN "
                "session_scope_version INTEGER NOT NULL DEFAULT 0"
            )
        # 解除綁定時綁的是誰（ADR-0326 決定 10）：只由 release_agent_sessions 寫，存檔不寫
        if "former_agent_id" not in columns:
            await db.execute("ALTER TABLE user_sessions ADD COLUMN former_agent_id TEXT")
        await db.execute(project_folders_db.CREATE_PLACE_INDEX)  # 欄位都補完才建得了

        # 換家交接紀錄與子對話回報位置（3d PR 2a，ADR-0306）：升級時既有子對話的回報位置
        # 設在當下內容，不補寫歷史；之後新建的子對話沒有位置（全部算新內容）。
        # 建表與初始位置在同一個明確交易：中途失敗就整個重來，不留下空的位置表
        await db.commit()
        await db.execute("BEGIN IMMEDIATE")
        if await home_transitions.create_tables(db):
            await home_transitions.set_initial_marks(
                db, await _initial_report_marks(db), get_current_epoch_ms()
            )
        await db.commit()

        # ADR-0107: projects gain an explicit human owner column (migrate existing DBs).
        proj_cursor = await db.execute("PRAGMA table_info(projects)")
        proj_columns = [row[1] for row in await proj_cursor.fetchall()]
        if "owner_user_id" not in proj_columns:
            await db.execute("ALTER TABLE projects ADD COLUMN owner_user_id TEXT")
        # 第 22 項 E3（ADR-0340）：給 Auto 審查員的專案規則；只有專用端點寫，/projects/save 不碰
        if "reviewer_rules" not in proj_columns:
            await db.execute("ALTER TABLE projects ADD COLUMN reviewer_rules TEXT")
        await sent_messages_db.prepare_tables(db)  # 送出紀錄與專案世代（ADR-0357）
        await review_grants_db.create_table(db)
        await turn_checkpoints_db.create_table(db)  # 回合存檔點（ADR-0364）
        await waiting_items_db.create_table(db)  # 「等你回來」清單（ADR-0374）
        await away_permits_db.create_table(db)  # 離開許可（ADR-0374）
        await turn_records_db.create_table(db)  # 完整紀錄（ADR-0382）
        await environment_changes_db.create_table(db)  # 設定什麼時候變了（ADR-0397）
        await schedules_db.create_table(db)  # 排程是誰排的、跑過哪幾次（ADR-0398）

        await db.commit()
        await waiting_items_db.drop_expired(db)
        await away_permits_db.drop_expired(db)
        await folder_owners_db.note_registered(db)  # 資料夾是誰的專案（ADR-0332）
    logger.info("📁 Async Database initialized at %s", get_db_path())
