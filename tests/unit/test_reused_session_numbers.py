"""編號會重用的對話刪掉後又建起來：以前切走的不算它剪掉的（ADR-0385）.

心跳與社群頻道的編號是算出來的，排程也會照指定的編號再建一次。切分、刪除、重置、心跳重建都跑真的程式；
對話庫與舊對話庫是 ``tmp_path`` 裡真的 SQLite。
"""

from __future__ import annotations

import asyncio
import shutil
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from memory_server.services.legacy_store import LegacyStore
from src.core.exceptions import ToukaException
from src.models.session_persistence import PersistedStreamAdmission, SessionChanges
from src.services import (
    destructive_ops,
    earlier_messages,
    home_handover,
    recall_service,
    recall_talks,
    session_split,
)
from src.services.sliding_window_config import load_sliding_window_config
from src.utils import async_db

from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.conversation_search import search
from tests.support.links import make_dir_link
from tests.support.recall import ALLERGY, DINNER, ME, say, settle, the_index
from tests.support.recall import recall_on as recall_on
from tests.support.session_scope import HUMAN, A, B
from tests.support.session_scope import scope_db as scope_db
from tests.unit.test_heartbeat_session_scope_security import awaken
from tests.unit.test_heartbeat_session_scope_security import heartbeat_gates as heartbeat_gates

pytestmark = pytest.mark.usefixtures("conversation_db", "heartbeat_gates")

service = async_db.session_service
OLD, NEW = ["old1 user", "old1 assistant"], ["new1 user", "new1 assistant"]


async def _pulse() -> str:
    """心跳醒來：獨立頻道不在就建."""
    result, _tasks = await awaken(A)
    return result["session_id"]


async def _scheduled() -> str:
    """排程指定一段對話；那段刪掉了，心跳照同一個編號再建."""
    result, _tasks = await awaken(A, session_id="picked")
    return result["session_id"]


async def _discord() -> str:
    return await service.open_channel_session("sns", A, "discord", "42", title="Discord")


async def _delete(sid: str) -> None:
    snapshot = await service.read_persistence_snapshot(sid, HUMAN)
    deleted = await service.conditional_delete_session(sid, snapshot.revision, HUMAN)
    assert deleted.status == "saved"


async def _reset(_sid: str = "") -> None:
    assert await service.purge_agent_sessions(A)


async def _release(_sid: str) -> None:
    """解除綁定、刪掉靈魂：頻道刪掉，名字之後可能給別的靈魂用."""
    assert (await service.release_agent_sessions(A)).channels


async def _talk(sid: str, *names: str, soul=A) -> None:
    """每個名字一問一答."""
    for name in names:
        for role in ("user", "assistant"):
            text = f"{name} {role}"
            assert await service.append_message_to_session(sid, role, text, identity=soul)


async def _split(sid: str) -> None:
    """按「切分」，只留最後一輪."""
    assert (await session_split.split_session(HUMAN, sid, 0)).status == "split"


def _ours(texts: list[str]) -> list[str]:
    """心跳自己的提示不算."""
    return [text for text in texts if text.endswith((" user", " assistant"))]


async def _above(sid: str) -> list[str]:
    """往上滑那個端點給的（畫面上只有家會問它）."""
    session = (await service.read_persistence_snapshot(sid, HUMAN)).session
    page = await earlier_messages.read_page(session, None, 30)
    return _ours([one.node["content"] for one in page.messages])


async def _remembered(sid: str, known: recall_talks.Moved | None = None) -> list[str]:
    """自動想起會收的、已經搬走的."""
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), sid, known=known)
    return _ours([line.text for line in talk.lines if line.moved])


async def _first_life(wake=_pulse) -> str:
    """聊過、切過一次，還沒刪."""
    sid = await wake()
    await _talk(sid, "old1", "old2")
    await _split(sid)
    assert await _above(sid) == OLD
    return sid


async def _start_of(sid: str) -> int:
    async with async_db.get_async_db() as db:
        return await async_db.archive_start(db, sid)


@pytest.fixture(autouse=True)
def _keep_one_round(monkeypatch):
    monkeypatch.setattr(session_split, "KEEP_ROUNDS", 1)


@pytest.fixture
def held_back():
    """把一個在執行緒裡做的函式停在開始的地方，等測試放行."""
    started, go = threading.Event(), threading.Event()

    def hold_back(real):
        def slow(*args, **kwargs):
            started.set()
            assert go.wait(10)
            return real(*args, **kwargs)

        return slow

    yield hold_back, started, go
    go.set()


@pytest.mark.parametrize(
    ("wake", "gone"),
    [
        (_pulse, _delete),
        (_pulse, _reset),
        (_pulse, _release),
        (_scheduled, _delete),
        (_scheduled, _reset),
        (_discord, _delete),
        (_discord, _reset),
        (_discord, _release),
    ],
)
async def test_what_the_last_one_moved_does_not_come_back(wake, gone):
    sid = await _first_life(wake)
    await gone(sid)
    assert await wake() == sid
    assert await _above(sid) == []
    if wake is not _discord:  # 社群頻道本來就不收
        assert await _remembered(sid) == []
    await _talk(sid, "new1", "new2")
    await _split(sid)
    assert await _above(sid) == NEW
    if wake is not _discord:
        assert await _remembered(sid) == NEW
    assert OLD[0] in await search(query="old1")  # 靈魂自己查照舊找得到（ADR-0104、0113）


async def test_only_making_it_again_starts_over():
    """平常每次醒來都經過同一個地方：還在的對話，切走的一直都是它的."""
    sid = await _first_life()
    assert await _pulse() == sid
    assert await _above(sid) == OLD
    assert await _remembered(sid) == OLD


async def test_each_time_it_is_made_again_counts_from_there():
    sid = await _first_life()
    await _delete(sid)
    await _pulse()
    await _talk(sid, "new1", "new2")
    await _split(sid)
    await _reset(sid)
    await _pulse()
    assert await _above(sid) == []
    assert await _remembered(sid) == []


async def test_what_the_index_kept_from_the_last_one_is_not_reused():
    """索引記著上次算好的主幹；舊對話庫沒有新的、剪點也沒變，還是要重算."""
    sid = await _first_life()
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), sid)
    assert _ours([line.text for line in talk.lines if line.moved]) == OLD
    await _delete(sid)
    await _pulse()
    again = await recall_talks.read_talk(
        await recall_talks.viewer_of(A, ME), sid, known=talk.moved
    )
    assert again.moved.rows == {}


@pytest.mark.usefixtures("recall_on")
async def test_the_soul_is_not_reminded_of_what_the_last_one_moved():
    sid = await _pulse()
    assert await service.append_message_to_session(sid, "user", ALLERGY, identity=A)
    await _talk(sid, "old1", "old2")
    await _split(sid)
    assert ALLERGY in await say(DINNER)
    await _delete(sid)
    await _pulse()
    recall_service.after_change(sid)
    await settle()
    assert ALLERGY not in await say(DINNER, wait=False)
    assert the_index().moved_of(sid).rows == {}


async def test_the_other_version_of_a_reply_with_the_same_number():
    """同一個編號、內容不同的，舊對話庫另存一列（``~v``）：看那一列是什麼時候存的."""

    async def life(first: str, second: str) -> str:
        sid = await _pulse()
        for reply, name in (("same", first), (None, second)):
            await service.append_message_to_session(sid, "user", f"{name} user", identity=A)
            await service.append_message_to_session(
                sid, "assistant", f"{name} assistant", identity=A, reply_id=reply
            )
        return sid

    sid = await life("old1", "old2")
    await _split(sid)
    await _delete(sid)
    assert await life("new1", "new2") == sid
    await _split(sid)
    assert await _above(sid) == NEW


async def test_nothing_archived_yet_leaves_no_file(conversation_db):
    sid = await _pulse()
    legacy = conversation_db.manager.get_legacy_sync_service().get_store(A)
    assert not Path(legacy.db_path).exists()
    assert await _start_of(sid) == 0


async def test_a_new_archive_counts_from_nothing(conversation_db):
    """名字給了別的靈魂：舊對話庫整個換新的，列號從頭算，以前記的不能留著."""
    sid = await _first_life()
    assert await _pulse() == sid
    await _delete(sid)
    await _pulse()
    assert await _start_of(sid) > 0
    await _release(sid)
    legacy = conversation_db.manager.get_legacy_sync_service().get_store(A)
    legacy.db_path = str(Path(legacy.db_path).with_name("another.db"))
    await _pulse()
    await _talk(sid, "new1", "new2")
    await _split(sid)
    assert await _above(sid) == NEW


async def _save_as_b(sid: str) -> None:
    """選單換成另一個靈魂就存."""
    snapshot = await service.read_persistence_snapshot(sid, HUMAN)
    given = await service.save_ui_session(sid, snapshot.revision, SessionChanges(), HUMAN, B)
    assert given.status == "saved"


async def _start_a_turn_as_b(sid: str) -> None:
    """送出一則、開始那一輪時才換."""
    assert await service.append_message_to_session(sid, "user", "hello", identity=A)
    snapshot = await service.read_persistence_snapshot(sid, HUMAN)
    turn = PersistedStreamAdmission(
        mode="persistent",
        revision=snapshot.revision,
        user_parent_id=snapshot.session["messages"]["currentId"],
        assistant_node_id="a-hello",
    )
    assert (await service.admit_ui_stream(sid, turn, HUMAN, B)).session["agent_id"] == "ScopeB"


@pytest.mark.parametrize("give", [_save_as_b, _start_a_turn_as_b])
async def test_given_to_another_soul_it_counts_from_that_souls_archive(give):
    """記的是原本那個靈魂的列號；另一個靈魂的舊對話庫從頭算，不能拿來比."""
    sid = await _first_life(_scheduled)
    await _delete(sid)
    await _scheduled()
    assert await _start_of(sid) > 0
    await give(sid)
    assert await service.set_home(sid, B, True)
    await _talk(sid, "new1", "new2", soul=B)
    await _split(sid)
    assert await _above(sid) == NEW


async def test_two_waking_at_once_both_get_it():
    assert len({*await asyncio.gather(_discord(), _discord(), _discord())}) == 1


async def test_a_start_that_cannot_be_written_makes_no_conversation(monkeypatch):
    """記號和對話是同一個交易：寫不進去就不建，不會留下一段沒有記號的."""
    sid = await _first_life()
    await _delete(sid)
    with monkeypatch.context() as broken:
        broken.setattr(async_db, "_SET_SETTING", "INSERT INTO missing VALUES (?, ?)")
        refused, tasks = await awaken(A)
        with pytest.raises(ToukaException):  # 沒有建成就要說，不能把編號交出去
            await _discord()
    assert isinstance(refused, ToukaException)
    assert not tasks.tasks
    assert (await service.read_persistence_snapshot(sid, HUMAN)).session is None
    await _pulse()
    assert await _above(sid) == []


@pytest.mark.parametrize("made_again", ["before", "after"])
async def test_made_again_while_reading_is_never_half_and_half(monkeypatch, made_again):
    """讀的途中被刪掉又建起來：讀到整段以前的或現在的，不會把以前搬走的接到現在的上面."""
    sid = await _first_life()
    real = recall_talks.read_trims

    async def meanwhile(session_id):
        if made_again == "after":
            trims = await real(session_id)
        await _delete(sid)
        await _pulse()
        return await real(session_id) if made_again == "before" else trims

    monkeypatch.setattr(recall_talks, "read_trims", meanwhile)
    talk = await recall_talks.read_talk(await recall_talks.viewer_of(A, ME), sid)
    moved = _ours([line.text for line in talk.lines if line.moved])
    still_here = _ours([line.text for line in talk.lines if not line.moved])
    assert still_here == ["old2 user", "old2 assistant"]
    assert moved == (OLD if made_again == "after" else [])


# --- 剛好有人在搬 -------------------------------------------------------------------------------


async def test_a_split_under_way_is_part_of_the_last_one(monkeypatch, held_back):
    """切到一半被刪掉、又醒來：等它寫完才看最後一列，晚寫進去的也算以前的."""
    hold_back, started, go = held_back
    sid = await _pulse()
    await _talk(sid, "old1", "old2")
    monkeypatch.setattr(session_split, "archive_cut", hold_back(session_split.archive_cut))
    splitting = asyncio.create_task(session_split.split_session(HUMAN, sid, 0))
    assert await asyncio.to_thread(started.wait, 10)
    await _delete(sid)
    waking = asyncio.create_task(_pulse())
    await asyncio.wait({waking}, timeout=0.5)  # 不等的話，這時候已經建好了
    go.set()
    with pytest.raises(ToukaException):
        await splitting
    assert await waking == sid
    assert await _start_of(sid) > 0
    assert await _above(sid) == []


def _handover() -> home_handover._Pass:
    return home_handover._Pass(
        A,
        A.agent_id,
        async_db.soul_session_agents(A),
        load_sliding_window_config(),
        destructive_ops.generation(A),
    )


async def _old_home() -> dict:
    """排程指定的那段，剛好是正在封存的舊家."""
    sid = await _scheduled()
    await _talk(sid, "old1", "old2")
    return (await service.read_persistence_snapshot(sid, HUMAN)).session


async def _reset_for_real() -> None:
    destructive_ops.hold(A)
    destructive_ops.stop_heartbeats(A)
    await _reset()
    destructive_ops.release(A)


async def test_an_old_home_being_archived_is_part_of_the_last_one(monkeypatch, held_back):
    hold_back, started, go = held_back
    source = await _old_home()
    monkeypatch.setattr(home_handover, "_archive", hold_back(home_handover._archive))
    archiving = asyncio.create_task(home_handover._archive_old_home(_handover(), 1, source))
    assert await asyncio.to_thread(started.wait, 10)
    await _reset_for_real()
    waking = asyncio.create_task(_scheduled())
    await asyncio.wait({waking}, timeout=0.5)
    go.set()
    await archiving
    assert await waking == source["id"]
    assert await _start_of(source["id"]) > 0
    assert await _above(source["id"]) == []


async def test_an_old_home_is_not_archived_after_it_was_made_again():
    """封存排在重建後面：重置過了，不能再寫進去."""
    source = await _old_home()
    async with async_db.trim_lock(source["id"]):
        archiving = asyncio.create_task(home_handover._archive_old_home(_handover(), 1, source))
        await asyncio.sleep(0)
        await _reset_for_real()
    with pytest.raises(home_handover._Stopped):
        await archiving
    await _scheduled()
    assert await _above(source["id"]) == []


# --- 讀不到、更新之前的、備份 -------------------------------------------------------------------


async def test_an_unreadable_archive_is_unknown_and_not_empty(monkeypatch, caplog):
    """心跳照常醒來；以前的不放出來，讀得到之後新切走的照常."""
    sid = await _first_life()
    await _delete(sid)

    busy = Mock(side_effect=OSError("database is locked"))
    with monkeypatch.context() as broken:
        broken.setattr(LegacyStore, "last_row", busy)
        assert await _pulse() == sid
        assert "unknown for now" in caplog.text
        await _talk(sid, "new1", "new2")
        await _split(sid)
        assert await _above(sid) == []
        assert await _pulse() == sid  # 還是讀不到：繼續不知道
        assert await _above(sid) == []
    assert await _remembered(sid) == []
    assert await _pulse() == sid
    assert await _above(sid) == []  # 分不出是誰的，寧可不放
    await _talk(sid, "new3", "new4")
    await _split(sid)
    shown = await _above(sid)
    assert shown[-2:] == ["new3 user", "new3 assistant"]
    assert not {*OLD, *NEW} & {*shown}
    assert await _remembered(sid) == shown


def _linked_archive(conversation_db, tmp_path, whole: bool) -> tuple[Path, Path]:
    """這個靈魂的（或全部靈魂的）舊對話資料夾連到別的磁碟；回連結和那顆磁碟."""
    store = conversation_db.manager.get_legacy_sync_service().get_store(A)
    folder, disk = Path(store.db_path).parents[1 if whole else 0], tmp_path / "disk"
    disk.mkdir()
    folder.parent.mkdir(parents=True, exist_ok=True)
    make_dir_link(folder, disk)
    return folder, disk


@pytest.mark.parametrize("whole", [False, True])
async def test_an_archive_linked_to_a_disk_that_is_away_is_unknown(
    conversation_db, tmp_path, caplog, whole
):
    """管理員把舊對話連到別的磁碟，重建時那顆剛好不在：是不知道，不是沒有舊的."""
    folder, disk = _linked_archive(conversation_db, tmp_path, whole)
    sid = await _first_life()
    folder.unlink()
    away = tmp_path / "away"
    away.mkdir()  # Windows 的連結建立時，另一頭要先在
    make_dir_link(folder, away)
    away.rmdir()
    await _delete(sid)
    assert await _pulse() == sid
    assert "unknown for now" in caplog.text
    folder.unlink()
    make_dir_link(folder, disk)
    assert await _above(sid) == []
    assert await _pulse() == sid
    await _talk(sid, "new1", "new2")
    await _split(sid)
    assert await _above(sid) == NEW


@pytest.mark.parametrize("whole", [False, True])
async def test_a_linked_archive_that_is_still_empty_is_not_unknown(
    conversation_db, tmp_path, whole
):
    """連結好好的、只是還沒存過：真的沒有舊的，第一次切走的就要列得出來."""
    _linked_archive(conversation_db, tmp_path, whole)
    sid = await _pulse()
    assert await _start_of(sid) == 0
    await _talk(sid, "new1", "new2")
    await _split(sid)
    assert await _above(sid) == NEW


async def test_one_made_again_before_this_is_left_as_it_was():
    """更新之前就重建過的沒有記號：照舊，不猜."""
    sid = await _first_life()
    await _delete(sid)
    await _pulse()
    async with async_db.get_async_db() as db:
        await db.execute("DELETE FROM system_settings WHERE key LIKE 'archive_start:%'")
        await db.commit()
    assert await _pulse() == sid
    assert await _above(sid) == OLD


async def test_a_restored_backup_still_knows_where_it_starts(conversation_db, tmp_path):
    """兩個檔一起備份、一起換回來：記號和它說的那幾列對得上."""
    legacy = Path(conversation_db.manager.get_legacy_sync_service().get_store(A).db_path)
    files = [(conversation_db.path, tmp_path / "ui.bak"), (legacy, tmp_path / "legacy.bak")]
    sid = await _first_life()
    await _delete(sid)
    await _pulse()
    await _talk(sid, "new1", "new2")
    await _split(sid)
    for live, kept in files:
        shutil.copyfile(live, kept)
    await _reset(sid)
    await _pulse()
    assert await _above(sid) == []
    for live, kept in files:
        shutil.copyfile(kept, live)
    await service.invalidate_restored_sessions()
    assert await _above(sid) == NEW
    assert await _pulse() == sid
    assert await _above(sid) == NEW
