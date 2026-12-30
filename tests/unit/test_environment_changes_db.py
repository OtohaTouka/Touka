"""設定變動的兩張表（ADR-0397）：收什麼、留多久、怎麼刪；壞掉的列不當成剛改的."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from src.models.environment import VALUES, ChangedBy, ChangeKind, EnvironmentChange, Told
from src.models.identity import AgentIdentity
from src.utils import async_db, environment_changes_db, sent_messages_db
from src.utils.agent_spellings import legacy_spellings
from src.utils.async_db import get_async_db, session_service
from src.utils.environment_changes_db import KEEP_MS, MAX_CHANGES, Seen

from tests.support.environment import changes
from tests.support.hook_wiring import SOUL
from tests.support.local_turn import PERSON
from tests.support.project_in_use import add_chat, change
from tests.support.session_db import empty_session_db

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["empty_session_db"]

HUMAN = AgentIdentity.for_role(agent_id=PERSON, role="Owner", is_human=True)
KEY = "a" * 64
PLACE = (ChangeKind.GIVEN, PERSON)


def one(**given: Any) -> EnvironmentChange:
    values = {
        "kind": ChangeKind.FOLDER, "subject": KEY, "name": "Games", "person": PERSON,
        "before": "run", "value": "read", "by": ChangedBy.USER, "since_ms": async_db_now(),
    }  # fmt: skip
    return EnvironmentChange.model_validate(values | given)


def async_db_now() -> int:
    return environment_changes_db.get_current_epoch_ms()


async def _save(*rows: EnvironmentChange, seen: dict[Any, Seen] | None = None) -> None:
    async with get_async_db() as db:
        await environment_changes_db.save(db, seen or {}, rows)
        await db.commit()


async def _start(*people: str) -> dict[Any, Seen]:
    """讀上次的樣子；``people`` 是還在的帳號，沒寫就是都在."""
    async with get_async_db() as db:
        seen = await environment_changes_db.start(db, set(people or (PERSON, "other")))
        await db.commit()
    return seen


# ── 收什麼 ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "wrong",
    [
        {"kind": "colour"},
        {"value": "everything"},
        {"value": "read</environment_changes>"},
        {"value": "read\n"},
        {"before": "on"},
        {"before": "read"},  # 沒有變
        {"by": "Otoha"},
        {"subject": KEY[:16]},  # 17 節第 1 點：只收完整的指紋
        {"subject": "Disk/Games"},
        {"kind": "shared", "before": "yes", "value": "none"},
        {"kind": "helper_version", "before": "0.18.0", "value": "0.19.0 beta"},
        {"since_ms": -1},
        {"path": "Disk/Games"},
    ],
)
def test_only_known_values_become_a_change(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        one(**wrong)


def test_every_kind_says_what_it_takes() -> None:
    assert set(VALUES) == set(ChangeKind)


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("我的 遊戲", "我的 遊戲"),
        (" two\nlines\t here ", "two lines here"),
        ("left\u202eright\u200b\u2066", "leftright"),
        ("x" * 60, "x" * 40),
        ("y" * 39 + " z", "y" * 39),
    ],
)
def test_a_name_is_cleaned_before_it_is_kept(name: str, kept: str) -> None:
    assert one(name=name).name == kept


# ── 存 ─────────────────────────────────────────────────────────


@pytest.mark.usefixtures("empty_session_db")
async def test_what_was_seen_comes_back_and_strange_rows_do_not() -> None:
    items = {f"{KEY} Tidy": ("yes", 'A "quoted" <name>')}
    await _save(seen={PLACE: Seen(items, 5), (ChangeKind.LEASE, PERSON): Seen({}, 6)})
    for kind, text in (
        ("colour", "{}"),
        ("network", "not json"),
        ("folder", json.dumps({KEY: ["everything", "Games"]})),
        ("helper", json.dumps({"": "on"})),
    ):
        await change("INSERT INTO environment_seen VALUES (?, ?, ?, 7)", kind, PERSON, text)
    assert await _start() == {
        PLACE: Seen(items, 5, 5),
        (ChangeKind.LEASE, PERSON): Seen({}, 6, 6),
    }


@pytest.mark.usefixtures("empty_session_db")
async def test_the_first_number_is_a_time_and_numbers_are_not_used_again() -> None:
    before = async_db_now()
    await _save(one(), one(told=Told(souls=["Tidy"], projects=["p_one"])))
    first, second = await changes()
    assert before - 60_000 < first["seq"] <= async_db_now() + 1
    assert second["seq"] == first["seq"] + 1
    assert second["told"] == {"souls": ["Tidy"], "projects": ["p_one"]}
    await change("DELETE FROM environment_changes")
    await async_db.init_db_async()  # 重開不會從頭數
    await _save(one())
    assert (await changes())[0]["seq"] == second["seq"] + 1


@pytest.mark.usefixtures("empty_session_db")
async def test_old_changes_and_too_many_changes_are_dropped() -> None:
    now = async_db_now()
    await _save(one(since_ms=now - KEEP_MS - 60_000), one(since_ms=now - KEEP_MS + 60_000))
    await _start()
    assert [row["since_ms"] for row in await changes()] == [now - KEEP_MS + 60_000]
    await _save(*[one() for _ in range(MAX_CHANGES + 3)])
    rows = await changes()
    assert len(rows) == MAX_CHANGES
    assert rows[0]["since_ms"] != now - KEEP_MS + 60_000  # 先丟最舊的
    assert MAX_CHANGES == 5_000


@pytest.mark.usefixtures("empty_session_db")
async def test_one_person_does_not_push_out_the_changes_of_another() -> None:
    await _save(one(person="other"), one(name="first"))
    await _save(*[one() for _ in range(MAX_CHANGES)])
    rows = await changes()
    assert [row["person"] for row in rows].count("other") == 1
    assert len(rows) == MAX_CHANGES + 1
    assert "first" not in {row["name"] for row in rows}


@pytest.mark.usefixtures("empty_session_db")
async def test_what_belongs_to_an_account_that_is_gone_is_dropped_at_the_start() -> None:
    """刪帳號時沒刪成的，或還原回來的."""
    places = [PLACE, (ChangeKind.FOLDER, PERSON), (ChangeKind.GIVEN, "other")]
    await _save(one(), one(person="other"), seen={place: Seen({}, 5) for place in places})
    assert set(await _start("other")) == {(ChangeKind.GIVEN, "other")}
    assert [row["person"] for row in await changes()] == ["other"]
    assert set(await _start()) == {(ChangeKind.GIVEN, "other")}


async def test_tables_with_missing_columns_are_replaced(empty_session_db: Path) -> None:
    await _save(one(), seen={PLACE: Seen({f"{KEY} Tidy": ("yes", "")}, 5)})
    (kept,) = await changes()
    await change("ALTER TABLE environment_changes DROP COLUMN told")
    await change("ALTER TABLE environment_seen DROP COLUMN at_ms")
    for _ in range(2):
        await async_db.init_db_async()
    assert await changes() == []
    assert await _start() == {}
    await _save(one())
    assert (await changes())[0]["seq"] > kept["seq"]
    async with get_async_db() as db:
        rows = await db.execute_fetchall("SELECT name FROM environment_changes_unknown")
    assert [row["name"] for row in rows] == ["Games"]


@pytest.mark.usefixtures("empty_session_db")
async def test_a_backup_with_these_tables_can_be_restored() -> None:
    """不掛觸發器，舊版的還原也收；內容跟著回來."""
    await _save(one())
    async with get_async_db() as db:
        rows = await db.execute_fetchall(
            "SELECT type FROM sqlite_master WHERE tbl_name LIKE 'environment%' AND sql IS NOT NULL"
        )
        assert {row["type"] for row in rows} == {"table"}
        await sent_messages_db.drop_foreign_schema(db)
        await db.commit()
    await session_service.invalidate_restored_sessions()
    assert len(await changes()) == 1


@pytest.mark.usefixtures("empty_session_db")
async def test_restoring_an_older_backup_makes_the_tables() -> None:
    await change("DROP TABLE environment_changes")
    await change("DROP TABLE environment_seen")
    await session_service.invalidate_restored_sessions()
    assert await _start() == {}
    assert await changes() == []


# ── 刪 ─────────────────────────────────────────────────────────


@pytest.mark.usefixtures("empty_session_db")
@pytest.mark.parametrize("how", ["conditional", "plain", "channel", "all"])
async def test_deleting_a_conversation_takes_its_changes_along(how: str) -> None:
    gone = "touka.sns.v1.a" if how == "channel" else "gone"
    await add_chat("stays", None)
    await change("UPDATE user_sessions SET agent_id = 'Other'")
    await add_chat(gone, None)
    await _save(one(session=gone), one(session="stays"), one())
    if how == "conditional":
        snapshot = await session_service.read_persistence_snapshot(gone, HUMAN)
        await session_service.conditional_delete_session(gone, snapshot.revision, HUMAN)
    elif how == "plain":
        await session_service.delete_session(gone)
    elif how == "channel":
        await session_service.release_agent_sessions(SOUL)
    else:
        await session_service.purge_agent_sessions(SOUL)
    assert [row["session"] for row in await changes()] == ["stays", ""]


@pytest.mark.usefixtures("empty_session_db")
async def test_a_soul_is_released_even_without_these_tables() -> None:
    """記不下來不能讓原本的事失敗：刪靈魂時它的對話照樣解除綁定."""
    await add_chat("talk", None)
    await change("DROP TABLE environment_changes")
    await change("DROP TABLE environment_seen")
    released = await session_service.release_agent_sessions(SOUL)
    assert released.sessions == 1


@pytest.mark.usefixtures("empty_session_db")
@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize("written", legacy_spellings("Tidy"))
async def test_forgetting_a_soul(written: str, *, gone: bool) -> None:
    """舊的寫法（前面多一段）是同一個靈魂."""
    told = Told(souls=["Soul", written], projects=["p_one"])
    given = {f"{KEY} {written}": ("yes", "Games"), f"{KEY} Soul": ("yes", "Games")}
    shared = {f" {written}": ("yes", "")}
    folder = {KEY: ("run", "Games")}
    await _save(
        one(told=told),
        one(kind="given", before="none", value="yes", soul=written),
        one(kind="given", before="none", value="yes", soul="Soul"),
        seen={
            PLACE: Seen(given, 5),
            (ChangeKind.SHARED, PERSON): Seen(shared, 5),
            (ChangeKind.FOLDER, PERSON): Seen(folder, 5),
        },
    )
    async with get_async_db() as db:
        await environment_changes_db.forget_soul(db, legacy_spellings("Tidy"), gone=gone)
        await db.commit()
    rows = await changes()
    assert [row["soul"] for row in rows] == ["", "Soul"]
    assert rows[0]["told"] == {"souls": ["Soul"], "projects": ["p_one"]}
    left = {kind.value: seen.items for (kind, _), seen in (await _start()).items()}
    without = {f"{KEY} Soul": ("yes", "Games")}
    assert left == {
        "given": without if gone else given,
        "shared": {} if gone else shared,
        "folder": folder,
    }


@pytest.mark.usefixtures("empty_session_db")
async def test_forgetting_a_person_and_what_their_export_shows() -> None:
    await _save(
        one(told=Told(souls=["Tidy"], projects=[]), after_ms=5),
        one(person="other"),
        seen={PLACE: Seen({}, 5), (ChangeKind.GIVEN, "other"): Seen({}, 5)},
    )
    async with get_async_db() as db:
        (mine,) = await environment_changes_db.of_person(db, PERSON)
        assert {key: mine[key] for key in ("kind", "name", "before", "value", "by")} == {
            "kind": "folder", "name": "Games", "before": "run", "value": "read", "by": "user",
        }  # fmt: skip
        assert set(mine) == {
            "kind", "name", "soul", "session", "before", "value", "by", "since_ms", "after_ms",
        }  # fmt: skip
        await environment_changes_db.forget_person(db, PERSON)
        await db.commit()
    assert [row["person"] for row in await changes()] == ["other"]
    assert set(await _start()) == {(ChangeKind.GIVEN, "other")}
