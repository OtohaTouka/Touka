"""在籠子裡開一個程式：順序、核對、桌面的進出（ADR-0353 PR 4c-2）。

系統呼叫在 ``cage_launch_api.py``。順序不能換：先建 Job 並交出去（這之後開的程式都停得掉），再把
程式建成暫停的，用**它自己的權杖**當場問 Windows 碰得到什麼，全部對了才回傳；恢復執行由呼叫的人在
鎖裡做。任何一步不對就丟 ``Refused``，Job 留給呼叫的人結束。

擋住使用者桌面的是登入識別碼降級：籠子和桌面的權限表原本都認它。降級之後籠子連 WinSta0 也進不去，
所以跑的期間替使用者本人加一條窄的，沒有籠子在跑時拿掉。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol

from touka_local import acl
from touka_local.cage_boot import start_line
from touka_local.cage_folder import cage_sid
from touka_local.errors import Refused

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

logger = logging.getLogger(__name__)

DEFAULT_DESK: Final = "Default"
INPUT_DESK: Final = "input"
# 籠子在 WinSta0 最多能做的：和 Windows 給每個籠子的一樣，不能建桌面、不能改它
STATION_RIGHTS: Final = 0x20327
# 籠子在自己的桌面：讀、建視窗與選單、列舉、寫。沒有攔鍵盤、側錄、切換畫面
CAGE_DESK_RIGHTS: Final = 0x200C7
# 桌面的讀取、WinSta0 的列舉桌面：剛好都是最低的那一位
_READ: Final = 0x1
_SYSTEM: Final = "S-1-5-18"
_EVERYONE: Final = "S-1-1-0"
_ALL_PACKAGES: Final = "S-1-15-2-1"
_LOW: Final = "S-1-16-4096"
# SeChangeNotifyPrivilege：略過走訪，每個人都有
_PASS_THROUGH: Final = 23
_GIB: Final = 1024**3
MAX_PROCESSES: Final = 32
PIPE_BYTES: Final = 64 * 1024

# Job：關掉就全部結束、行程數上限、沒處理的例外就結束、記憶體上限、優先權
_JOB_FLAGS: Final = 0x2000 | 0x8 | 0x400 | 0x200 | 0x20
_BELOW_NORMAL: Final = 0x4000
# 外面的視窗、剪貼簿讀寫、系統設定、顯示設定、全域 atom、桌面、登出關機
_JOB_SCREEN: Final = 0xFF


def _capability(name: str) -> str:
    """Windows 從名稱算「能力」識別碼的方式（2026-12-17 A 批實測過）。"""
    digest = hashlib.sha256(name.upper().encode("utf-16-le")).digest()
    parts = (str(int.from_bytes(digest[at : at + 4], "little")) for at in range(0, 32, 4))
    return "S-1-15-3-1024-" + "-".join(parts)


# 讀登錄檔（沒有它連 Python 都開不了）；可以上網的資料夾多一個。只有這兩種組合（ADR-0382）。
# 要多給別的，先回到資安審查並問 Owner：PowerShell 還要兩個（登記事件記錄、叫用 COM），2026-12-19
# 決定先不給
OFFLINE: Final = (_capability("registryRead"),)
ONLINE: Final = ("S-1-15-3-1", *OFFLINE)


@dataclass(frozen=True)
class TokenFacts:
    """一個權杖裡要核對的每一項。"""

    package: str
    capabilities: frozenset[str]
    integrity: str
    privileges: frozenset[int]
    deny_only: frozenset[str]
    session: int
    login: str
    elevated: bool


@dataclass(frozen=True)
class JobLimits:
    """Job 的限制；設完讀回來要一樣。"""

    flags: int
    processes: int
    priority: int
    memory: int
    screen: int


@dataclass(frozen=True)
class Program:
    """要開的程式；``given`` 是先放進標準輸入的內容。"""

    path: str
    line: str
    folder: str
    environment: str
    desk: str
    container: str
    capabilities: tuple[str, ...]
    given: bytes
    pipe_bytes: int


class Started(NamedTuple):
    """建好的程式：程序、第一條執行緒、讀輸出的管線（都是把手），與程序編號。"""

    process: int
    thread: int
    output: int
    pid: int


class LaunchApi(Protocol):
    """開程式要用的系統呼叫；做不到都丟 ``OSError``。"""

    def close(self, handle: int) -> None:
        """關把手。"""

    def myself(self) -> TokenFacts:
        """小幫手自己的權杖。"""

    def my_logon(self) -> frozenset[str]:
        """這次登入的識別碼。"""

    def loopback_exempt(self) -> frozenset[str]:
        """哪些籠子可以連回這台電腦自己。"""

    def memory(self) -> int:
        """實體記憶體有多少。"""

    def windows_folder(self) -> str:
        """Windows 資料夾。"""

    def drives(self) -> dict[str, str]:
        """磁碟代號 → 裝置名稱。"""

    def make_desk(self, name: str, descriptor: bytes) -> int:
        """建一個看不見的桌面。"""

    def close_desk(self, desk: int) -> None:
        """關桌面。"""

    def desk_security(self, desk: int | str) -> bytes | None:
        """桌面的權限；現在的畫面連小幫手都打不開時是 None。"""

    def station_security(self) -> bytes:
        """WinSta0 的權限。"""

    def set_station_security(self, descriptor: bytes) -> None:
        """換掉 WinSta0 的權限表。"""

    def make_job(self, limits: JobLimits) -> int:
        """建 Job；限制讀回來不一樣就失敗。"""

    def start(self, program: Program, job: int) -> Started:
        """建好、暫停著、已經在 Job 裡。"""

    def in_job(self, process: int, job: int) -> bool:
        """這個程序在這個 Job 裡。"""

    def facts(self, process: int) -> TokenFacts:
        """這個程序的權杖。"""

    def asking_token(self, process: int) -> int:
        """拿來問「碰得到什麼」的權杖複本。"""

    def rights(self, token: int, descriptor: bytes, mapping: tuple[int, ...]) -> int:
        """拿這個權杖去開，最多得到哪些權利。"""


class StationNote(Protocol):
    """WinSta0 那一條是不是我們加的：先落盤才改。"""

    @property
    def station(self) -> bool:
        """加了，還沒拿掉。"""

    def note_station(self, *, added: bool) -> None:
        """記下來；寫不進去丟 ``OSError``。"""


@dataclass(frozen=True)
class Order:
    """要跑的一件：哪個籠子、開放的資料夾、在裡面的哪裡跑、指令、給它讀的內容、能不能上網。"""

    cage: str
    folder: str
    place: str
    command: str
    given: str
    network: bool

    @property
    def capabilities(self) -> tuple[str, ...]:
        """給它的和開好之後核對的，都用這一份。"""
        return ONLINE if self.network is True else OFFLINE


@dataclass(frozen=True)
class Launched:
    """核對過、還暫停著的程式。``token`` 留著之後再問一次。"""

    started: Started
    token: int
    desk: int
    container: str


class Desks:
    """籠子的桌面（一個籠子一個）與 WinSta0 那一條。呼叫的人拿著「啟動」鎖。"""

    def __init__(self, api: LaunchApi, note: StationNote, user: str) -> None:
        self._api = api
        self._note = note
        self._user = user
        self._mine = acl.allow(user, STATION_RIGHTS)
        # 籠子的名稱 →（桌面的名稱、把手）
        self._open: dict[str, tuple[str, int]] = {}

    def enter(self, cage: str) -> tuple[str, int]:
        """讓這個籠子有桌面可以用；回傳（名稱、把手）。"""
        self._let_in()
        if cage not in self._open:
            # 每次都用新的隨機名稱，不沿用；權限讀回來要和要求的一樣
            name = f"Touka-{secrets.token_hex(8)}"
            rows = [
                acl.allow(self._user, acl.DESK_RIGHTS[-1]),
                acl.allow(_SYSTEM, acl.DESK_RIGHTS[-1]),
                acl.allow(cage_sid(cage), CAGE_DESK_RIGHTS),
            ]
            desk = self._api.make_desk(name, acl.descriptor(self._user, acl.table(rows)))
            same = False
            try:
                same = _rows_of(self._api.desk_security(desk)) == rows
            finally:
                # 不一樣或讀不到都不用它；它不在名單上，之後沒有人會關
                if not same:
                    with contextlib.suppress(OSError):
                        self._api.close_desk(desk)
            if not same:
                raise Refused("run_desktop")
            self._open[cage] = (name, desk)
        return self._open[cage]

    def leave(self, in_use: Collection[str]) -> None:
        """沒有程式在跑的籠子關掉桌面；一個都沒有時拿掉 WinSta0 那一條。"""
        for cage in [name for name in self._open if name not in in_use]:
            _name, desk = self._open.pop(cage)
            # 一個關不掉，別的照樣要關、WinSta0 那一條照樣要拿掉
            with contextlib.suppress(OSError):
                self._api.close_desk(desk)
        if in_use or not self._note.station:
            return
        security = self._api.station_security()
        rows = _rows_of(security)
        if rows is not None and self._mine in rows:
            rows.remove(self._mine)
            self._api.set_station_security(acl.with_table(security, acl.table(rows)))
        self._note.note_station(added=False)

    def _let_in(self) -> None:
        security = self._api.station_security()
        rows = _rows_of(security)
        if rows is None:
            raise Refused("run_desktop")
        # 已經有一模一樣的：是我們加的就不用再加；不是的話，不加也不拿
        if self._mine in rows:
            return
        self._note.note_station(added=True)
        rows.append(self._mine)
        self._api.set_station_security(acl.with_table(security, acl.table(rows)))
        if _rows_of(self._api.station_security()) != rows:
            raise Refused("run_desktop")


def _rows_of(security: bytes | None) -> list[bytes] | None:
    table = None if security is None else acl.table_in(security)
    return None if table is None else acl.entries(table)


class Launcher:
    """開程式，與跑的期間再看一次。"""

    def __init__(
        self,
        api: LaunchApi,
        *,
        desks: Desks,
        trace: Callable[[str], bool | None],
        environ: Mapping[str, str],
        local_app_data: str,
        patch: Callable[[], str],
    ) -> None:
        self._api = api
        self._desks = desks
        self._trace = trace
        self._environ = environ
        self._local = local_app_data
        # 放 Python 補丁的資料夾：籠子只能讀，每次要跑之前核對
        self._patch = patch

    def create(self, order: Order, take_job: Callable[[int], None]) -> Launched:
        """照順序建好並核對；``take_job`` 在開任何程式之前拿到 Job。"""
        container = cage_sid(order.cage)
        me = self._api.myself()
        if me.elevated:
            raise Refused("run_elevated")
        if container in self._api.loopback_exempt():
            raise Refused("run_loopback")
        try:
            memory = max(_GIB, self._api.memory() - 2 * _GIB)
            job = self._api.make_job(
                JobLimits(_JOB_FLAGS, MAX_PROCESSES, _BELOW_NORMAL, memory, _JOB_SCREEN)
            )
        except OSError as exc:
            # 小幫手自己在別人的 Job 裡時建不起來：不能拿掉限制來湊合
            raise Refused("run_no_job") from exc
        take_job(job)
        name, desk = self._desks.enter(order.cage)
        started = self._api.start(self._program(order, container, name), job)
        held = [started.process, started.thread, started.output]
        try:
            facts, my_logon = self._api.facts(started.process), self._api.my_logon()
            problem = wrong_token(facts, container, order.capabilities, me, my_logon)
            if not self._api.in_job(started.process, job):
                problem = "job"
            held.append(self._api.asking_token(started.process))
            # 之後靠這個看它是不是都沒了：現在一定要真的看得到，不然以後永遠會說「乾淨」
            # （服務的工作階段剛好有同一個籠子留下的也算數；那種要它也沒了才會說乾淨）
            if self._trace(container) is not True:
                problem = "trace"
            problem = problem or self._reaches(held[-1], desk)
        except BaseException:
            self._drop(held)
            raise
        if problem is not None:
            self._drop(held)
            logger.warning("a program in a cage was not what it should be: %s", problem)
            raise Refused("run_not_caged")
        return Launched(started, held[-1], desk, container)

    def _drop(self, handles: list[int]) -> None:
        for handle in handles:
            self._api.close(handle)

    def look_again(self, launched: Launched) -> str | None:
        """跑的期間固定再看一次；有問題回是哪一項。"""
        if launched.container in self._api.loopback_exempt():
            return "loopback"
        return self._reaches(launched.token, launched.desk)

    def _reaches(self, token: int, desk: int) -> str | None:
        """用籠子的權杖當場問：使用者的桌面一定是什麼都不行。比的是結果，不是權限表的寫法。"""
        ask, station = self._api.rights, self._api.station_security()
        table = acl.table_in(station)
        if table is None:
            return "station"
        screens = {
            "default desktop": self._api.desk_security(DEFAULT_DESK),
            # 鎖定畫面、UAC 的畫面連小幫手都打不開，籠子也打不開
            "screen": self._api.desk_security(INPUT_DESK),
            # 別的程式照預設權限建的桌面
            "other desktops": acl.with_table(station, acl.desktop_default(table)),
        }
        # 開放給「所有應用程式套件」的東西（Windows 裡很多），這種更緊的籠子拿不到
        rows = [acl.allow(who, 1) for who in (_EVERYONE, _ALL_PACKAGES)]
        if ask(token, acl.descriptor(_SYSTEM, acl.table(rows)), acl.DESK_RIGHTS):
            return "less privileged"
        for name, security in screens.items():
            if security is not None and ask(token, security, acl.DESK_RIGHTS):
                return name
        own = self._api.desk_security(desk)
        # 這兩個一定要碰得到一點：什麼都問不到的話，上面那幾項也不算數
        rights = ask(token, station, acl.STATION_MAPPING)
        if rights & ~STATION_RIGHTS or not rights & _READ:
            return "station"
        rights = 0 if own is None else ask(token, own, acl.DESK_RIGHTS)
        if rights & ~CAGE_DESK_RIGHTS or not rights & _READ:
            return "own desktop"
        return None

    def _program(self, order: Order, container: str, desk: str) -> Program:
        windows = self._api.windows_folder()
        path = f"{windows}\\System32\\cmd.exe"
        values = environment(
            order,
            environ=self._environ,
            windows=windows,
            local_app_data=self._local,
            drives=self._api.drives(),
            patch=self._patch(),
        )
        # Windows 規定照名稱排，不分大小寫
        names = sorted(values, key=str.upper)
        return Program(
            path=path,
            line=start_line(path),
            folder=order.place,
            environment="".join(f"{name}={values[name]}\0" for name in names) + "\0",
            desk=f"WinSta0\\{desk}",
            container=container,
            capabilities=order.capabilities,
            given=order.given.encode(),
            pipe_bytes=PIPE_BYTES,
        )


def wrong_token(
    facts: TokenFacts,
    container: str,
    capabilities: tuple[str, ...],
    me: TokenFacts,
    my_logon: frozenset[str],
) -> str | None:
    """哪一項不對；全對是 None。"""
    checks = {
        "package": facts.package == container,
        "capabilities": facts.capabilities == frozenset(capabilities),
        "integrity": facts.integrity == _LOW,
        "privileges": facts.privileges <= {_PASS_THROUGH},
        "logon": bool(my_logon) and my_logon <= facts.deny_only,
        "session": (facts.session, facts.login) == (me.session, me.login),
        "elevated": not facts.elevated,
    }
    return next((name for name, fine in checks.items() if not fine), None)


# 從小幫手自己的環境照抄的：系統的位置與硬體，沒有秘密
_COPIED: Final = (
    "SystemDrive",
    "ProgramData",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "CommonProgramFiles",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "NUMBER_OF_PROCESSORS",
    "OS",
)
# 名單放在資料夾裡的模型快取；資料夾與 .gitignore 由 Python 補丁建
CACHE_FOLDER: Final = ".touka-cache"


def environment(
    order: Order,
    *,
    environ: Mapping[str, str],
    windows: str,
    local_app_data: str,
    drives: Mapping[str, str],
    patch: str,
) -> dict[str, str]:
    """整份環境變數自己組；使用者的一律不帶（裡面常有金鑰）。"""
    system = f"{windows}\\System32"
    # Windows 替這個籠子建好的資料夾：刪身分時一起清掉
    home = f"{local_app_data}\\Packages\\{order.cage}\\AC"
    cache = f"{order.folder}\\{CACHE_FOLDER}"
    given = {name.upper(): value for name, value in environ.items()}
    copied = {name: given[name.upper()] for name in _COPIED if name.upper() in given}
    return copied | {
        "SystemRoot": windows,
        "windir": windows,
        "ComSpec": f"{system}\\cmd.exe",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        # 只有系統的。cmd 預設先跑目前資料夾裡同名的程式：關掉，要寫 .\名稱
        "PATH": ";".join((system, windows, f"{system}\\Wbem")),
        "NoDefaultCurrentDirectoryInExePath": "1",
        # 沒有它開不了程式：Windows 用它把籠子的暫存資料夾指到 home 裡
        "LOCALAPPDATA": local_app_data,
        "TEMP": f"{home}\\Temp",
        "TMP": f"{home}\\Temp",
        "APPDATA": home,
        "USERPROFILE": home,
        "HOME": home,
        "PYTHONPATH": patch,
        "PYTHONIOENCODING": "utf-8",
        # 硬連結會讓資料夾不能重新開放
        "UV_LINK_MODE": "copy",
        # 不能叫 pip、uv：那是它們放設定的資料夾
        "PIP_CACHE_DIR": f"{home}\\pip-cache",
        "UV_CACHE_DIR": f"{home}\\uv-cache",
        "HF_TOKEN_PATH": f"{home}\\huggingface-token",
        "HF_HOME": f"{cache}\\huggingface",
        "TORCH_HOME": f"{cache}\\torch",
        "XDG_CACHE_HOME": f"{cache}\\cache",
        "TOUKA_CACHE": cache,
        "TOUKA_PLACE": order.place,
        "TOUKA_COMMAND": order.command,
        "TOUKA_DRIVES": ";".join(f"{device}={letter}" for letter, device in drives.items()),
    }
