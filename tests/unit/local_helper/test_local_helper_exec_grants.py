"""可以跑程式的資料夾在名單上的規則（ADR-0353 PR 3b）.

只能在小幫手的視窗開放；Touka 只能收回、檔案工具只能看；收回就整筆拿掉，並記成
「曾經可以跑程式」，之後同一個位置要再開放都要先走訪。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import exec_records as records_module
from touka_local.cage_folder import new_cage_name
from touka_local.cages import CLOSING, SPENT, Cage
from touka_local.errors import Refused
from touka_local.exec_records import (
    BASELINE_FOLDER,
    MAX_REVOKED_RECORDS,
    REVOKED_FILE,
    ExecRecords,
    RecordsUnreadable,
)
from touka_local.executable_scan import ScanResult, accepted
from touka_local.grants import (
    ROOM_FOR_FILES,
    SCAN_VALID_SECONDS,
    Environment,
    Grant,
    GrantBook,
)
from touka_local.paths import MAX_PATH_CHARS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

USER = "C:\\Users\\Me"
TOUKA = "D:\\Touka"
COMFY = "D:\\AI\\ComfyUI"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class Locations:
    """可以跑程式的位置規則（真的規則在 exec_locations.py，這裡只看有沒有被叫到）."""

    def __init__(self) -> None:
        self.refused: set[str] = set()
        self.checked: list[str] = []
        self.also: list[tuple[str, ...]] = []

    def __call__(self, path: str, also: Sequence[str] = ()) -> None:
        self.checked.append(path)
        self.also.append(tuple(also))
        if path.casefold() in {p.casefold() for p in self.refused}:
            raise Refused("exec_location")


@pytest.fixture
def env() -> Environment:
    return Environment(
        user_profile=USER,
        windows_dir="C:\\Windows",
        program_files=("C:\\Program Files",),
        program_data="C:\\ProgramData",
        app_data=f"{USER}\\AppData\\Roaming",
        local_app_data=f"{USER}\\AppData\\Local",
        helper_dir=f"{USER}\\AppData\\Local\\ToukaLocal",
        code_paths=("E:\\Python",),
        touka_folder=TOUKA,
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def locations() -> Locations:
    return Locations()


@pytest.fixture
def records(tmp_path: Path) -> ExecRecords:
    return ExecRecords(tmp_path / "exec")


@pytest.fixture
def book(fs, env, tmp_path, clock, locations, records) -> GrantBook:
    made = GrantBook(
        tmp_path / "grants.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=records,
        cage_ready=lambda _cage: True,
    )
    made.set_mount_roots([])
    return made


def _scan(path: str = COMFY, *, at: float = 1_000.0) -> ScanResult:
    return ScanResult(
        path=path,
        finished_at=at,
        entries_seen=3,
        auto_run=(),
        secrets=(),
        special_acl=(),
        odd_names=(),
    )


def _make(book: GrantBook, scan: ScanResult) -> Grant:
    """開放在名單這一半做的事；籠子與權限那一半在 test_local_helper_cage.py。"""
    path = book.check_can_add_executable(scan.path)
    cage = Cage(new_cage_name(), path, 1, 1)
    before, _old = book.start_reopening(path)
    book.begin_executable(cage, scan, before)
    book._exec_records.save_baseline(scan.path, accepted(scan.auto_run))
    return book.finish_executable(cage.name, before, online=True)


def _tidied(book: GrantBook) -> None:
    """拿掉之後背景整理完的樣子。"""
    for cage in book.cages():
        if cage.state == CLOSING:
            book.change_cage(cage.name, state=SPENT, identity=False)


def _open_exec(fs, book: GrantBook, path: str = COMFY) -> Grant:
    fs.add_dir(path)
    return _make(book, _scan(path))


# --- 名單檔的格式 ---------------------------------------------------------


def test_an_executable_folder_is_saved_with_two_more_fields(fs, book, tmp_path) -> None:
    _open_exec(fs, book)
    saved = json.loads((tmp_path / "grants.json").read_text(encoding="utf-8"))
    assert saved["grants"] == [
        {
            "name": "ComfyUI",
            "path": COMFY,
            "writable": True,
            "executable": True,
            "network": True,
        }
    ]


def test_without_executable_folders_the_file_keeps_three_fields(fs, book, tmp_path) -> None:
    fs.add_dir("D:\\Notes")
    book.add("D:\\Notes", writable=True)
    saved = json.loads((tmp_path / "grants.json").read_text(encoding="utf-8"))
    notes = {"name": "Notes", "path": "D:\\Notes", "writable": True}
    assert saved == {"v": 2, "grants": [notes]}


def test_both_formats_are_read_back(fs, env, tmp_path, clock, locations, records) -> None:
    (tmp_path / "grants.json").write_text(
        json.dumps(
            {
                "grants": [
                    {"name": "Notes", "path": "D:\\Notes", "writable": False},
                    {"name": "ComfyUI", "path": COMFY, "writable": True, "executable": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded = GrantBook(
        tmp_path / "grants.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=records,
    )
    assert loaded.grants() == [
        Grant("Notes", "D:\\Notes", writable=False),
        Grant("ComfyUI", COMFY, writable=True, executable=True, network=True),
    ]


@pytest.mark.parametrize(
    "entry",
    [
        {"name": "A", "path": "D:\\A", "writable": False, "executable": True},
        {"name": "A", "path": "D:\\A", "writable": True, "executable": False},
        {"name": "A", "path": "D:\\A", "writable": True, "executable": 1},
        {"name": "A", "path": "D:\\A", "writable": True, "executable": "yes"},
    ],
)
def test_a_bad_fourth_field_empties_the_list(fs, env, tmp_path, entry) -> None:
    (tmp_path / "grants.json").write_text(
        json.dumps({"grants": [{"name": "N", "path": "D:\\N", "writable": True}, entry]}),
        encoding="utf-8",
    )
    loaded = GrantBook(tmp_path / "grants.json", fs=fs, env=env, drive_type=lambda _a: "fixed")
    assert loaded.grants() == []


# --- 開放 -----------------------------------------------------------------


def test_opening_records_the_location_before_the_list_is_saved(fs, book, records) -> None:
    order: list[str] = []
    original_remember = records.remember
    original_baseline = records.save_baseline

    def remember(path: str) -> None:
        order.append("remember")
        original_remember(path)

    def baseline(path: str, seen: Any) -> None:
        order.append("baseline")
        original_baseline(path, seen)

    records.remember = remember  # type: ignore[method-assign]
    records.save_baseline = baseline  # type: ignore[method-assign]
    grant = _open_exec(fs, book)
    assert grant == Grant("ComfyUI", COMFY, writable=True, executable=True, network=True)
    assert order == ["remember", "baseline"]
    assert records.paths() == (COMFY,)


def test_a_record_that_cannot_be_written_stops_the_opening(fs, book, records, monkeypatch) -> None:
    def broken(_path: str) -> None:
        raise OSError

    monkeypatch.setattr(records, "remember", broken)
    with pytest.raises(Refused) as caught:
        _open_exec(fs, book)
    assert caught.value.code == "io_error"
    assert book.grants() == []


def test_a_stale_scan_must_be_redone(fs, book, clock) -> None:
    fs.add_dir(COMFY)
    clock.now = 1_000.0 + SCAN_VALID_SECONDS + 1
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "scan_stale"
    assert book.grants() == []


def test_the_location_rules_run_when_opening(fs, book, locations) -> None:
    fs.add_dir(COMFY)
    locations.refused.add(COMFY)
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "exec_location"
    assert book.grants() == []


def test_before_touka_reports_its_mounts_nothing_can_be_executable(
    fs, env, tmp_path, clock, locations, records
) -> None:
    fresh = GrantBook(
        tmp_path / "grants.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=records,
    )
    fs.add_dir(COMFY)
    with pytest.raises(Refused) as caught:
        _make(fresh, _scan())
    assert caught.value.code == "mounts_unknown"


def test_without_location_rules_nothing_can_be_executable(fs, env, tmp_path) -> None:
    plain = GrantBook(tmp_path / "grants.json", fs=fs, env=env, drive_type=lambda _a: "fixed")
    plain.set_mount_roots([])
    fs.add_dir(COMFY)
    with pytest.raises(Refused):
        _make(plain, _scan())


def test_a_git_clone_can_be_executable_but_not_an_ordinary_open(fs, book) -> None:
    fs.add_dir(f"{COMFY}\\.git")
    with pytest.raises(Refused) as caught:
        book.add(COMFY, writable=True)
    assert caught.value.code == "git_project"
    grant = _make(book, _scan())
    assert grant.executable is True
    _revision, shown = book.snapshot()
    assert shown == [(grant, True)]


def test_a_git_project_above_still_refuses(fs, book) -> None:
    fs.add_dir("D:\\AI\\.git")
    fs.add_dir(COMFY)
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "git_project"


def test_a_writable_folder_can_be_made_executable_in_place(fs, book) -> None:
    fs.add_dir(COMFY)
    book.add(COMFY, writable=True)
    grant = _make(book, _scan())
    assert book.grants() == [grant]
    assert grant == Grant("ComfyUI", COMFY, writable=True, executable=True, network=True)


def test_overlapping_another_folder_is_still_refused(fs, book) -> None:
    fs.add_dir(f"{COMFY}\\output")
    book.add(f"{COMFY}\\output", writable=True)
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "overlap"


def test_a_later_location_change_pauses_it(fs, book, locations) -> None:
    grant = _open_exec(fs, book)
    locations.refused.add(COMFY)
    _revision, shown = book.snapshot()
    assert shown == [(grant, False)]


# --- 檔案工具只能看 ---------------------------------------------------------


def test_file_tools_only_find_executable_folders_when_they_only_look(fs, book) -> None:
    """不說「只是看」就找不到：新建、搬移、復原那幾條路都不用改（ADR-0353 決定 6 的修訂）。"""
    fs.add_dir("D:\\Notes")
    notes = book.add("D:\\Notes", writable=True)
    _open_exec(fs, book)
    assert book.usable() == [notes]
    assert book.find("ComfyUI") is None
    assert book.find("Notes") == notes
    assert [g.name for g in book.grants()] == ["Notes", "ComfyUI"]
    assert [g.name for g in book.usable(look=True)] == ["Notes", "ComfyUI"]
    assert book.find("comfyui", look=True) == book.grants()[1]
    assert book.find("Notes", look=True) == notes


def test_looking_still_needs_a_folder_that_is_fine(fs, book, locations) -> None:
    _open_exec(fs, book)
    locations.refused.add(COMFY)
    assert book.usable(look=True) == []
    assert book.find("ComfyUI", look=True) is None


# --- 收回 -----------------------------------------------------------------


@pytest.mark.parametrize("change", ["remove", "read_only"])
def test_touka_taking_it_back_removes_the_whole_entry(fs, book, change) -> None:
    _open_exec(fs, book)
    grant, _revision, done = book.shrink("ComfyUI", COMFY, change)
    assert grant.executable is True
    assert done == "remove"
    assert book.grants() == []


def test_shrinking_an_ordinary_folder_is_unchanged(fs, book) -> None:
    fs.add_dir("D:\\Notes")
    book.add("D:\\Notes", writable=True)
    _grant, _revision, done = book.shrink("Notes", "D:\\Notes", "read_only")
    assert done == "read_only"
    assert book.grants() == [Grant("Notes", "D:\\Notes", writable=False)]


def test_switching_permission_on_an_executable_folder_is_refused(fs, book) -> None:
    _open_exec(fs, book)
    with pytest.raises(Refused) as caught:
        book.set_writable("ComfyUI", writable=False)
    assert caught.value.code == "exec_remove_only"
    assert book.grants()[0].executable is True


def test_removing_keeps_the_record_and_drops_the_baseline(fs, book, records, tmp_path) -> None:
    _open_exec(fs, book)
    baselines = tmp_path / "exec" / BASELINE_FOLDER
    assert len(list(baselines.glob("*.json"))) == 1
    book.remove("ComfyUI")
    assert book.grants() == []
    assert records.paths() == (COMFY,)
    assert list(baselines.glob("*.json")) == []


def test_a_missing_record_is_written_when_taken_back(fs, book, records) -> None:
    _open_exec(fs, book)
    records.reset([])
    book.remove("ComfyUI")
    assert records.paths() == (COMFY,)


def test_a_record_that_cannot_be_written_does_not_stop_taking_it_back(
    fs, book, records, monkeypatch
) -> None:
    _open_exec(fs, book)
    records.reset([])

    def broken(_path: str) -> None:
        raise OSError

    monkeypatch.setattr(records, "remember", broken)
    book.shrink("ComfyUI", COMFY, "remove")
    assert book.grants() == []


# --- 曾經可以跑程式的位置 ----------------------------------------------------


@pytest.mark.parametrize("path", [COMFY, f"{COMFY}\\output", "D:\\AI"])
def test_an_ordinary_open_near_a_record_needs_a_scan(fs, book, path) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    fs.add_dir(path)
    with pytest.raises(Refused) as caught:
        book.add(path, writable=True)
    assert caught.value.code == "needs_scan"
    assert book.add(path, writable=True, scan=_scan(path)).path == path


def test_a_scan_of_a_subfolder_keeps_the_record_above(fs, book, records) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    fs.add_dir(f"{COMFY}\\output")
    book.add(f"{COMFY}\\output", writable=True, scan=_scan(f"{COMFY}\\output"))
    assert records.paths() == (COMFY,)


def test_a_scan_that_covers_the_record_clears_it(fs, book, records) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    book.add("D:\\AI", writable=False, scan=_scan("D:\\AI"))
    assert records.paths() == ()


def test_the_scan_must_be_of_the_same_folder(fs, book) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    with pytest.raises(Refused) as caught:
        book.add(COMFY, writable=True, scan=_scan("D:\\Elsewhere"))
    assert caught.value.code == "needs_scan"


def test_a_full_record_refuses_new_executable_folders(fs, book, records) -> None:
    for index in range(MAX_REVOKED_RECORDS):
        records.remember(f"E:\\Old{index}")
    fs.add_dir(COMFY)
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "records_full"
    assert len(records.paths()) == MAX_REVOKED_RECORDS
    records.forget("E:\\Old0")
    assert _make(book, _scan()).executable is True


def test_unreadable_records_need_a_scan_everywhere(fs, book, records, tmp_path) -> None:
    (tmp_path / "exec" / records_module.REVOKED_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "exec" / records_module.REVOKED_FILE).write_text("not json", encoding="utf-8")
    fs.add_dir("D:\\Notes")
    with pytest.raises(Refused) as caught:
        book.add("D:\\Notes", writable=True)
    assert caught.value.code == "needs_scan"
    fs.add_dir(COMFY)
    with pytest.raises(Refused) as caught:
        _make(book, _scan())
    assert caught.value.code == "records_unreadable"


def test_resetting_rebuilds_from_the_current_executable_folders(
    fs, book, records, tmp_path
) -> None:
    _open_exec(fs, book)
    records.remember("E:\\Old")
    (tmp_path / "exec" / REVOKED_FILE).write_text("not json", encoding="utf-8")
    assert not records.readable()
    book.reset_exec_records()
    assert records.paths() == (COMFY,)


def test_touka_cannot_request_a_location_that_once_ran_programs(fs, book) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    for path in (COMFY, f"{COMFY}\\output", "D:\\AI"):
        fs.add_dir(path)
        with pytest.raises(Refused) as caught:
            book.check_can_request(path)
        assert caught.value.code == "once_executable"
    fs.add_dir("D:\\Other")
    assert book.check_can_request("D:\\Other") == "D:\\Other"


# --- 新建空資料夾、主視窗看紀錄 ---------------------------------------------


def test_a_new_empty_folder_is_made_inside_the_chosen_parent(fs, book, locations) -> None:
    fs.add_dir("D:\\AI")
    made = book.create_exec_folder("D:\\AI", "Sandbox")
    assert made == "D:\\AI\\Sandbox"
    assert fs.lstat(made) is not None
    assert locations.checked[-1] == made


@pytest.mark.parametrize("name", ["", "a\\b", "..", "con", "x:y", "AppData", ".git"])
def test_a_bad_name_makes_nothing(fs, book, name) -> None:
    fs.add_dir("D:\\AI")
    with pytest.raises(Refused):
        book.create_exec_folder("D:\\AI", name)
    assert fs.children("D:\\AI") == []


def test_a_new_folder_follows_the_location_rules(fs, book, locations) -> None:
    fs.add_dir("D:\\Tools")
    locations.refused.add("D:\\Tools\\New")
    with pytest.raises(Refused) as caught:
        book.create_exec_folder("D:\\Tools", "New")
    assert caught.value.code == "exec_location"
    assert fs.children("D:\\Tools") == []


def test_a_new_folder_waits_for_the_mounts(fs, env, tmp_path, clock, locations, records) -> None:
    fresh = GrantBook(
        tmp_path / "g2.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=records,
    )
    fs.add_dir("D:\\AI")
    with pytest.raises(Refused) as caught:
        fresh.create_exec_folder("D:\\AI", "New")
    assert caught.value.code == "mounts_unknown"


# --- 只看能不能建，什麼都不寫（ADR-0398）---


def _all_files(folder: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def _refusal(act: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        act()
    return caught.value.code


def test_checking_a_new_place_writes_nothing(fs, book, tmp_path) -> None:
    fs.add_dir("D:\\AI")
    before = (dict(fs.nodes), _all_files(tmp_path), book.revision)
    assert book.check_new_exec_folder("D:/AI/New/") == "D:\\AI\\New"
    assert (dict(fs.nodes), _all_files(tmp_path), book.revision) == before


def _no_parent(fs, _book, _locations, _records) -> None:
    fs.remove_tree_for_test("D:\\AI")


def _linked_parent(fs, _book, _locations, _records) -> None:
    fs.add_dir("D:\\AI", reparse=True)


def _file_parent(fs, _book, _locations, _records) -> None:
    fs.remove_tree_for_test("D:\\AI")
    fs.add_file("D:\\AI")


def _project_parent(fs, _book, _locations, _records) -> None:
    fs.add_dir("D:\\AI\\.git")


def _parent_open(_fs, book, _locations, _records) -> None:
    book.add("D:\\AI", writable=False)


def _bad_place(_fs, _book, locations, _records) -> None:
    locations.refused.add("D:\\AI\\New")


def _no_mounts(_fs, book, _locations, _records) -> None:
    book._mounts = None


def _full(_fs, _book, _locations, records) -> None:
    records.reset([f"E:\\old{n}" for n in range(MAX_REVOKED_RECORDS)])


@pytest.mark.parametrize(
    ("spoil", "code"),
    [
        (_no_parent, "not_found"),
        (_linked_parent, "link"),
        (_file_parent, "not_a_folder"),
        (_project_parent, "git_project"),
        (_parent_open, "overlap"),
        (_bad_place, "exec_location"),
        (_no_mounts, "mounts_unknown"),
        (_full, "records_full"),
    ],
)
def test_checking_and_making_give_the_same_reason(
    fs, book, locations, records, spoil: Callable[..., None], code: str
) -> None:
    fs.add_dir("D:\\AI")
    spoil(fs, book, locations, records)
    before = dict(fs.nodes)
    assert _refusal(lambda: book.check_new_exec_folder("D:\\AI\\New")) == code
    assert _refusal(lambda: book.create_exec_folder("D:\\AI", "New")) == code
    assert dict(fs.nodes) == before


@pytest.mark.parametrize("name", ["..", "con", "x:y", "AppData", ".git", "a."])
def test_a_bad_name_is_known_before_anyone_agrees(fs, book, name: str) -> None:
    fs.add_dir("D:\\AI")
    assert _refusal(lambda: book.check_new_exec_folder(f"D:\\AI\\{name}")) != "exists"
    assert fs.children("D:\\AI") == []


@pytest.mark.parametrize("taken", ["folder", "file", "link", "broken link"])
def test_a_taken_name_is_said_before_the_real_place(fs, book, locations, taken: str) -> None:
    """同名的連結不能說成「位置不對」：真正的位置規則會先跟著它走。"""
    fs.add_dir("D:\\AI")
    if taken in ("folder", "link"):
        fs.add_dir("D:\\AI\\New", reparse=taken == "link")
    else:
        fs.add_file("D:\\AI\\New", reparse=taken == "broken link")
    locations.refused.add("D:\\AI\\New")
    assert _refusal(lambda: book.check_new_exec_folder("D:\\AI\\New")) == "exists"
    assert _refusal(lambda: book.create_exec_folder("D:\\AI", "New")) == "exists"


def test_making_looks_again_by_itself(fs, book, locations) -> None:
    """看過之後、人按同意之前可能變了：建的時候自己再看一次。"""
    fs.add_dir("D:\\AI")
    path = book.check_new_exec_folder("D:\\AI\\New")
    locations.refused.add(path)
    assert _refusal(lambda: book.create_exec_folder("D:\\AI", "New")) == "exec_location"
    assert fs.children("D:\\AI") == []


def test_only_the_last_level_is_made(fs, book) -> None:
    fs.add_dir("D:\\AI")
    before = dict(fs.nodes)
    assert _refusal(lambda: book.check_new_exec_folder("D:\\AI\\a\\b")) == "not_found"
    assert _refusal(lambda: book.create_exec_folder("D:\\AI\\a", "b")) == "not_found"
    assert dict(fs.nodes) == before
    assert _refusal(lambda: book.check_new_exec_folder("D:\\")) == "blocked"


@pytest.mark.parametrize("name", [".cursor", ".Gemini", ".devcontainer", ".vs"])
def test_a_folder_tools_read_by_themselves_is_never_opened_for_programs(
    fs, book, name: str
) -> None:
    """編輯器、AI 工具打開上一層就會讀、會跑裡面的設定：不建，已經有的也不開放成可以跑程式。"""
    fs.add_dir("D:\\AI")
    assert _refusal(lambda: book.check_new_exec_folder(f"D:\\AI\\{name}")) == "tool_folder"
    assert _refusal(lambda: book.create_exec_folder("D:\\AI", name)) == "tool_folder"
    assert fs.children("D:\\AI") == []
    for path in (f"D:\\AI\\{name}", f"D:\\AI\\{name}\\inside"):
        fs.add_dir(path)
        assert _refusal(lambda path=path: book.check_can_add_executable(path)) == "tool_folder"


def test_what_was_already_open_keeps_working(fs, book, monkeypatch) -> None:
    """以前開放的照常用；停用之後才不能再重新開放。一般（不能跑程式）的開放不看這一條。"""
    inside = "D:\\AI\\.cursor\\tool"
    fs.add_dir("D:\\AI\\.cursor")
    with monkeypatch.context() as before:
        before.setattr(GrantBook, "_check_worth_opening", lambda *_a, **_k: None)
        opened = _open_exec(fs, book, inside)
    assert book.snapshot()[1] == [(opened, True)]
    assert _refusal(lambda: book.check_can_add_executable(inside)) == "tool_folder"
    fs.add_dir("E:\\.cursor")
    book.add("E:\\.cursor", writable=True)
    assert [(g.path, usable) for g, usable in book.snapshot()[1]] == [
        (inside, True),
        ("E:\\.cursor", True),
    ]


def test_a_path_too_long_for_anything_inside_is_said_first(fs, book) -> None:
    """太長的建得出來，但裡面的檔讀不了、程式跑不了：按同意之前就說。"""
    fs.add_dir("D:\\AI")
    room = MAX_PATH_CHARS - len("\\.git") - ROOM_FOR_FILES - len("D:\\AI\\")
    fits, longer = "n" * room, "n" * (room + 1)
    assert book.check_new_exec_folder(f"D:\\AI\\{fits}") == f"D:\\AI\\{fits}"
    assert _refusal(lambda: book.check_new_exec_folder(f"D:\\AI\\{longer}")) == "path_long"
    assert _refusal(lambda: book.create_exec_folder("D:\\AI", longer)) == "path_long"
    assert fs.children("D:\\AI") == []
    # 本來就有的只擋連它自己都用不了的
    fs.add_dir(f"D:\\AI\\{longer}")
    assert book.check_can_add_executable(f"D:\\AI\\{longer}") == f"D:\\AI\\{longer}"
    # 請小幫手建、其實已經有了：照一般的新增走，不說太長
    assert _refusal(lambda: book.check_new_exec_folder(f"D:\\AI\\{longer}")) == "exists"
    useless = "n" * (MAX_PATH_CHARS - len("D:\\AI\\"))
    fs.add_dir(f"D:\\AI\\{useless}")
    assert _refusal(lambda: book.check_can_add_executable(f"D:\\AI\\{useless}")) == "path_long"


def test_the_main_window_can_read_the_records(fs, book, records, monkeypatch) -> None:
    _open_exec(fs, book)
    assert book.exec_record_paths() == (COMFY,)

    def unreadable() -> tuple[str, ...]:
        raise RecordsUnreadable

    monkeypatch.setattr(records, "paths", unreadable)
    with pytest.raises(RecordsUnreadable):
        book.exec_record_paths()


def test_the_scan_uses_the_books_clock(fs, book, clock) -> None:
    fs.add_dir(COMFY)
    clock.now = 5_000.0
    result = book.scan(
        COMFY,
        pathext=(),
        special_acl=lambda _p: False,
        cancelled=lambda: False,
        progress=lambda _n: None,
    )
    assert result.finished_at == 5_000.0
    assert result.path == COMFY


def test_the_baseline_is_the_list_you_saw(fs, book, tmp_path) -> None:
    """確認時不重新走訪：看完清單之後才放進去的檔，不會無聲進入基準。"""
    fs.add_file(f"{COMFY}\\.git\\hooks\\post-checkout", b"a")
    shown = book.scan(
        COMFY,
        pathext=(),
        special_acl=lambda _p: False,
        cancelled=lambda: False,
        progress=lambda _n: None,
    )
    fs.add_file(f"{COMFY}\\.git\\hooks\\pre-commit", b"b")
    _make(book, shown)
    baseline = next((tmp_path / "exec" / BASELINE_FOLDER).glob("*.json"))
    saved = json.loads(baseline.read_text(encoding="utf-8"))
    assert [entry["rel"] for entry in saved["entries"]] == [item.rel for item in shown.auto_run]
    assert ".git\\hooks\\pre-commit" not in [entry["rel"] for entry in saved["entries"]]


# --- 審查後補的（ADR-0353 PR 3b DEV-B）---


def test_the_main_window_can_check_before_scanning(fs, book, locations) -> None:
    fs.add_dir(COMFY)
    assert book.check_can_add_executable(COMFY) == COMFY
    locations.refused.add(COMFY)
    with pytest.raises(Refused) as caught:
        book.check_can_add_executable(COMFY)
    assert caught.value.code == "exec_location"


def test_the_check_before_scanning_needs_the_mounts(
    fs, env, tmp_path, clock, locations, records
) -> None:
    fresh = GrantBook(
        tmp_path / "g3.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=records,
    )
    fs.add_dir(COMFY)
    with pytest.raises(Refused) as caught:
        fresh.check_can_add_executable(COMFY)
    assert caught.value.code == "mounts_unknown"


def test_the_check_before_scanning_knows_the_records_are_full(fs, book, records) -> None:
    fs.add_dir(COMFY)
    records.reset([f"E:\\old{n}" for n in range(MAX_REVOKED_RECORDS)])
    with pytest.raises(Refused) as caught:
        book.check_can_add_executable(COMFY)
    assert caught.value.code == "records_full"


def test_the_check_before_scanning_knows_the_records_are_unreadable(
    fs, book, records, monkeypatch
) -> None:
    fs.add_dir(COMFY)

    def unreadable() -> tuple[str, ...]:
        raise RecordsUnreadable

    monkeypatch.setattr(records, "paths", unreadable)
    with pytest.raises(Refused) as caught:
        book.check_can_add_executable(COMFY)
    assert caught.value.code == "records_unreadable"


def test_the_helper_touka_and_python_folders_go_to_the_location_rules(fs, book, locations) -> None:
    fs.add_dir(COMFY)
    book.check_can_add_executable(COMFY)
    also = locations.also[-1]
    assert TOUKA in also
    assert "E:\\Python" in also
    assert f"{USER}\\AppData\\Local\\ToukaLocal" in also


def test_a_new_folder_is_not_made_when_the_records_are_full(fs, book, records) -> None:
    fs.add_dir("D:\\AI")
    records.reset([f"E:\\old{n}" for n in range(MAX_REVOKED_RECORDS)])
    with pytest.raises(Refused) as caught:
        book.create_exec_folder("D:\\AI", "New")
    assert caught.value.code == "records_full"
    assert fs.children("D:\\AI") == []


def test_records_that_can_be_read_are_not_reset(fs, book, records) -> None:
    _open_exec(fs, book)
    book.remove("ComfyUI")
    _tidied(book)
    with pytest.raises(Refused) as caught:
        book.reset_exec_records()
    assert caught.value.code == "records_readable"
    assert records.paths() == (COMFY,)


def test_a_place_that_still_runs_programs_cannot_be_forgotten(fs, book, records) -> None:
    _open_exec(fs, book)
    with pytest.raises(Refused) as caught:
        book.forget_exec_record(COMFY)
    assert caught.value.code == "exec_still_open"
    assert records.paths() == (COMFY,)


def test_taking_back_with_full_records_still_remembers_the_place(fs, book, records) -> None:
    """紀錄滿了照樣補記，而且讀得懂：上限只擋新開放，不能讓人按「重設」把紀錄全部抹掉。"""
    _open_exec(fs, book)
    records.reset([f"E:\\old{n}" for n in range(MAX_REVOKED_RECORDS)])
    book.remove("ComfyUI")
    assert book.grants() == []
    assert records.readable()
    assert COMFY in records.paths()
    assert len(records.paths()) == MAX_REVOKED_RECORDS + 1


# 記事本存成 UTF-16、單一個壞位元組、巢狀很深的 JSON：都不是「讀得懂但格式不對」
_BROKEN_RECORDS = (b'\xff\xfe{\x00"\x00', b"\xff", b"[" * 100_000)
_BROKEN_IDS = ("utf16", "bad_byte", "deep")


@pytest.mark.parametrize("content", _BROKEN_RECORDS, ids=_BROKEN_IDS)
def test_records_broken_in_any_way_are_unreadable(records, tmp_path, content: bytes) -> None:
    (tmp_path / "exec").mkdir(parents=True, exist_ok=True)
    (tmp_path / "exec" / REVOKED_FILE).write_bytes(content)
    assert not records.readable()
    with pytest.raises(RecordsUnreadable):
        records.paths()


@pytest.mark.parametrize("content", _BROKEN_RECORDS, ids=_BROKEN_IDS)
def test_broken_records_never_stop_taking_a_folder_back(
    fs, book, records, tmp_path, content: bytes
) -> None:
    """收回只會縮小：紀錄壞成什麼樣子，主視窗的「拿掉」與「重設紀錄」都要做得到。"""
    _open_exec(fs, book)
    (tmp_path / "exec" / REVOKED_FILE).write_bytes(content)
    book.remove("ComfyUI")
    assert book.grants() == []
    book.reset_exec_records()
    assert records.readable()


def test_a_deeply_nested_list_file_is_read_as_empty(fs, env, tmp_path, clock, locations) -> None:
    """名單檔巢狀很深也不讓小幫手起不來：當成沒有開放（不開放，方向安全）。"""
    (tmp_path / "grants.json").write_text("[" * 100_000, encoding="utf-8")
    made = GrantBook(
        tmp_path / "grants.json",
        fs=fs,
        env=env,
        drive_type=lambda _anchor: "fixed",
        clock=clock,
        exec_locations=locations,
        exec_records=ExecRecords(tmp_path / "exec"),
    )
    assert made.grants() == []


def test_names_with_lone_surrogates_are_written_safely(records, tmp_path) -> None:
    """NTFS 允許孤立代理字元：紀錄與基準要寫得進去、讀得回來，不能讓確認卡在例外裡。"""
    odd = "D:\\AI\\\udc80x"
    records.reset([odd])
    assert records.paths() == (odd,)
    seen = {(".vscode\\\udc80", False): "a", ("x", True): "b"}
    records.save_baseline(odd, seen)
    saved = list((tmp_path / "exec" / BASELINE_FOLDER).glob("*.json"))
    assert len(saved) == 1
    assert saved[0].read_bytes().isascii()
    assert records.load_baseline(odd) == seen


# --- 基準（ADR-0353 PR 4e）---


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", "{}", '{"entries": 1}', '{"entries": [1]}', '{"entries": [{"rel": "a"}]}', "["],
)
def test_a_baseline_that_makes_no_sense_means_nothing_was_seen(records, tmp_path, text) -> None:
    """往多列一次的方向，不當成沒事。"""
    records.save_baseline(COMFY, {("a", False): "x"})
    (file,) = (tmp_path / "exec" / BASELINE_FOLDER).iterdir()
    file.write_text(text * (100_000 if text == "[" else 1), encoding="utf-8")
    assert records.load_baseline(COMFY) == {}


def test_a_baseline_that_cannot_be_read_right_now_is_not_empty(records, monkeypatch) -> None:
    records.save_baseline(COMFY, {("a", False): "x"})

    def busy(_path: Any) -> str:
        raise PermissionError

    monkeypatch.setattr(records_module, "read_durable_text", busy)
    with pytest.raises(OSError):
        records.load_baseline(COMFY)


def test_writing_the_baseline_again_never_looks_like_taking_it_back(records, monkeypatch) -> None:
    """「看過了」在程式正在跑的時候寫：每一步之間都要說基準還在。"""
    records.save_baseline(COMFY, {})
    seen: list[bool] = []
    rename = Path.rename

    def watched(self: Path, target: Any) -> Any:
        seen.append(records.has_baseline(COMFY))
        done = rename(self, target)
        seen.append(records.has_baseline(COMFY))
        return done

    monkeypatch.setattr(Path, "rename", watched)
    records.save_baseline(COMFY, {("a", False): "x"})
    assert seen == [True] * 4


@pytest.mark.parametrize("stuck", [".old", ".new", ".json"])
def test_taking_back_works_even_if_one_file_cannot_be_deleted(records, monkeypatch, stuck) -> None:
    """換下來的或暫存的刪不掉，照樣算收回過；正式檔刪不掉才不算（還有根目錄的權限那一層）。"""
    records.save_baseline(COMFY, {})
    file = records._baseline_file(COMFY)
    for extra in (".old", ".new"):
        file.with_name(file.name + extra).write_text("{}", encoding="utf-8")
    unlink = Path.unlink

    def refuse(self: Path, **options: Any) -> None:
        if self.name.endswith(stuck):
            raise PermissionError
        unlink(self, **options)

    monkeypatch.setattr(Path, "unlink", refuse)
    records.drop_baseline(COMFY)
    assert records.has_baseline(COMFY) is (stuck == ".json")
