"""在籠子裡開程式的順序與核對（ADR-0353 PR 4c-2）。真的 Windows 呼叫換成假的。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import acl
from touka_local.cage_boot import start_line
from touka_local.cage_folder import cage_sid
from touka_local.cage_launch import (
    CAGE_DESK_RIGHTS,
    DEFAULT_DESK,
    INPUT_DESK,
    OFFLINE,
    ONLINE,
    STATION_RIGHTS,
    Desks,
    Launcher,
    Order,
    Started,
    TokenFacts,
    environment,
)
from touka_local.errors import Refused

if TYPE_CHECKING:
    from collections.abc import Callable

    from touka_local.cage_launch import JobLimits, Program

CAGE, OTHER = "Touka.Cage." + "1" * 32, "Touka.Cage." + "2" * 32
SID = cage_sid(CAGE)
ME, LOGON, APPS = "S-1-5-21-1-2-3-1001", "S-1-5-5-0-777", "S-1-15-2-1"
WINDOWS, LOCAL, FOLDER = "W:/Windows", "U:/Local", "G:/games"
PATCH = "U:/Local/ToukaLocal/cage-python"
ORDER = Order(CAGE, FOLDER, f"{FOLDER}/mine", "python -", "print('中')\n", network=True)

GOOD = TokenFacts(
    package=SID,
    capabilities=frozenset(ONLINE),
    integrity="S-1-16-4096",
    privileges=frozenset({23}),
    deny_only=frozenset({LOGON, "S-1-5-32-544"}),
    session=1,
    login="aa",
    elevated=False,
)
MYSELF = replace(GOOD, package="", capabilities=frozenset(), deny_only=frozenset())


class Note:
    """WinSta0 那一條的紀錄；``steps`` 和假的系統呼叫共用，看得出先後。"""

    def __init__(self, steps: list[str]) -> None:
        self.station = False
        self.steps = steps
        self.full = False

    def note_station(self, *, added: bool) -> None:
        if added and self.full:
            raise OSError(28, "disk full")
        self.steps.append(f"note {added}")
        self.station = added


@dataclass
class FakeApi:
    steps: list[str]
    me: TokenFacts = MYSELF
    theirs: TokenFacts = GOOD
    exempt: frozenset[str] = frozenset()
    station: list[bytes] = field(default_factory=lambda: [acl.allow(LOGON, 0xF037F)])
    desks: dict[int, bytes] = field(default_factory=dict)
    # 籠子的權杖去問，每一種東西得到什麼；別的都是零
    reach: dict[str, int] = field(
        default_factory=lambda: {"station": STATION_RIGHTS, "own": CAGE_DESK_RIGHTS}
    )
    inside: bool = True
    locked: bool = False
    jobs_work: bool = True
    open: set[int] = field(default_factory=set)
    program: Program | None = None
    limits: JobLimits | None = None

    def _new(self) -> int:
        handle = 100 + len(self.steps) + len(self.open) * 50
        self.open.add(handle)
        return handle

    def close(self, handle: int) -> None:
        self.open.remove(handle)

    def myself(self) -> TokenFacts:
        return self.me

    def my_logon(self) -> frozenset[str]:
        return frozenset({LOGON})

    def loopback_exempt(self) -> frozenset[str]:
        return self.exempt

    def memory(self) -> int:
        return 32 * 1024**3

    def windows_folder(self) -> str:
        return WINDOWS

    def drives(self) -> dict[str, str]:
        return {"C:": "\\Device\\One", "D:": "\\Device\\Two"}

    def make_desk(self, name: str, descriptor: bytes) -> int:
        self.steps.append("desk")
        assert name.startswith("Touka-")
        handle = self._new()
        self.desks[handle] = descriptor
        return handle

    def close_desk(self, desk: int) -> None:
        self.steps.append("close desk")
        del self.desks[desk]
        self.close(desk)

    def desk_security(self, desk: int | str) -> bytes | None:
        if isinstance(desk, int):
            return self.desks[desk]
        if desk == INPUT_DESK and self.locked:
            return None
        assert desk in (DEFAULT_DESK, INPUT_DESK)
        mask = 1 if desk == DEFAULT_DESK else 2
        return acl.descriptor(ME, acl.table([acl.allow(LOGON, mask)]))

    def station_security(self) -> bytes:
        return acl.descriptor(ME, acl.table(self.station))

    def set_station_security(self, descriptor: bytes) -> None:
        self.steps.append("station")
        table = acl.table_in(descriptor)
        assert table is not None
        self.station = acl.entries(table)

    def make_job(self, limits: JobLimits) -> int:
        self.steps.append("job")
        if not self.jobs_work:
            raise OSError(5, "job")
        self.limits = limits
        return self._new()

    def start(self, program: Program, job: int) -> Started:
        assert job in self.open
        self.steps.append("start")
        self.program = program
        return Started(self._new(), self._new(), self._new(), 4242)

    def in_job(self, process: int, job: int) -> bool:
        assert {process, job} <= self.open
        return self.inside

    def facts(self, process: int) -> TokenFacts:
        assert process in self.open
        self.steps.append("facts")
        return self.theirs

    def asking_token(self, process: int) -> int:
        assert process in self.open
        return self._new()

    def rights(self, token: int, descriptor: bytes, mapping: tuple[int, ...]) -> int:
        assert token in self.open
        return self.reach.get(self._what(descriptor, mapping), 0)

    def _what(self, descriptor: bytes, mapping: tuple[int, ...]) -> str:
        if mapping == acl.STATION_MAPPING:
            return "station"
        if descriptor in self.desks.values():
            return "own"
        rows = acl.entries(acl.table_in(descriptor) or b"")
        kinds = {
            (acl.allow(LOGON, 1),): "default",
            (acl.allow(LOGON, 2),): "screen",
            (acl.allow("S-1-1-0", 1), acl.allow(APPS, 1)): "all packages",
        }
        return kinds.get(tuple(rows), "other desktops")


@pytest.fixture
def steps() -> list[str]:
    return []


@pytest.fixture
def api(steps: list[str]) -> FakeApi:
    return FakeApi(steps)


@pytest.fixture
def note(steps: list[str]) -> Note:
    return Note(steps)


@pytest.fixture
def desks(api: FakeApi, note: Note) -> Desks:
    return Desks(api, note, ME)


@pytest.fixture
def launcher(api: FakeApi, desks: Desks, steps: list[str]) -> Launcher:
    return Launcher(
        api,
        desks=desks,
        trace=lambda sid: sid == SID or None,
        environ={"PATHEXT": ".EXE", "OPENAI_API_KEY": "secret", "programdata": "P:/Data"},
        local_app_data=LOCAL,
        patch=lambda: steps.append("patch") or PATCH,
    )


def _refused(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


def _none(_job: int) -> None:
    return None


# --- 開程式 ---


def test_the_job_is_handed_over_before_anything_starts(
    api: FakeApi, launcher: Launcher, steps: list[str]
) -> None:
    """從有程式的那一刻起就停得掉。"""
    launched = launcher.create(ORDER, lambda job: steps.append(f"took {job in api.open}"))
    order = [s for s in steps if not s.startswith(("note", "station"))]
    assert order == ["job", "took True", "desk", "patch", "start", "facts"]
    assert launched.container == SID
    assert {launched.token, *launched.started[:3]} <= api.open


def test_what_the_job_does_not_allow(api: FakeApi, launcher: Launcher) -> None:
    launcher.create(ORDER, _none)
    limits = api.limits
    assert limits is not None
    # 把手關掉就全部結束、行程數、沒處理的例外、記憶體、優先權；沒有「准許脫離」的 0x800、0x1000
    assert limits.flags == 0x2628
    assert (limits.processes, limits.screen) == (32, 0xFF)
    assert limits.memory == 30 * 1024**3


def test_what_is_started(api: FakeApi, launcher: Launcher) -> None:
    launcher.create(ORDER, _none)
    program = api.program
    assert program is not None
    assert program.path == f"{WINDOWS}\\System32\\cmd.exe"
    # 指令與位置都不在這一行，在環境變數裡，一字不差
    assert program.line == start_line(program.path)
    values = dict(one.split("=", 1) for one in program.environment.split("\0") if one)
    assert values["TOUKA_COMMAND"] == ORDER.command
    # Windows 規定要照名稱排，不分大小寫：不照的話，籠子裡改環境變數可能變成兩份
    assert list(values) == sorted(values, key=str.upper)
    # 兩邊一樣，籠子裡才比得起來
    assert program.folder == values["TOUKA_PLACE"] == ORDER.place
    # 有這個名稱的話，!CD! 就不是現在的位置
    assert "CD" not in {name.upper() for name in values}
    assert values["PYTHONPATH"] == PATCH
    assert program.desk.startswith("WinSta0\\Touka-")
    assert (program.container, program.capabilities) == (SID, ONLINE)
    assert program.given == ORDER.given.encode()
    assert "print" not in program.line + program.environment


def test_exactly_these_two_sets_of_capabilities() -> None:
    """要多給別的能力，先回到資安審查並問 Owner。"""
    registry_read = (
        "S-1-15-3-1024-1065365936-1281604716-3511738428-1654721687-432734479-"
        "3232135806-4053264122-3456934681"
    )
    assert OFFLINE == (registry_read,)
    assert ONLINE == ("S-1-15-3-1", registry_read)


@pytest.mark.parametrize("network", [True, False])
def test_the_folder_decides_whether_it_goes_online(
    api: FakeApi, launcher: Launcher, network: bool
) -> None:
    """給它的、開好之後核對的是同一份：多一個、少一個都不跑（ADR-0382）。"""
    right, wrong = (ONLINE, OFFLINE) if network else (OFFLINE, ONLINE)
    order = replace(ORDER, network=network)
    api.theirs = replace(GOOD, capabilities=frozenset(right))
    launcher.create(order, _none)
    assert api.program is not None
    assert api.program.capabilities == right
    api.theirs = replace(GOOD, capabilities=frozenset(wrong))
    assert _refused(lambda: launcher.create(order, _none)) == "run_not_caged"


@pytest.mark.parametrize("network", [None, 1, "yes"])
def test_anything_but_a_plain_yes_is_a_no(network: Any) -> None:
    assert replace(ORDER, network=network).capabilities == OFFLINE


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"me": replace(MYSELF, elevated=True)}, "run_elevated"),
        ({"exempt": frozenset({SID})}, "run_loopback"),
        ({"jobs_work": False}, "run_no_job"),
    ],
)
def test_it_does_not_even_begin(
    api: FakeApi, launcher: Launcher, change: dict[str, object], code: str
) -> None:
    for name, value in change.items():
        setattr(api, name, value)
    taken: list[int] = []
    assert _refused(lambda: launcher.create(ORDER, taken.append)) == code
    assert taken == []
    assert "start" not in api.steps


@pytest.mark.parametrize(
    "theirs",
    [
        replace(GOOD, package=""),
        replace(GOOD, package=cage_sid(OTHER)),
        replace(GOOD, capabilities=frozenset({*ONLINE, "S-1-15-3-3"})),
        replace(GOOD, capabilities=frozenset(ONLINE[:-1])),
        replace(GOOD, integrity="S-1-16-8192"),
        replace(GOOD, privileges=frozenset({23, 20})),
        replace(GOOD, deny_only=frozenset({"S-1-5-32-544"})),
        replace(GOOD, session=2),
        replace(GOOD, login="bb"),
        replace(GOOD, elevated=True),
    ],
)
def test_a_program_that_is_not_what_was_asked_for(
    api: FakeApi, launcher: Launcher, theirs: TokenFacts
) -> None:
    api.theirs = theirs
    taken: list[int] = []
    assert _refused(lambda: launcher.create(ORDER, taken.append)) == "run_not_caged"
    # 程序的把手都關了；Job 留給呼叫的人結束
    assert api.open == {*taken, *api.desks}


def _with_trace(api: FakeApi, desks: Desks, seen: bool | None) -> Launcher:
    return Launcher(
        api,
        desks=desks,
        trace=lambda _sid: seen,
        environ={},
        local_app_data=LOCAL,
        patch=lambda: PATCH,
    )


@pytest.mark.parametrize("seen", [False, None])
def test_without_a_trace_it_does_not_run(api: FakeApi, desks: Desks, seen: bool | None) -> None:
    """現在就看不到的話，之後會一直說「都沒了」。"""
    blind = _with_trace(api, desks, seen)
    assert _refused(lambda: blind.create(ORDER, _none)) == "run_not_caged"


def test_nothing_starts_without_the_patch(api: FakeApi, launcher: Launcher) -> None:
    def gone() -> str:
        raise Refused("gone")

    launcher._patch = gone
    taken: list[int] = []
    assert _refused(lambda: launcher.create(ORDER, taken.append)) == "gone"
    # Job 已經交出去，由呼叫的人收
    assert taken
    assert api.program is None


def test_outside_the_job_it_does_not_run(api: FakeApi, desks: Desks) -> None:
    api.inside = False
    fine = _with_trace(api, desks, seen=True)
    assert _refused(lambda: fine.create(ORDER, _none)) == "run_not_caged"


@pytest.mark.parametrize(
    "reach",
    [
        {"default": 1},
        {"screen": 0x20000},
        {"other desktops": 0x20041},
        {"all packages": 1},
        {"station": STATION_RIGHTS | 0x8},
        {"own": CAGE_DESK_RIGHTS | 0x8},
        {"own": CAGE_DESK_RIGHTS | 0x100},
        # 連自己的都問不到：問法有問題，前面的「碰不到」不能信
        {"station": 0},
        {"own": 0},
        {"station": 0, "own": 0},
    ],
)
def test_a_program_that_could_reach_the_users_screen(
    api: FakeApi, launcher: Launcher, reach: dict[str, int]
) -> None:
    api.reach |= reach
    assert _refused(lambda: launcher.create(ORDER, _none)) == "run_not_caged"


def test_the_same_question_again_while_it_runs(api: FakeApi, launcher: Launcher) -> None:
    """跑的期間有人改了桌面的權限、把籠子加進可以連回自己的名單：看得出來。鎖定畫面不算。"""
    launched = launcher.create(ORDER, _none)
    assert launcher.look_again(launched) is None
    api.locked = True
    assert launcher.look_again(launched) is None
    api.reach["default"] = 0x41
    assert launcher.look_again(launched) == "default desktop"
    del api.reach["default"]
    assert launcher.look_again(launched) is None
    api.exempt = frozenset({SID})
    assert launcher.look_again(launched) == "loopback"


def test_everything_is_closed_when_windows_fails(api: FakeApi, launcher: Launcher) -> None:
    def broken(_process: int) -> TokenFacts:
        raise OSError(5, "token")

    api.facts = broken  # type: ignore[method-assign]
    taken: list[int] = []
    with pytest.raises(OSError, match="token"):
        launcher.create(ORDER, taken.append)
    assert api.open == {*taken, *api.desks}


# --- 桌面與 WinSta0 ---


def test_the_entry_is_written_down_before_it_is_added(
    desks: Desks, api: FakeApi, steps: list[str]
) -> None:
    before = list(api.station)
    desks.enter(CAGE)
    assert steps == ["note True", "station", "desk"]
    assert api.station == [*before, acl.allow(ME, STATION_RIGHTS)]
    # 第二次不用再加，桌面也是同一個
    assert desks.enter(CAGE) == desks.enter(CAGE)
    assert steps == ["note True", "station", "desk"]


def test_nothing_is_added_when_it_cannot_be_written_down(
    desks: Desks, api: FakeApi, note: Note
) -> None:
    note.full = True
    before = list(api.station)
    with pytest.raises(OSError, match="disk full"):
        desks.enter(CAGE)
    assert api.station == before


def test_only_my_entry_is_taken_out(desks: Desks, api: FakeApi, steps: list[str]) -> None:
    before = list(api.station)
    desks.enter(CAGE)
    desks.enter(OTHER)
    assert len(api.desks) == 2
    # 別的程式在中間加了一條
    api.station.append(acl.allow("S-1-5-21-9-9-9-500", 0x1))
    desks.leave({OTHER})
    assert len(api.desks) == 1
    assert len(api.station) == 3
    desks.leave(set())
    assert api.desks == {}
    assert api.station == [*before, acl.allow("S-1-5-21-9-9-9-500", 0x1)]
    assert steps[-2:] == ["station", "note False"]


def test_a_desktop_that_does_not_close_keeps_nothing_else(desks: Desks, api: FakeApi) -> None:
    before = list(api.station)
    desks.enter(CAGE)
    desks.enter(OTHER)

    def stuck(_desk: int) -> None:
        raise OSError(170, "desktop")

    api.close_desk = stuck  # type: ignore[method-assign]
    desks.leave(set())
    assert api.station == before


def test_an_entry_that_was_there_before_stays(desks: Desks, api: FakeApi, note: Note) -> None:
    api.station.append(acl.allow(ME, STATION_RIGHTS))
    before = list(api.station)
    desks.enter(CAGE)
    desks.leave(set())
    assert api.station == before
    assert not note.station


def test_what_a_crash_left_is_taken_out(desks: Desks, api: FakeApi, note: Note) -> None:
    """上次加了就當掉：照紀錄拿掉。登出過的話已經沒有了，只清紀錄。"""
    before = list(api.station)
    note.station = True
    api.station.append(acl.allow(ME, STATION_RIGHTS))
    desks.leave(set())
    assert (api.station, note.station) == (before, False)
    note.station = True
    desks.leave(set())
    assert (api.station, note.station) == (before, False)


def test_a_desktop_with_other_rights_is_not_used(api: FakeApi, desks: Desks) -> None:
    """名稱剛好被別人先建了，或 Windows 改了權限：讀回來不一樣就不用。"""
    asked = api.make_desk

    def other(name: str, _descriptor: bytes) -> int:
        return asked(name, acl.descriptor(ME, acl.table([acl.allow(APPS, 0x1FF)])))

    api.make_desk = other  # type: ignore[method-assign]
    assert _refused(lambda: desks.enter(CAGE)) == "run_desktop"
    assert api.desks == {}


@pytest.mark.parametrize("error", [OSError(5, "desktop security"), ValueError("table")])
def test_a_desktop_we_cannot_check_is_closed(
    api: FakeApi, desks: Desks, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """讀不到權限就不用它，也要關掉：留著的話，小幫手重開之前都沒有人關得掉。"""

    def unreadable(_desk: int | str) -> bytes:
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(api, "desk_security", unreadable)
        with pytest.raises(type(error)):
            desks.enter(CAGE)
    assert (api.desks, api.open) == ({}, set())
    # 下一次讀得到就照常
    assert desks.enter(CAGE)[1] in api.desks


def test_a_desktop_is_never_used_twice(desks: Desks) -> None:
    first, _handle = desks.enter(CAGE)
    desks.leave(set())
    second, _handle = desks.enter(CAGE)
    assert first != second


# --- 環境變數 ---


def test_only_listed_variables_go_in() -> None:
    values = environment(
        ORDER,
        environ={
            "PATHEXT": ".EXE",
            "ProgramFiles(x86)": "P86",
            "OPENAI_API_KEY": "secret",
            "PATH": "G:/games",
            "PSModulePath": "U:/mine",
            "ComSpec": "G:/games/cmd.exe",
        },
        windows=WINDOWS,
        local_app_data=LOCAL,
        drives={"C:": "\\Device\\One"},
        patch=PATCH,
    )
    assert set(values) == {
        *("ProgramFiles(x86)", "SystemRoot", "windir", "ComSpec", "PATH", "PATHEXT"),
        "NoDefaultCurrentDirectoryInExePath",
        *("LOCALAPPDATA", "TEMP", "TMP", "APPDATA", "USERPROFILE", "HOME"),
        *("PYTHONPATH", "PYTHONIOENCODING", "UV_LINK_MODE", "PIP_CACHE_DIR", "UV_CACHE_DIR"),
        *("HF_TOKEN_PATH", "HF_HOME", "TORCH_HOME", "XDG_CACHE_HOME"),
        *("TOUKA_CACHE", "TOUKA_PLACE", "TOUKA_COMMAND", "TOUKA_DRIVES"),
    }
    assert "secret" not in "".join(values.values())
    # 資料夾裡放的同名程式蓋不過系統的；也沒有 WindowsApps
    assert all(part.startswith(WINDOWS) for part in values["PATH"].split(";"))
    # 叫 PowerShell 會得到「找不到」，不是開起來又當掉
    assert "powershell" not in str(values).casefold()
    # 這兩個不照抄：別的值會讓同一個指令跑到別的程式
    assert values["ComSpec"] == f"{WINDOWS}\\System32\\cmd.exe"
    assert values["PATHEXT"] == ".COM;.EXE;.BAT;.CMD"
    inner = f"{LOCAL}\\Packages\\{CAGE}\\AC"
    for name in ("TEMP", "PIP_CACHE_DIR", "UV_CACHE_DIR", "HF_TOKEN_PATH"):
        assert values[name].startswith(f"{inner}\\")
    # Windows 建好的，不用先建
    assert {values[name] for name in ("APPDATA", "USERPROFILE", "HOME")} == {inner}
    assert values["PIP_CACHE_DIR"] != f"{inner}\\pip", "和 pip 的設定同一個資料夾"
    # 幾十 GB 的模型放在使用者自己選的資料夾
    for name in ("HF_HOME", "TORCH_HOME", "XDG_CACHE_HOME"):
        assert values[name].startswith(f"{FOLDER}\\.touka-cache\\")
    assert (values["TOUKA_COMMAND"], values["TOUKA_PLACE"]) == (ORDER.command, ORDER.place)
    assert values["PYTHONPATH"] == PATCH
    assert values["TOUKA_DRIVES"] == "\\Device\\One=C:"
