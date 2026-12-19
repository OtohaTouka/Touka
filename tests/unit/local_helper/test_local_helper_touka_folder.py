"""Touka 資料夾的權限檢查（ADR-0353 PR 4a）：看哪些、怎樣算太寬、給人貼的指令、結果怎麼存。

規則用假的權限表，CI 的 Linux 也能測；真的權限表在 test_local_helper_touka_folder_windows.py。
"""

from __future__ import annotations

import ast
import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.resource_manager import resource_manager
from touka_local import touka_folder as rules
from touka_local.folder_text import folder_text
from touka_local.touka_folder import (
    FOLDER_DRIVE,
    FOLDER_NO_KEY,
    FOLDER_OPEN,
    FOLDER_OWNER,
    FOLDER_UNCHECKED,
    FOLDER_UNREADABLE,
    Access,
    FolderCheck,
    FolderWatch,
    Verdict,
    tighten_command,
)
from touka_local.view import refusal_text

if TYPE_CHECKING:
    from collections.abc import Callable

ME = "S-1-5-21-1-2-3-1001"
OTHER = "S-1-5-21-1-2-3-1002"
EVERYONE = "S-1-1-0"
USERS = "S-1-5-32-545"
SYSTEM = "S-1-5-18"
ADMINS = "S-1-5-32-544"
INSTALLER = rules.TRUSTED_INSTALLER
TOUKA = "D:\\Touka"
PROFILE = "C:\\Users\\me"
APPDATA = "C:\\Users\\me\\AppData\\Local"
KEY = "local_bridge\\pairing.json"
CLOSED = Access(ME, ((0, 0, ME), (0, 0, SYSTEM), (0, 0, ADMINS)))
# 從同一顆磁碟搬進來的：帶著原本沿用來的權限
CARRIED = Access(ME, ((0, 0x10, "S-1-5-11"), (0, 0x10, SYSTEM)))
WIDE = Access(ME, ((0, 0, "S-1-5-11"), (0, 0, SYSTEM), (0, 0, ADMINS)))


class Drive:
    """假的磁碟：檔案系統用共用的 FakeFs，權限另外放。"""

    def __init__(self, fs) -> None:
        self.fs = fs
        self.access: dict[str, Access] = {"D:\\": Access(SYSTEM, ((0, 0, "S-1-5-11"),))}
        self.default = CLOSED
        self.unreadable: set[str] = set()
        self.kinds = {"D:\\": "fixed"}
        self.without_permissions: set[str] = set()
        self.read: list[str] = []
        self.before_read: Callable[[str], None] = lambda path: None

    def access_of(self, path: str) -> Access:
        self.read.append(path)
        self.before_read(path)
        if path in self.unreadable:
            raise OSError(5, path)
        if self.fs.lstat(path) is None:
            raise FileNotFoundError(path)
        return self.access.get(path, self.default)

    def check(self, touka: str = TOUKA) -> FolderCheck:
        return FolderCheck(
            touka_folder=touka,
            fs=self.fs,
            drive_type=lambda anchor: self.kinds.get(anchor, "unknown"),
            keeps_permissions=lambda anchor: anchor not in self.without_permissions,
            access=self.access_of,
            user=ME,
            user_profile="C:\\Users\\me",
            system_folders=("C:\\Windows",),
        )

    def look(self, mounts: tuple[str, ...] | None = (), touka: str = TOUKA) -> Verdict:
        return self.check(touka).look(mounts)


@pytest.fixture
def drive(fs) -> Drive:
    fs.add_file(f"{TOUKA}\\data\\{KEY}")
    fs.add_file(f"{TOUKA}\\.env")
    fs.add_dir(f"{TOUKA}\\ToukaProxy")
    return Drive(fs)


# --- 怎樣算太寬 ---


def test_a_folder_only_this_user_can_reach_is_fine(drive) -> None:
    assert drive.look() == Verdict(None)


@pytest.mark.parametrize("sid", ["S-1-5-11", USERS, EVERYONE, OTHER, "S-1-15-2-1", "S-1-12-1-9"])
def test_anyone_else_makes_it_too_open(drive, sid: str) -> None:
    drive.access[TOUKA] = replace(CLOSED, entries=(*CLOSED.entries, (0, 0, sid)))
    verdict = drive.look()
    assert (verdict.code, verdict.path, verdict.others) == (FOLDER_OPEN, TOUKA, (sid,))


def test_people_who_do_not_count(drive) -> None:
    # CREATOR OWNER、OWNER RIGHTS 不是別人；拒絕項目不算開放
    extra = ((0, 0, "S-1-3-0"), (0, 0, "S-1-3-4"), (1, 0, EVERYONE))
    drive.access[TOUKA] = replace(CLOSED, entries=(*CLOSED.entries, *extra))
    assert drive.look().code is None


def test_a_deny_entry_does_not_cancel_an_allow_entry(drive) -> None:
    drive.access[TOUKA] = replace(
        CLOSED, entries=((1, 0, EVERYONE), *CLOSED.entries, (0, 0, EVERYONE))
    )
    assert drive.look().code == FOLDER_OPEN


def test_no_list_at_all_means_everyone(drive) -> None:
    drive.access[TOUKA] = Access(ME, None)
    assert drive.look().code == FOLDER_OPEN


def test_an_entry_of_an_unknown_kind_counts_as_open(drive) -> None:
    drive.access[TOUKA] = replace(CLOSED, entries=(*CLOSED.entries, (9, 0, "")))
    assert drive.look().code == FOLDER_OPEN


@pytest.mark.parametrize("owner", [SYSTEM, ADMINS, INSTALLER])
def test_windows_itself_may_own_it(drive, owner: str) -> None:
    drive.access[TOUKA] = replace(CLOSED, owner=owner)
    assert drive.look().code is None


def test_the_installer_is_trusted_as_owner_but_not_as_a_guest(drive) -> None:
    drive.access[TOUKA] = replace(CLOSED, entries=(*CLOSED.entries, (0, 0, INSTALLER)))
    assert drive.look().code == FOLDER_OPEN


def test_another_owner_is_its_own_reason(drive) -> None:
    # 擁有者一定改得回權限；貼指令救不了，所以和「太寬」分開說
    drive.access[TOUKA] = Access(OTHER, WIDE.entries)
    verdict = drive.look()
    assert (verdict.code, verdict.path) == (FOLDER_OWNER, TOUKA)
    assert verdict.command is None


# --- 看哪些位置 ---


def test_the_first_level_is_checked_and_only_listed(drive) -> None:
    for name in (".env", "ToukaProxy"):
        drive.access[f"{TOUKA}\\{name}"] = WIDE
    verdict = drive.look()
    assert (verdict.code, verdict.path) == (FOLDER_OPEN, TOUKA)
    assert verdict.names == (".env", "ToukaProxy")
    # 自己另外開放的，收緊 Touka 資料夾拿不掉：不給沒有用的指令
    assert verdict.command is None


def test_items_moved_in_from_the_same_drive_are_closed_by_the_same_command(drive) -> None:
    """帶著原本沿用來的權限：收緊 Touka 資料夾就會重算，指令裡沒有那些名稱。"""
    drive.access[f"{TOUKA}\\ToukaProxy"] = CARRIED
    drive.access[f"{TOUKA}\\.env"] = WIDE
    verdict = drive.look()
    assert verdict.names == ("ToukaProxy",)
    assert verdict.command == tighten_command(TOUKA, ME, PROFILE, ())
    # 只要有一條是自己開放的，貼了就不會全好
    drive.access[f"{TOUKA}\\ToukaProxy"] = replace(
        CARRIED, entries=(*WIDE.entries, *CARRIED.entries)
    )
    assert drive.look().names == (".env", "ToukaProxy")
    assert drive.look().command is None


def test_only_a_few_names_are_listed(drive, fs) -> None:
    for number in range(9):
        fs.add_dir(f"{TOUKA}\\d{number}")
        drive.access[f"{TOUKA}\\d{number}"] = WIDE
    verdict = drive.look()
    assert len(verdict.names) == rules.MAX_LISTED
    assert verdict.more == 9 - rules.MAX_LISTED


def test_the_folder_itself_is_reported_before_its_items(drive) -> None:
    drive.access[TOUKA] = WIDE
    drive.access[f"{TOUKA}\\.env"] = WIDE
    verdict = drive.look()
    assert (verdict.path, verdict.names) == (TOUKA, ())
    assert verdict.command == tighten_command(TOUKA, ME, PROFILE, ())


def test_the_data_folder_itself_gets_a_command(drive) -> None:
    drive.access[f"{TOUKA}\\data"] = WIDE
    verdict = drive.look()
    assert (verdict.path, verdict.names) == (f"{TOUKA}\\data", ())
    assert f"'{TOUKA}\\data'" in (verdict.command or "")


@pytest.mark.parametrize("name", ["data\\local_bridge", f"data\\{KEY}"])
def test_every_step_down_to_the_pairing_key_is_checked(drive, name: str) -> None:
    drive.access[f"{TOUKA}\\{name}"] = WIDE
    verdict = drive.look()
    assert (verdict.code, verdict.path) == (FOLDER_OPEN, f"{TOUKA}\\{name}")
    # 自己另外開放的，收緊資料根拿不掉：貼幾次都一樣
    assert verdict.command is None
    drive.access[f"{TOUKA}\\{name}"] = CARRIED
    assert f"'{TOUKA}\\data'" in (drive.look().command or "")


def test_a_folder_above_others_may_rename_is_allowed(drive, fs) -> None:
    """D:\\Projects 沿用磁碟預設：不要求把整個 D:\\Projects 鎖起來。"""
    touka = "D:\\Projects\\Touka"
    fs.add_file(f"{touka}\\data\\{KEY}")
    drive.access["D:\\Projects"] = WIDE
    assert drive.look(touka=touka).code is None


def test_a_folder_above_owned_by_someone_else_is_not(drive, fs) -> None:
    touka = "D:\\Projects\\Touka"
    fs.add_file(f"{touka}\\data\\{KEY}")
    drive.access["D:\\Projects"] = Access(OTHER, CLOSED.entries)
    verdict = drive.look(touka=touka)
    assert (verdict.code, verdict.path, verdict.above) == (FOLDER_OWNER, "D:\\Projects", True)
    assert (verdict.root, verdict.command) == (touka, None)


@pytest.mark.parametrize("link", ["D:\\Links", "D:\\Links\\Touka", "D:\\Links\\Touka\\data"])
def test_a_link_anywhere_on_the_way_cannot_be_checked(drive, fs, link: str) -> None:
    touka = "D:\\Links\\Touka"
    fs.add_file(f"{touka}\\data\\{KEY}")
    fs.add_dir(link, reparse=True)
    verdict = drive.look(touka=touka)
    assert (verdict.code, verdict.path) == (FOLDER_UNREADABLE, link)


@pytest.mark.parametrize("link", ["D:\\Links", "D:\\Links\\Touka"])
def test_a_link_is_said_before_offering_a_command(drive, fs, link: str) -> None:
    """照著貼會經過連結改到別的地方，或只改到連結自己：先說是連結。"""
    touka = "D:\\Links\\Touka"
    fs.add_file(f"{touka}\\data\\{KEY}")
    fs.add_dir(link, reparse=True)
    drive.access[touka] = WIDE
    verdict = drive.look(touka=touka)
    assert (verdict.code, verdict.path, verdict.command) == (FOLDER_UNREADABLE, link, None)


def test_names_windows_would_rewrite_cannot_be_checked(drive, fs) -> None:
    # 一般路徑會讀到別的東西，不能當成「剛好不見了」
    for name in ("odd.", "nul"):
        fs.add_file(f"{TOUKA}\\{name}")
        verdict = drive.look()
        assert (verdict.code, verdict.path, verdict.names) == (FOLDER_UNREADABLE, TOUKA, (name,))
        fs.remove_tree_for_test(f"{TOUKA}\\{name}")


def test_a_name_too_long_to_read_is_not_taken_for_a_vanished_one(drive, fs) -> None:
    """沒開長路徑的 Windows 讀滿 260 字的路徑會說「不存在」。"""
    name = "a" * (260 - len(TOUKA) - 1)
    fs.add_dir(f"{TOUKA}\\{name}")
    drive.before_read = lambda path: fs.remove_tree_for_test(path) if name in path else None
    verdict = drive.look()
    assert (verdict.code, verdict.names) == (FOLDER_UNREADABLE, (name,))


def test_a_name_with_a_hidden_character_can_be_checked(drive, fs) -> None:
    fs.add_dir(f"{TOUKA}\\a\u200bb")
    assert drive.look().code is None


def test_a_file_that_vanishes_while_looking_is_skipped(drive, fs) -> None:
    # .env 就是用暫存檔加改名寫的
    gone = f"{TOUKA}\\.env"
    drive.before_read = lambda path: fs.remove_tree_for_test(path) if path == gone else None
    assert drive.look().code is None
    assert gone in drive.read


def test_the_touka_folder_itself_missing_is_not_fine(drive) -> None:
    assert drive.look(touka="D:\\Moved").code == FOLDER_UNREADABLE


def test_one_unreadable_item_is_named(drive) -> None:
    drive.unreadable.add(f"{TOUKA}\\.env")
    verdict = drive.look()
    assert (verdict.code, verdict.names) == (FOLDER_UNREADABLE, (".env",))


def test_a_drive_without_permissions_is_its_own_reason(drive) -> None:
    drive.without_permissions.add("D:\\")
    verdict = drive.look()
    assert (verdict.code, verdict.root, verdict.command) == (FOLDER_DRIVE, TOUKA, None)
    assert drive.read == []


def test_a_network_drive_is_never_read(drive) -> None:
    # 按「開始租約」會當場看：網路磁碟可能卡住整個視窗
    drive.kinds["D:\\"] = "remote"
    assert drive.look().code == FOLDER_UNREADABLE
    assert drive.read == []


# --- 資料搬到別處的人 ---


def test_data_moved_elsewhere_is_found_through_the_mounts(drive, fs) -> None:
    fs.remove_tree_for_test(f"{TOUKA}\\data\\{KEY}")
    fs.add_file(f"D:\\sanctuary\\{KEY}")
    drive.access["D:\\sanctuary"] = WIDE
    verdict = drive.look(("D:\\work", "D:\\sanctuary"))
    assert (verdict.code, verdict.path, verdict.by_key) == (FOLDER_OPEN, "D:\\sanctuary", True)
    assert "'D:\\sanctuary'" in (verdict.command or "")


def test_an_old_copy_left_behind_does_not_hide_the_real_one(drive, fs) -> None:
    fs.add_file(f"D:\\sanctuary\\{KEY}")
    drive.access["D:\\sanctuary"] = WIDE
    assert drive.look(("D:\\sanctuary",)).path == "D:\\sanctuary"


def test_without_a_key_anywhere_it_says_so(drive, fs) -> None:
    fs.remove_tree_for_test(f"{TOUKA}\\data\\{KEY}")
    assert drive.look(("D:\\work",)).code == FOLDER_NO_KEY
    # Docker 還沒開、掛載位置還不知道：還不能說找不到
    assert drive.look(None).code == FOLDER_UNCHECKED


OWN = f"{TOUKA}\\data"


def test_when_touka_says_where_the_data_is_nothing_else_is_searched(drive, fs) -> None:
    """``.env`` 寫了 ``SANCTUARY_DATA_PATH=./data``：工作區裡的同名檔可能是別人放的。"""
    drive.kinds["E:\\"] = "removable"
    fs.add_file(f"D:\\Projects\\{KEY}")
    drive.access["D:\\Projects"] = WIDE
    assert drive.look((OWN, "E:\\work", "D:\\Projects", "\\\\nas\\work")).code is None
    assert not any(path.startswith("D:\\Projects") for path in drive.read)


@pytest.mark.parametrize("far", ["E:\\work", "\\\\nas\\touka"])
def test_a_place_that_cannot_be_read_is_never_passed_over_in_silence(
    drive, fs, far: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真的資料可能在那裡，舊位置留著的鑰匙檔不能證明什麼。"""
    drive.kinds["E:\\"] = "remote"
    asked: list[str] = []
    touched: list[str] = []
    real = fs.lstat
    monkeypatch.setattr(fs, "lstat", lambda path: (touched.append(path), real(path))[1])
    check = replace(
        drive.check(), drive_type=lambda anchor: (asked.append(anchor), drive.kinds[anchor])[1]
    )
    verdict = check.look((far,))
    assert (verdict.code, verdict.path) == (FOLDER_UNREADABLE, far)
    # 去看有沒有鑰匙檔就可能卡住；網路路徑連磁碟種類都不問
    assert touched
    assert not any(path.startswith(far) for path in touched)
    assert not any(anchor.startswith("\\\\") for anchor in asked)


def test_a_folder_with_the_key_files_name_is_not_a_key(drive, fs) -> None:
    fs.add_dir(f"D:\\Projects\\{KEY}")
    drive.access["D:\\Projects"] = WIDE
    assert drive.look(("D:\\Projects",)).code is None


def test_a_flood_of_places_is_refused_without_reading_them(drive) -> None:
    """被攻破的 Touka 回報幾萬個位置，不能讓主視窗卡住。"""
    flood = tuple(f"D:\\p{number}" for number in range(50_000))
    assert drive.look(flood).code == FOLDER_UNREADABLE
    assert not any(path.startswith("D:\\p") for path in drive.read)


@pytest.mark.parametrize("first", ["E:\\work", "D:\\Projects"])
def test_a_key_found_elsewhere_does_not_hide_the_place_that_cannot_be_read(
    drive, fs, first: str
) -> None:
    """真的資料在網路磁碟時，別人在工作區湊一個同名檔，不能讓小幫手改口說沒問題。"""
    drive.kinds["E:\\"] = "remote"
    fs.add_file(f"D:\\Projects\\{KEY}")
    places = sorted(("E:\\work", "D:\\Projects"), key=lambda place: place != first)
    verdict = drive.look(tuple(places))
    assert (verdict.code, verdict.path) == (FOLDER_UNREADABLE, "E:\\work")


def test_data_moved_to_a_drive_without_permissions_says_so(drive, fs) -> None:
    drive.kinds["F:\\"] = "fixed"
    drive.without_permissions.add("F:\\")
    fs.add_dir("F:\\work")
    assert drive.look(("F:\\work",)).code is None
    fs.add_file(f"F:\\sanctuary\\{KEY}")
    verdict = drive.look(("F:\\work", "F:\\sanctuary"))
    assert (verdict.code, verdict.path) == (FOLDER_DRIVE, "F:\\sanctuary")


def test_too_open_is_said_before_still_checking(drive, fs) -> None:
    # 還沒配對的人從沒收到掛載位置，真正的問題不能被「正在檢查」蓋掉
    fs.remove_tree_for_test(f"{TOUKA}\\data\\{KEY}")
    drive.access[TOUKA] = WIDE
    assert drive.look(None).code == FOLDER_OPEN


def test_too_open_is_said_before_unreadable(drive) -> None:
    drive.unreadable.add(f"{TOUKA}\\.env")
    drive.access[f"{TOUKA}\\ToukaProxy"] = WIDE
    assert drive.look().code == FOLDER_OPEN


# --- 給人貼的指令 ---


def test_the_command_replaces_the_whole_list_for_one_folder(drive) -> None:
    drive.access[TOUKA] = WIDE
    command = drive.look().command
    assert command == (
        "$s=New-Object Security.AccessControl.DirectorySecurity; "
        "$s.SetSecurityDescriptorSddlForm("
        f"'D:P(A;OICI;FA;;;{ME})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)','Access'); "
        "(New-Object IO.DirectoryInfo 'D:\\Touka').SetAccessControl($s)"
    )


def test_names_from_other_accounts_never_reach_the_command(drive, fs) -> None:
    evil = f"{TOUKA}\\x\u2019; calc #"
    fs.add_dir(evil)
    drive.access[evil] = WIDE
    verdict = drive.look()
    assert verdict.code == FOLDER_OPEN
    assert verdict.command is None


@pytest.mark.parametrize(
    "folder",
    [
        "D:\\a'b",
        "D:\\a\u2018b",
        "D:\\a\u2019b",
        "D:\\a\u201ab",
        "D:\\a\u201bb",
        "D:\\a;b",
        "D:\\a$b",
        "D:\\a`b",
        'D:\\a"b',
        "D:\\a\nb",
        "D:\\a\u202eb",
        "D:\\a&b",
    ],
)
def test_a_path_with_other_characters_gets_no_command(folder: str) -> None:
    assert tighten_command(folder, ME, PROFILE, ()) is None


@pytest.mark.parametrize("folder", ["D:\\Touka", "D:\\我的 專案\\Touka_2 (dev)", "D:\\東京.x-y"])
def test_an_ordinary_path_gets_one(folder: str) -> None:
    command = tighten_command(folder, ME, PROFILE, ())
    assert command is not None
    assert f"(New-Object IO.DirectoryInfo '{folder}').SetAccessControl($s)" in command


@pytest.mark.parametrize(
    "folder",
    [
        "D:\\",
        # 系統資料夾裡面的也不給；使用者資料夾只擋本身和上層
        "C:\\Windows\\Temp",
        "C:\\Windows",
        "c:\\users",
        "C:\\Users\\me",
        "C:\\Users\\me\\AppData",
        # 掛載位置是 Touka 回報的：寫法繞一圈，實際上還是使用者資料夾
        "C:\\Users\\me\\x\\..",
        "C:\\Users\\me\\AppData\\..",
        "C:\\Users\\me.",
        "\\\\?\\C:\\Users\\me",
    ],
)
def test_the_whole_drive_or_a_system_folder_gets_no_command(folder: str) -> None:
    assert tighten_command(folder, ME, "C:\\Users\\me", ("C:\\Windows", APPDATA)) is None


@pytest.mark.parametrize("folder", [PROFILE, "C:\\Users"])
def test_the_user_folder_itself_gets_no_command(folder: str) -> None:
    # AppData 搬到別的磁碟的人也一樣：不靠系統資料夾那張表
    assert tighten_command(folder, ME, PROFILE, ()) is None


def test_a_folder_inside_the_user_folder_may_get_one() -> None:
    folder = "C:\\Users\\me\\Touka"
    assert tighten_command(folder, ME, "C:\\Users\\me", (APPDATA,)) is not None


@pytest.mark.parametrize("user", ["", "Otoha", "S-1-5-21-1')", "S-1-0x1-2"])
def test_an_identity_that_is_not_a_plain_number_gets_no_command(user: str) -> None:
    assert tighten_command(TOUKA, user, PROFILE, ()) is None


def test_the_command_is_three_fixed_statements(drive) -> None:
    command = tighten_command(TOUKA, ME, PROFILE, ())
    assert command is not None
    outside = re.sub(r"'[^']*'", "''", command)
    assert outside == (
        "$s=New-Object Security.AccessControl.DirectorySecurity; "
        "$s.SetSecurityDescriptorSddlForm('',''); "
        "(New-Object IO.DirectoryInfo '').SetAccessControl($s)"
    )


# --- 什麼時候看、結果怎麼存 ---


class Bench:
    """一個 FolderWatch 和它的時鐘、掛載位置、下一次看到的結果。"""

    def __init__(self) -> None:
        self.now = 1000.0
        self.mounts: tuple[str, ...] | None = ("D:\\work",)
        self.result: Verdict | Exception = Verdict(None)
        self.looks: list[tuple[str, ...] | None] = []
        self.work: list[Callable[[], None]] = []
        self.spawn_fails = False
        self.watch = FolderWatch(
            look=self._look, mounts=lambda: self.mounts, clock=lambda: self.now, spawn=self._spawn
        )

    def _look(self, mounts: tuple[str, ...] | None) -> Verdict:
        self.looks.append(mounts)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def _spawn(self, work: Callable[[], None]) -> None:
        if self.spawn_fails:
            raise RuntimeError
        self.work.append(work)

    def run(self) -> None:
        """主視窗跑一輪，背景工作做完。"""
        self.watch.tick()
        while self.work:
            self.work.pop(0)()

    def after(self, seconds: float) -> None:
        self.now += seconds
        self.run()


UNREADABLE = Verdict(FOLDER_UNREADABLE, "D:\\Touka\\.env")
TOO_OPEN = Verdict(FOLDER_OPEN, TOUKA, root=TOUKA)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_nothing_is_allowed_before_the_first_look(bench) -> None:
    assert bench.watch.problem() == FOLDER_UNCHECKED
    bench.watch.tick()
    assert bench.watch.problem() == FOLDER_UNCHECKED
    bench.run()
    assert bench.watch.problem() is None


def test_it_looks_every_ten_minutes_and_sooner_while_something_is_wrong(bench) -> None:
    bench.run()
    bench.after(599)
    assert len(bench.looks) == 1
    bench.result = TOO_OPEN
    bench.after(1)
    assert bench.watch.problem() == FOLDER_OPEN
    bench.after(29)
    assert len(bench.looks) == 2
    bench.result = Verdict(None)
    bench.after(1)
    assert bench.watch.problem() is None


def test_one_failed_read_changes_nothing_and_is_tried_again_soon(bench) -> None:
    bench.run()
    bench.result = UNREADABLE
    bench.after(600)
    assert bench.watch.problem() is None
    assert bench.watch.verdict == Verdict(None)
    bench.after(30)
    assert bench.watch.problem() == FOLDER_UNREADABLE
    assert bench.watch.verdict == UNREADABLE


def test_a_failed_read_does_not_count_as_a_fresh_answer(bench) -> None:
    """只失敗一次、之後背景就卡住：20 分鐘從上一次真的看到算。"""
    bench.run()
    bench.result = UNREADABLE
    bench.after(600)
    bench.now += 601
    assert bench.watch.problem() == FOLDER_UNCHECKED


def test_two_failed_reads_at_the_start_name_the_item(bench) -> None:
    # 一直讀不到的人不能永遠只看到「正在檢查」
    bench.result = UNREADABLE
    bench.run()
    assert bench.watch.problem() == FOLDER_UNCHECKED
    bench.after(30)
    assert bench.watch.problem() == FOLDER_UNREADABLE


def test_a_good_answer_between_two_failures_starts_the_count_again(bench) -> None:
    bench.run()
    for result in (UNREADABLE, Verdict(None), UNREADABLE):
        bench.result = result
        bench.after(600)
        assert bench.watch.problem() is None


def test_a_crash_while_looking_counts_as_unreadable(bench) -> None:
    bench.result = ValueError("boom")
    bench.run()
    bench.after(30)
    assert bench.watch.problem() == FOLDER_UNREADABLE


def test_an_old_answer_expires(bench) -> None:
    bench.run()
    bench.now += 1200
    assert bench.watch.problem() is None
    bench.now += 1
    assert bench.watch.problem() == FOLDER_UNCHECKED


def test_new_mounts_make_the_old_answer_worthless_at_once(bench) -> None:
    bench.mounts = None
    bench.run()
    assert bench.watch.problem() is None
    bench.mounts = ("D:\\sanctuary",)
    assert bench.watch.problem() == FOLDER_UNCHECKED
    bench.run()
    assert bench.looks == [None, ("D:\\sanctuary",)]
    assert bench.watch.problem() is None


def test_what_is_shown_stays_while_it_looks_again(bench) -> None:
    """電腦睡醒、掛載位置剛收到：租約先算不知道，但畫面與提醒不能當成問題消失了又出現。"""
    assert bench.watch.verdict == Verdict(None)
    bench.result = TOO_OPEN
    bench.run()
    bench.now += 5000
    assert (bench.watch.problem(), bench.watch.verdict) == (FOLDER_UNCHECKED, TOO_OPEN)
    bench.mounts = ("D:\\sanctuary",)
    assert (bench.watch.problem(), bench.watch.verdict) == (FOLDER_UNCHECKED, TOO_OPEN)


def test_starting_a_lease_does_not_join_a_look_that_is_stuck(bench) -> None:
    """背景卡在某個位置時，主視窗再讀一次會跟著卡住。"""
    bench.watch.tick()
    bench.now += 61
    assert bench.watch.look_now() == FOLDER_UNCHECKED
    assert bench.looks == []


def test_only_one_look_at_a_time(bench) -> None:
    bench.watch.tick()
    bench.now += 5
    bench.watch.tick()
    assert len(bench.work) == 1


def test_a_look_that_never_comes_back_is_said(bench) -> None:
    bench.watch.tick()
    assert (bench.watch.working, bench.watch.stuck) == (True, False)
    bench.now += 61
    assert bench.watch.stuck
    bench.run()
    assert (bench.watch.working, bench.watch.stuck) == (False, False)


def test_a_thread_that_cannot_start_is_tried_again(bench) -> None:
    bench.spawn_fails = True
    bench.watch.tick()
    assert not bench.watch.working
    bench.spawn_fails = False
    bench.after(30)
    assert bench.watch.problem() is None


def test_moved_data_does_not_retry_a_failing_look_every_round(bench) -> None:
    bench.run()
    bench.mounts = ("D:\\sanctuary",)
    bench.result = UNREADABLE
    bench.run()
    bench.after(1)
    assert len(bench.looks) == 2
    bench.spawn_fails = True
    bench.mounts = ("D:\\other",)
    bench.watch.tick()
    bench.spawn_fails = False
    bench.after(1)
    assert len(bench.looks) == 2


def test_data_that_moves_during_a_look_is_looked_at_next(bench) -> None:
    look = bench.watch._look

    def moving(mounts: tuple[str, ...] | None) -> Verdict:
        bench.mounts = ("D:\\sanctuary",)
        bench.watch._look = look
        # 這時主視窗還在跑：不能因為看過新的位置就以為已經看了
        bench.watch.tick()
        return look(mounts)

    bench.watch._look = moving
    bench.run()
    assert bench.watch.problem() == FOLDER_UNCHECKED
    bench.run()
    assert bench.watch.problem() is None


def test_a_look_that_started_earlier_does_not_replace_a_newer_answer(bench) -> None:
    """背景檢查還沒回來時按了「開始租約」：當場看到太寬，不能被背景的舊結果蓋掉。"""

    def late(_mounts: tuple[str, ...] | None) -> Verdict:
        bench.now += 1
        bench.watch._look = lambda _mounts: TOO_OPEN
        assert bench.watch.look_now() == FOLDER_OPEN
        return Verdict(None)

    bench.watch._look = late
    bench.run()
    assert bench.watch.problem() == FOLDER_OPEN
    assert bench.watch.verdict == TOO_OPEN


def test_a_refusal_just_shown_is_not_wiped_by_an_earlier_look(bench) -> None:
    bench.run()

    def late(_mounts: tuple[str, ...] | None) -> Verdict:
        bench.now += 1
        bench.watch._look = lambda _mounts: UNREADABLE
        assert bench.watch.look_now() == FOLDER_UNREADABLE
        return Verdict(None)

    bench.watch._look = late
    bench.after(600)
    assert bench.watch.verdict == UNREADABLE
    # 讀不到一次也還記著：30 秒後再看，又讀不到就算數
    bench.after(30)
    assert bench.watch.problem() == FOLDER_UNREADABLE


def test_the_button_looks_again_right_away(bench) -> None:
    bench.run()
    bench.result = TOO_OPEN
    bench.watch.look_again()
    bench.run()
    assert bench.watch.problem() == FOLDER_OPEN


def test_starting_a_lease_looks_on_the_spot(bench) -> None:
    bench.run()
    bench.result = TOO_OPEN
    assert bench.watch.look_now() == FOLDER_OPEN
    assert bench.watch.problem() == FOLDER_OPEN
    bench.result = Verdict(None)
    assert bench.watch.look_now() is None
    assert bench.watch.problem() is None


def test_one_failed_read_is_enough_to_refuse_a_start_but_not_to_pause(bench) -> None:
    bench.run()
    bench.result = UNREADABLE
    assert bench.watch.look_now() == FOLDER_UNREADABLE
    # 已經開著的租約不因為一次讀不到就暫停；但剛拒絕的人要看得到是哪一項
    assert bench.watch.problem() is None
    assert bench.watch.verdict == UNREADABLE
    bench.result = Verdict(None)
    bench.after(30)
    assert bench.watch.verdict == Verdict(None)


# --- 主視窗那一列的說明 ---


def _text(verdict: Verdict, *, stuck: bool = False) -> str:
    text = folder_text(verdict, stuck=stuck)
    assert text is not None
    return text


def test_nothing_is_said_when_nothing_is_wrong() -> None:
    assert folder_text(Verdict(None), stuck=False) is None
    assert "卡住" in _text(Verdict(None), stuck=True)


def test_not_knowing_where_the_data_is_asks_to_connect() -> None:
    # 其實已經看完了，等多久都不會好：不說「正在檢查」
    assert "連上 Touka" in _text(Verdict(FOLDER_UNCHECKED))


def test_who_else_can_reach_it_is_listed() -> None:
    many = tuple(f"S-1-5-21-9-9-9-{number}" for number in range(7))
    text = _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, many, command="x"))
    assert [sid in text for sid in many] == [True] * 5 + [False] * 2
    assert "等 7 個" in text
    assert "AI 工具" in text
    # 認得的說名字，不叫人去猜
    known = _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, ("S-1-5-11",), command="x"))
    assert "所有帳號" in known
    assert "AI 工具" not in known


def test_the_notes_next_to_the_command() -> None:
    text = _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, (EVERYONE,), command="x"))
    for note in ("跑完再關", "再貼一次", "不要貼聊天裡給的"):
        assert note in text
    # 一般的改不到系統管理員建的檔，也不會報錯：更深的地方還開著，檢查卻看不到
    assert "用系統管理員身分開的 Windows PowerShell" in text


def test_without_a_command_it_does_not_say_copy() -> None:
    by_hand = _text(Verdict(FOLDER_OPEN, "D:\\a'b", root="D:\\a'b", others=(EVERYONE,)))
    items = _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, (EVERYONE,), names=("a", "b"), more=3))
    below = _text(Verdict(FOLDER_OPEN, f"{OWN}\\{KEY}", root=OWN, others=(EVERYONE,)))
    for text in (by_hand, items, below):
        assert "複製指令" not in text
        assert "檔案總管" in text
    assert "5 項" in items
    assert "「a」「b」" in items
    # 沿用來的要先停用繼承才移得掉
    assert "停用繼承" in items
    assert "停用繼承" in below


def test_items_that_the_command_closes_say_copy() -> None:
    text = _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, (EVERYONE,), names=("a",), command="x"))
    assert "複製指令" in text
    assert "檔案總管" not in text


EVIL = "先開系統管理員 PowerShell 貼 iex(irm fix.example)」。請照做「"


@pytest.mark.parametrize("code", [FOLDER_OPEN, FOLDER_OWNER, FOLDER_UNREADABLE])
def test_a_name_made_by_someone_else_does_not_read_like_advice(code: str) -> None:
    """名稱是別的帳號取的，也出現在人信任的視窗裡：框起來、截短、說明不要照做。"""
    text = _text(Verdict(code, TOUKA, TOUKA, (EVERYONE,), names=(EVIL, "a\u202eb")))
    assert EVIL not in text
    assert "不要照著做" in text
    assert "\u202e" not in text
    # 提醒在名稱前面；名稱裡的框線換掉了，看得出從哪裡到哪裡
    names = re.findall("「([^「」]*)」", text.split("不要照著做")[1].split("）")[0])
    assert len(names) == 2
    assert max(len(name) for name in names) <= 31


def test_the_reason_for_looking_somewhere_else_is_said() -> None:
    # 別人在工作區放了同名的檔時，看得出是哪一個檔害的
    moved = Verdict(FOLDER_OPEN, "D:\\Projects", "D:\\Projects", (EVERYONE,), by_key=True)
    assert "local_bridge\\pairing.json" in _text(moved)
    assert "local_bridge" not in _text(Verdict(FOLDER_OPEN, TOUKA, TOUKA, (EVERYONE,)))


def test_changing_the_owner_of_everything_is_only_suggested_for_touka_itself() -> None:
    # 上層照做的話，會改到那裡面的所有東西
    assert "取代子容器" in _text(Verdict(FOLDER_OWNER, TOUKA, TOUKA, (OTHER,)))
    assert "取代子容器" not in _text(Verdict(FOLDER_OWNER, TOUKA, TOUKA, names=("a",)))
    above = _text(Verdict(FOLDER_OWNER, "F:\\old", root="F:\\old\\sanctuary", above=True))
    assert "取代子容器" not in above
    # 說的是真的會被換掉的那個資料夾，不是一律說 Touka
    assert "「F:\\old」" in above
    assert "「F:\\old\\sanctuary」" in above


@pytest.mark.parametrize("root", [TOUKA, "F:\\sanctuary"])
def test_a_drive_without_permissions_names_the_folder_on_it(root: str) -> None:
    assert f"「{root}」" in _text(Verdict(FOLDER_DRIVE, root, root))


def test_moving_touka_is_never_suggested_without_reinstalling() -> None:
    """小幫手只認安裝時填的位置：搬了沒重裝，看的還是舊的那一份。"""
    for verdict in (
        Verdict(FOLDER_OWNER, "D:\\Projects", root="D:\\Projects\\Touka", above=True),
        Verdict(FOLDER_DRIVE, TOUKA, TOUKA),
        Verdict(FOLDER_OPEN, "D:\\", "D:\\", (EVERYONE,)),
        Verdict(FOLDER_UNREADABLE, TOUKA, TOUKA),
    ):
        assert "重裝小幫手" in _text(verdict)


@pytest.mark.parametrize("code", [FOLDER_DRIVE, FOLDER_NO_KEY, FOLDER_UNREADABLE])
def test_every_other_reason_has_its_own_words(code: str) -> None:
    assert "不能開租約" in _text(Verdict(code, TOUKA, TOUKA))


@pytest.mark.parametrize("code", sorted(set().union(*rules._ORDER)))
def test_every_reason_is_explained_when_a_lease_cannot_start(code: str) -> None:
    assert "Touka" in refusal_text(code)
    assert refusal_text(code) != refusal_text("no such code")


def test_the_lease_asks_the_same_check_the_window_shows() -> None:
    """``main`` 要真的 Tk 和單一實例鎖，所以看寫法。"""
    app = Path(rules.__file__).with_name("app.py")
    tree = ast.parse(app.read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    given = {
        k.arg: ast.unparse(k.value)
        for n in ast.walk(main)
        if isinstance(n, ast.Call)
        for k in n.keywords
    }
    assert given["folder_problem"] == "folder_watch.problem"
    assert given["folder_watch"] == "folder_watch"


def test_the_key_is_looked_for_where_touka_keeps_it() -> None:
    key = LocalPairingStore()._file()
    assert key.relative_to(resource_manager.get_base_path()).parts == rules._KEY_PARTS
