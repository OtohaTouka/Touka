"""舊對話歸檔直接寫舊對話庫；同步不搬檔、以 (檔名, 內容雜湊) 記已處理。

背景：`legacy/` 受 `resource_manager.is_protected_path` 保護，系統先寫 JSON 中繼檔再搬檔的
做法在正式環境一律被擋。改成經 LegacyStore 一個交易寫資料庫；保護不放寬。

Memory 端用 tmp_path；Proxy 端點在 conftest 沙盒的真實 ResourceManager 上跑，不換假檔案層。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import create_autospec

import pytest
from fastapi.testclient import TestClient
from memory_server.models.conversation_search import base_message_id
from memory_server.services import legacy_store as legacy_store_module
from memory_server.services import legacy_sync as legacy_sync_module
from memory_server.services.legacy_store import LegacyStore
from memory_server.services.legacy_sync import LegacySyncService
from memory_server.services.manager import MemoryManager
from src.main import app
from src.models.identity import AgentIdentity
from src.services.identity_router import get_verified_identity
from src.services.resource_manager import resource_manager

from tests.support.whole_messages import archived, expected_whole, whole_messages

sqlite3 = legacy_store_module.sqlite3  # 測試只讀寫 tmp_path 的庫（同其他舊對話測試）
IDENTITY = AgentIdentity.for_role(agent_id="DebugAgent", role="Debugger")
_REPO = Path(__file__).resolve().parents[2]


def _service(directory: Path) -> LegacySyncService:
    manager = create_autospec(MemoryManager, instance=True)
    manager.get_legacy_dir.return_value = directory
    return LegacySyncService(manager)


def _payload(*messages: dict[str, Any], session_id: str = "session-a") -> dict[str, Any]:
    return {"id": session_id, "title": "session a", "messages": list(messages)}


def _write(directory: Path, data: Any, name: str = "chat-a.json") -> Path:
    path = directory / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _rows(db: Path, sql: str) -> list[tuple]:
    with sqlite3.connect(db) as conn:
        return conn.execute(sql).fetchall()


def _stored(directory: Path) -> list[tuple[Any, ...]]:
    """每一列除了 metadata 以外的欄位，照存進去的先後."""
    return _rows(
        directory / "legacy_history.db",
        "SELECT id, session_id, parent_id, role, content, timestamp FROM messages ORDER BY rowid",
    )


def _messages(directory: Path) -> dict[str, str]:
    return dict(_rows(directory / "legacy_history.db", "SELECT id, content FROM messages"))


def _with_meta(directory: Path) -> list[tuple[str, str, dict]]:
    rows = _rows(directory / "legacy_history.db", "SELECT id, content, metadata FROM messages")
    return [(msg_id, content, json.loads(meta or "{}")) for msg_id, content, meta in rows]


def _originals(directory: Path) -> dict[str, str]:
    """不是版本列的訊息：id → 內容。"""
    return {i: c for i, c, meta in _with_meta(directory) if "version_of" not in meta}


def _versions(directory: Path) -> dict[str, list[str]]:
    """版本列：原 id → 內容（依內容排序）。"""
    out: dict[str, list[str]] = {}
    for _, content, meta in _with_meta(directory):
        if "version_of" in meta:
            out.setdefault(meta["version_of"], []).append(content)
    return {k: sorted(v) for k, v in out.items()}


_HELLO = {"id": "m1", "role": "user", "content": "hello"}
_HI = {"id": "m2", "role": "assistant", "content": "hi"}


# ── LegacyStore.archive ─────────────────────────────────────────────────────


_SESSION = {"id": "s", "filename": "f", "title": "old", "created_at": 1, "updated_at": 1}


def _counts(db: Path) -> list[list[tuple]]:
    return [_rows(db, sql) for sql in ("SELECT COUNT(*) FROM sessions",
                                       "SELECT COUNT(*) FROM messages",
                                       "SELECT COUNT(*) FROM processed_files")]


def test_archive_is_one_transaction(tmp_path: Path) -> None:
    """任一列寫不進去（role 是 NOT NULL）→ sessions、messages、已處理紀錄全部不留。"""
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    with pytest.raises(sqlite3.IntegrityError):
        store.archive(
            IDENTITY,
            [_SESSION],
            [{**_HELLO, "session_id": "s"}, {"id": "bad", "session_id": "s", "role": None,
                                            "content": "x"}],
            source=("f.json", "0" * 64),
        )
    assert _counts(tmp_path / "legacy_history.db") == [[(0,)], [(0,)], [(0,)]]


def test_archive_keeps_a_changed_message_as_another_version(tmp_path: Path) -> None:
    """同 id、不同內容再歸檔一次：原內容不變，新內容另存成這則訊息的版本（舊審查報告乙-1）.

    版本列的 id 由原 id 與內容算出，metadata 記 version_of；重跑不多存一份；session 標題照常更新。
    """
    db = tmp_path / "legacy_history.db"
    store = LegacyStore(str(db))
    store.archive(IDENTITY, [_SESSION], [{**_HELLO, "session_id": "s"}])
    renamed = {**_SESSION, "title": "new", "updated_at": 2}
    changed = [{**_HELLO, "content": "changed", "session_id": "s"}]
    first = store.archive(IDENTITY, [renamed], changed)
    again = store.archive(IDENTITY, [renamed], changed)

    assert (first.confirmed, first.versions) == (1, 1)
    assert (again.confirmed, again.versions) == (1, 1)
    assert _originals(tmp_path) == {"m1": "hello"}
    assert _versions(tmp_path) == {"m1": ["changed"]}
    assert _rows(db, "SELECT title FROM sessions") == [("new",)]


def test_each_different_content_is_its_own_version(tmp_path: Path) -> None:
    """同一則訊息改過兩次：兩個內容各存一個版本，不互相蓋掉。"""
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    for content in ("hello", "first edit", "second edit", "first edit"):
        store.archive(IDENTITY, [_SESSION], [{**_HELLO, "content": content, "session_id": "s"}])
    assert _originals(tmp_path) == {"m1": "hello"}
    assert _versions(tmp_path) == {"m1": ["first edit", "second edit"]}


@pytest.mark.parametrize(
    ("batch", "outcome", "versions"),
    [
        ([{**_HELLO, "session_id": "s"}, {**_HELLO, "session_id": "s"}], (2, 0), {}),
        ([{**_HELLO, "session_id": "s"}, {**_HELLO, "content": "b", "session_id": "s"}],
         (2, 1), {"m1": ["b"]}),
    ],
    ids=["same-content", "different-content"],
)
def test_the_same_id_twice_in_one_batch(
    tmp_path: Path, batch: list[dict], outcome: tuple[int, int], versions: dict
) -> None:
    """同一批裡同 id 出現兩次：內容相同不另存；不同的第二則另存成版本，重跑結果一樣。"""
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    for _ in range(2):
        result = store.archive(IDENTITY, [_SESSION], batch)
        assert (result.confirmed, result.versions) == outcome
    assert _originals(tmp_path) == {"m1": "hello"}
    assert _versions(tmp_path) == versions


def test_same_content_in_several_sessions_gets_one_version_each(tmp_path: Path) -> None:
    """同 id、同內容出現在三個 session：版本 id 也看 session，各存一份、不互相擋。"""
    db = tmp_path / "legacy_history.db"
    store = LegacyStore(str(db))
    for session_id in ("s", "other", "third"):
        store.archive(IDENTITY, [{**_SESSION, "id": session_id}],
                      [{**_HELLO, "session_id": session_id}])
    rows = _rows(db, "SELECT session_id, content FROM messages ORDER BY session_id")
    assert rows == [("other", "hello"), ("s", "hello"), ("third", "hello")]


def test_numeric_ids_are_compared_as_text(tmp_path: Path) -> None:
    """匯入檔的 session 或訊息 id 是數字：SQLite 存成文字，比對也用文字，不當成衝突（乙-1 審查）."""
    data = {"id": 7, "title": "t", "messages": [{"id": 5, "role": "user", "content": "a"}]}
    _write(tmp_path, data, "a.json")
    _write(tmp_path, data, "b.json")
    result = _service(tmp_path).sync_all_json_to_db(IDENTITY)
    assert (result["synced"], result["errors"], result["conflicts"]) == (2, 0, 0)
    rows = _rows(tmp_path / "legacy_history.db", "SELECT id, session_id, content FROM messages")
    assert rows == [("5", "7", "a")]


@pytest.mark.parametrize(
    "change", [{"session_id": "other"}, {"role": "assistant"}], ids=["session", "role"]
)
def test_same_id_in_another_session_or_role_is_also_a_version(
    tmp_path: Path, change: dict[str, str]
) -> None:
    """messages.id 是全域主鍵：同 id 但 session 或角色不同，也另存成版本，不當成同一則。"""
    db = tmp_path / "legacy_history.db"
    store = LegacyStore(str(db))
    store.archive(IDENTITY, [_SESSION], [{**_HELLO, "session_id": "s"}])
    outcome = store.archive(IDENTITY, [_SESSION], [{**_HELLO, "session_id": "s", **change}])

    assert outcome.versions == 1
    assert _rows(db, "SELECT COUNT(*) FROM messages") == [(2,)]


def test_archiving_the_same_messages_again_confirms_them(tmp_path: Path) -> None:
    """已經在庫、內容相同的訊息算確認在庫（不是「這次插入幾筆」）.

    剪裁存 session 失敗後重剪靠這個。
    """
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    batch = [{**_HELLO, "session_id": "s"}, {**_HI, "session_id": "s"}]
    store.archive(IDENTITY, [_SESSION], batch)
    outcome = store.archive(IDENTITY, [_SESSION], batch)

    assert (outcome.confirmed, outcome.versions) == (2, 0)
    assert _messages(tmp_path) == {"m1": "hello", "m2": "hi"}


def test_a_version_id_that_reads_back_different_rolls_everything_back(tmp_path: Path) -> None:
    """版本列寫不進去（同一個版本 id 已存著別的內容）→ 丟錯、整筆 rollback，不回成功。"""
    db = tmp_path / "legacy_history.db"
    store = LegacyStore(str(db))
    store.archive(IDENTITY, [_SESSION], [{**_HELLO, "session_id": "s"}])
    changed = {**_HELLO, "content": "changed", "session_id": "s"}
    version_id = legacy_store_module._version_row(legacy_store_module._message_row(changed))[0]
    store.upsert_messages([{"id": version_id, "session_id": "s", "role": "user",
                            "content": "squatter"}])
    before = _counts(db)

    with pytest.raises(legacy_store_module.LegacyArchiveMismatchError):
        store.archive(IDENTITY, [{**_SESSION, "title": "new"}],
                      [changed, {**_HI, "session_id": "s"}], source=("f.json", "1" * 64))

    assert _counts(db) == before
    assert _rows(db, "SELECT title FROM sessions") == [("old",)]
    assert "m2" not in _messages(tmp_path)


@pytest.mark.parametrize(
    ("content", "stored"),
    [(None, ""), ([{"type": "text", "text": "hi"}], '[{"type": "text", "text": "hi"}]'),
     ({"k": 1}, '{"k": 1}')],
    ids=["none", "list", "dict"],
)
def test_content_that_is_not_text_is_stored_as_text(
    tmp_path: Path, content: Any, stored: str
) -> None:
    """節點內容不是字串（None、多模態 list）也能歸檔：None 存空字串、其他存成 JSON 文字."""
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    store.archive(IDENTITY, [_SESSION], [{**_HELLO, "content": content, "session_id": "s"}])
    assert _messages(tmp_path) == {"m1": stored}


def test_deterministic_ids_still_use_the_original_content(tmp_path: Path) -> None:
    """沒有 id 的訊息：決定性 id 仍由原始內容算（正規化之前），舊紀錄的 id 不變。"""
    parts = [{"type": "text", "text": "hi"}]
    _service(tmp_path).archive_payload(
        IDENTITY, _payload({"role": "user", "content": parts}), "x.json"
    )
    expected = legacy_sync_module._stable_message_id("session-a", 0, parts)
    assert list(_messages(tmp_path)) == [expected]


def test_upsert_messages_behaviour_is_unchanged(tmp_path: Path) -> None:
    """既有 upsert_messages（其他呼叫端用）照舊覆寫內容。"""
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    store.upsert_messages([{**_HELLO, "session_id": "s"}])
    store.upsert_messages([{**_HELLO, "content": "changed", "session_id": "s"}])
    assert _messages(tmp_path) == {"m1": "changed"}


@pytest.mark.parametrize("state", ["missing", "old_db"])
def test_processed_keys_is_read_only(tmp_path: Path, state: str) -> None:
    """沒有庫、或還沒有新表的舊庫：回空集合，不建檔、不建表。"""
    db = tmp_path / "legacy_history.db"
    if state == "old_db":
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
    assert LegacyStore(str(db)).processed_keys() == set()
    if state == "missing":
        assert not db.exists()
    else:
        tables = {name for (name,) in _rows(db, "SELECT name FROM sqlite_master")}
        assert "processed_files" not in tables


# ── 補成整則、沒走的版本不重複存（ADR-0264 修訂）─────────────────────────────


_WHOLE = {"archived_whole": True}
_TRIMMED = {**_WHOLE, "archived_cut": "trim"}
_BRANCHES = "s~branches"


def _node(message_id: str, content: str, **fields: Any) -> dict[str, Any]:
    return {"id": message_id, "session_id": "s", "role": "assistant", "content": content,
            "timestamp": 1_778_601_600_000, **fields}


def _metadata(directory: Path) -> dict[str, dict[str, Any]]:
    return {msg_id: meta for msg_id, _content, meta in _with_meta(directory)}


def _archive(directory: Path, *messages: dict[str, Any], **kwargs: Any) -> tuple[int, int]:
    store = LegacyStore(str(directory / "legacy_history.db"))
    sessions = [{**_SESSION, "id": sid} for sid in {m["session_id"]: 1 for m in messages}]
    return tuple(store.archive(IDENTITY, sessions, list(messages), **kwargs))


def test_a_message_kept_as_text_is_filled_in(tmp_path: Path) -> None:
    """只補附註：文字、上一則、時間與列的先後都不變；只有舊的才有的欄位留著；再跑一次不變."""
    _archive(tmp_path, _node("a", "x"), _node("b", "y", old=1, model="was"), _node("c", "z"))
    before = _stored(tmp_path)
    whole = _node("b", "y", parentId="a", timestamp=5_000_000_000_000, model="is",
                  steps=[{"id": "1"}], **_TRIMMED)
    for _ in range(2):
        assert _archive(tmp_path, whole) == (1, 0)
        assert _stored(tmp_path) == before
        assert _metadata(tmp_path) == {
            "a": {}, "b": {"old": 1, "model": "is", "steps": [{"id": "1"}], **_TRIMMED}, "c": {},
        }


def test_a_whole_message_only_gets_what_it_lacks(tmp_path: Path) -> None:
    """已經是整則：之後每次歸檔只補缺的欄位與記號，存過的值與記號不動；沒有缺的就不寫."""
    _archive(tmp_path, _node("b", "y", steps=["kept"], **_WHOLE))
    _archive(tmp_path, _node("b", "y", steps=["later"], extra=2, **_TRIMMED))
    expected = {"steps": ["kept"], "extra": 2, **_TRIMMED}
    assert _metadata(tmp_path) == {"b": expected}

    # 上次歸檔了卻沒剪成，那一則之後才多出來的欄位：這次剪掉就只剩這裡有
    _archive(tmp_path, _node("b", "y", steps=["again"], more=3, archived_whole=True,
                             archived_cut="split"))
    assert _metadata(tmp_path) == {"b": {**expected, "more": 3}}
    _archive(tmp_path, _node("b", "y", steps=["home"], late=4, **_WHOLE))
    assert _metadata(tmp_path) == {"b": {**expected, "more": 3, "late": 4}}

    with sqlite3.connect(tmp_path / "legacy_history.db") as conn:
        conn.execute("CREATE TRIGGER no_update BEFORE UPDATE ON messages"
                     " BEGIN SELECT RAISE(ABORT, 'written again'); END")
    _archive(tmp_path, _node("b", "y", steps=["again"], more=5, **_TRIMMED))


@pytest.mark.parametrize(
    "change", [{"session_id": "other"}, {"role": "user"}, {"content": "changed"}],
    ids=["conversation", "role", "text"],
)
def test_only_the_very_same_message_is_filled_in(tmp_path: Path, change: dict[str, str]) -> None:
    """編號一樣但對話、角色或文字不同：那一列一字不動，新的另存版本，版本自己是整則."""
    _archive(tmp_path, _node("m", "x", mine=1))
    before = _stored(tmp_path)

    assert _archive(tmp_path, {**_node("m", "x", steps=[1], **_TRIMMED), **change}) == (1, 1)

    assert _stored(tmp_path)[:1] == before
    metadata = _metadata(tmp_path)
    assert metadata.pop("m") == {"mine": 1}
    assert list(metadata.values()) == [{"steps": [1], "version_of": "m", **_TRIMMED}]


def test_a_version_is_filled_in_as_well(tmp_path: Path) -> None:
    _archive(tmp_path, _node("a", "1"))
    _archive(tmp_path, _node("a", "2"))
    before = _stored(tmp_path)

    assert _archive(tmp_path, _node("a", "2", steps=[1], **_TRIMMED)) == (1, 1)

    assert _stored(tmp_path) == before
    original, version = _metadata(tmp_path).values()
    assert (original, version) == ({}, {"steps": [1], "version_of": "a", **_TRIMMED})


def test_a_branch_already_kept_in_its_conversation_is_not_kept_twice(tmp_path: Path) -> None:
    """換家先存了整棵樹，之後它當分支剪掉：認得是同一則，不另存一份，只補上記號."""
    _archive(tmp_path, _node("b", "y", steps=[9], **_WHOLE))
    before = _stored(tmp_path)
    for _ in range(2):
        branch = _node("b", "y", session_id=_BRANCHES, steps=[1], **_TRIMMED)
        assert _archive(tmp_path, branch) == (1, 0)
        assert _stored(tmp_path) == before
        assert _metadata(tmp_path) == {"b": {"steps": [9], **_TRIMMED}}


@pytest.mark.parametrize("change", [{"content": "other"}, {"role": "user"}])
def test_a_branch_that_differs_is_kept_on_its_own(tmp_path: Path, change: dict[str, str]) -> None:
    _archive(tmp_path, _node("b", "y"))
    branch = {**_node("b", "y", session_id=_BRANCHES, **_TRIMMED), **change}
    assert _archive(tmp_path, branch) == (1, 1)
    assert [row[1] for row in _stored(tmp_path)] == ["s", _BRANCHES]
    assert _metadata(tmp_path)["b"] == {}


def test_a_branch_that_became_the_main_line_is_in_both(tmp_path: Path) -> None:
    """反過來不合併：原編號底下少了它，往上滑看的主線會缺一則；再跑幾次都只有這兩份."""
    _archive(tmp_path, _node("b", "y", session_id=_BRANCHES, **_TRIMMED))
    for _ in range(2):
        assert _archive(tmp_path, _node("b", "y", **_TRIMMED)) == (1, 1)
    branch, trunk = _stored(tmp_path)
    assert branch[:2] == ("b", _BRANCHES)
    assert trunk[1] == "s" and trunk[0].startswith("b~v")
    assert _metadata(tmp_path)[trunk[0]] == {"version_of": "b", **_TRIMMED}


def test_the_whole_talk_after_its_branches_is_still_in_order(tmp_path: Path) -> None:
    """剪裁存了卻沒剪成，分支先占走編號；之後換家存整棵樹，往上滑靠先後認主線：最後的仍排最後."""
    _archive(tmp_path, _node("q", "1"), _node("unused", "2", session_id=_BRANCHES, **_TRIMMED))
    tree = [_node("q", "1"), _node("unused", "2", parentId="q"), _node("a", "3", parentId="q"),
            _node("last", "4", parentId="a")]
    for _ in range(2):
        assert _archive(tmp_path, *tree) == (4, 1)
        links = LegacyStore(str(tmp_path / "legacy_history.db")).session_links("s")
        assert [(base_message_id(row), above) for row, above, _role in links] == [
            ("q", None), ("unused", "q"), ("a", "q"), ("last", "a"),
        ]


_DEEP = 100_000


@pytest.mark.parametrize(
    "broken",
    ["{broken", "[1]", "null", "", None, b'{"a": "\xff"}', "[" * _DEEP,
     '{"a": ' + "[" * _DEEP + "]" * _DEEP + "}"],
    ids=["broken", "list", "null", "empty", "none", "not-utf8", "deep-broken", "deep"],
)
def test_unreadable_extra_fields_do_not_stop_the_archive(
    tmp_path: Path, broken: str | bytes | None
) -> None:
    """附註壞掉的那一列當成沒有附註：丟例外的話，這段對話就永遠剪不了."""
    _archive(tmp_path, _node("a", "x"))
    with sqlite3.connect(tmp_path / "legacy_history.db") as conn:
        conn.execute("UPDATE messages SET metadata = CAST(? AS TEXT)", (broken,))
    assert _archive(tmp_path, _node("a", "x", steps=[1], **_TRIMMED)) == (1, 0)
    assert _metadata(tmp_path) == {"a": {"steps": [1], **_TRIMMED}}


def test_a_failed_fill_rolls_everything_back(tmp_path: Path) -> None:
    db = tmp_path / "legacy_history.db"
    _archive(tmp_path, _node("a", "x"))
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TRIGGER no_update BEFORE UPDATE ON messages"
                     " BEGIN SELECT RAISE(ABORT, 'disk'); END")
    before = (_stored(tmp_path), _counts(db))
    with pytest.raises(sqlite3.IntegrityError):
        _archive(tmp_path, _node("new", "z"), _node("a", "x", **_TRIMMED))
    assert (_stored(tmp_path), _counts(db)) == before
    assert _metadata(tmp_path) == {"a": {}}


def test_a_file_can_neither_claim_nor_fill_in(tmp_path: Path) -> None:
    """使用者放的檔：帶來的記號去掉，也不拿它補已經存著的（那是系統自己搬走時才做的）."""
    _archive(tmp_path, _node("m1", "hello", session_id="session-a"))
    marked = [{**m, "archived_whole": True, "archived_cut": "trim", "kept": 1}
              for m in ({"id": "m1", "role": "assistant", "content": "hello"}, _HI)]
    _write(tmp_path, _payload(*marked))

    result = _service(tmp_path).sync_all_json_to_db(IDENTITY)

    assert (result["synced"], result["conflicts"]) == (1, 0)
    assert _metadata(tmp_path) == {"m1": {}, "m2": {"kept": 1}}


def test_a_random_memory_is_never_a_version_that_was_not_taken(tmp_path: Path) -> None:
    """隨機回想不抽他沒選的版本；主動查才找得到，標題說得出是哪一種."""
    _archive(tmp_path, _node("a", "taken"), _node("b", "not taken", session_id=_BRANCHES))
    store = LegacyStore(str(tmp_path / "legacy_history.db"))
    assert [row["id"] for row in store.get_random_messages(limit=10)] == ["a"]
    found = store.query_messages("not taken")
    assert [(row.message_id, row.session_id) for row in found.rows] == [("b", _BRANCHES)]


# ── 同步：不搬檔、記已處理、冪等 ────────────────────────────────────────────


def test_sync_keeps_json_in_place_and_records_it(tmp_path: Path) -> None:
    source = _write(tmp_path, _payload(_HELLO, _HI))
    result = _service(tmp_path).sync_all_json_to_db(IDENTITY)
    assert (result["synced"], result["skipped"], result["errors"]) == (1, 0, 0)
    assert source.exists() and not (tmp_path / "backup").exists()
    assert _messages(tmp_path) == {"m1": "hello", "m2": "hi"}
    assert _service(tmp_path).file_status(IDENTITY) == {"processed": 1, "pending": 0}


@pytest.mark.parametrize(
    ("second", "synced", "skipped", "conflicts", "versions"),
    [
        # 同一個檔重跑：跳過、零寫入
        (None, 0, 1, 0, {}),
        # 同名改內容：重做；同 id 的不被覆寫，改過的另存成版本，新訊息加進來（乙-1）
        (_payload({**_HELLO, "content": "edited"}, _HI, {"id": "m3", "role": "user",
                                                          "content": "more"}),
         1, 0, 1, {"m1": ["edited"]}),
    ],
)
def test_sync_rerun_is_idempotent(
    tmp_path: Path, second: dict | None, synced: int, skipped: int, conflicts: int,
    versions: dict,
) -> None:
    _write(tmp_path, _payload(_HELLO, _HI))
    service = _service(tmp_path)
    assert service.sync_all_json_to_db(IDENTITY)["conflicts"] == 0
    if second is not None:
        _write(tmp_path, second)
    result = service.sync_all_json_to_db(IDENTITY)
    assert (result["synced"], result["skipped"], result["errors"]) == (synced, skipped, 0)
    assert result["conflicts"] == conflicts
    expected = {"m1": "hello", "m2": "hi"} | ({"m3": "more"} if second else {})
    assert _originals(tmp_path) == expected
    assert _versions(tmp_path) == versions


def test_messages_without_id_get_deterministic_ids(tmp_path: Path) -> None:
    """沒 id 的訊息用決定性 id：同內容換檔名再同步一次，不多一份。"""
    data = _payload({"role": "user", "content": "no id"}, {"role": "assistant", "content": "x"})
    _write(tmp_path, data, "a.json")
    service = _service(tmp_path)
    service.sync_all_json_to_db(IDENTITY)
    _write(tmp_path, data, "b.json")
    assert service.sync_all_json_to_db(IDENTITY)["synced"] == 1
    assert len(_messages(tmp_path)) == 2


def test_sync_failure_leaves_no_record_and_can_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _payload(_HELLO))
    service = _service(tmp_path)

    def _locked(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError

    monkeypatch.setattr(LegacyStore, "archive", _locked)
    assert service.sync_all_json_to_db(IDENTITY)["errors"] == 1
    monkeypatch.undo()
    assert service.file_status(IDENTITY) == {"processed": 0, "pending": 1}
    result = service.sync_all_json_to_db(IDENTITY)
    assert (result["synced"], result["errors"]) == (1, 0)


def test_file_status_counts_an_unreadable_file_as_pending(tmp_path: Path) -> None:
    """不是 UTF-8 的檔讀不出來：設定頁統計算成待處理，不讓整個統計失敗（乙-1）。"""
    _write(tmp_path, _payload(_HELLO, _HI))
    (tmp_path / "broken.json").write_bytes(bytes([0xFF, 0xFE, 0x00, 0x7B]))
    service = _service(tmp_path)
    service.sync_all_json_to_db(IDENTITY)
    assert service.file_status(IDENTITY) == {"processed": 1, "pending": 1}


def test_archive_payload_counts_versions_as_archived(tmp_path: Path) -> None:
    """剪裁與匯出端點收到的是確認在庫的筆數：改過的那則另存成版本，也算在內。"""
    service = _service(tmp_path)
    service.archive_payload(IDENTITY, [_payload(_HELLO, _HI)], "a.json")
    count = service.archive_payload(
        IDENTITY, [_payload({**_HELLO, "content": "changed"}, _HI)], "b.json"
    )
    assert count == 2
    assert _versions(tmp_path) == {"m1": ["changed"]}


def test_archive_payload_writes_without_any_file(tmp_path: Path) -> None:
    """剪裁與匯出端點的入口：直接寫庫、回寫入訊息數，不在 legacy 目錄產生 JSON。"""
    count = _service(tmp_path).archive_payload(IDENTITY, [_payload(_HELLO, _HI)], "label.json")
    assert count == 2
    assert _messages(tmp_path) == {"m1": "hello", "m2": "hi"}
    assert not list(tmp_path.glob("*.json"))
    assert _rows(tmp_path / "legacy_history.db", "SELECT filename FROM sessions") == [
        ("label.json",)
    ]


# ── Proxy 端點（沙盒真實 ResourceManager）與保護不放寬 ─────────────────────────


@pytest.fixture
def owner_client() -> Any:
    agent = AgentIdentity.for_role(
        agent_id=f"T4Arch{uuid.uuid4().hex[:6]}", role="Base", is_human=False, capabilities=[]
    )
    app.dependency_overrides[get_verified_identity] = lambda: agent
    with TestClient(app) as client:
        yield client, agent
    app.dependency_overrides.clear()


def test_export_endpoint_archives_into_the_database(owner_client: Any) -> None:
    client, agent = owner_client
    body = {"agent_id": agent.agent_id, "filename": f"{agent.agent_id}_2026/10/15.json",
            "json_content": [{"id": "ui-1", "title": "t", "chat": {"history": {"messages": {
                "n1": {"id": "n1", "role": "user", "content": "hi", "timestamp": 1_760_486_400}
            }}}}]}
    response = client.post("/v1/ui/sessions/legacy/export", json=body)
    assert response.status_code == 200
    assert response.json() == {"status": "success", "archived": 1}  # 不再回實體路徑
    legacy_dir = Path(resource_manager.get_vault_path("legacy", agent))
    assert not [p for p in legacy_dir.rglob("*") if p.suffix == ".json"]
    assert _messages(legacy_dir) == {"n1": "hi"}


def test_the_split_endpoint_keeps_the_whole_message(owner_client: Any) -> None:
    """切分送來的整則（圖片、步驟、上一則是誰）存進舊對話庫一欄不少（ADR-0264 修訂）。"""
    client, agent = owner_client
    asked, reply = whole_messages()
    sent = [expected_whole(asked), expected_whole(reply)]
    body = {"agent_id": agent.agent_id, "filename": f"{agent.agent_id}_2026-12-26.json",
            "json_content": [{"id": "ui-2", "title": "切分", "messages": sent}]}

    response = client.post("/v1/ui/sessions/legacy/export", json=body)

    assert response.json() == {"status": "success", "archived": 2}
    database = Path(resource_manager.get_vault_path("legacy", agent)) / "legacy_history.db"
    assert archived(database) == {"ask": sent[0], "reply": sent[1]}
    assert _rows(database, "SELECT id, title FROM sessions") == [("ui-2", "切分")]


def test_export_with_nothing_to_archive_is_not_success(owner_client: Any) -> None:
    """沒有可歸檔的訊息不能回成功（前端收到成功會把那段剪掉）。"""
    client, agent = owner_client
    body = {"agent_id": agent.agent_id, "filename": "x.json", "json_content": [{"id": "s"}]}
    response = client.post("/v1/ui/sessions/legacy/export", json=body)
    assert response.status_code >= 400
    legacy_dir = Path(resource_manager.get_vault_path("legacy", agent))
    assert not (legacy_dir / "legacy_history.db").exists()


def test_settings_sync_and_stats_endpoints(owner_client: Any) -> None:
    """設定頁：放進來的檔顯示待處理；手動同步成功（不再因搬檔被擋）；之後算已處理。"""
    client, agent = owner_client
    legacy_dir = Path(resource_manager.get_vault_path("legacy", agent))
    legacy_dir.mkdir(parents=True, exist_ok=True)
    _write(legacy_dir, _payload(_HELLO, _HI))

    def counts() -> tuple[int, int]:
        body = client.get(f"/v1/stats/legacy/{agent.agent_id}").json()
        return body["archived_files"], body["pending_files"]

    assert counts() == (0, 1)
    response = client.post(f"/v1/stats/legacy/{agent.agent_id}/sync")
    assert response.status_code == 200
    assert response.json()["result"]["synced"] == 1
    assert counts() == (1, 0)
    assert (legacy_dir / "chat-a.json").exists()


def test_protection_is_not_relaxed(owner_client: Any) -> None:
    _, agent = owner_client
    legacy_file = Path(resource_manager.get_vault_path("legacy", agent)) / "x.json"
    assert resource_manager.is_protected_path(legacy_file)
    with pytest.raises(PermissionError):
        resource_manager.write_json(legacy_file, {})


def test_no_tool_can_reach_the_archive_entry_points() -> None:
    """新的寫入口只給滑動視窗、匯出端點、手動同步；兩個 tools 目錄都不得引用。"""
    tool_dirs = (_REPO / "ToukaProxy/src/tools", _REPO / "ToukaMemory/src/memory_server/tools")
    offenders = [
        str(path.relative_to(_REPO))
        for directory in tool_dirs
        for path in directory.rglob("*.py")
        if any(name in path.read_text(encoding="utf-8")
               for name in ("archive_payload", "sync_all_json_to_db", ".archive(", "_archive("))
    ]
    assert offenders == []
