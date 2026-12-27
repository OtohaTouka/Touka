"""啟動時清完整紀錄（ADR-0382）：三件事都成立才刪，任何一件讀不到或看不懂就當作那一則還在.

全部離線：SQLite 與舊對話庫都在測試沙盒，找舊對話庫走真的 ``ResourceManager``。
"""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

import aiosqlite
import pytest
from memory_server.services.legacy_store import LegacyStore
from src import main as main_module
from src.models.identity import AgentIdentity
from src.services import resource_manager as rm_module
from src.services import turn_record_cleanup
from src.utils import async_db, turn_records_db
from src.utils.async_db import session_service
from src.utils.time_utils import get_current_epoch_ms
from src.utils.turn_records_db import TurnRecord

from tests.support.links import make_dir_link
from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

OWNER = AgentIdentity.for_role(agent_id="records-owner", role="normal", is_human=True)
SOUL = AgentIdentity.for_role(agent_id="RecordSoul", role="Owner")
DAY = 24 * 60 * 60 * 1000
TREE = {
    "messages": {"back": {"id": "back", "role": "user", "content": "hi", "parentId": None}},
    "currentId": "back",
}
# 還在的不留標記；標了還沒滿 30 天的照舊
SAFE = {"kept": False, "back": False, "archived": False, "recent": True}
UNTOUCHED = {**SAFE, "back": True, "archived": True, "gone": True}


def archive(data: Path, *nodes: str, soul: str = "one") -> None:
    folder = data / "legacy" / soul
    folder.mkdir(parents=True, exist_ok=True)
    LegacyStore(str(folder / "legacy_history.db")).archive(
        SOUL,
        [{"id": "talk", "filename": "f", "title": "T", "created_at": 1, "updated_at": 1}],
        [{"id": node, "session_id": "talk", "role": "assistant", "content": "x",
          "parent_id": None, "timestamp": 1} for node in nodes],
    )  # fmt: skip


async def run_sql(sql: str, *values: Any) -> list[tuple[Any, ...]]:
    async with async_db.get_async_db() as db:
        cursor = await db.execute(sql, values)
        found = [tuple(row) for row in await cursor.fetchall()]
        await db.commit()
        return found


@pytest.fixture
async def data(empty_session_db: Path, zone_data_root: Path) -> Path:
    """資料根：第一個靈魂的舊對話庫存著 ``archived``，第二個還沒有檔；``back`` 只在現在的對話裡."""
    archive(zone_data_root, "archived")
    (zone_data_root / "legacy" / "two").mkdir()
    (zone_data_root / "legacy" / ".gitkeep").touch()
    assert await session_service.upsert_session("talk", "T", TREE, owner_user_id=OWNER.agent_id)
    now = get_current_epoch_ms()
    async with async_db.get_async_db() as db:
        await turn_records_db.add(
            db, [TurnRecord("talk", node, "step", None, "c", "t", 1, 1, b"x")
                 for node in ("kept", "back", "archived", "recent", "gone")],
        )  # fmt: skip
        await db.commit()
    for node, days in (("back", 31), ("archived", 31), ("recent", 29), ("gone", 31)):
        await run_sql(
            "UPDATE turn_records SET removed_at_ms = ? WHERE node_id = ?", now - days * DAY, node
        )
    await run_sql(
        "INSERT INTO turn_records (session_id, node_id, kind, created_at_ms, size, body) "
        "VALUES ('deleted-elsewhere', 'stray', 'step', 1, 1, x'00')"
    )
    return zone_data_root


async def left() -> dict[str, bool]:
    """還在的那幾則 → 有沒有移除標記."""
    rows = await run_sql("SELECT node_id, removed_at_ms IS NOT NULL FROM turn_records")
    return {node: bool(marked) for node, marked in rows}


async def test_only_what_is_really_gone_is_deleted(data: Path) -> None:
    before = sorted(data.rglob("*"))
    for _ in range(2):
        await turn_record_cleanup.clean_turn_records()
        assert await left() == SAFE
    assert sorted(data.rglob("*")) == before  # 只看，不建檔


@pytest.mark.parametrize("soul", ["one", "two"])
@pytest.mark.parametrize("damage", [b"", b"not a database, just long enough to look like one" * 40])
async def test_an_archive_that_cannot_be_read_keeps_every_marked_reply(
    data: Path, caplog: pytest.LogCaptureFixture, damage: bytes, soul: str
) -> None:
    (data / "legacy" / soul / "legacy_history.db").write_bytes(damage)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == UNTOUCHED
    assert "left in place until the next start" in caplog.text


async def test_a_folder_that_cannot_be_listed_whole_keeps_them_too(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def partly(_path: Any, report: Any, **_kwargs: Any) -> Any:
        report.errors.append(("two", "denied"))
        yield from ()

    monkeypatch.setattr(rm_module, "_walk_plain", partly)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == UNTOUCHED


@pytest.mark.parametrize("linked", ["legacy", "legacy/one"])
@pytest.mark.parametrize("connected", [True, False])
async def test_archives_kept_on_another_disk(
    data: Path, tmp_path: Path, linked: str, connected: bool
) -> None:
    """管理員把封存連到別處：連得到照樣看，那一頭不在（磁碟沒接上）就當作還在."""
    elsewhere = tmp_path / "other-disk"
    (data / linked).rename(elsewhere)
    make_dir_link(data / linked, elsewhere)
    if not connected:
        elsewhere.rename(tmp_path / "unplugged")
    await turn_record_cleanup.clean_turn_records()
    assert await left() == (SAFE if connected else UNTOUCHED)


async def test_without_any_archive_the_conversation_decides(data: Path, tmp_path: Path) -> None:
    (data / "legacy").rename(tmp_path / "gone-for-good")
    await turn_record_cleanup.clean_turn_records()
    assert await left() == {node: marked for node, marked in SAFE.items() if node != "archived"}


async def test_nothing_is_deleted_while_a_restore_is_unfinished(data: Path) -> None:
    mark = data / ".session-restore-pending"
    mark.write_text("pending\n", encoding="utf-8")
    await turn_record_cleanup.clean_turn_records()
    mark.unlink()
    assert await left() == {**UNTOUCHED, "stray": False}


@pytest.mark.parametrize("stored", ["[]", '{"messages": null}', '{"currentId": null}', "{broken"])
async def test_a_conversation_that_makes_no_sense_counts_as_having_them(
    data: Path, stored: str
) -> None:
    await run_sql("UPDATE user_sessions SET messages = ?", stored)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == UNTOUCHED


def while_archives_are_read(
    monkeypatch: pytest.MonkeyPatch, happens: Callable[[], Any]
) -> None:
    """讀完舊對話庫、還沒刪之前發生的事."""
    read = turn_record_cleanup._archived
    loop = asyncio.get_running_loop()

    def then(nodes: set[str]) -> set[str]:
        found = read(nodes)
        asyncio.run_coroutine_threadsafe(happens(), loop).result(10)
        return found

    monkeypatch.setattr(turn_record_cleanup, "_archived", then)


async def test_a_reply_trimmed_in_the_middle_is_not_lost(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """剪裁先存進舊對話庫、才從對話拿掉：剛好在兩次讀取之間做完，也不能當成兩邊都沒有."""

    async def trim() -> None:
        archive(data, "back")
        await run_sql(
            "UPDATE user_sessions SET messages = ?", '{"messages": {}, "currentId": null}'
        )

    while_archives_are_read(monkeypatch, trim)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == SAFE


async def test_a_reply_put_back_in_the_middle_stays(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪的那一刻再看一次對話."""

    async def put_back() -> None:
        await run_sql(
            "UPDATE user_sessions SET messages = ?",
            '{"messages": {"back": {}, "gone": {}}, "currentId": null}',
        )

    while_archives_are_read(monkeypatch, put_back)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == {**SAFE, "gone": False}


async def test_a_reply_put_back_and_deleted_again_in_the_middle_starts_over(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刪的那一刻再看一次標記：剛又刪一次的還沒滿 30 天."""
    now = get_current_epoch_ms()

    async def deleted_again() -> None:
        await run_sql("UPDATE turn_records SET removed_at_ms = ? WHERE node_id = 'gone'", now)

    while_archives_are_read(monkeypatch, deleted_again)
    await turn_record_cleanup.clean_turn_records()
    assert await left() == {**SAFE, "gone": True}


async def test_what_is_still_there_is_not_deleted_even_with_its_mark(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清標記和「還在的不刪」是兩道：標記沒清成，還在的也不刪."""
    monkeypatch.setattr(
        turn_records_db, "_BRING_BACK",
        "UPDATE turn_records SET size = size WHERE session_id = ? AND node_id = ?",
    )  # fmt: skip
    await turn_record_cleanup.clean_turn_records()
    assert await left() == {**SAFE, "back": True, "archived": True}


async def test_nobody_changes_the_conversation_between_the_last_look_and_the_delete(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """最後一次看對話時已經拿著寫入鎖：看完到刪掉之間，沒有人能把那一則放回來."""
    look, writable = turn_records_db.in_tree, []

    async def then_someone_saves(db: Any, session_id: str) -> set[str]:
        found = await look(db, session_id)
        async with async_db.get_async_db() as other:
            await other.execute("PRAGMA busy_timeout = 0")
            try:
                await other.execute("UPDATE user_sessions SET title = 'x'")
                writable.append(True)
            except aiosqlite.OperationalError:
                writable.append(False)
        return found

    monkeypatch.setattr(turn_records_db, "in_tree", then_someone_saves)
    await turn_record_cleanup.clean_turn_records()
    assert writable == [True, False]
    assert await left() == SAFE


def test_an_archive_that_is_gone_is_not_an_empty_one(tmp_path: Path) -> None:
    """列出來之後才不見的：丟例外、不建檔，不回「沒有存過」."""
    path = tmp_path / "legacy_history.db"
    with pytest.raises(aiosqlite.OperationalError):
        LegacyStore(str(path)).stored_ids({"gone"})
    assert not path.exists()


async def test_archives_are_left_alone_when_nothing_is_marked(
    data: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await run_sql("UPDATE turn_records SET removed_at_ms = NULL")
    (data / "legacy" / "two" / "legacy_history.db").write_bytes(b"")  # 讀了就會失敗、留紀錄
    await turn_record_cleanup.clean_turn_records()
    assert "stray" not in await left() and "left in place" not in caplog.text


async def test_finding_the_marked_ones_does_not_read_the_whole_table(data: Path) -> None:
    plan = await run_sql("EXPLAIN QUERY PLAN " + turn_records_db._REMOVED_BEFORE, 1)
    assert "idx_turn_records_removed" in " ".join(str(row[-1]) for row in plan)


def test_it_runs_at_startup_after_the_database_is_ready() -> None:
    source = inspect.getsource(main_module._lifespan_runtime)
    cleanup = source.index("spawn_logged(clean_turn_records(),")
    assert source.index("await session_service.recover_pending_restore()") < cleanup
    assert source.index("await merge_interrupted_turns()") < cleanup
