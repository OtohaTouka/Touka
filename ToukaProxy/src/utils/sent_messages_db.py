"""送出紀錄、專案世代與共用序號的存取（第二批 PR-B0）；判斷在 ``utils/owner_message.py``.

- ``human_sent_messages``：誰在哪段對話親手送出哪一則。新增只在 ``record_turn``（由
  ``admit_ui_stream`` 在開始一輪的同一個交易裡呼叫），沒有修改；刪除只在刪對話的觸發器與還原失效。
  每段對話另有最多一列「開了口、對話裡卻沒有紀錄」的記號（``note_spoke``；節點與作者是空字串，不是
  任何人的話）。
- ``projects.scope_token``／``scope_root``：專案的世代。換資料夾、刪掉重建、還原都換新記號。
- ``review_seq``：先後一律比這個序號，不用主機時間。

交易由呼叫端開始與提交；這裡的 SQL 全部是字面量（禁令 24）。
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.away_permits_db import DROP_TRIGGER as AWAY_PERMITS_DROP_TRIGGER
from src.utils.owner_message import (
    OwnMessage,
    ProjectScopeNow,
    SentState,
    content_fingerprint,
)
from src.utils.time_utils import get_current_epoch_ms
from src.utils.turn_checkpoints_db import DROP_TRIGGER as TURN_CHECKPOINT_DROP_TRIGGER
from src.utils.user_intent import (
    ATTENDED_MAX_MESSAGES,
    ATTENDED_TOTAL_CHARS,
    TOUCH_ORIGIN,
    chat_intent_attended,
    names_a_file,
    said_in,
    said_whole,
)
from src.utils.waiting_items_db import DROP_TRIGGER as WAITING_ITEMS_DROP_TRIGGER

if TYPE_CHECKING:
    from collections.abc import Iterator

    import aiosqlite

    from src.models.session_persistence import PersistedStreamAdmission

logger = logging.getLogger(__name__)

MAX_NEW_USER_NODES = 2  # 一次存檔新增超過這個數就不是輸入框送出（例如匯入），不記
PROJECT_INTERNAL_COLUMNS: Final = frozenset({"scope_token", "scope_root"})  # 不給用戶端

_CREATE_MESSAGES = (
    "CREATE TABLE IF NOT EXISTS human_sent_messages ("
    "session_id TEXT NOT NULL, node_id TEXT NOT NULL, author_user_id TEXT NOT NULL, "
    "content_sha256 TEXT NOT NULL, project_id TEXT, scope_token TEXT, "
    "seq INTEGER NOT NULL, sent_at INTEGER NOT NULL, "
    "kind TEXT NOT NULL CHECK (kind IN ('typed', 'edited')), "
    "edit_root_node_id TEXT NOT NULL, PRIMARY KEY (session_id, node_id))"
)
_CREATE_SEQ = (
    "CREATE TABLE IF NOT EXISTS review_seq ("
    "id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)"
)
_SEED_SEQ = "INSERT OR IGNORE INTO review_seq (id, value) VALUES (1, 0)"
_NEXT_SEQ = "UPDATE review_seq SET value = value + 1 WHERE id = 1 RETURNING value"

# 刪對話時一起刪紀錄，涵蓋所有刪除的路徑與將來新加的。還原失效時會刪掉再用同一個常數重建
_CREATE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS human_sent_messages_follow_session "
    "AFTER DELETE ON user_sessions BEGIN "
    "DELETE FROM human_sent_messages WHERE session_id = OLD.id; END"
)
# 這個資料庫裡自己建的觸發器與刪掉它的句子；新增觸發器要登記、並在 forget_all 重建
KNOWN_TRIGGERS: Final = {
    "human_sent_messages_follow_session": (
        "DROP TRIGGER IF EXISTS human_sent_messages_follow_session"
    ),
    # 回合存檔點（ADR-0364）：重建在 turn_checkpoints_db.forget_all
    "turn_checkpoints_follow_session": TURN_CHECKPOINT_DROP_TRIGGER,
    # 「等你回來」清單（ADR-0374）：重建在 waiting_items_db.forget_all
    "waiting_items_follow_session": WAITING_ITEMS_DROP_TRIGGER,
    # 離開許可（ADR-0374）：重建在 away_permits_db.forget_all
    "away_permits_follow_session": AWAY_PERMITS_DROP_TRIGGER,
}
_PLAIN_OBJECT = re.compile(r"CREATE (?:TABLE|(?:UNIQUE )?INDEX)\s")

_READ_RECORD = "SELECT * FROM human_sent_messages WHERE session_id = ? AND node_id = ?"
_INSERT_RECORD = (
    "INSERT OR IGNORE INTO human_sent_messages (session_id, node_id, author_user_id, "
    "content_sha256, project_id, scope_token, seq, sent_at, kind, edit_root_node_id) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_RECORDS_OF_AUTHOR = "SELECT * FROM human_sent_messages WHERE session_id = ? AND author_user_id = ?"
# IS：沒有專案的對話存的是 NULL，用 = 永遠比不到
_STILL_SENT = (
    "SELECT 1 FROM human_sent_messages WHERE session_id = ? AND node_id = ? "
    "AND author_user_id = ? AND project_id IS ? AND scope_token IS ? AND seq = ? "
    "AND edit_root_node_id = ?"
)
# 沿用同一張表：刪對話、還原失效、退回舊版都不用另外處理
_IN_TURN: Final = ""
_AUTHORS = (
    "SELECT node_id, author_user_id, content_sha256 FROM human_sent_messages "
    "WHERE session_id = ? AND node_id != ?"
)
_NOTE_SPOKE = (
    "INSERT INTO human_sent_messages (session_id, node_id, author_user_id, content_sha256, "
    "seq, sent_at, kind, edit_root_node_id) VALUES (?, '', '', '', ?, ?, 'typed', '') "
    "ON CONFLICT (session_id, node_id) DO UPDATE SET seq = excluded.seq, sent_at = excluded.sent_at"
)
_OWNS = "SELECT 1 FROM user_sessions WHERE id = ? AND owner_user_id = ?"
_SCOPE_OF_PROJECT = "SELECT scope_token FROM projects WHERE id = ?"
_SCOPE_OF_SESSION = (
    "SELECT p.id, p.scope_token, p.root_path, p.scope_root FROM user_sessions AS s "
    "JOIN projects AS p ON p.id = s.project_id WHERE s.id = ?"
)


NO_SEQUENCE: Final = "no_sequence"
FOREIGN_SCHEMA: Final = "foreign_schema"
SCOPE_NOT_RENEWED: Final = "scope_not_renewed"


class SentRecordError(RuntimeError):
    """寫不進、算不出、或還原後清不掉；訊息只有上面的固定原因，不帶內容."""


@dataclass(frozen=True)
class FreshSave:
    """這段對話最後一次網頁存檔：誰存的、存完的版本、這次新增的 user 節點；只放記憶體."""

    saver_id: str
    revision: str
    new_user_nodes: frozenset[str]


def fresh_save(
    before: dict[str, Any] | None, after: dict[str, Any], saver_id: str, revision: str
) -> FreshSave:
    """比存檔前後的對話樹；新增太多（匯入、整棵換掉）就當成沒有新增."""
    known = _nodes(before)
    added = frozenset(
        key
        for key, node in _nodes(after).items()
        if key not in known and isinstance(node, dict) and node.get("role") == "user"
    )
    return FreshSave(saver_id, revision, added if len(added) <= MAX_NEW_USER_NODES else frozenset())


def _nodes(session: dict[str, Any] | None) -> dict[str, Any]:
    tree = session.get("messages") if session else None
    nodes = tree.get("messages") if isinstance(tree, dict) else None
    return nodes if isinstance(nodes, dict) else {}


def _ids_agree(nodes: dict[str, Any]) -> bool:
    """每一則自己寫的 ``id`` 和它在樹裡的編號相同（沒寫也可以）.

    不同的樹不認任何送出紀錄：畫面可能拿 ``id`` 指你那則，顯示與送出的卻是別人放的這一則。
    """
    return all(
        isinstance(node, dict) and (not node.get("id") or node["id"] == key)
        for key, node in nodes.items()
    )


async def prepare_tables(db: aiosqlite.Connection) -> None:
    """每次啟動：建表、序號、刪除觸發器與專案世代的欄位；``user_sessions``、``projects`` 要先在."""
    cursor = await db.execute("PRAGMA table_info(projects)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "scope_token" not in columns:
        await db.execute("ALTER TABLE projects ADD COLUMN scope_token TEXT")
    if "scope_root" not in columns:
        await db.execute("ALTER TABLE projects ADD COLUMN scope_root TEXT")
    await _fill_missing_scopes(db)
    await _create_tables(db)


async def _create_tables(db: aiosqlite.Connection) -> None:
    await db.execute(_CREATE_MESSAGES)
    await db.execute(_CREATE_SEQ)
    await db.execute(_SEED_SEQ)
    cursor = await db.execute("PRAGMA table_info(user_sessions)")
    if await cursor.fetchone() is not None:  # 舊備份可能缺這張表：留給正常啟動建
        await db.execute(_CREATE_TRIGGER)


def new_scope_token() -> str:
    """新的專案世代記號（隨機值，猜不到也不會重複）."""
    return secrets.token_hex(16)


async def _fill_missing_scopes(db: aiosqlite.Connection) -> None:
    """沒有記號的專案（升級前的、直接插入的）補上新的，資料夾記成當下的."""
    cursor = await db.execute("SELECT id FROM projects WHERE scope_token IS NULL")
    for row in await cursor.fetchall():
        await db.execute(
            "UPDATE projects SET scope_token = ?, scope_root = root_path WHERE id = ?",
            (new_scope_token(), row[0]),
        )


async def scope_for_write(
    db: aiosqlite.Connection, project_id: str, root_path: str, *, renew: bool = False
) -> tuple[str, str]:
    """寫專案時該存的 (記號, 記號的資料夾)：新專案、換了資料夾就換新記號（``renew`` 是一定換）.

    和 ``scope_root`` 比，不和舊的 ``root_path`` 比：在沒有這個功能的舊版本換過資料夾的專案，
    兩者已經不同，重新存檔才會回到一致。
    """
    cursor = await db.execute(
        "SELECT scope_token, scope_root FROM projects WHERE id = ?", (project_id,)
    )
    row = await cursor.fetchone()
    if renew or row is None or not row[0] or row[1] != root_path:
        return new_scope_token(), root_path
    return row[0], row[1]


async def next_seq(db: aiosqlite.Connection) -> int:
    """取下一個序號（同一個交易裡）；拿不到列就失敗，不猜."""
    cursor = await db.execute(_NEXT_SEQ)
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        raise SentRecordError(NO_SEQUENCE)
    return int(row[0])


async def scope_of_session(db: aiosqlite.Connection, session_id: str) -> ProjectScopeNow | None:
    """這段對話現在的專案世代，一次讀出；沒有對話或沒有專案回 None."""
    cursor = await db.execute(_SCOPE_OF_SESSION, (session_id,))
    row = await cursor.fetchone()
    if row is None:
        return None
    return ProjectScopeNow(row[0], row[1], folder_matches=row[2] is not None and row[2] == row[3])


async def record_turn(
    db: aiosqlite.Connection,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
    requester_id: str,
    fresh: FreshSave | None,
) -> SentState | None:
    """開始一輪時寫這一則的送出紀錄（條件成立才寫），回傳它的狀態；沒有紀錄回 None.

    呼叫端在同一個交易裡已經驗過：請求者是人類、版本相符、這則是目前位置的 user 節點。
    出錯時退回這裡寫的、回 None：這一輪照常開始，只是不當成他說的話。

    主人開了口卻沒有紀錄（不論原因），等於說了審查員看不到的話：之後那則被拿掉就看不出來，所以
    照進行中開口那樣記一個序號，這之前的話都不能再當長期授權的依據。
    """
    await db.execute("SAVEPOINT sent_record")
    try:
        state = await _record_turn(db, session, admission, requester_id, fresh)
    except Exception:
        logger.warning("The sent-message record was not written", exc_info=True)
        await db.execute("ROLLBACK TO sent_record")
        state = None
    await db.execute("RELEASE sent_record")
    if state is None and session.get("owner_user_id") == requester_id:
        try:
            await note_spoke(db, session["id"])
        except Exception:
            logger.warning("A message without a record was not noted", exc_info=True)
    return state


async def _record_turn(
    db: aiosqlite.Connection,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
    requester_id: str,
    fresh: FreshSave | None,
) -> SentState | None:
    session_id, node_id = session["id"], admission.user_parent_id
    nodes = _nodes(session)
    if not _ids_agree(nodes):
        return None
    now = content_fingerprint(nodes[node_id].get("content"))
    written = False
    if now is not None and _just_saved(fresh, admission, requester_id):
        project_id = session.get("project_id")
        token = await _token_of(db, project_id)
        chain = await _edit_chain(db, session, admission, requester_id, (project_id, token))
        if chain is not None:
            kind, root = chain
            cursor = await db.execute(
                _INSERT_RECORD,
                (
                    session_id, node_id, requester_id, now, project_id, token,
                    await next_seq(db), get_current_epoch_ms(), kind, root,
                ),
            )  # fmt: skip
            written = cursor.rowcount == 1
    record = await _record(db, session_id, node_id)
    if record is None:
        return None
    author_id = record["author_user_id"]
    cursor = await db.execute(_RECORDS_OF_AUTHOR, (session_id, author_id))
    records = {row["node_id"]: row for row in await cursor.fetchall()}
    # 別人的對話、點對話裡的東西送出的：不用新標準，什麼都不給
    own_words = (
        session.get("owner_user_id") == author_id and nodes[node_id].get("origin") != TOUCH_ORIGIN
    )
    line = list(_line_up(nodes, node_id)) if own_words else []
    unbroken, missing = _in_full_view(nodes, records, line, await last_spoke(db, session_id))
    return SentState(
        author_user_id=author_id,
        content_matches=now is not None and record["content_sha256"] == now,
        project_id=record["project_id"],
        scope_token=record["scope_token"],
        seq=record["seq"],
        edit_root_node_id=record["edit_root_node_id"],
        written_now=written,
        is_latest=all(other["seq"] <= record["seq"] for other in records.values()),
        has_attachment=_has_more_than_words(nodes[node_id]),
        intent=chat_intent_attended([nodes[key] for key in reversed(line)]) if line else None,
        earlier=tuple(_said_earlier(nodes, records, line)),
        unbroken=unbroken,
        missing_earlier=missing,
    )


def _just_saved(
    fresh: FreshSave | None, admission: PersistedStreamAdmission, requester_id: str
) -> bool:
    """這一則是請求者剛剛那次存檔新增的；重啟過、之後那一列又被動過（版本不同）就不算."""
    return (
        fresh is not None
        and fresh.saver_id == requester_id
        and fresh.revision == admission.revision
        and admission.user_parent_id in fresh.new_user_nodes
    )


async def _edit_chain(
    db: aiosqlite.Connection,
    session: dict[str, Any],
    admission: PersistedStreamAdmission,
    requester_id: str,
    scope: tuple[str | None, str | None],
) -> tuple[str, str] | None:
    """該寫的 (種類, 編輯鏈最早那一則)；網頁沒標是剛打的、或編輯的不是自己那則就回 None."""
    node_id, source_id = admission.user_parent_id, admission.edited_from
    if source_id is None:
        return ("typed", node_id) if admission.typed else None
    nodes = _nodes(session)
    source = nodes.get(source_id)
    if admission.typed or not isinstance(source, dict):
        return None
    if (source.get("parentId") or None) != (nodes[node_id].get("parentId") or None):
        return None
    record = await _record(db, session["id"], source_id)
    if (
        record is None
        or record["author_user_id"] != requester_id
        or record["content_sha256"] != content_fingerprint(source.get("content"))
        or (record["project_id"], record["scope_token"]) != scope
    ):
        return None
    return "edited", record["edit_root_node_id"]


async def note_spoke(db: aiosqlite.Connection, session_id: str) -> None:
    """人開了口、對話裡卻沒有對得上的紀錄（進行中開口、沒有紀錄的訊息）：只記時候，不記說了什麼."""
    await db.execute(_NOTE_SPOKE, (session_id, await next_seq(db), get_current_epoch_ms()))


async def authors_of(db: aiosqlite.Connection, session_id: str) -> dict[str, tuple[str, str]]:
    """有送出紀錄的每一則：（誰親手送的, 送出時的指紋）；沒有紀錄的不在裡面（自動想起用）."""
    rows = await db.execute_fetchall(_AUTHORS, (session_id, _IN_TURN))
    return {node_id: (author, sent) for node_id, author, sent in rows}


async def owns(db: aiosqlite.Connection, session_id: str, user_id: str) -> bool:
    """這個人是這段對話的主人."""
    cursor = await db.execute(_OWNS, (session_id, user_id))
    return await cursor.fetchone() is not None


async def last_spoke(db: aiosqlite.Connection, session_id: str) -> int:
    """上面那個記號最近一次的序號；沒有是 0."""
    mark = await _record(db, session_id, _IN_TURN)
    return int(mark["seq"]) if mark is not None else 0


def _said_earlier(
    nodes: dict[str, Any], records: dict[str, Any], line: list[str]
) -> Iterator[OwnMessage]:
    """``line`` 第一則（這一輪那則）之前，他親口說的每一則，新的在前.

    有他的送出紀錄、現在的文字和紀錄一字不差、看得到全文，而且從那則到現在，審查員看到的就是他
    說過的全部、順序也對（``_unbroken_line``、``_hidden_since``）才算：看不到的、被搬動的可能就是收回。
    """
    sound = _unbroken_line(nodes, records, line)
    hidden = _hidden_since(records, sound)
    for key in sound[1:]:
        message = _own_message(key, nodes[key], records[key])
        if message is not None and message.seq > hidden:
            yield message


def _has_more_than_words(node: dict[str, Any]) -> bool:
    """那則不全是他寫的字：夾了附件，或用 ``@檔案`` 提到檔（ADR-0363 PR 6）.

    檔的內容審查員看不到，檔名也可能是代理人取的。
    """
    return bool(node.get("attachment")) or names_a_file(said_in(node))


def _own_message(key: str, node: dict[str, Any], record: Any) -> OwnMessage | None:
    """有紀錄的一則；看不到全文回 ``None``."""
    text = said_whole(node)
    if text is None:
        return None
    return OwnMessage(
        node_id=key,
        root_node_id=record["edit_root_node_id"],
        seq=record["seq"],
        project_id=record["project_id"],
        scope_token=record["scope_token"],
        text=text,
        has_attachment=_has_more_than_words(node),
    )


def _in_full_view(
    nodes: dict[str, Any], records: dict[str, Any], line: list[str], spoke: int
) -> tuple[tuple[OwnMessage, ...] | None, bool]:
    """這一輪那則之前，他說過的話全部看得到的那一段（新的在前），和更早還有沒有沒列的.

    給審查本機指令用（ADR-0353）。往前碰到第一個審查員看不到的就停：少給一句「不要動那個資料夾」，看
    起來就像沒說過。``spoke`` 比這一輪那則還新（插過話再按重新產生），整段都不能用，回 ``None``。
    """
    if not line or spoke > (now := records[line[0]])["seq"]:
        return None, True
    sound = _unbroken_line(nodes, records, line)
    hidden = max(_hidden_since(records, sound), spoke)
    said: list[OwnMessage] = []
    total = len(said_in(nodes[line[0]]))
    for key in sound[1:]:
        message = _own_message(key, nodes[key], records[key])
        if (
            message is None
            or message.seq <= hidden
            or (message.project_id, message.scope_token) != (now["project_id"], now["scope_token"])
        ):
            break
        total += len(message.text)
        if len(said) + 2 > ATTENDED_MAX_MESSAGES or total > ATTENDED_TOTAL_CHARS:
            break
        said.append(message)
    before = [nodes[key] for key in line[1:]]
    unseen = any(node.get("interjections") for node in before)
    asked = sum(node.get("role") == "user" for node in before)
    return tuple(said), hidden > 0 or unseen or asked > len(said)


def _unbroken_line(nodes: dict[str, Any], records: dict[str, Any], line: list[str]) -> list[str]:
    """從這一輪那則（含）往上，人的話全是他親口說的、照先後排的那一段；碰到不對的就停.

    有權限的別人改得了對話樹。夾了不是他說的或改過字的話、順序倒過來：更早的都不算。審查員看不到的
    話也停：回覆裡有插話、他那則沒有字，或開頭、中間有系統與附件的標記而被整則或從中截掉。太長而截短
    的不停（看得到截斷記號）。
    """
    sound: list[str] = []
    for key in line:
        node, record = nodes[key], records.get(key)
        if node.get("role") != "user":
            if node.get("interjections"):
                break
            continue
        if record is None or record["content_sha256"] != content_fingerprint(node.get("content")):
            if said_in(node):
                break
            continue
        if sound and record["seq"] > records[sound[-1]]["seq"]:
            break
        if not (shown := said_in(node)) or shown != node["content"].strip():
            break
        sound.append(key)
    return sound


def _hidden_since(records: dict[str, Any], sound: list[str]) -> int:
    """他說過、那一段裡卻看不到（拿掉、改過字、搬走、在別的分支）的話裡，最新一則的序號；沒有是 0.

    改過再送、而且較新的那則就在那一段的不算看不到。``sound`` 新的在前：同一則的新舊版都在線上時
    （正常只會在兩個分支），記下的是舊版的序號，新版就當成看不到，之前的都不算。
    """
    shown = {records[key]["edit_root_node_id"]: records[key]["seq"] for key in sound}
    return max(
        (
            record["seq"]
            for record in records.values()
            if record["seq"] > shown.get(record["edit_root_node_id"], 0)
        ),
        default=0,
    )


def _line_up(nodes: dict[str, Any], node_id: str) -> Iterator[str]:
    """從這一則（含）沿樹裡的編號往上走（不看節點自己寫的 ``id``）；繞圈就停."""
    seen: set[str] = set()
    current: str | None = node_id
    while current in nodes and current not in seen:
        yield current
        seen.add(current)
        current = nodes[current].get("parentId")


async def still_sent(
    db: aiosqlite.Connection, session_id: str, author_id: str, message: OwnMessage
) -> bool:
    """這一則的送出紀錄還在（對話刪了、還原失效之後就沒有）."""
    cursor = await db.execute(
        _STILL_SENT,
        (
            session_id, message.node_id, author_id, message.project_id, message.scope_token,
            message.seq, message.root_node_id,
        ),
    )  # fmt: skip
    return await cursor.fetchone() is not None


async def _record(db: aiosqlite.Connection, session_id: str, node_id: str) -> Any:
    cursor = await db.execute(_READ_RECORD, (session_id, node_id))
    return await cursor.fetchone()


async def sent_at(db: aiosqlite.Connection, session_id: str, node_id: str) -> int | None:
    """這一則什麼時候送出的（毫秒，伺服器的時鐘）；沒有紀錄是 ``None``."""
    record = await _record(db, session_id, node_id)
    return record["sent_at"] if record is not None else None


async def _token_of(db: aiosqlite.Connection, project_id: str | None) -> str | None:
    if not project_id:
        return None
    cursor = await db.execute(_SCOPE_OF_PROJECT, (project_id,))
    row = await cursor.fetchone()
    return row[0] if row is not None else None


async def drop_foreign_schema(db: aiosqlite.Connection) -> None:
    """還原失效的第一步：在任何寫入之前，只留一般的資料表與索引；有別的就失敗、留下標記.

    還原進來的資料庫可能自帶觸發器或檢視表。自己的觸發器先刪掉（同名的可能是假的），最後由
    ``forget_all`` 用自己的常數重建；刪完還有的不動態刪（禁令 24）。SQLite 照 ``sql`` 欄建物件，
    ``type``、``name`` 兩欄可以被改寫，所以只看 ``sql``。
    """
    for drop in KNOWN_TRIGGERS.values():
        await db.execute(drop)
    cursor = await db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    if not all(_PLAIN_OBJECT.match(row[0]) for row in await cursor.fetchall()):
        raise SentRecordError(FOREIGN_SCHEMA)


async def forget_all(db: aiosqlite.Connection) -> None:
    """還原失效：換掉每個專案的記號，再把送出紀錄與序號換成自己建的空表.

    不沿用還原進來的表：欄位可能被改過（``seq`` 變成文字，先後就比錯）。序號從頭算，所以存了
    序號的表（``review_grants_db``）要在同一個交易裡一起清空。
    """
    await _renew_every_scope(db)
    await db.execute("DROP TABLE IF EXISTS human_sent_messages")
    await db.execute("DROP TABLE IF EXISTS review_seq")
    await _create_tables(db)


async def _renew_every_scope(db: aiosqlite.Connection) -> None:
    """換完再讀一次核對，有一個沒換到就失敗；功能上線前的備份沒有欄位，下次啟動會補新的.

    用 rowid 對列：專案編號沒有限制格式，空的也要換得到（不然每次還原都失敗）。
    """
    # xinfo 含計算出來的欄位：那種換不掉，照樣往下做才會失敗
    cursor = await db.execute("PRAGMA table_xinfo(projects)")
    if not {row[1] for row in await cursor.fetchall()} >= PROJECT_INTERNAL_COLUMNS:
        return
    old = await _tokens_by_row(db)
    for row_id in old:
        await db.execute(
            "UPDATE projects SET scope_token = ?, scope_root = root_path WHERE rowid = ?",
            (new_scope_token(), row_id),
        )
    fresh = await _tokens_by_row(db)
    if any(not fresh.get(row_id) or fresh[row_id] == token for row_id, token in old.items()):
        raise SentRecordError(SCOPE_NOT_RENEWED)


async def _tokens_by_row(db: aiosqlite.Connection) -> dict[int, str | None]:
    cursor = await db.execute("SELECT rowid, scope_token FROM projects")
    return {row[0]: row[1] for row in await cursor.fetchall()}
