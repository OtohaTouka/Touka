"""定期檢查（ADR-0353 PR 4e）：什麼時候看、和基準比、要你看的、通知、停用，與沒有權限功能的磁碟。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_cage import COMFY, ME, World, _inside
from touka_local import cage_watch as watch_module
from touka_local import executable_scan as scan_module
from touka_local.cage_files import look_inside
from touka_local.cage_watch import (
    GONE,
    WORD_FILLING,
    WORD_NEW,
    WORD_STOPPED,
    WORD_TIDYING,
    AwakeClock,
    CageWatch,
    DriveWatch,
)
from touka_local.cages import READY, cage_is_ready
from touka_local.errors import Refused

if TYPE_CHECKING:
    from collections.abc import Callable

MINUTE = 60.0
HOUR = 60 * MINUTE
DAY = 24 * HOUR


class Watched(World):
    """一台電腦，加上定期檢查。``used`` 是每個籠子（在不在跑, 跑完過幾個）。"""

    def restart(self) -> None:
        super().restart()
        self.used: dict[str, tuple[bool, int]] = {}
        self.work: list[Callable[[], None]] = []
        self.looks = 0
        self.said: list[tuple[str, str]] = []
        self.before_look: Callable[[], None] = lambda: None
        self.fail: Exception | None = None
        self.watch = CageWatch(
            grants=self.book,
            records=self.records,
            ready=cage_is_ready(self.api, ME),
            look=self._look,
            used=lambda name: self.used.get(name, (False, 0)),
            clock=self.clock,
            spawn=self.work.append,
        )

    def _look(self, cage: Any, cancelled: Callable[[], bool]) -> Any:
        self.looks += 1
        self.before_look()
        if self.fail is not None:
            raise self.fail
        return look_inside(self.api, ME, cage, pathext=(".EXE",), cancelled=cancelled)

    def pass_time(self, seconds: float = 0.0) -> int:
        """過這麼久、讓檢查做完；回這次看了幾遍。"""
        before = self.looks
        self.clock.now += seconds
        self.tick()
        while self.work:
            self.work.pop(0)()
        self.tick()
        return self.looks - before

    def tick(self) -> None:
        self.said += self.watch.tick()

    def events(self) -> list[tuple[str, str]]:
        """上次問之後說了什麼。"""
        said, self.said = self.said, []
        return said

    @property
    def name(self) -> str:
        return self.book.watched()[0].name

    def put(self, rel: str, data: bytes = b"x") -> None:
        self.fs.add_file(f"{COMFY}\\{rel}", data)
        # 籠子裡新建的檔沿用上一層的權限
        parts = rel.split("\\")
        for cage in self.book.watched():
            table = self.table(cage.name)
            for depth in range(1, len(parts)):
                self.api.perms.setdefault(_inside("\\".join(parts[:depth])), table.folder)
            self.api.perms[_inside(rel)] = table.file

    def drop(self, rel: str) -> None:
        self.fs.remove_tree_for_test(f"{COMFY}\\{rel}")

    def rels(self, kind: str) -> list[str]:
        finding = self.watch.finding(COMFY)
        return [] if finding is None else [item.rel for item in finding.kinds[kind]]


@pytest.fixture
def pc(fs, tmp_path, clock) -> Watched:
    fs.add_dir(f"{COMFY}\\custom_nodes")
    fs.add_file(f"{COMFY}\\main.py", b"print()")
    fs.add_file(f"{COMFY}\\.git\\config", b"[core]\n\tbare = false\n")
    home = tmp_path / "home"
    home.mkdir()
    made = Watched(fs, home, clock)
    made.open()
    return made


# --- 什麼時候看 ---


def test_nothing_changed_says_nothing(pc) -> None:
    assert pc.pass_time() == 1
    assert pc.events() == []
    assert pc.watch.word(COMFY) is None
    assert pc.watch.finding(COMFY) is None
    assert not pc.watch.wants_you()


def test_once_a_day_when_nothing_runs(pc) -> None:
    assert [pc.pass_time(after) for after in (0, DAY - 1, 1, DAY - 1, 1)] == [1, 0, 1, 0, 1]


def test_every_half_hour_while_something_runs(pc) -> None:
    pc.pass_time()
    pc.used[pc.name] = (True, 0)
    assert [pc.pass_time(after) for after in (30 * MINUTE - 1, 1, 1)] == [0, 1, 0]


def test_soon_after_a_program_ends(pc) -> None:
    """很短的程式也算：看的是跑完過幾個，不是剛好看到它在跑。"""
    pc.pass_time()
    pc.used[pc.name] = (False, 1)
    assert [pc.pass_time(after) for after in (5 * MINUTE - 1, 1, HOUR)] == [0, 1, 0]


def test_a_program_that_ends_during_the_look_gets_another_one(pc) -> None:
    """看的途中才跑完的：這次看到的不能當成跑完之後的樣子。"""

    def ends() -> None:
        pc.used[pc.name] = (False, 1)

    pc.before_look = ends
    assert pc.pass_time() == 1
    pc.before_look = lambda: None
    assert [pc.pass_time(5 * MINUTE), pc.pass_time(5 * MINUTE)] == [1, 0]


def test_one_look_at_a_time_for_each_folder_and_they_do_not_wait_for_each_other(pc) -> None:
    pc.fs.add_dir("D:\\Second")
    pc.open("D:\\Second")
    pc.tick()
    pc.tick()
    assert len(pc.work) == 2
    # 第一個一直沒回來，第二個照樣看
    pc.work.pop(0)
    pc.work.pop(0)()
    pc.used[pc.book.watched()[1].name] = (False, 1)
    assert pc.pass_time(5 * MINUTE) == 1


def test_a_look_that_comes_back_while_it_is_being_asked_about_is_fine(pc) -> None:
    """看它卡了多久的途中剛好做完：不能出錯，那一輪的通知會跟著不見。"""
    pc.tick()
    clock, work = pc.clock, pc.work.pop(0)

    def finishing() -> float:
        while pending:
            pending.pop()()
        return clock()

    pending = [work]
    pc.watch._clock = finishing
    pc.tick()
    assert pc.states() == [READY]


def test_a_look_that_never_comes_back_stops_the_folder(pc) -> None:
    """常駐的程式占著一個檔不放就能讓檢查停在那裡：停用它，占住就放開了。"""
    pc.tick()
    stuck = pc.work.pop(0)
    assert pc.pass_time(35 * MINUTE) == 0
    assert (pc.states(), pc.events()) == ([READY], [])
    pc.pass_time(1)
    assert (pc.states() != [READY], pc.events()) == (True, [(WORD_STOPPED, "ComfyUI")])
    assert pc.watch.why_stopped(COMFY) == ("too_slow", "")
    # 後來才回來的不算數
    stuck()
    pc.settle()
    pc.pass_time(DAY)
    assert (pc.watch.word(COMFY), pc.events()) == (WORD_STOPPED, [])


def test_no_new_thread_right_now_is_tried_again(pc) -> None:
    def full(_work: Any) -> None:
        raise RuntimeError

    pc.watch._spawn = full
    pc.tick()
    pc.watch._spawn = pc.work.append
    assert pc.pass_time(MINUTE) == 1


def test_it_does_not_wait_for_touka(pc) -> None:
    pc.book._mounts = None
    assert pc.pass_time() == 1


# --- 要你看的 ---


def test_new_and_changed_files_wait_for_you(pc) -> None:
    pc.pass_time()
    pc.put(".git\\config", b"[core]\n\thooksPath = x\n")
    pc.put("custom_nodes\\a\\.vscode\\tasks.json")
    pc.put("custom_nodes\\a\\main.py")
    pc.pass_time(DAY)
    assert pc.rels("new") == ["custom_nodes\\a\\.vscode\\tasks.json"]
    assert pc.rels("changed") == [".git\\config"]
    assert pc.watch.word(COMFY) == WORD_NEW
    assert pc.watch.wants_you()
    assert pc.events() == [(WORD_NEW, "ComfyUI")]
    assert pc.events() == []
    # 程式照跑
    assert pc.states() == [READY]


def test_size_and_time_alone_are_not_a_change(pc) -> None:
    pc.pass_time()
    pc.fs.touch(f"{COMFY}\\.git\\config")
    pc.put(".git\\index")
    pc.pass_time(DAY)
    assert pc.watch.finding(COMFY) is None


def test_what_you_have_seen_is_not_shown_again(pc) -> None:
    pc.put("a.lnk", b"1")
    pc.pass_time()
    assert pc.watch.accept(pc.watch.finding(COMFY))
    assert pc.watch.finding(COMFY) is None
    assert not pc.watch.wants_you()
    assert [pc.pass_time(DAY), pc.watch.word(COMFY)] == [1, None]
    pc.restart()
    pc.pass_time()
    assert pc.watch.finding(COMFY) is None
    pc.put("a.lnk", b"2")
    pc.pass_time(DAY)
    assert pc.rels("changed") == ["a.lnk"]


def test_what_changed_while_the_window_was_open_is_still_to_be_seen(pc) -> None:
    pc.put("a.lnk", b"1")
    pc.pass_time()
    on_screen = pc.watch.finding(COMFY)
    pc.put("a.lnk", b"2")
    pc.put("b.lnk")
    pc.pass_time(DAY)
    assert pc.watch.accept(on_screen)
    assert (pc.rels("changed"), pc.rels("new")) == (["a.lnk"], ["b.lnk"])


def test_what_came_and_went_while_the_window_was_open_is_still_to_be_seen(pc) -> None:
    pc.put("a.lnk", b"1")
    pc.put("b.lnk", b"1")
    pc.pass_time()
    pc.drop("b.lnk")
    pc.pass_time(DAY)
    on_screen = pc.watch.finding(COMFY)
    assert [item.rel for item in on_screen.kinds[GONE]] == ["b.lnk"]
    pc.put("c.lnk")
    pc.pass_time(DAY)
    pc.drop("a.lnk")
    pc.drop("c.lnk")
    pc.pass_time(DAY)
    assert pc.watch.accept(on_screen)
    assert pc.rels("gone") == ["c.lnk"]


def test_seeing_it_while_the_next_look_is_under_way_is_enough(pc) -> None:
    """看一遍要幾秒到幾分鐘，剛好在那時按「看過了」不能又被問一次。"""
    pc.put("a.lnk")
    pc.pass_time()
    pc.events()

    def accept() -> None:
        pc.watch.accept(pc.watch.finding(COMFY))

    pc.before_look = accept
    pc.pass_time(DAY)
    assert (pc.watch.finding(COMFY), pc.events()) == (None, [])


def test_seeing_it_right_when_the_look_is_compared_is_enough(pc, monkeypatch) -> None:
    """讀好基準、還沒比完的那一下按的也算：比的時候拿著鎖，按的人等它比完。"""
    held: list[bool] = []
    load = pc.records.load_baseline

    def loading(path: str) -> Any:
        held.append(pc.watch._lock.locked())
        return load(path)

    monkeypatch.setattr(pc.records, "load_baseline", loading)
    pc.pass_time()
    assert held == [True]


def test_only_what_was_on_the_screen_counts_as_seen(pc, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 2)
    for name in ("a", "b", "c"):
        pc.put(f"{name}.lnk")
    pc.pass_time()
    finding = pc.watch.finding(COMFY)
    assert (pc.rels("new"), finding.hidden) == (["a.lnk", "b.lnk"], 1)
    pc.watch.accept(finding)
    assert (pc.rels("new"), pc.watch.finding(COMFY).hidden) == (["c.lnk"], 0)
    pc.restart()
    pc.pass_time()
    assert pc.rels("new") == ["c.lnk"]


def test_what_did_not_fit_when_opening_is_shown_afterwards(pc, monkeypatch) -> None:
    pc.book.remove("ComfyUI")
    pc.settle()
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 1)
    pc.put("a.lnk")
    pc.open()
    pc.pass_time()
    assert pc.rels("new") == ["a.lnk"]


def test_a_settings_file_not_shown_in_full_is_never_accepted(pc, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SETTING_LINES", 1)
    pc.put(".git\\config", b"[alias]\na = 1\nb = 2\n")
    pc.pass_time()
    assert pc.watch.accept(pc.watch.finding(COMFY))
    assert pc.rels("changed") == [".git\\config"]
    # 只通知一次
    pc.events()
    pc.pass_time(DAY)
    assert pc.events() == []
    # 畫面叫人去刪掉它：刪了之後按得掉
    pc.drop(".git\\config")
    pc.pass_time(DAY)
    assert pc.rels("gone") == [".git\\config"]
    assert pc.watch.accept(pc.watch.finding(COMFY))
    assert pc.watch.finding(COMFY) is None


@pytest.mark.parametrize("how", ["deleted", "put back"])
def test_something_that_came_and_went_still_waits_for_you(pc, how) -> None:
    """放一下又拿走、改壞又改回原樣，不能當沒事。"""
    rel = ".git\\config"
    before = pc.fs.data(f"{COMFY}\\{rel}")
    pc.put(rel, b"[core]\n\thooksPath = x\n")
    pc.pass_time()
    if how == "deleted":
        pc.drop(rel)
    else:
        pc.put(rel, before)
    pc.pass_time(DAY)
    assert (pc.rels("changed"), pc.rels("gone")) == ([], [rel])
    assert pc.watch.wants_you()
    # 又出現了：回到原本那一類，不會兩邊都有
    pc.put(rel, b"[core]\n\thooksPath = x\n")
    pc.pass_time(DAY)
    assert (pc.rels("changed"), pc.rels("gone")) == ([rel], [])
    pc.watch.accept(pc.watch.finding(COMFY))
    assert pc.watch.finding(COMFY) is None


def test_something_seen_only_after_it_went_is_new_again_when_it_comes_back(pc) -> None:
    """不見了才看到的不算看過：不然放一下、拿走、等人按過，再放回來就沒有人知道。"""
    pc.put("a.lnk", b"1")
    pc.pass_time()
    pc.drop("a.lnk")
    pc.pass_time(DAY)
    assert pc.rels("gone") == ["a.lnk"]
    pc.watch.accept(pc.watch.finding(COMFY))
    assert pc.watch.finding(COMFY) is None
    pc.put("a.lnk", b"1")
    pc.pass_time(DAY)
    assert pc.rels("new") == ["a.lnk"]


def test_a_different_batch_of_names_each_time_does_not_pile_up(pc, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 2)
    for round_ in range(5):
        for name in "ab":
            pc.put(f"{round_}{name}.lnk")
        pc.pass_time(DAY)
        for name in "ab":
            pc.drop(f"{round_}{name}.lnk")
    pc.pass_time(DAY)
    finding = pc.watch.finding(COMFY)
    assert ([item.rel for item in finding.kinds[GONE]], len(finding.unnamed)) == (
        ["0a.lnk", "0b.lnk"],
        8,
    )
    state = pc.watch._states[pc.name]
    assert len(state.gone) + len(state.told) <= 4
    assert pc.watch.accept(finding)
    assert pc.watch.finding(COMFY) is None


def test_what_comes_and_goes_is_counted_once(pc, monkeypatch) -> None:
    """放不下的那幾筆：回來了就不算不見，再不見也只算一次。"""
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 2)
    names = [f"{one}.lnk" for one in "abcde"]
    seen = []
    for _round in range(3):
        for name in names:
            pc.put(name)
        pc.pass_time(DAY)
        back = pc.watch.finding(COMFY)
        for name in names:
            pc.drop(name)
        pc.pass_time(DAY)
        seen.append((len(back.unnamed), len(pc.watch.finding(COMFY).unnamed)))
    assert seen == [(0, 3)] * 3
    # 開著視窗的時候又多了幾筆：只有畫面上的算看過
    finding = pc.watch.finding(COMFY)
    for name in ("f.lnk", "g.lnk"):
        pc.put(name)
    pc.pass_time(DAY)
    for name in ("f.lnk", "g.lnk"):
        pc.drop(name)
    pc.pass_time(DAY)
    assert pc.watch.accept(finding)
    left = pc.watch._states[pc.name]
    assert (len(left.gone), len(left.unnamed)) == (0, 2)


def test_what_has_no_name_does_not_pile_up_forever(pc, monkeypatch) -> None:
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 1)
    monkeypatch.setattr(watch_module, "MAX_UNNAMED", 3)
    for round_ in range(3):
        for name in "abc":
            pc.put(f"{round_}{name}.lnk")
        pc.pass_time(DAY)
        for name in "abc":
            pc.drop(f"{round_}{name}.lnk")
    pc.pass_time(DAY)
    assert len(pc.watch.finding(COMFY).unnamed) == 3


def test_files_opened_to_others_wait_for_you_too(pc) -> None:
    pc.pass_time()
    table = pc.table(pc.name)
    pc.api.perms[_inside("custom_nodes")] = table.folder + "(A;;FA;;;S-1-5-21-9)"
    pc.pass_time(DAY)
    assert pc.rels("opened") == ["custom_nodes"]
    pc.watch.accept(pc.watch.finding(COMFY))
    pc.pass_time(DAY)
    assert pc.watch.finding(COMFY) is None
    # 看過之後又多開放給一個人
    pc.api.perms[_inside("custom_nodes")] += "(A;;FA;;;WD)"
    pc.pass_time(DAY)
    assert pc.rels("opened") == ["custom_nodes"]


def test_a_baseline_that_makes_no_sense_lists_everything(pc) -> None:
    (file,) = (pc.folder / "exec" / "exec_baseline").iterdir()
    file.write_text("{", encoding="utf-8")
    pc.pass_time()
    assert pc.rels("new") == [".git\\config"]


def test_a_folder_nearly_full_says_so(pc, monkeypatch) -> None:
    monkeypatch.setattr(watch_module, "NEARLY_FULL", 3)
    pc.pass_time()
    assert pc.watch.word(COMFY) == WORD_FILLING


# --- 通知 ---


def test_command_names_where_tools_put_them_do_not_notify(pc) -> None:
    pc.put("venv\\Scripts\\python.exe")
    pc.pass_time()
    assert pc.watch.word(COMFY) == WORD_NEW
    assert pc.events() == []
    assert not pc.watch.wants_you()
    pc.put("git.exe")
    pc.pass_time(DAY)
    assert pc.events() == [(WORD_NEW, "ComfyUI")]
    assert pc.watch.wants_you()


def test_until_you_look_it_notifies_at_most_once_an_hour_and_forgets_nothing(pc) -> None:
    pc.put("a.lnk")
    pc.pass_time()
    assert pc.events() == [(WORD_NEW, "ComfyUI")]
    pc.put(".git\\hooks\\pre-commit")
    pc.used[pc.name] = (False, 1)
    assert pc.pass_time(10 * MINUTE) == 1
    assert pc.events() == []
    assert pc.pass_time(50 * MINUTE) == 0
    assert pc.events() == [(WORD_NEW, "ComfyUI")]
    pc.pass_time(DAY)
    assert pc.events() == []


def test_after_you_look_the_next_one_notifies_right_away(pc) -> None:
    pc.put("a.lnk")
    pc.pass_time()
    pc.events()
    pc.watch.accept(pc.watch.finding(COMFY))
    pc.put("b.lnk")
    pc.used[pc.name] = (False, 1)
    pc.pass_time(5 * MINUTE)
    assert pc.events() == [(WORD_NEW, "ComfyUI")]


def test_something_you_have_seen_that_changes_notifies_again(pc) -> None:
    pc.put("a.lnk", b"1")
    pc.pass_time()
    pc.watch.accept(pc.watch.finding(COMFY))
    pc.events()
    pc.put("a.lnk", b"2")
    pc.pass_time(DAY)
    assert pc.events() == [(WORD_NEW, "ComfyUI")]


def test_settings_never_shown_in_full_do_not_hide_what_comes_after(pc, monkeypatch) -> None:
    """永遠不算看過的排在最後：不然下一批一直是它們，後面真的 hook 看不到。"""
    monkeypatch.setattr(scan_module, "MAX_SETTING_LINES", 1)
    monkeypatch.setattr(scan_module, "MAX_SHOWN_PER_KIND", 2)
    for name in "abc":
        pc.put(f"{name}\\.git\\config", b"[alias]\na = 1\nb = 2\n")
    pc.put("z\\.git\\hooks\\pre-commit")
    pc.pass_time()
    assert pc.rels("new") == ["z\\.git\\hooks\\pre-commit", "a\\.git\\config"]


def test_two_folders_notify_on_their_own(pc) -> None:
    pc.fs.add_dir("D:\\Second")
    pc.open("D:\\Second")
    pc.put("a.lnk")
    pc.pass_time()
    assert pc.events() == [(WORD_NEW, "ComfyUI")]
    pc.fs.add_file("D:\\Second\\b.lnk")
    pc.pass_time(DAY)
    assert (WORD_NEW, "Second") in pc.events()


# --- 看不完 ---


def _three_times(pc: Watched) -> list[int]:
    return [pc.pass_time(after) for after in (DAY, MINUTE - 1, 1, MINUTE)]


def _link(pc: Watched) -> None:
    pc.put("models")
    pc.api.final[_inside("models")] = "E:\\models"


def test_three_looks_in_a_row_that_do_not_finish_stop_the_folder(pc) -> None:
    grant = pc.book.grants()[0]
    pc.pass_time()
    _link(pc)
    assert pc.pass_time(DAY) == 1
    assert pc.pass_time(MINUTE) == 1
    # 兩次還不停：改名、刪除的瞬間也會像連結
    assert (pc.states(), pc.events()) == ([READY], [])
    assert pc.pass_time(MINUTE) == 1
    assert pc.book.snapshot()[1] == [(grant, False)]
    assert pc.running.number(pc.book.cages()[0].name) is None
    assert pc.events() == [(WORD_STOPPED, "ComfyUI")]
    # 還在整理時先寫整理
    assert pc.watch.word(COMFY) == WORD_TIDYING
    assert pc.watch.wants_you()
    pc.settle()
    assert (pc.pass_time(DAY), pc.watch.word(COMFY)) == (0, WORD_STOPPED)
    # 看過原因就不再有記號；原因留到重新開放為止
    assert pc.watch.why_stopped(COMFY) == ("link", "models")
    assert not pc.watch.wants_you()
    assert pc.watch.why_stopped(COMFY) is not None
    pc.drop("models")
    pc.open()
    pc.pass_time()
    assert pc.watch.word(COMFY) is None
    assert pc.watch.why_stopped(COMFY) is None


def test_a_stop_that_lands_during_a_tick_keeps_its_reason(pc, monkeypatch) -> None:
    """tick 用停用之前的名單清的話，剛記下的原因會不見：看名單時要拿著鎖。"""
    held: list[bool] = []
    watched, pc.fail = pc.book.watched, PermissionError()

    def asked() -> Any:
        held.append(pc.watch._lock.locked())
        return watched()

    monkeypatch.setattr(pc.book, "watched", asked)
    pc.tick()
    assert held == [True]


def test_taking_a_stopped_folder_out_forgets_why(pc) -> None:
    _link(pc)
    _three_times(pc)
    pc.settle()
    assert pc.watch.word(COMFY) == WORD_STOPPED
    pc.book.remove("ComfyUI")
    pc.pass_time()
    assert pc.watch.word(COMFY) is None
    assert not pc.watch.wants_you()


def test_the_reasons_can_take_turns(pc) -> None:
    """輪流讓不同的東西看不完，照樣是連續三次。"""
    pc.pass_time()
    for error in (Refused("link", "a"), PermissionError(), RuntimeError()):
        pc.fail = error
        pc.pass_time(DAY)
    assert pc.watch.why_stopped(COMFY) == ("internal", "")


def test_one_look_that_finishes_starts_the_count_again(pc) -> None:
    pc.pass_time()
    for error in (PermissionError(), PermissionError(), None, PermissionError(), PermissionError()):
        pc.fail = error
        pc.pass_time(DAY)
    assert pc.states() == [READY]
    # 下一次 60 秒後就看
    pc.fail = None
    assert pc.pass_time(MINUTE) == 1


def test_a_look_that_takes_too_long_counts_as_not_finished(pc) -> None:
    def slow() -> None:
        pc.clock.now += 31 * MINUTE

    pc.before_look = slow
    _three_times(pc)
    assert pc.watch.why_stopped(COMFY) == ("too_slow", "")


def test_a_baseline_that_cannot_be_read_counts_as_not_finished(pc, monkeypatch) -> None:
    def busy(_path: str) -> Any:
        raise PermissionError

    monkeypatch.setattr(pc.records, "load_baseline", busy)
    pc.put("a.lnk")
    pc.pass_time()
    assert pc.watch._states[pc.name].misses == 1
    assert pc.watch.finding(COMFY) is None


def test_a_folder_that_is_not_there_counts_neither_way(pc) -> None:
    """磁碟拔掉、資料夾被換過：名單上本來就會寫，不是看不完。次數不加也不歸零。"""
    _link(pc)
    pc.pass_time()
    key = _inside("")
    number = pc.api.ids[key]
    pc.before_look = lambda: pc.api.ids.__setitem__(key, 999)
    for _ in range(5):
        pc.pass_time(MINUTE)
    assert pc.states() == [READY]
    assert pc.watch._states[pc.name].misses == 1
    pc.before_look = lambda: None
    pc.api.ids[key] = number
    assert [pc.pass_time(MINUTE), pc.pass_time(MINUTE)] == [1, 1]
    assert pc.watch.why_stopped(COMFY) is not None


def test_a_folder_that_was_replaced_is_not_even_looked_into(pc) -> None:
    """根目錄不是原來那一個：可能連到別的地方，不走進去。"""
    pc.api.ids[_inside("")] = 999
    assert pc.pass_time() == 0


# --- 看的途中名單變了 ---


@pytest.mark.parametrize("again", [False, True])
def test_a_result_for_a_folder_taken_out_meanwhile_is_dropped(pc, again) -> None:
    pc.put("a.lnk")
    pc.fail = Refused("link")
    pc.pass_time()
    pc.pass_time(MINUTE)
    old = pc.name

    def replaced() -> None:
        pc.before_look = lambda: None
        pc.book.remove("ComfyUI")
        pc.settle()
        if again:
            pc.open()

    pc.before_look = replaced
    pc.clock.now += MINUTE
    pc.tick()
    pc.work.pop(0)()
    assert pc.events() == []
    assert pc.watch.why_stopped(COMFY) is None
    if again:
        # 新的籠子照樣能用，舊的結果停不掉它
        assert pc.name != old
        assert pc.book.snapshot()[1][0][1]
        assert pc.watch._states.get(pc.name) is None or pc.watch._states[pc.name].misses == 0


def test_what_was_seen_in_a_folder_that_was_replaced_meanwhile_is_dropped(pc) -> None:
    """看到一半根目錄被換掉：看到的不是它的東西，不問人，也不算看不完。"""

    def replaced() -> None:
        pc.put("a.lnk")
        pc.api.ids[_inside("")] = 999

    pc.before_look = replaced
    assert pc.pass_time() == 1
    assert (pc.watch.finding(COMFY), pc.events()) == (None, [])
    assert pc.watch._states[pc.name].misses == 0


def test_seeing_a_list_for_a_folder_taken_out_meanwhile_changes_nothing(pc) -> None:
    pc.put("a.lnk")
    pc.pass_time()
    finding = pc.watch.finding(COMFY)
    pc.book.remove("ComfyUI")
    assert not pc.watch.accept(finding)
    assert not pc.records.has_baseline(COMFY)


# --- 沒有權限功能的磁碟 ---


class Drives:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.there: list[str] = []
        self.fail = False
        self.work: list[Callable[[], None]] = []
        self.looks = 0
        self.watch = DriveWatch(look=self._look, clock=clock, spawn=self.work.append)

    def _look(self) -> list[str]:
        self.looks += 1
        if self.fail:
            raise OSError
        return list(self.there)

    def tick(self, seconds: float = 0.0, *, leased: bool = True) -> list[str]:
        self.clock.now += seconds
        said = self.watch.tick(leased=leased)
        while self.work:
            self.work.pop(0)()
        return said + self.watch.tick(leased=leased)


@pytest.fixture
def drives(clock) -> Drives:
    return Drives(clock)


def test_a_drive_found_while_the_list_is_read_is_said_next_time(drives) -> None:
    """背景剛好在主視窗讀到一半時寫進新的：不能記成已經說過。"""

    class Slow(list):
        def __iter__(self):
            drives.watch._found = ["E:\\"]
            return iter(())

    drives.tick()
    drives.watch._found = Slow()
    assert drives.watch.tick(leased=True) == []
    assert drives.watch.tick(leased=True) == ["E:\\"]


def test_a_drive_without_permissions_is_said_once_for_each_lease(drives) -> None:
    drives.there = ["E:\\"]
    assert drives.tick(leased=False) == []
    assert drives.looks == 0
    assert drives.tick() == ["E:\\"]
    assert drives.tick(10 * MINUTE) == []
    drives.there = ["E:\\", "F:\\"]
    assert drives.tick(10 * MINUTE - 1) == []
    assert drives.tick(1) == ["F:\\"]
    # 換一個租約再說一次
    assert drives.tick(leased=False) == []
    assert drives.tick() == ["E:\\", "F:\\"]


def test_a_drive_put_back_is_said_again(drives) -> None:
    drives.there = ["E:\\"]
    drives.tick()
    drives.there = []
    drives.tick(10 * MINUTE)
    drives.there = ["E:\\"]
    assert drives.tick(10 * MINUTE) == ["E:\\"]


def test_a_look_that_fails_or_has_no_thread_is_tried_again(drives) -> None:
    drives.there = ["E:\\"]
    drives.fail = True
    assert drives.tick() == []
    drives.fail = False

    def full(_work: Any) -> None:
        raise RuntimeError

    drives.watch._spawn = full
    assert drives.tick(10 * MINUTE) == []
    drives.watch._spawn = drives.work.append
    assert drives.tick(10 * MINUTE) == ["E:\\"]


def test_a_look_that_comes_back_after_the_lease_ended_says_nothing(drives) -> None:
    drives.there = ["E:\\"]
    assert drives.watch.tick(leased=True) == []
    (work,) = drives.work
    assert drives.watch.tick(leased=False) == []
    work()
    assert drives.watch.tick(leased=False) == []


# --- 醒著的時鐘 -------------------------------------------------------------------


class Clocks:
    """平常的時鐘連睡著的也算；醒著的那個有時候問不到。"""

    def __init__(self) -> None:
        self.mono, self.awake = 1_000_000.0, 5_000.0
        self.works = True
        self.clock = AwakeClock(lambda: self.awake if self.works else None, lambda: self.mono)

    def live(self, seconds: float) -> float:
        self.mono += seconds
        self.awake += seconds
        return self.clock()

    def sleep(self, seconds: float) -> float:
        self.mono += seconds
        return self.clock()


def test_time_asleep_does_not_count() -> None:
    pc = Clocks()
    start = pc.clock()
    assert pc.live(10) - start == 10
    assert pc.sleep(8 * HOUR) - start == 10


@pytest.mark.parametrize("first", [True, False])
def test_one_failed_reading_does_not_jump(first: bool) -> None:
    """睡過很久之後有一次問不到：不能換成連睡著也算的那一個，正常的資料夾會被當成卡住。"""
    pc = Clocks()
    pc.works = first
    start = pc.clock()
    pc.works = True
    pc.sleep(8 * HOUR)
    pc.live(10)
    pc.works = False
    assert pc.sleep(8 * HOUR) - start <= 10 + 2 * MINUTE
    pc.works = True
    assert pc.live(10) - start <= 20 + 2 * MINUTE


def test_it_keeps_going_when_it_can_never_be_read() -> None:
    """一直問不到也要往前走：停住的話，資料夾再也不會檢查。"""
    pc = Clocks()
    pc.works = False
    start = pc.clock()
    for _second in range(100):
        pc.live(1)
    assert pc.clock() - start == 100


def test_it_never_goes_back() -> None:
    pc = Clocks()
    seen = [pc.clock()]
    for works in (False, True, False, True, True):
        pc.works = works
        seen += [pc.sleep(HOUR), pc.live(1)]
    assert seen == sorted(seen)
