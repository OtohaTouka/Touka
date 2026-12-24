"""電腦上的哪個資料夾給哪些靈魂用：名單檔（ADR-0377）.

沒有紀錄、讀不懂、換了別人配對，都是誰都不能用。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services import local_folder_souls as souls_module
from src.services.local_folder_souls import LocalFolderSoulsStore, folder_key
from src.utils import hard_floor, readonly_command

if TYPE_CHECKING:
    from pathlib import Path

PERSON = "owner-1"
GAMES = folder_key(r"D:\Games")
NOTES = folder_key(r"D:\Notes")


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "local_bridge" / "folder_souls.json"


@pytest.fixture
def store(path: Path) -> LocalFolderSoulsStore:
    return LocalFolderSoulsStore(path=path)


async def test_nobody_can_use_a_folder_nobody_was_picked_for(store: LocalFolderSoulsStore) -> None:
    assert not store.allows(PERSON, "Mio", GAMES)
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    assert store.allows(PERSON, "Mio", GAMES)
    assert not store.allows(PERSON, "Ren", GAMES)
    assert not store.allows(PERSON, "Mio", NOTES)
    assert not store.allows("someone-else", "Mio", GAMES)
    assert not store.allows(PERSON, "Mio")  # 沒說是哪個資料夾也不行


def test_the_same_folder_in_another_letter_case_is_the_same_folder() -> None:
    # 和小幫手同一套：``exec_records`` 的 casefold 後雜湊
    assert folder_key(r"d:\GAMES") == GAMES
    assert folder_key(r"D:\Games2") != GAMES


async def test_the_file_keeps_no_full_path(store: LocalFolderSoulsStore, path: Path) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    text = path.read_text(encoding="utf-8")
    assert "D:" not in text
    assert json.loads(text)["folders"] == [{"key": GAMES, "name": "Games", "souls": ["Mio"]}]


async def test_adding_keeps_the_others_and_updates_the_name(store: LocalFolderSoulsStore) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    await store.add(PERSON, GAMES, "My games", ["Ren", "Mio"])
    await store.add(PERSON, NOTES, "Notes", ["Ren"])
    assert [(e.name, e.souls) for e in store.entries(PERSON)] == [
        ("My games", ["Mio", "Ren"]),
        ("Notes", ["Ren"]),
    ]
    assert store.folders_of(PERSON, "Ren") == {GAMES, NOTES}
    assert store.folders_of(PERSON, "Mio") == {GAMES}


async def test_taking_away_says_who_really_lost_it(store: LocalFolderSoulsStore) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio", "Ren"])
    assert await store.remove(PERSON, GAMES, ["Mio", "Nobody"]) == ["Mio"]
    assert not store.allows(PERSON, "Mio", GAMES)
    assert store.allows(PERSON, "Ren", GAMES)
    # 最後一個也拿掉：整筆不留
    assert await store.remove(PERSON, GAMES, ["Ren"]) == ["Ren"]
    assert store.entries(PERSON) == []


async def test_forgetting_a_folder_removes_the_whole_entry(store: LocalFolderSoulsStore) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    await store.add(PERSON, NOTES, "Notes", ["Mio"])
    assert await store.remove(PERSON, GAMES, None) == ["Mio"]
    assert store.folders_of(PERSON, "Mio") == {NOTES}


async def test_a_soul_is_forgotten_everywhere(store: LocalFolderSoulsStore) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio", "Ren"])
    await store.add(PERSON, NOTES, "Notes", ["Mio"])
    await store.forget_souls(["Mio"])
    assert store.folders_of(PERSON, "Mio") == frozenset()
    assert [e.name for e in store.entries(PERSON)] == ["Games"]


async def test_another_person_starts_with_an_empty_list(store: LocalFolderSoulsStore) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    assert store.entries("owner-2") == []
    await store.add("owner-2", NOTES, "Notes", ["Ren"])
    assert store.entries(PERSON) == []
    assert not store.allows("owner-2", "Mio", GAMES)


async def test_pairing_again_keeps_the_list_only_for_the_same_person(
    store: LocalFolderSoulsStore,
) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    await store.keep_only(PERSON)
    assert store.allows(PERSON, "Mio", GAMES)
    await store.keep_only("owner-2")
    # 換過人就清掉：之後換回來也不會自己復活
    assert not store.allows(PERSON, "Mio", GAMES)


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "{",
        "[]",
        json.dumps({"human_id": PERSON}),
        json.dumps({"human_id": PERSON, "folders": [{"key": "x", "name": "G", "souls": ["Mio"]}]}),
        json.dumps(
            {"human_id": PERSON, "folders": [{"key": GAMES, "name": "G", "souls": ["Mio"]}], "a": 1}
        ),
        json.dumps(
            {"human_id": PERSON, "folders": [{"key": GAMES, "name": "G", "souls": "Mio"}]}
        ),
        json.dumps(
            {"human_id": PERSON, "folders": [{"key": GAMES, "name": "G", "souls": ["Mio"]}] * 2}
        ),
    ],
)
async def test_a_file_that_makes_no_sense_lets_nobody_in(
    store: LocalFolderSoulsStore, path: Path, broken: str
) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(broken, encoding="utf-8")
    assert not store.allows(PERSON, "Mio", GAMES)
    assert store.entries(PERSON) == []
    assert store.unreadable
    # 清靈魂不蓋掉它：等人重新挑了才換新的
    await store.forget_souls(["Mio"])
    assert path.read_text(encoding="utf-8") == broken
    await store.add(PERSON, NOTES, "Notes", ["Ren"])
    assert not store.unreadable
    assert store.allows(PERSON, "Ren", NOTES)
    assert not store.allows(PERSON, "Mio", GAMES)


async def test_a_disk_error_is_not_an_empty_list(
    store: LocalFolderSoulsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio", "Ren"])

    def fails(*_args: object) -> str:
        raise PermissionError

    with monkeypatch.context() as patched:
        patched.setattr(souls_module.resource_manager, "read_file_text", fails)
        assert not store.allows(PERSON, "Mio", GAMES)
        # 讀不到就不能當成空的寫回去：會把別的靈魂一起弄丟
        for change in (
            store.add(PERSON, NOTES, "Notes", ["Ren"]),
            store.remove(PERSON, GAMES, ["Mio"]),
            store.forget_souls(["Mio"]),
        ):
            with pytest.raises(ToukaException) as caught:
                await change
            assert caught.value.code == ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED
    assert store.allows(PERSON, "Ren", GAMES)


async def test_a_failed_write_is_reported_and_changes_nothing(
    store: LocalFolderSoulsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store.add(PERSON, GAMES, "Games", ["Mio"])

    def fails(*_args: object) -> None:
        raise OSError

    with monkeypatch.context() as patched:
        patched.setattr(souls_module.resource_manager, "write_json", fails)
        with pytest.raises(ToukaException):
            await store.remove(PERSON, GAMES, ["Mio"])
    assert store.allows(PERSON, "Mio", GAMES)


async def test_too_many_folders_is_refused_instead_of_dropping_one(
    store: LocalFolderSoulsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(souls_module, "MAX_REMEMBERED_FOLDERS", 1)
    await store.add(PERSON, GAMES, "Games", ["Mio"])
    with pytest.raises(ToukaException) as caught:
        await store.add(PERSON, NOTES, "Notes", ["Mio"])
    assert caught.value.code == ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED
    assert store.folders_of(PERSON, "Mio") == {GAMES}


async def test_too_many_souls_for_one_folder_is_refused(
    store: LocalFolderSoulsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(souls_module, "MAX_SOULS_PER_FOLDER", 2)
    await store.add(PERSON, GAMES, "Games", ["Mio", "Ren"])
    with pytest.raises(ToukaException) as caught:
        await store.add(PERSON, GAMES, "Games", ["Yuki"])
    assert caught.value.code == ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED
    assert not store.allows(PERSON, "Yuki", GAMES)


async def test_both_spellings_of_a_soul_are_forgotten(store: LocalFolderSoulsStore) -> None:
    soul = AgentIdentity(agent_id="Mio")
    await store.add(PERSON, GAMES, "Games", [soul.agent_id])
    await store.forget_soul(soul)
    assert store.entries(PERSON) == []


def test_agents_cannot_touch_the_file() -> None:
    assert ("local_bridge", "folder_souls.json") in hard_floor.SECRET_TAILS
    assert readonly_command._TAIL_COPY_RE.search("folder_souls.json.bak")
