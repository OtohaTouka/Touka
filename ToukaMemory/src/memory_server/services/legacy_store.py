"""舊對話紀錄存儲服務 (Legacy Store).

本模組負責管理從舊系統遷移或歸檔的對話紀錄。
採用 SQLite 作為後端，支援訊息間的父子關係 (Parent-Child) 以還原對話樹，
並提供全文檢索、隨機回想與統計功能。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, Any, NamedTuple

from memory_server.config_utils import get_current_epoch
from memory_server.models.conversation_search import (
    BRANCHES_SUFFIX,
    ConversationPage,
    ConversationRow,
    base_session_id,
    conversation_ref,
)
from memory_server.utils.legacy_time import to_epoch_ms

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

_SESSION_UPSERT = """
    INSERT INTO sessions (id, agent_id, filename, title, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET
        title=excluded.title,
        updated_at=excluded.updated_at
"""
_MESSAGE_UPSERT = """
    INSERT INTO messages (id, session_id, parent_id, role, content, timestamp, metadata)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET
        content=excluded.content,
        metadata=excluded.metadata
"""
# 歸檔只新增：已歸檔的訊息不被同 id 的新內容蓋掉（寫進去就不再被系統改動）；
# 只略過 id 衝突，其他限制（例如 NOT NULL）照樣失敗、整筆 rollback
_MESSAGE_INSERT_ONLY = """
    INSERT INTO messages (id, session_id, parent_id, role, content, timestamp, metadata)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(id) DO NOTHING
"""
# 歸檔前後讀這批 id 存著的內容：一句固定 SQL，只綁一個 JSON 陣列參數（禁令 24）。
# metadata 讀原始位元組：照文字讀的話，有一列不是 UTF-8 就整批丟例外
_MESSAGES_BY_IDS = """
    SELECT id, session_id, role, content, CAST(metadata AS BLOB) FROM messages
    WHERE id IN (SELECT value FROM json_each(?))
"""
_STORED_IDS = "SELECT id FROM messages WHERE id IN (SELECT value FROM json_each(?))"
# 補成整則只換這一欄；不可以用 REPLACE：列會排到最後面，對話的先後就亂了
_MESSAGE_FILL = "UPDATE messages SET metadata = ? WHERE id = ?"
# 往上滑看剪掉的對話（ADR-0302 修訂）：先列一段對話的編號，挑好了才讀那幾則的全部
_SESSION_LINKS = (
    "SELECT id, parent_id, role FROM messages WHERE session_id = ? AND rowid > ? ORDER BY rowid"
)
_MESSAGE_WHOLE = "SELECT id, role, content, timestamp, metadata FROM messages WHERE id = ?"
# 有沒有新存的：最後一列沒變就是沒變。要刪就整段一起刪；刪到一半失敗才會只少前面幾批，再刪一次就好
_LAST_ROW = "SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE session_id = ?"
# 整段刪掉：分批，每批自己一個交易，中間停一下，別人讀寫不用等整段刪完
_DROP_MESSAGES = (
    "DELETE FROM messages WHERE rowid IN "
    "(SELECT rowid FROM messages WHERE session_id IN (?, ?) LIMIT ?)"
)
# 訊息都刪完的那一批連標題一起：分開刪，剛好停在中間就看不出還有
_DROP_SESSIONS = (
    "DELETE FROM sessions WHERE id IN (?, ?) AND NOT EXISTS ("
    "SELECT 1 FROM messages WHERE session_id IN (?, ?))"
)
DROP_BATCH = 200
DROP_PAUSE_SECONDS = 0.02
# 這段對話從哪裡來：第一次存進來時的檔名、有沒有開頭是這個記號的使用者訊息
_ORIGINS = (
    "SELECT (SELECT filename FROM sessions WHERE id = ?), EXISTS (SELECT 1 FROM messages "
    "WHERE session_id IN (?, ?) AND role = 'user' AND substr(content, 1, length(?)) = ?)"
)
# 自動想起要的幾欄：圖片、步驟、思考不讀進來。照原本的型別放在一個 JSON 陣列裡，壞的附註當成沒有
_TEXT_FIELDS = (
    "interjections", "notices", "generationStopped", "generationFailed", "deliveryFailed",
    "deliveryPlatform",
)
_MESSAGE_TEXTS = """
    SELECT id, role, content, timestamp, json_extract(
        CASE WHEN json_valid(metadata) THEN metadata ELSE '{}' END,
        '$.attachment.text', '$.attachment.type',
        '$.interjections', '$.notices', '$.generationStopped',
        '$.generationFailed', '$.deliveryFailed', '$.deliveryPlatform'
    ) AS few
    FROM messages WHERE id IN (SELECT value FROM json_each(?)) ORDER BY rowid
"""
# 附註裡有沒有那串字；圖片不讀出來。先問這一列要不要找，再比整格，比到的才解開
_SEARCH_METADATA = """
    SELECT m.id, m.session_id, m.role, m.content, m.timestamp, s.title,
        json_remove(m.metadata, '$.attachment.url')
    FROM messages m LEFT JOIN sessions s ON s.id = m.session_id
    WHERE wanted(m.timestamp)
      AND (m.metadata LIKE ? ESCAPE '\\' OR m.metadata LIKE ? ESCAPE '\\'
        OR m.metadata LIKE ? ESCAPE '\\')
      AND json_valid(m.metadata)
    ORDER BY m.timestamp DESC
"""
_ATTACHED = """
    SELECT id, length(json_extract(few, '$.attachment.text')),
        json_extract(few, '$.attachment.type') IS 'image'
    FROM (SELECT id, CASE WHEN json_valid(metadata) THEN metadata ELSE '{}' END AS few
        FROM messages WHERE id IN (SELECT value FROM json_each(?)))
"""
_PROCESSED_INSERT = """
    INSERT INTO processed_files (filename, content_sha256, processed_at) VALUES (?, ?, ?)
    ON CONFLICT(filename, content_sha256) DO NOTHING
"""
_SESSION_LABEL = "SELECT filename FROM sessions WHERE id = ?"  # 第一次存入時的標籤，之後不換
_RESERVED_KEYS = ("id", "session_id", "parentId", "role", "content", "timestamp", "createdAt")
# 先正規化再篩選、計數與切頁，避免異常時間佔掉有效候選。
_SEARCH_NORMALIZED = """
    WITH normalized_messages AS (
        SELECT id, session_id, role, content, to_epoch_ms(timestamp) AS timestamp FROM messages
    )
"""
# 第三個條件排除聊天對話裡已有的同一則（所屬對話＋訊息編號；一個 JSON 陣列參數，禁令 24）；
# 最後一個只在讀一則的全文時有值
_SEARCH_MATCH = """
    FROM normalized_messages m LEFT JOIN sessions s ON s.id = m.session_id
    WHERE (? = '' OR m.content LIKE ? ESCAPE '\\') AND (? IS NULL OR m.role = ?)
      AND (m.session_id || char(31) || m.id) NOT IN (SELECT value FROM json_each(?))
      AND (? IS NULL OR conversation_ref(m.session_id, m.id, m.role, m.content) = ?)
"""
_SEARCH_FROM = (
    _SEARCH_MATCH
    + """
      AND (? IS NULL OR m.timestamp >= ?) AND (? IS NULL OR m.timestamp <= ?)
"""
)
_SEARCH_COUNT = _SEARCH_NORMALIZED + "SELECT COUNT(*)" + _SEARCH_FROM
_SEARCH_UNKNOWN = (
    _SEARCH_NORMALIZED + "SELECT COUNT(*)" + _SEARCH_MATCH + " AND m.timestamp IS NULL"
)
_SEARCH_PAGE = (
    _SEARCH_NORMALIZED
    + "SELECT m.id, m.session_id, m.role, m.content, m.timestamp, s.title"
    + _SEARCH_FROM
)
_SEARCH_OLDEST = (
    _SEARCH_PAGE
    + """
    ORDER BY m.timestamp IS NULL ASC, m.timestamp ASC, m.id ASC, m.session_id ASC LIMIT ? OFFSET ?
"""
)
_SEARCH_NEWEST = (
    _SEARCH_PAGE
    + """
    ORDER BY m.timestamp IS NULL ASC, m.timestamp DESC, m.id DESC, m.session_id ASC LIMIT ? OFFSET ?
"""
)


class ArchiveOutcome(NamedTuple):
    """一次歸檔的結果."""

    confirmed: int  # 確認在庫的訊息數（含另存成版本的）
    versions: int  # 同 id 已存著不同內容、另存成版本的筆數


class LegacyArchiveMismatchError(RuntimeError):
    """歸檔後讀回的內容和要存的不一樣（版本 id 已被別的內容占用）；整筆 rollback."""


def _content_text(content: Any) -> str:
    """訊息內容存成文字：字串原樣、None 是空字串、其他（多模態 list 等）存成 JSON."""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False, default=str)


def _message_row(msg: dict[str, Any]) -> tuple[Any, ...]:
    """訊息轉成資料列：其餘欄位存成 metadata JSON；時間一律毫秒，沒有才用寫入當下.

    id 與 session id 先換成文字：欄位是 TEXT，SQLite 本來就把數字存成文字，讀回比對時型別才一致
    （匯入檔的 id 可能是數字；舊審查報告乙-1 審查）。
    """
    metadata = {k: v for k, v in msg.items() if k not in _RESERVED_KEYS}
    ts = (
        to_epoch_ms(msg.get("timestamp"))
        or to_epoch_ms(msg.get("createdAt"))
        or int(get_current_epoch() * 1000)
    )
    return (
        str(msg["id"]),
        str(msg["session_id"]),
        msg.get("parentId"),
        msg["role"],
        _content_text(msg["content"]),
        ts,
        json.dumps(metadata, ensure_ascii=False, default=str),
    )


def _row_key(row: tuple[Any, ...]) -> tuple[Any, Any, Any]:
    """比對「同一則訊息」用的欄位：session、角色、內容（messages.id 是全域主鍵）."""
    return row[1], row[3], row[4]


def _version_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
    """同 id 已存著不同內容時另存的版本列：id 由原 id 與內容算出，metadata 記 version_of."""
    msg_id, session_id, parent_id, role, content, ts, metadata = row
    key = json.dumps([session_id, role, content], ensure_ascii=False)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    meta = {**json.loads(metadata), "version_of": msg_id}
    return (
        f"{msg_id}~v{digest}",
        session_id,
        parent_id,
        role,
        content,
        ts,
        json.dumps(meta, ensure_ascii=False),
    )


def _stored(conn: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> dict[Any, tuple[Any, ...]]:
    """這批列的 id 目前存著的 (session, 角色, 內容, metadata)."""
    ids = json.dumps([row[0] for row in rows], ensure_ascii=False)
    return {msg_id: tuple(held) for msg_id, *held in conn.execute(_MESSAGES_BY_IDS, (ids,))}


def _filled(held: bytes | None, row: tuple[Any, ...]) -> str | None:
    """同一則已存著的 metadata 補成整則之後的樣子；不用補回 None（ADR-0264 修訂）.

    存著的已經是整則：只補它沒有的欄位，存過的值不動。上次歸檔了卻沒剪成、之後才多出來的欄位，
    這次剪掉就只剩這裡有。存著的讀不懂時當成空的：丟例外的話，這段對話就永遠剪不了。
    """
    new = json.loads(row[6])
    try:
        old = json.loads(held or b"{}")
    except (ValueError, RecursionError):
        old = {}
    old = old if isinstance(old, dict) else {}
    merged = {**new, **old} if old.get("archived_whole") else {**old, **new}
    return None if merged == old else json.dumps(merged, ensure_ascii=False)


def _put(
    conn: sqlite3.Connection, rows: list[tuple[Any, ...]], *, fill: bool
) -> tuple[list[tuple[Any, ...]], dict[Any, tuple[Any, ...]]]:
    """只新增這批列，``fill`` 時把已存著的同一則補成整則；回實際的列與讀回的內容.

    沒走的分支若已經在原對話底下（例如換家先存過整棵樹），就當成那一列，不另存一份。反過來不合併：
    原對話底下少了它，主線會缺一則。
    """
    held = _stored(conn, rows)
    rows = [
        (row[0], base_session_id(row[1]), *row[2:])
        if held.get(row[0], ())[:3] == (base_session_id(row[1]), row[3], row[4])
        else row
        for row in rows
    ]
    conn.executemany(_MESSAGE_INSERT_ONLY, rows)
    for row in rows if fill else ():
        was = held.get(row[0], ())
        if was[:3] == _row_key(row) and (metadata := _filled(was[3], row)) is not None:
            conn.execute(_MESSAGE_FILL, (metadata, row[0]))
    return rows, _stored(conn, rows)


class LegacyStore:
    """舊對話紀錄資料庫引擎.

    負責會話 (Sessions) 與訊息 (Messages) 的持久化與查詢。
    訊息表支援 parent_id 欄位，可用於構建非線性的對話分支。

    Attributes:
        db_path (str): SQLite 資料庫檔案的實體路徑。
    """

    def __init__(self, db_path: str) -> None:
        """初始化 LegacyStore；資料庫在第一次寫入時才建立，只查看不會產生檔案.

        Args:
            db_path (str): 實體資料庫路徑。
        """
        self.db_path = db_path

    def _db_exists(self) -> bool:
        """資料庫檔案是否已存在（讀取前檢查，避免 sqlite 自動建立空檔）."""
        return Path(self.db_path).is_file()

    def _read_only(self) -> sqlite3.Connection:
        """唯讀連線：不建檔、不改檔；先用 ``_db_exists`` 確認檔案在."""
        return sqlite3.connect(Path(self.db_path).resolve().as_uri() + "?mode=ro", uri=True)

    def _init_db(self) -> None:
        """建立資料庫表結構與索引；失敗直接往上拋 (Internal)."""
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.cursor()

            # 1. 會話表 (Sessions)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    filename TEXT,
                    title TEXT,
                    created_at INTEGER,
                    updated_at INTEGER
                )
            """)

            # 2. 訊息表 (Messages) - 支援樹狀分支
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    parent_id TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp INTEGER,
                    metadata TEXT,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
            """)

            # 建立索引以提升搜尋與樹狀查找速度
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_msg_parent ON messages(parent_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_msg_timestamp ON messages(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_msg_content ON messages(content)")

            # 3. 已處理的同步來源（檔名＋內容雜湊）：同步不搬檔，重跑靠這張表跳過
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS processed_files (
                    filename TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    processed_at INTEGER NOT NULL,
                    PRIMARY KEY (filename, content_sha256)
                )
            """)

            conn.commit()

    def upsert_session(
        self,
        session_id: str,
        identity: AgentIdentity,
        filename: str,
        title: str,
        created_at: int,
        updated_at: int
    ) -> None:
        """新增或更新會話資訊；寫入失敗往上拋，由呼叫端決定是否保留原檔.

        Args:
            session_id (str): 會話唯一識別碼。
            identity (AgentIdentity): 所屬代理人身分。
            filename (str): 原始檔名備註。
            title (str): 會話標題。
            created_at (int): 建立時間戳。
            updated_at (int): 更新時間戳。
        """
        self._init_db()
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                _SESSION_UPSERT,
                (session_id, identity.agent_id, filename, title, created_at, updated_at),
            )

    def upsert_messages(self, messages: list[dict[str, Any]]) -> None:
        """批次新增或更新訊息內容；寫入失敗往上拋，由呼叫端決定是否保留原檔.

        自動從輸入字典中分離元數據 (Metadata) 並轉換為 JSON 存儲。

        Args:
            messages (list[dict[str, Any]]): 訊息物件列表。
        """
        self._init_db()
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.executemany(_MESSAGE_UPSERT, [_message_row(msg) for msg in messages])

    def archive(
        self,
        identity: AgentIdentity,
        sessions: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        source: tuple[str, str] | None = None,
    ) -> ArchiveOutcome:
        """歸檔：一個交易寫完 sessions、訊息與已處理紀錄；任一列失敗整筆 rollback 並往上拋.

        sessions 的標題等中繼資料照 upsert；訊息只新增，已歸檔的文字不被覆寫；系統歸檔時，以前只存了
        文字的同一則補成整則（``_put``，ADR-0264 修訂）。同一個交易裡讀回比對：
        同 id 已存著同樣的 session、角色與內容算確認在庫；不同的另存成這則訊息的版本列（重跑不
        重複存），也讀回確認；讀回對不上丟 ``LegacyArchiveMismatchError``（舊審查報告乙-1）。
        ``source`` 是同步來源 ``(檔名, 內容 SHA-256)``；剪裁、換家與切分沒有來源檔，傳 None。
        """
        session_rows = [
            (s["id"], identity.agent_id, s["filename"], s["title"], s["created_at"],
             s["updated_at"])
            for s in sessions
        ]
        message_rows = [_message_row(msg) for msg in messages]
        self._init_db()
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.executemany(_SESSION_UPSERT, session_rows)
            # 編號被沒走的分支占走的先存：比這一批新的那幾則早，最後才補的話對話的先後就亂了
            held = _stored(conn, message_rows)
            taken = [r for r in message_rows if held.get(r[0], ("",))[0] == r[1] + BRANCHES_SUFFIX]
            _put(conn, [_version_row(row) for row in taken], fill=False)
            message_rows, stored = _put(conn, message_rows, fill=source is None)
            version_rows = [
                _version_row(row)
                for row in message_rows
                if stored.get(row[0], ())[:3] != _row_key(row)
            ]
            if version_rows:
                version_rows, stored = _put(conn, version_rows, fill=source is None)
                if any(stored.get(row[0], ())[:3] != _row_key(row) for row in version_rows):
                    raise LegacyArchiveMismatchError
            if source is not None:
                conn.execute(_PROCESSED_INSERT, (*source, int(get_current_epoch() * 1000)))
        return ArchiveOutcome(confirmed=len(message_rows), versions=len(version_rows))

    def processed_keys(self) -> set[tuple[str, str]]:
        """已處理的 (檔名, 內容雜湊)；沒有庫、或舊庫還沒有這張表回空集合（只讀，不建檔不建表）."""
        if not self._db_exists():
            return set()
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'processed_files'"
            ).fetchone()
            if not exists:
                return set()
            rows = conn.execute("SELECT filename, content_sha256 FROM processed_files")
            return {(name, digest) for name, digest in rows.fetchall()}

    def is_imported(self, session_id: str) -> bool:
        """這段是不是使用者自己放進資料夾的檔；系統存進來的標籤不在已處理的檔名裡."""
        with contextlib.closing(self._read_only()) as conn:
            label = conn.execute(_SESSION_LABEL, (session_id,)).fetchone()
        return label is not None and label[0] in {name for name, _ in self.processed_keys()}

    def query_messages(
        self,
        query: str = "",
        role: str | None = None,
        date_start: int | None = None,
        date_end: int | None = None,
        limit: int = 10,
        offset: int = 0,
        oldest_first: bool = False,
        exclude_keys: Collection[str] = (),
        ref: str | None = None,
        attached: bool = True,
    ) -> ConversationPage:
        """搜尋舊對話：回總數、這一頁與未知時間數；每列帶所屬對話的標題.

        修正前寫入的列可能是秒：篩選與排序一律先換成毫秒再比（門檻見 legacy_time，ADR-0258）。
        只讀：沒有資料庫回空頁、不建檔；以唯讀模式開啟；讀取失敗往上拋。
        時間是毫秒（含頭含尾）；同時間的列再依訊息 ID 排，翻頁才不會重複或漏掉。
        ``exclude_keys``（``conversation_key``）：聊天對話裡已有的同一則，總數、未知時間數與這一頁
        都不算（合併查詢去重，ADR-0305）。``ref``（``conversation_ref``）：只留這一則。
        ``attached``：要不要看附件有幾個字、是不是照片；一次拿全部的列時不看，每一則的附註都要拆開。
        """
        if not self._db_exists():
            return ConversationPage(0, [])
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        matching = (query, pattern, role, role, json.dumps(sorted(exclude_keys)), ref, ref)
        where = (*matching, date_start, date_start, date_end, date_end)
        page_sql = _SEARCH_OLDEST if oldest_first else _SEARCH_NEWEST
        with contextlib.closing(self._read_only()) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.create_function("to_epoch_ms", 1, to_epoch_ms, deterministic=True)
            conn.create_function("conversation_ref", 4, conversation_ref, deterministic=True)
            conn.execute("BEGIN")
            total = conn.execute(_SEARCH_COUNT, where).fetchone()[0]
            unknown = conn.execute(_SEARCH_UNKNOWN, matching).fetchone()[0]
            rows = conn.execute(page_sql, (*where, limit, offset)).fetchall()
            asked = [row["id"] for row in rows] if attached else []
            files = {one: more for one, *more in conn.execute(_ATTACHED, (json.dumps(asked),))}
        return ConversationPage(
            total,
            [
                ConversationRow(
                    "legacy",
                    row["id"],
                    row["session_id"],
                    row["timestamp"],
                    row["role"],
                    row["content"],
                    row["title"],
                    files.get(row["id"], (0,))[0] or 0,
                    bool(files.get(row["id"], (0,))[-1]),
                )
                for row in rows
            ],
            unknown,
        )

    def search_metadata(
        self, wanted: Callable[[Any], bool], *patterns: str
    ) -> Iterator[tuple[ConversationRow, dict[str, Any]]]:
        """附註裡可能有那串字的每一則和它的附註，由新到舊；呼叫的人再比一次.

        ``wanted``：每一列比內容之前先拿它存著的時間問一次，日期與時限都在那裡判斷；一則照片就有
        好幾 MB，讀太久的話剪裁會存不進來。``patterns`` 是三個 ``LIKE`` 樣式（中文原樣的、寫成跳脫
        的、另外也要看的）。只讀；沒有資料庫就沒有；讀取失敗往上拋。
        """
        if not self._db_exists():
            return
        with contextlib.closing(self._read_only()) as conn:
            conn.text_factory = lambda raw: raw.decode("utf-8", "replace")  # 壞的字只壞自己
            conn.create_function("wanted", 1, wanted)
            found = conn.execute(_SEARCH_METADATA, patterns)
            for key, place, role, content, at, title, node in found:
                row = ConversationRow("legacy", key, place, to_epoch_ms(at), role, content, title)
                yield row, json.loads(node)

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        """依 ID 取一則訊息（記憶來源查回用）；資料庫不存在回 None、不建檔，讀取失敗往上拋."""
        if not self._db_exists():
            return None
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id, session_id, role, content, timestamp FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
        return dict(row) if row else None

    def session_links(self, session_id: str, after: int = 0) -> list[tuple[str, str | None, str]]:
        """一段對話存過的每一列 ``(列編號, 上一則, 角色)``，照寫入先後；不含內容（ADR-0302 修訂）.

        ``after``：只要這個列號（``last_row``）之後存的。沒有資料庫回空清單、不建檔；讀取失敗往上拋。
        """
        if not self._db_exists():
            return []
        with contextlib.closing(self._read_only()) as conn:
            return conn.execute(_SESSION_LINKS, (session_id, after)).fetchall()

    def last_row(self, session_id: str) -> int:
        """這段對話存過的最後一列的列號：沒變就不用重讀；沒有資料庫回 0."""
        if not self._db_exists():
            return 0
        with contextlib.closing(self._read_only()) as conn:
            return conn.execute(_LAST_ROW, (session_id,)).fetchone()[0]

    def origins(self, session_id: str, mark: str) -> tuple[str | None, bool]:
        """（第一次存進來時的檔名, 有沒有開頭是 ``mark`` 的使用者訊息）；剪裁切分的檔名只是標籤."""
        if not self._db_exists():
            return None, False
        asked = (session_id, session_id, session_id + BRANCHES_SUFFIX, mark, mark)
        with contextlib.closing(self._read_only()) as conn:
            filename, marked = conn.execute(_ORIGINS, asked).fetchone()
        return filename, bool(marked)

    def drop_session(self, session_id: str) -> Iterator[int]:
        """刪掉一整段對話，含沒走的分支：一批刪完回報這批幾則，讀到底才算刪完；沒有資料庫就不建檔.

        中途失敗往上拋：前面幾批已經刪了，再叫一次會接著刪。``processed_files`` 不動，匯入過的檔
        不會因此又匯一次。
        """
        if not self._db_exists():
            return
        both = (session_id, session_id + BRANCHES_SUFFIX)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            dropped = DROP_BATCH
            while dropped == DROP_BATCH:
                with conn:
                    dropped = conn.execute(_DROP_MESSAGES, (*both, DROP_BATCH)).rowcount
                    conn.execute(_DROP_SESSIONS, (*both, *both))
                yield dropped
                if dropped == DROP_BATCH:
                    sleep(DROP_PAUSE_SECONDS)

    def read_texts(self, row_ids: Iterable[str]) -> list[dict[str, Any]]:
        """這幾列的文字與組出文字要的幾欄（``_TEXT_FIELDS``），不含圖片與步驟（自動想起用）.

        編號來自 ``session_links``；讀取失敗往上拋。
        """
        wanted = json.dumps([*row_ids])
        if wanted == "[]":
            return []
        with contextlib.closing(self._read_only()) as conn:
            conn.text_factory = lambda raw: raw.decode("utf-8", "replace")  # 壞的字只壞自己
            rows = conn.execute(_MESSAGE_TEXTS, (wanted,)).fetchall()
        found = []
        for row_id, role, content, at, few in rows:
            pasted, kind, *rest = json.loads(few)
            node = {"id": row_id, "role": role, "content": content, "timestamp": at}
            node["attachment"] = {"text": pasted, "type": kind}
            found.append(node | dict(zip(_TEXT_FIELDS, rest, strict=True)))
        return found

    def stored_ids(self, message_ids: Collection[str]) -> set[str]:
        """這些訊息裡存過的（ADR-0382）；只讀，檔案不在或讀取失敗往上拋，不當成沒有."""
        with contextlib.closing(self._read_only()) as conn:
            rows = conn.execute(_STORED_IDS, (json.dumps(sorted(message_ids)),))
            return {row[0] for row in rows}

    def read_whole(self, row_ids: Iterable[str], max_bytes: int) -> list[dict[str, Any]]:
        """照給的先後讀整列，含 ``metadata``（圖片、步驟、思考）；合計超過上限就停，至少一列.

        裡面有圖片，不可以整份拿去送給模型。編號來自 ``session_links``；剛列出來又不在了
        （資料庫正被換掉）丟 ``LookupError``，不當成沒有這一則。讀取失敗往上拋。
        """
        found: list[dict[str, Any]] = []
        size = 0
        with contextlib.closing(self._read_only()) as conn:
            conn.row_factory = sqlite3.Row
            for row_id in row_ids:
                row = conn.execute(_MESSAGE_WHOLE, (row_id,)).fetchone()
                if row is None:
                    raise LookupError(row_id)
                metadata = row["metadata"] or "{}"
                size += len(row["content"].encode()) + len(metadata.encode())
                if found and size > max_bytes:
                    break
                at = to_epoch_ms(row["timestamp"])  # 修正前寫入的可能是秒（ADR-0258）
                found.append({**dict(row), "timestamp": at, "metadata": json.loads(metadata)})
        return found

    def get_random_messages(self, limit: int = 3) -> list[dict[str, Any]]:
        """隨機挑選訊息 (用於代理人的自發回想機制)；資料庫不存在回空清單，讀取失敗往上拋.

        沒走的分支不抽：不主動拿使用者沒選的版本出來說；靈魂自己去查照樣找得到。

        Args:
            limit (int): 挑選筆數。

        Returns:
            list[dict[str, Any]]: 隨機訊息列表。
        """
        sql = "SELECT * FROM messages WHERE session_id NOT LIKE ? ORDER BY RANDOM() LIMIT ?"
        results = []
        if not self._db_exists():
            return results
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(sql, (f"%{BRANCHES_SUFFIX}", limit))
            for row in cursor.fetchall():
                item = dict(row)
                meta_raw = item.get("metadata")
                item["metadata"] = json.loads(meta_raw) if meta_raw else {}
                results.append(item)
        return results

    def get_stats(self) -> dict[str, Any]:
        """獲取資料庫統計數據；資料庫不存在回 0，讀取失敗往上拋.

        Returns:
            dict[str, Any]: 包含 session_count 與 message_count 的字典。
        """
        if not self._db_exists():
            return {"session_count": 0, "message_count": 0}
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM sessions")
            session_count = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM messages WHERE role='user'")
            message_count = cursor.fetchone()[0]
            return {"session_count": session_count, "message_count": message_count}
