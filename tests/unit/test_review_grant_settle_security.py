"""審查員記下、撤銷授權（第二批 PR-B2a，ADR-0357）：真的沙盒資料庫.

- 記下一筆的每個條件都在寫入的同一個交易裡再查一次：問模型的那幾秒，人可能刪了一筆、換了專案。
- 撤銷過之後，只認撤銷之後說的話；「改掉一筆」的依據是這一輪那則時，不算這次自己的撤銷。
- 寫不進去只是沒記下，不影響判決；建立不成，撤銷照樣生效。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.routers import ui_sessions
from src.services import review_grants as desk_module
from src.services.review_grants import GrantChange, GrantDesk
from src.utils import async_db, review_grants_db
from src.utils.attended_verdict import AttendedVerdict, StandingWish
from src.utils.presence import PARENT_SESSION_ID

from tests.support.review_grants import PROJECT, add_grant, add_sent, grants, sql
from tests.support.session_scope import EMPTY, HUMAN, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from pathlib import Path

    from src.utils.grant_evidence import GrantEvidence
    from src.utils.owner_message import OwnMessage

OWNER = HUMAN.agent_id
SCOPE = "在這個專案跑 npm test"


@pytest.fixture(autouse=True)
def _own_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: tmp_path / "restore-pending")


async def _save_project(root: str = "/projects/game") -> None:
    project = ui_sessions.ProjectModel(id=PROJECT, name="game", root_path=root)
    await ui_sessions._write_project(project, HUMAN)


@pytest.fixture(autouse=True)
async def latest(scope_db: object) -> OwnMessage:
    """這一輪那則：有送出紀錄、序號 100."""
    await _save_project()
    await seed(tree=EMPTY, project_id=PROJECT)
    return await add_sent()


def _verdict(
    *revoke: str, standing: bool = True, source: str = "latest", session_only: bool = False
) -> AttendedVerdict:
    wish = StandingWish(source, SCOPE, session_only) if standing else None
    return AttendedVerdict("allow", "the owner allowed it", wish, revoke)


async def _read(desk: GrantDesk) -> GrantEvidence:
    evidence = await desk.read()
    assert evidence is not None
    return evidence


async def _settle(
    desk: GrantDesk, verdict: AttendedVerdict, *, allowed: bool = True
) -> tuple[GrantChange, ...]:
    return await desk.settle(
        await _read(desk), verdict, allowed=allowed, model="test:model", still_wanted=lambda: True
    )


def _codes(changes: tuple[GrantChange, ...]) -> list[str]:
    return [change.code for change in changes]


def _desk(message: OwnMessage, *cited: OwnMessage) -> GrantDesk:
    return GrantDesk("chat", OWNER, message, cited)


# --- 記下 --------------------------------------------------------------------


async def test_a_standing_permission_is_written_from_the_server_text(latest: OwnMessage) -> None:
    (change,) = await _settle(_desk(latest), _verdict())
    ((grant_id, row),) = (await grants()).items()
    assert change == GrantChange("grant_created", PROJECT, grant_id, latest.text, SCOPE)
    (project,) = await sql("SELECT scope_token FROM projects")
    assert {key: row[key] for key in row if key not in ("id", "created_at")} == {
        "project_id": PROJECT,
        "scope_token": project["scope_token"],
        "seq": 101,  # 和送出紀錄共用的序號
        "revoked_seq": None,
        "session_only_id": None,
        "created_by": OWNER,
        "source_session_id": "chat",
        "source_node_id": "u1",
        "source_root_node_id": "u1",
        "quote": latest.text,
        "scope_text": SCOPE,
        "review_model": "test:model",
        "reason": "the owner allowed it",
        "revoked_at": None,
        "revoked_by": None,
    }
    assert row["created_at"] > 0
    # 下一次送審就看得到，側欄也列得出來
    assert [grant.id for grant in (await _read(_desk(latest))).grants.values()] == [grant_id]
    listed = await async_db.session_service.current_review_grants(PROJECT)
    assert [grant.id for grant in listed] == [grant_id]


async def test_one_for_this_conversation_only(latest: OwnMessage) -> None:
    await _settle(_desk(latest), _verdict(session_only=True))
    ((grant_id, row),) = (await grants()).items()
    assert row["session_only_id"] == "chat"
    assert [g.id for g in (await _read(_desk(latest))).grants.values()] == [grant_id]
    await seed("another", tree=EMPTY, project_id=PROJECT)
    other = await add_sent("u5", 200, session_id="another")
    assert (await _read(GrantDesk("another", OWNER, other))).grants == {}


async def test_nothing_is_written_unless_the_action_was_allowed(latest: OwnMessage) -> None:
    assert await _settle(_desk(latest), _verdict(), allowed=False) == ()
    assert await grants() == {}


async def test_one_message_backs_one_grant_only(latest: OwnMessage) -> None:
    desk = _desk(latest)
    stale = await _read(desk)  # 兩個動作同時在審：第二個讀的時候第一筆還沒寫
    assert _codes(await _settle(desk, _verdict())) == ["grant_created"]
    assert _codes(await _settle(desk, _verdict())) == ["grant_exists"]
    late = await desk.settle(stale, _verdict(), allowed=True, model="m", still_wanted=lambda: True)
    assert _codes(late) == ["grant_rejected"]
    assert len(await grants()) == 1


async def test_an_edited_resend_is_the_same_message(latest: OwnMessage) -> None:
    """編輯重送會換新的序號：編輯鏈最早那一則用過，就不能再當依據."""
    await _settle(_desk(latest), _verdict())
    edited = await add_sent(
        "u2", 300, edit_root_node_id="u1", text="以後 npm test 和 lint 都不用問"
    )
    evidence = await _read(_desk(edited))
    assert evidence.sources["latest"].edited_from == "grant_1"
    assert _codes(await _settle(_desk(edited), _verdict())) == ["grant_exists"]


async def test_a_grant_from_an_edited_message_belongs_to_the_first_one() -> None:
    """改過再送的那則記下授權：記在編輯鏈最早那一則上，之後再改一次也不能再記."""
    edited = await add_sent("u2", 300, edit_root_node_id="u1")
    assert _codes(await _settle(_desk(edited), _verdict())) == ["grant_created"]
    ((_, row),) = (await grants()).items()
    assert (row["source_node_id"], row["source_root_node_id"]) == ("u2", "u1")
    again = await add_sent("u3", 400, edit_root_node_id="u1")
    assert _codes(await _settle(_desk(again), _verdict())) == ["grant_exists"]


async def test_changing_his_mind_while_waiting_for_the_database(latest: OwnMessage) -> None:
    """等資料庫的時候又開口或按停止：不記；取消照做."""
    await add_grant("old")
    desk = _desk(latest)
    changes = await desk.settle(
        await _read(desk), _verdict("grant_1"), allowed=True, model="m", still_wanted=lambda: False
    )
    assert _codes(changes) == ["grant_revoked", "grant_rejected"]


# --- 寫入當下再查一次 -------------------------------------------------------------


async def _revoke_in_sidebar() -> None:
    await async_db.session_service.revoke_review_grant(PROJECT, "old", OWNER)


async def _move_folder() -> None:
    await _save_project("/projects/elsewhere")


async def _delete_project() -> None:
    await sql("DELETE FROM projects WHERE id = ?", (PROJECT,))


async def _move_chat() -> None:
    await sql("UPDATE user_sessions SET project_id = NULL")


async def _drop_record() -> None:
    await sql("DELETE FROM human_sent_messages")


async def _new_owner() -> None:
    await sql("UPDATE projects SET owner_user_id = 'someone-else'")


async def _speak() -> None:
    """插話、回答提問、拒絕核准卡：之後的話才能當依據."""
    await async_db.session_service.note_human_spoke("chat")


async def _change_record() -> None:
    await sql("UPDATE human_sent_messages SET author_user_id = 'someone-else'")


@pytest.mark.parametrize(
    "meanwhile",
    [
        _revoke_in_sidebar,
        _move_folder,
        _delete_project,
        _move_chat,
        _drop_record,
        _new_owner,
        _speak,
        _change_record,
    ],
)
async def test_what_changed_during_the_review_stops_the_grant(
    meanwhile: Any, latest: OwnMessage
) -> None:
    await add_grant("old")
    desk = _desk(latest)
    evidence = await _read(desk)
    await meanwhile()
    changes = await desk.settle(
        evidence, _verdict(), allowed=True, model="m", still_wanted=lambda: True
    )
    assert _codes(changes) == ["grant_rejected"]
    assert set(await grants()) == {"old"}


async def test_moving_the_folder_stops_the_first_grant_too(latest: OwnMessage) -> None:
    """清單還是空的（沒有任何撤銷可以擋）：問模型時換了資料夾，舊世代的話不能記進新世代."""
    desk = _desk(latest)
    evidence = await _read(desk)
    await _move_folder()
    changes = await desk.settle(
        evidence, _verdict(), allowed=True, model="m", still_wanted=lambda: True
    )
    assert _codes(changes) == ["grant_rejected"]
    assert await grants() == {}


async def test_a_revocation_of_words_from_another_conversation_counts(latest: OwnMessage) -> None:
    await add_grant("old", source_session_id="another")
    await _revoke_in_sidebar()
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]


async def test_only_words_said_after_a_revocation_count(latest: OwnMessage) -> None:
    await add_grant("old")
    await _revoke_in_sidebar()
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]
    newer = await add_sent("u2", 300)
    assert _codes(await _settle(_desk(newer), _verdict())) == ["grant_created"]


async def test_a_revocation_follows_the_conversation_to_another_project(
    latest: OwnMessage,
) -> None:
    await add_grant(
        "old", project_id="earlier", scope_token="x", revoked_seq=150, revoked_at=1, revoked_by="y"
    )
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]


async def test_at_most_fifty_current_grants(latest: OwnMessage) -> None:
    await add_grant("stale", scope_token="earlier")  # 列不出來的不佔名額
    for number in range(review_grants_db.MAX_REVIEW_GRANTS_PER_PROJECT - 1):
        await add_grant(f"g{number}")
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_created"]
    newer = await add_sent("u2", 300)
    assert _codes(await _settle(_desk(newer), _verdict())) == ["grant_rejected"]


# --- 撤銷與改掉一筆 ---------------------------------------------------------------


async def test_revoking_does_not_depend_on_the_outcome(latest: OwnMessage) -> None:
    await add_grant("g1", seq=2)
    await add_grant("g2", seq=3, quote="以後 git push 不用問", scope_text="推送")
    desk = _desk(latest)
    evidence = await _read(desk)
    label = next(name for name, grant in evidence.grants.items() if grant.id == "g2")
    verdict = _verdict(label, standing=False)
    changes = await desk.settle(
        evidence, verdict, allowed=False, model="m", still_wanted=lambda: True
    )
    assert changes == (GrantChange("grant_revoked", PROJECT, "g2", "以後 git push 不用問", "推送"),)
    rows = await grants()
    assert rows["g2"]["revoked_by"] == "reviewer:chat:u1"  # 因為哪一則話撤銷的
    assert rows["g2"]["quote"] == ""
    assert rows["g1"]["revoked_seq"] is None


async def test_replacing_one_uses_the_message_of_this_turn(latest: OwnMessage) -> None:
    """撤銷舊的、拿這一輪那則建新的：自己這次的撤銷不算在「之後」裡."""
    await add_grant("old")
    changes = await _settle(_desk(latest), _verdict("grant_1"))
    assert _codes(changes) == ["grant_revoked", "grant_created"]
    rows = await grants()
    assert rows.pop("old")["revoked_seq"] == 101
    assert [row["seq"] for row in rows.values()] == [102]


async def test_replacing_one_over_two_reviews(latest: OwnMessage) -> None:
    """這一輪第一個送審的動作和那句話無關，只撤銷了舊的；之後碰到那類動作才記下新的."""
    await add_grant("old")
    assert _codes(await _settle(_desk(latest), _verdict("grant_1", standing=False))) == [
        "grant_revoked"
    ]
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_created"]


async def test_a_deletion_between_the_two_reviews_still_counts(latest: OwnMessage) -> None:
    """兩次審查之間你自己在側欄刪了一筆：那句話比你的刪除早，不能再記."""
    await add_grant("old")
    await add_grant("mine", seq=2)
    evidence = await _read(_desk(latest))
    label = next(name for name, grant in evidence.grants.items() if grant.id == "mine")
    await _settle(_desk(latest), _verdict(label, standing=False))
    await _revoke_in_sidebar()
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]


@pytest.mark.parametrize("session", ["chat", "another"])
async def test_what_other_words_withdrew_still_counts(latest: OwnMessage, session: str) -> None:
    """只略過這一則自己造成的取消：別句話（同一段或別段對話）讓審查員取消的照樣擋."""
    if session != "chat":
        await seed(session, tree=EMPTY, project_id=PROJECT)
    newer = GrantDesk(session, OWNER, await add_sent("u2", 300, session_id=session))
    await add_grant("old")
    assert _codes(await _settle(newer, _verdict("grant_1", standing=False))) == ["grant_revoked"]
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]


async def test_a_stale_list_cannot_claim_what_other_words_withdrew(latest: OwnMessage) -> None:
    """問模型的那幾秒，別段對話較新的話先取消了同一筆：不能改寫成自己取消的、再記下新的."""
    await add_grant("old")
    desk = _desk(latest)
    stale = await _read(desk)
    await seed("another", tree=EMPTY, project_id=PROJECT)
    newer = GrantDesk("another", OWNER, await add_sent("u2", 300, session_id="another"))
    await _settle(newer, _verdict("grant_1", standing=False))
    changes = await desk.settle(
        stale, _verdict("grant_1"), allowed=True, model="m", still_wanted=lambda: True
    )
    assert _codes(changes) == ["grant_rejected"]
    assert (await grants())["old"]["revoked_by"] == "reviewer:another:u2"


@pytest.mark.parametrize("session", ["chat", "another"])
async def test_a_grant_withdrawn_by_other_words_ends_the_new_rules(
    latest: OwnMessage, session: str
) -> None:
    """這一則記下的那筆被別句話取消：這一則不能再照新標準審，原本的標準也聽得到收回."""
    await _settle(_desk(latest), _verdict())
    if session != "chat":
        await seed(session, tree=EMPTY, project_id=PROJECT)
    newer = GrantDesk(session, OWNER, await add_sent("u2", 300, session_id=session))
    await _settle(newer, _verdict("grant_1", standing=False))
    assert await _desk(latest).read() is None
    assert await desk_module.words_taken_back({}, "chat")


async def test_a_blocked_source_keeps_the_revocation(latest: OwnMessage) -> None:
    """改過再送的那則不能再當依據，但它要收回的那筆照樣取消."""
    await _settle(_desk(latest), _verdict())
    edited = await add_sent("u2", 300, edit_root_node_id="u1", text="以後 npm test 要問我")
    changes = await _settle(_desk(edited), _verdict("grant_1"))
    assert sorted(_codes(changes)) == ["grant_exists", "grant_revoked"]
    await _read(_desk(edited))  # 是這句話自己要收回的：其他動作照新標準審


async def test_a_deletion_in_the_sidebar_still_counts_when_replacing(latest: OwnMessage) -> None:
    await add_grant("old")
    await add_grant("mine", seq=2)
    desk = _desk(latest)
    evidence = await _read(desk)
    await _revoke_in_sidebar()  # 問模型的那幾秒，人自己刪了另一筆
    label = next(name for name, grant in evidence.grants.items() if grant.id == "mine")
    changes = await desk.settle(
        evidence, _verdict(label), allowed=True, model="m", still_wanted=lambda: True
    )
    assert _codes(changes) == ["grant_revoked", "grant_rejected"]


async def test_an_earlier_message_cannot_replace_one(latest: OwnMessage) -> None:
    """依據是較早的話時，這次自己的撤銷也算：撤銷之後只認之後說的."""
    await add_grant("old")
    earlier = await add_sent("u0", 50)
    changes = await _settle(_desk(latest, earlier), _verdict("grant_1", source="cited_1"))
    assert _codes(changes) == ["grant_revoked", "grant_rejected"]
    await sql("UPDATE project_review_grants SET revoked_seq = 10")
    assert _codes(await _settle(_desk(latest, earlier), _verdict(source="cited_1"))) == [
        "grant_created"
    ]


async def test_a_failed_insert_keeps_the_revocation(
    latest: OwnMessage, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_grant("old")
    monkeypatch.setattr(review_grants_db, "_INSERT", "INSERT INTO nowhere VALUES (1)")
    changes = await _settle(_desk(latest), _verdict("grant_1"))
    assert _codes(changes) == ["grant_revoked", "grant_rejected"]
    assert (await grants())["old"]["revoked_seq"] is not None


async def test_a_revocation_of_one_that_is_gone_says_nothing(latest: OwnMessage) -> None:
    await add_grant("old")
    desk = _desk(latest)
    evidence = await _read(desk)
    await _revoke_in_sidebar()
    changes = await desk.settle(
        evidence,
        _verdict("grant_1", standing=False),
        allowed=True,
        model="m",
        still_wanted=lambda: True,
    )
    assert changes == ()


async def test_deleting_one_the_reviewer_already_withdrew(latest: OwnMessage) -> None:
    """側欄還沒更新，你刪的是審查員剛取消的那筆：留下你的刪除，之前說的話不能再當依據."""
    await add_grant("old")
    await _settle(_desk(latest), _verdict("grant_1", standing=False))
    assert await async_db.session_service.revoke_review_grant(PROJECT, "old", OWNER)
    assert (await grants())["old"]["revoked_by"] == OWNER
    assert _codes(await _settle(_desk(latest), _verdict())) == ["grant_rejected"]
    # 人刪過的不能再刪一次，也不會被審查員改寫
    assert not await async_db.session_service.revoke_review_grant(PROJECT, "old", OWNER)
    async with async_db.get_async_db() as db:
        assert not await review_grants_db.revoke_one(db, PROJECT, "old", "reviewer:chat:u1")


# --- 有沒有收回過（原本的標準） ------------------------------------------------------


async def test_withdrawn_words_are_found_by_conversation(latest: OwnMessage) -> None:
    ctx: dict[str, Any] = {}
    assert not await desk_module.words_taken_back(ctx, "chat")
    await add_grant("old")
    assert not await desk_module.words_taken_back(ctx, "chat")
    await _revoke_in_sidebar()
    assert await desk_module.words_taken_back(ctx, "chat")
    assert not await desk_module.words_taken_back(ctx, "another")
    assert not await desk_module.words_taken_back(ctx, None)
    # 子代理自己沒有對話：看派它的那段
    assert await desk_module.words_taken_back({PARENT_SESSION_ID: "chat"}, None)


async def test_not_knowing_counts_as_withdrawn(latest: OwnMessage) -> None:
    async_db.session_service.mark_restore_pending()
    assert await desk_module.words_taken_back({}, "chat")


async def test_no_table_means_nothing_was_ever_noted(latest: OwnMessage) -> None:
    await sql("DROP TABLE project_review_grants")
    assert not await desk_module.words_taken_back({}, "chat")


# --- 讀不到、寫不進、正在還原 --------------------------------------------------------


async def test_an_unfinished_restore_means_the_old_rules(latest: OwnMessage) -> None:
    desk = _desk(latest)
    evidence = await _read(desk)
    async_db.session_service.mark_restore_pending()
    assert await desk.read() is None
    changes = await desk.settle(
        evidence, _verdict(), allowed=True, model="m", still_wanted=lambda: True
    )
    assert _codes(changes) == ["grant_rejected"]
    assert await grants() == {}


async def test_a_database_that_cannot_be_read_means_the_old_rules(latest: OwnMessage) -> None:
    await sql("DROP TABLE project_review_grants")
    assert await _desk(latest).read() is None


def test_the_read_waits_as_long_as_the_database_does() -> None:
    """時限到了也打斷不了正在等鎖的查詢：比資料庫短的話，等一樣久、讀到的卻丟掉."""
    assert desk_module.READ_TIMEOUT_S > async_db.DATABASE_WAIT_SECONDS


async def test_a_stuck_read_does_not_hold_the_review(
    latest: OwnMessage, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stuck(*_args: str) -> None:
        await desk_module.asyncio.Event().wait()

    monkeypatch.setattr(desk_module, "READ_TIMEOUT_S", 0.01)
    monkeypatch.setattr(desk_module.session_service, "review_grant_state", stuck)
    monkeypatch.setattr(desk_module.session_service, "any_review_grant_revoked", stuck)
    async with desk_module.asyncio.timeout(5):
        assert await _desk(latest).read() is None
        assert await desk_module.words_taken_back({}, "chat")


async def test_words_of_an_earlier_project_generation_do_not_count(latest: OwnMessage) -> None:
    assert await _desk(replace(latest, scope_token="token-0")).read() is None
