"""找籠子還活著的程式（ADR-0353 PR 4c-2）：結束逃到 Job 外面的，說得準乾不乾淨。"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from touka_local.cage_folder import cage_sid
from touka_local.cage_sweep import Seen, belongs_to, sweep

ONE, TWO = "Touka.Cage." + "1" * 32, "Touka.Cage." + "2" * 32


@dataclass
class FakeApi:
    """``hidden`` 是把自己鎖住、誰都看不到的；``stubborn`` 是看得到、結束不掉的。"""

    containers: dict[int, str] = field(default_factory=dict)
    hidden: dict[int, str] = field(default_factory=dict)
    stubborn: set[int] = field(default_factory=set)
    ended: list[int] = field(default_factory=list)
    asked: int = 0
    # Windows 說不出來的時候
    unsure: bool = False
    # 子籠子算不算在原本那個籠子的記號裡：真的是哪一種還沒實測過，兩種都要擋得住
    nested: bool = True

    def processes(self) -> list[Seen]:
        self.asked += 1
        return [Seen(pid, pid * 10, f"p{pid}.exe") for pid in {**self.containers, **self.hidden}]

    def container_of(self, seen: Seen) -> str | None:
        assert seen.started == seen.pid * 10
        return None if seen.pid in self.hidden else self.containers.get(seen.pid, "")

    def end(self, seen: Seen) -> None:
        self.ended.append(seen.pid)
        if seen.pid not in self.stubborn:
            del self.containers[seen.pid]

    def trace(self, container: str) -> bool | None:
        alive = [*self.containers.values(), *self.hidden.values()]
        if self.unsure:
            return None
        return any(belongs_to(sid, container) if self.nested else sid == container for sid in alive)


def _sweep(api: FakeApi, names: list[str], *, members: frozenset[int] = frozenset()) -> object:
    return sweep(api, names, lambda: members)


def test_a_program_outside_the_job_is_ended() -> None:
    api = FakeApi({7: cage_sid(ONE), 8: "S-1-15-2-1-2-3-4-5-6-7", 9: ""})
    # 這一輪找到過就再找一輪：列完之後它可能又開了一個
    assert _sweep(api, [ONE]).still == {ONE: ()}
    assert api.ended == [7]
    assert _sweep(api, [ONE]).still == {}


def test_a_cage_inside_the_cage_counts() -> None:
    """籠子自己再開的子籠子，識別碼是接在後面的；數字剛好開頭相同的不是。"""
    mine = cage_sid(ONE)
    assert belongs_to(mine, mine)
    assert belongs_to(f"{mine}-1-2-3-4", mine)
    assert not belongs_to(f"{mine}4", mine)
    assert not belongs_to("", mine)
    api = FakeApi({7: f"{mine}-1-2-3-4", 8: f"{mine}4"})
    assert _sweep(api, [ONE]).still == {ONE: ()}
    assert api.ended == [7]
    assert _sweep(api, [ONE]).still == {}


def test_what_was_just_found_is_never_called_clean() -> None:
    """子籠子的記號可能在別的名稱底下：結束不了的、一個接一個換的，也不能說乾淨（資安審查 M1）。"""
    child = f"{cage_sid(ONE)}-1-2-3-4"
    api = FakeApi({7: child}, stubborn={7}, nested=False)
    assert _sweep(api, [ONE, TWO]).still == {ONE: ("p7.exe（7）",)}

    class Replaced(FakeApi):
        def end(self, seen: Seen) -> None:
            super().end(seen)
            self.containers[seen.pid + 1] = child

    api = Replaced({7: child}, nested=False)
    for _ in range(3):
        assert _sweep(api, [ONE]).still == {ONE: ()}


def test_a_program_still_in_a_job_is_left_alone() -> None:
    """同一個籠子的另一件還在跑：它的程式不能被當成逃出去的。"""
    api = FakeApi({7: cage_sid(ONE), 8: cage_sid(ONE)})
    _sweep(api, [ONE], members=frozenset({8}))
    assert api.ended == [7]
    assert 8 in api.containers


def test_the_jobs_are_asked_after_the_list() -> None:
    """先列程序再問 Job：中間才開的程式不在清單上；反過來就會把它當成逃出去的。"""
    api = FakeApi({7: cage_sid(ONE)})

    def members() -> frozenset[int]:
        assert api.asked
        return frozenset({7})

    sweep(api, [ONE], members)
    assert api.ended == []


def test_a_program_that_hides_is_still_noticed() -> None:
    """把自己鎖住的看不到是誰，但 Windows 留著籠子的資料夾：還沒停乾淨，也不會去動別的程序。"""
    api = FakeApi({1: ""}, hidden={7: cage_sid(ONE), 5: "S-1-5-18"})
    seen = _sweep(api, [ONE, TWO])
    assert seen.still == {ONE: ()}
    assert api.ended == []


def test_windows_programs_nobody_can_look_at_do_not_matter() -> None:
    """鎖定畫面、UAC、別的使用者的服務：打不開，也不是我們的。"""
    assert _sweep(FakeApi(hidden={5: "system"}), [ONE]).still == {}


def test_what_cannot_be_ended_is_named() -> None:
    api = FakeApi({7: cage_sid(ONE), 8: cage_sid(TWO)}, stubborn={7})
    assert _sweep(api, [ONE, TWO]).still == {ONE: ("p7.exe（7）",), TWO: ()}
    assert _sweep(api, [ONE, TWO]).still == {ONE: ("p7.exe（7）",)}


def test_nothing_to_look_for_touches_nothing() -> None:
    api = FakeApi({7: cage_sid(ONE)})
    assert _sweep(api, []).still == {}
    assert (api.ended, api.asked) == ([], 0)


def test_one_that_goes_wrong_does_not_stop_the_rest() -> None:
    class Broken(FakeApi):
        def end(self, seen: Seen) -> None:
            if seen.pid == 7:
                raise OSError(5, "end")
            super().end(seen)

    api = Broken({7: cage_sid(ONE), 8: cage_sid(ONE)})
    assert _sweep(api, [ONE]).still == {ONE: ("p7.exe（7）",)}
    assert api.ended == [8]


def test_not_being_able_to_tell_is_not_clean() -> None:
    assert _sweep(FakeApi(unsure=True), [ONE]).still == {ONE: ()}


def test_not_being_able_to_look_is_not_clean() -> None:
    class Blind(FakeApi):
        def processes(self) -> list[Seen]:
            raise OSError(5, "processes")

    with pytest.raises(OSError, match="processes"):
        _sweep(Blind(), [ONE])
