"""Touka 資料夾的權限檢查（ADR-0353 PR 4a）.

這台電腦的別的帳號改得到 Touka 資料夾，就改得到 Touka 的程式、讀得到配對鑰匙，也就能叫小幫手
跑程式。所以權限太寬時不能開租約，開著的暫停。小幫手只看、只給人一行指令，不自己改權限。

- 看：Touka 資料夾、它的第一層、配對鑰匙那條路徑（``data`` 可能被搬到別處，從 Touka 回報的掛載
  位置找），以及每一層上層。第二層以下不走訪（ADR 的已知限制）。
- 可信的只有這個使用者、SYSTEM、Administrators；其他一律算太寬，包括這台電腦認不得的識別碼。
- 上層只看擁有者與連結：別人能把 Touka 的上層整個換掉不擋，換上來的資料夾擁有者會是他。
- 讀權限的系統呼叫由外面注入，這裡只有規則，CI 的 Linux 也能測。
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.paths import (
    anchor_of,
    check_segment_syntax,
    is_same_or_inside,
    join,
    normalize_folder,
    parts_of,
    same_path,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from touka_local.fsops import Clock, Fs

logger = logging.getLogger(__name__)

# 原因代碼，也是主視窗與租約列的說法（view.py）
FOLDER_OPEN: Final = "lease_folder_open"
FOLDER_OWNER: Final = "lease_folder_owner"
FOLDER_DRIVE: Final = "lease_folder_drive"
FOLDER_UNREADABLE: Final = "lease_folder_unreadable"
FOLDER_NO_KEY: Final = "lease_folder_no_key"
FOLDER_UNCHECKED: Final = "lease_folder_unchecked"
# 同時有好幾種時先說哪一種：確定有問題的在前，「還在檢查」最後
_ORDER: Final = (
    frozenset({FOLDER_OPEN, FOLDER_OWNER, FOLDER_DRIVE}),
    frozenset({FOLDER_UNREADABLE}),
    frozenset({FOLDER_NO_KEY}),
    frozenset({FOLDER_UNCHECKED}),
)

_SYSTEM: Final = "S-1-5-18"
_ADMINISTRATORS: Final = "S-1-5-32-544"
TRUSTED_INSTALLER: Final = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
# CREATOR OWNER、OWNER RIGHTS：指的是擁有者自己，擁有者另外看
_NOT_A_PERSON: Final = frozenset({"S-1-3-0", "S-1-3-4"})
_ALLOW: Final = 0
_DENY: Final = 1

_DATA_FOLDER: Final = "data"
# 和 Touka 的 local_bridge_pairing.py 相同（tests 核對）
_KEY_PARTS: Final = ("local_bridge", "pairing.json")
_FIXED: Final = "fixed"
# 第一層的項目最多列出幾個名稱
MAX_LISTED: Final = 5

LOOK_EVERY_SECONDS: Final = 600.0
LOOK_AGAIN_SECONDS: Final = 30.0
# 這麼久沒有新的結果就不算數：背景檢查卡住時，舊的「沒問題」不能一直有效
ANSWER_LASTS_SECONDS: Final = 1200.0
STUCK_AFTER_SECONDS: Final = 60.0

_SID: Final = re.compile(r"S(?:-\d+)+")
# 路徑只收這些和字母、數字（含中日韓文字）：PowerShell 把四種彎引號也當引號，不能只跳脫直的
_PLAIN_MARKS: Final = frozenset(" \\:._-()")


@dataclass(frozen=True)
class Access:
    """一個項目的擁有者與每一條權限（種類、識別碼）；沒有權限表是 None（誰都能做任何事）。"""

    owner: str
    entries: tuple[tuple[int, str], ...] | None


@dataclass(frozen=True)
class Verdict:
    """一次檢查的結果。``code`` 是 None 就是沒問題。"""

    code: str | None
    # 哪一個位置有問題
    path: str = ""
    # 多出來的是誰（識別碼；看不懂的種類是空字串）
    others: tuple[str, ...] = ()
    # 第一層有問題的項目名稱，與沒列出來的有幾個
    names: tuple[str, ...] = ()
    more: int = 0
    # 要收緊的是哪個資料夾，與給人貼的一行指令；None 是沒有（路徑特殊、整顆磁碟時只有資料夾）
    target: str | None = None
    command: str | None = None
    # 擁有者是 Administrators：要用系統管理員的 PowerShell 貼
    needs_admin: bool = False
    # 有問題的是上層資料夾
    above: bool = False


@dataclass(frozen=True)
class FolderCheck:
    """檢查要用的東西：都由外面注入，這裡不碰系統。"""

    touka_folder: str
    fs: Fs
    drive_type: Callable[[str], str]
    keeps_permissions: Callable[[str], bool]
    access: Callable[[str], Access]
    user: str
    # 這些位置本身和它們的上層不給收緊的指令
    never_tighten: Sequence[str]

    def look(self, mounts: Sequence[str] | None) -> Verdict:
        """看一次。``mounts`` 是 Touka 回報的掛載位置；還沒收到是 None。"""
        found = list(self._problems(mounts))
        for codes in _ORDER:
            for verdict in found:
                if verdict.code in codes:
                    return self._with_command(verdict)
        return Verdict(None)

    def _with_command(self, verdict: Verdict) -> Verdict:
        if verdict.target is None:
            return verdict
        command = tighten_command(verdict.target, self.user, self.never_tighten)
        return replace(verdict, command=command)

    # --- 看哪些 ---

    def _problems(self, mounts: Sequence[str] | None) -> Iterator[Verdict]:
        touka = self.touka_folder
        unusable = self._drive_problem(touka)
        if unusable is not None:
            yield unusable
            return
        yield from self._above(touka)
        yield from self._item(touka, target=touka)
        # 資料根先看：它給得出指令，第一層只列名稱
        yield from self._pairing_key(mounts)
        yield from self._first_level(touka)

    def _drive_problem(self, folder: str) -> Verdict | None:
        """磁碟不是本機固定的（讀了可能卡住），或不支援權限。"""
        anchor = anchor_of(folder)
        if self.drive_type(anchor) != _FIXED:
            return Verdict(FOLDER_UNREADABLE, folder)
        try:
            return None if self.keeps_permissions(anchor) else Verdict(FOLDER_DRIVE, folder)
        except OSError:
            return Verdict(FOLDER_UNREADABLE, folder)

    def _above(self, folder: str) -> Iterator[Verdict]:
        parts = parts_of(folder)
        for depth in range(1, len(parts)):
            yield from self._item(join(*parts[:depth]), above=True)

    def _first_level(self, touka: str) -> Iterator[Verdict]:
        """第一層的每一項。名稱可能是別人取的：只列出來，不給指令。"""
        try:
            names = self.fs.children(touka)
        except OSError:
            yield Verdict(FOLDER_UNREADABLE, touka)
            return
        found: list[Verdict] = []
        for name in names:
            path = join(touka, name)
            try:
                check_segment_syntax(name, allow_hidden=True)
            except Refused:
                # 一般路徑會被 Windows 改寫成別的項目，看到的不是它
                yield Verdict(FOLDER_UNREADABLE, path)
            else:
                found += self._item(path, may_vanish=True)
        yield from (verdict for verdict in found if verdict.code == FOLDER_UNREADABLE)
        for code in (FOLDER_OPEN, FOLDER_OWNER):
            items = [verdict for verdict in found if verdict.code == code]
            if items:
                yield Verdict(
                    code,
                    touka,
                    others=tuple(dict.fromkeys(sid for item in items for sid in item.others)),
                    names=tuple(parts_of(item.path)[-1] for item in items[:MAX_LISTED]),
                    more=max(0, len(items) - MAX_LISTED),
                )

    def _pairing_key(self, mounts: Sequence[str] | None) -> Iterator[Verdict]:
        """配對鑰匙那條路徑。找到幾份看幾份：搬走資料之後，舊位置可能還留著一份。"""
        own = join(self.touka_folder, _DATA_FOLDER)
        others = [mount for mount in mounts or () if not same_path(mount, own)]
        # 不是本機固定磁碟的不去讀（可能卡住）
        far = [m for m in others if self.drive_type(anchor_of(m)) != _FIXED]
        roots = [root for root in (own, *others) if root not in far and self._has_key(root)]
        if not roots:
            # 找到鑰匙的話，那些磁碟只是工作區之類，不擋
            if far:
                yield Verdict(FOLDER_UNREADABLE, far[0])
            else:
                yield Verdict(FOLDER_UNCHECKED if mounts is None else FOLDER_NO_KEY)
        for root in roots:
            unusable = self._drive_problem(root)
            if unusable is not None:
                yield unusable
                continue
            yield from self._above(root)
            for depth in range(len(_KEY_PARTS) + 1):
                yield from self._item(join(root, *_KEY_PARTS[:depth]), target=root)

    def _has_key(self, root: str) -> bool:
        try:
            return self.fs.lstat(join(root, *_KEY_PARTS)) is not None
        except OSError:
            # 讀不到也當作在這裡：接著看權限時會說是哪一項
            return True

    # --- 怎樣算有問題 ---

    def _item(
        self, path: str, *, target: str | None = None, above: bool = False, may_vanish: bool = False
    ) -> Iterator[Verdict]:
        """一個項目：不是連結、擁有者可信；不是上層的話，也沒有開放給別人。

        ``may_vanish``：列出來之後才不見的不算（``.env`` 是用暫存檔加改名寫的）。
        """
        access = None
        try:
            info = self.fs.lstat(path)
            gone = info is None
            if info is not None and not info.is_reparse:
                access = self.access(path)
        except OSError as exc:
            gone = isinstance(exc, FileNotFoundError)
        if gone and may_vanish:
            return
        if access is None:
            yield Verdict(FOLDER_UNREADABLE, path, above=above)
        elif access.owner not in {self.user, _SYSTEM, _ADMINISTRATORS, TRUSTED_INSTALLER}:
            yield Verdict(FOLDER_OWNER, path, above=above)
        elif not above and (others := self._others(access)) is not None:
            admin = access.owner == _ADMINISTRATORS
            yield Verdict(FOLDER_OPEN, path, others=others, target=target, needs_admin=admin)

    def _others(self, access: Access) -> tuple[str, ...] | None:
        """開放給哪些別人；沒有是 None。拒絕項目略過，不拿來抵銷；看不懂的種類算開放。"""
        if access.entries is None:
            return ()
        trusted = {self.user, _SYSTEM, _ADMINISTRATORS, *_NOT_A_PERSON}
        found = [
            sid if kind == _ALLOW else ""
            for kind, sid in access.entries
            if kind != _DENY and (kind != _ALLOW or sid not in trusted)
        ]
        return tuple(dict.fromkeys(found)) or None


def tighten_command(folder: str, user: str, never: Sequence[str]) -> str | None:
    """收緊一個資料夾的指令，貼到 Windows PowerShell：直接換掉整份權限，不管原本有誰。

    不用 ``icacls``：``/remove:g`` 遇到認不得的識別碼會整條失效；先 ``/reset`` 再收緊，會讓已經
    收緊過的資料夾先變回人人能改（2026-12-17 實測）。路徑有允許清單以外的字元、整顆磁碟、系統與
    使用者資料夾和它們的上層都不給。
    """
    try:
        # 掛載位置是 Touka 回報的：有 ``..`` 這種段落的，看起來和實際上不是同一個位置
        folder = normalize_folder(folder)
    except Refused:
        return None
    if (
        same_path(folder, anchor_of(folder))
        or not all(c.isalnum() or c in _PLAIN_MARKS for c in folder)
        or _SID.fullmatch(user) is None
        or any(is_same_or_inside(place, folder) for place in never)
    ):
        return None
    full = "".join(f"(A;OICI;FA;;;{who})" for who in (user, "SY", "BA"))
    return (
        "$s=New-Object Security.AccessControl.DirectorySecurity; "
        f"$s.SetSecurityDescriptorSddlForm('D:P{full}','Access'); "
        f"(New-Object IO.DirectoryInfo '{folder}').SetAccessControl($s)"
    )


@dataclass(frozen=True)
class _Answer:
    """最近一次真的看到的結果、那時的掛載位置與開始看的時間。一次換掉整個值。"""

    verdict: Verdict
    mounts: tuple[str, ...] | None
    at: float


class FolderWatch:
    """什麼時候看、結果留多久。

    租約每 0.3 秒、每次 poll 都會問（``problem``），所以只讀存好的結果，不當場看。
    """

    def __init__(
        self,
        *,
        look: Callable[[tuple[str, ...] | None], Verdict],
        mounts: Callable[[], tuple[str, ...] | None],
        clock: Clock,
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        self._look = look
        self._mounts = mounts
        self._clock = clock
        self._spawn = spawn
        self._lock = threading.Lock()
        self._answer: _Answer | None = None
        self._missed = False
        self._next_at = 0.0
        self._asked: tuple[str, ...] | None = None
        self._working_since: float | None = None

    @property
    def verdict(self) -> Verdict:
        """給主視窗顯示：最近一次的結果；還沒看過、或不算數了是「還沒檢查完」。"""
        answer = self._answer
        if (
            answer is None
            or self._clock() - answer.at > ANSWER_LASTS_SECONDS
            or answer.mounts != self._mounts()
        ):
            return Verdict(FOLDER_UNCHECKED)
        return answer.verdict

    def problem(self) -> str | None:
        """現在為什麼不能有租約；沒問題是 None。"""
        return self.verdict.code

    @property
    def working(self) -> bool:
        """背景正在看。"""
        return self._working_since is not None

    @property
    def stuck(self) -> bool:
        """背景看了很久還沒回來。"""
        since = self._working_since
        return since is not None and self._clock() - since > STUCK_AFTER_SECONDS

    def tick(self) -> None:
        """主視窗每一輪呼叫：該看就在背景看。"""
        if self.working:
            return
        mounts = self._mounts()
        if mounts != self._asked:
            # 掛載位置變了，舊的結果不算數：馬上看一次
            self._asked, self._next_at = mounts, 0.0
        if self._clock() < self._next_at:
            return
        self._working_since = self._clock()
        try:
            self._spawn(self._work)
        except RuntimeError:
            logger.exception("could not start checking the Touka folder")
            self._next_at = self._clock() + LOOK_AGAIN_SECONDS
            self._working_since = None

    def look_again(self) -> None:
        """人按了「重新檢查」：下一輪就看。"""
        self._next_at = 0.0

    def look_now(self) -> str | None:
        """按「開始租約」的當下在主視窗的執行緒看一次。讀不到一次就不能開。"""
        return self._look_once().code

    def _work(self) -> None:
        try:
            self._look_once()
        finally:
            self._working_since = None

    def _look_once(self) -> Verdict:
        started, mounts = self._clock(), self._mounts()
        try:
            verdict = self._look(mounts)
        except Exception:
            logger.exception("checking the Touka folder failed")
            verdict = Verdict(FOLDER_UNREADABLE)
        with self._lock:
            unreadable = verdict.code == FOLDER_UNREADABLE
            first_miss = unreadable and not self._missed
            self._missed = unreadable
            # 偶爾讀不到一次不算：留著上一次的結果（時間不更新），很快再看。
            # 背景和「開始租約」可能同時在看：比較早開始的不蓋掉比較晚的
            newer = self._answer is None or started >= self._answer.at
            if newer and not first_miss:
                self._answer = _Answer(verdict, mounts, started)
            soon = verdict.code is not None
            self._next_at = self._clock() + (LOOK_AGAIN_SECONDS if soon else LOOK_EVERY_SECONDS)
        return verdict
