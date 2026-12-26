"""籠子的資料夾權限（ADR-0353 PR 4b）：識別碼、權限表、逐項設定與整理。

只有規則，系統呼叫在 ``cage_api.py``。每一項都用一個把手看清楚是什麼，再用**同一個把手**改：
路徑中途被換成連結時，改到的也只會是核對過的那一個。設定用不會往下傳的系統呼叫，還沒看過的
東西不會先被改到。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from touka_local.errors import InUse, Refused
from touka_local.fsops import clear, place_files, previous_path
from touka_local.paths import is_too_long, same_path

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from contextlib import AbstractContextManager

logger = logging.getLogger(__name__)

# 打開一項的六種方式（要求哪些權限在 cage_api.py）
PEEK: Final = "peek"
LOOK: Final = "look"
HOLD: Final = "hold"
CHECK: Final = "check"
CHANGE: Final = "change"
READ: Final = "read"
# 代表別的名稱的重新剖析點（junction、符號連結都是）：不往裡面走
NAME_SURROGATE: Final = 0x20000000
MAX_LEFT_NAMES: Final = 20
_MAX_LEFT_CHARS: Final = 200
_NAME_PREFIX: Final = "Touka.Cage."
_NAME: Final = re.compile(re.escape(_NAME_PREFIX) + r"[0-9a-f]{32}")
# 修改，不含改權限、改擁有者、刪子項；根目錄另外少了刪除，籠子刪不掉也改不了它的名字
_MODIFY: Final = "0x1301bf"
_MODIFY_ROOT: Final = "0x1201bf"
# 讀與執行；「受限的應用程式套件」：籠子這種更緊的 AppContainer 都算
_READ: Final = "0x1200a9"
_RESTRICTED: Final = "S-1-15-2-2"
# 權限表裡的一條「允許」或「拒絕」：給誰
_ENTRY: Final = re.compile(r"\([AD];[^;()]*;[^;()]*;;;([^;()]+)\)")


class Item(Protocol):
    """打開著的一項。"""

    final: str
    is_dir: bool
    tag: int
    attributes: int
    volume: int
    file: int
    size: int

    def read(self, count: int) -> bytes:
        """接著讀下一段（用 ``READ`` 打開的才行）。"""

    def names(self, limit: int) -> list[str]:
        """資料夾裡的名稱，最多 ``limit`` 個（用 ``READ`` 打開的才行）。"""

    def links(self) -> int:
        """現在的硬連結數；打開之後被刪掉的是 0。"""

    def permissions(self) -> str:
        """擁有者與權限表（SDDL 的標準寫法）。"""

    def set_permissions(self, text: str) -> None:
        """換掉這一項的權限表，不往下傳。"""


class CageApi(Protocol):
    """要用到的系統呼叫。別人占著時丟 ``InUse``、碰到連結丟 ``Linked``，其他錯誤丟 ``OSError``。"""

    def create_identity(self, name: str) -> str:
        """建身分，回傳識別碼；已經有了就失敗。"""

    def delete_identity(self, name: str) -> None:
        """刪身分；本來就沒有也算好了。"""

    def open_item(
        self, path: str, how: str, inside: Item | None = None
    ) -> AbstractContextManager[Item]:
        """打開一項，不跟隨連結。有 ``inside`` 時從那個開著的資料夾往下找，路上也不經過連結。"""

    def children(self, path: str, limit: int | None = None) -> list[str]:
        """資料夾裡的名稱，最多 ``limit`` 個；名稱再長、結尾是點的也列得到。"""

    def canonical(self, text: str) -> str:
        """SDDL 的標準寫法，才能逐字比對。"""


def new_cage_name() -> str:
    """籠子的名稱。隨機的：刪掉之後不會再有同一個識別碼。"""
    return _NAME_PREFIX + secrets.token_hex(16)


def is_cage_name(name: object) -> bool:
    """是小幫手取的名稱：紀錄被改過時，不會拿別的 App 的名稱去刪。"""
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def cage_sid(name: str) -> str:
    """Windows 從名稱算識別碼的方式（2026-12-17 和本機登錄的 115 個比對過）。"""
    digest = hashlib.sha256(name.lower().encode("utf-16-le")).digest()
    parts = (str(int.from_bytes(digest[at : at + 4], "little")) for at in range(0, 28, 4))
    return "S-1-15-2-" + "-".join(parts)


@dataclass(frozen=True)
class Table:
    """根目錄、裡面的資料夾、裡面的檔案各該是什麼權限（含擁有者）。"""

    root: str
    folder: str
    file: str

    @property
    def owner(self) -> str:
        """擁有者的寫法。"""
        return owner_of(self.root)

    def of(self, *, root: bool, is_dir: bool) -> str:
        """這一項該有的權限。"""
        if root:
            return self.root
        return self.folder if is_dir else self.file


def owner_of(text: str) -> str:
    """``O:<擁有者>D:…`` 的擁有者。"""
    return text.removeprefix("O:").partition("D:")[0]


def permission_table(user: str, name: str | None, canonical: Callable[[str], str]) -> Table:
    """只有使用者、系統、系統管理員和這個籠子；``name`` 是 None 就是收回版。

    裡面的項目標成沿用的：之後新建的檔、人在檔案總管按「啟用繼承」，結果都和這裡一字不差。
    """
    sid = None if name is None else cage_sid(name)

    def text(kind: str, flags: str, *caged: tuple[str, str]) -> str:
        entries = [(flags, "FA", who) for who in (user, "SY", "BA")]
        if sid is not None:
            entries += [(cage_flags, rights, sid) for cage_flags, rights in caged]
        listed = "".join(f"(A;{f};{rights};;;{who})" for f, rights, who in entries)
        return canonical(f"O:{user}D:{kind}{listed}")

    return Table(
        # 根目錄自己那一條和往下傳的那一條分開：自己那一條沒有刪除
        root=text("PAI", "OICI", ("", _MODIFY_ROOT), ("OICIIO", _MODIFY)),
        folder=text("AI", "OICIID", ("OICIID", _MODIFY)),
        file=text("AI", "ID", ("ID", _MODIFY)),
    )


def walk(folder: str, visit: Callable[[str, str], list[str]]) -> None:
    """由上往下看每一項；``visit``（路徑, 相對路徑）回傳要再看的裡面的名稱。

    只留名稱，路徑用到才組：籠子能做出又深又多的檔，全部的路徑都留著會撐爆記憶體。
    """
    trail = [("", visit(folder, ""))]
    while trail:
        if not trail[-1][1]:
            trail.pop()
            continue
        name = trail[-1][1].pop()
        rel = "\\".join([*(above for above, _names in trail[1:]), name])
        trail.append((name, visit(f"{folder}\\{rel}", rel)))


def _problem(item: Item, owner: str) -> str | None:
    if item.tag:
        return "link"
    if not item.is_dir and item.links() != 1:
        return "hard_link"
    return None if owner_of(item.permissions()) == owner else "not_yours"


def item_check(
    api: CageApi, owner: str, expected: Table | None = None
) -> Callable[[str, str], None]:
    """走訪時每一項多看一次：連結、擁有者、有沒有程式開著準備寫；``expected`` 有給就比權限。

    開著寫的要先擋：收緊之前就打開的檔，權限改了照樣寫得進去。
    """

    def check(path: str, rel: str) -> None:
        try:
            with api.open_item(path, CHECK) as item:
                problem = _problem(item, owner)
                if problem is None and expected is not None:
                    wanted = expected.of(root=not rel, is_dir=item.is_dir)
                    if item.permissions() != wanted or item.final != path:
                        problem = "folder_busy"
        except InUse as exc:
            raise Refused("in_use", rel) from exc
        except OSError as exc:
            raise Refused("unreadable", rel) from exc
        if problem is not None:
            raise Refused(problem, rel)

    return check


@dataclass
class Progress:
    """開放做到哪裡：每一項之前叫 ``step``；``changed`` 是已經改掉權限的項數。"""

    step: Callable[[str], None]
    changed: int = 0


def lock_folder(api: CageApi, folder: str, table: Table, progress: Progress) -> None:
    """由上往下把每一項設成 ``table``。任何一項不對就停，丟 ``Refused``；已經設好的不改回去。

    ``folder`` 是拿著根目錄的把手問到的最終路徑。資料夾設好才列裡面的：列完之後別的帳號已經進不來。
    """

    def visit(path: str, rel: str) -> list[str]:
        progress.step(rel)
        try:
            with api.open_item(path, CHANGE) as item:
                problem = "scan_changed" if item.final != path else _problem(item, table.owner)
                if problem is not None:
                    raise Refused(problem, rel)
                item.set_permissions(table.of(root=not rel, is_dir=item.is_dir))
                progress.changed += 1
                is_dir = item.is_dir
                if not is_dir and item.links() != 1:
                    raise Refused("hard_link", rel)
            return api.children(path) if is_dir else []
        except OSError as exc:
            raise Refused("unreadable", rel) from exc

    walk(folder, visit)


def given_to_others(text: str, opened: Table) -> bool:
    """開放給使用者、系統、這個籠子以外的誰；看不懂的寫法也算。``opened`` 是能用時該有的權限。"""
    known = {*_ENTRY.findall(opened.root), "OW", "CO"}
    rest = _ENTRY.sub(lambda found: "" if found[1] in known else found[0], text)
    return "(" in rest or "NO_ACCESS_CONTROL" in rest


@dataclass
class _Tidy:
    """整理：能改的都改成收回版，要人知道的記下來，不停。

    名稱與權限都是籠子留下的：任何一項出什麼錯，都不能讓其他的沒人整理。
    """

    api: CageApi
    opened: Table
    closed: Table
    names: list[str] = field(default_factory=list)
    count: int = 0
    # 有別的名稱的檔 → 在裡面看到幾個名稱；第二次走過的改成 0（改好了）或 -1（外面也有）
    linked: dict[tuple[int, int], int] = field(default_factory=dict)

    def leave(self, rel: str) -> None:
        self.count += 1
        if len(self.names) < MAX_LEFT_NAMES:
            self.names.append(rel[:_MAX_LEFT_CHARS])

    def close(self, item: Item, rel: str) -> None:
        """改成收回版。連結改的是它自己；指到別處的、開放過給別人的（可能還拿著把手）要說。"""
        before = item.permissions()
        item.set_permissions(self.closed.of(root=not rel, is_dir=item.is_dir))
        if item.tag & NAME_SURROGATE or given_to_others(before, self.opened):
            self.leave(rel)

    def visit(self, path: str, rel: str) -> list[str]:
        try:
            with self.api.open_item(path, CHANGE) as item:
                if item.final != path or owner_of(item.permissions()) != self.closed.owner:
                    self.leave(rel)
                    return []
                if not item.is_dir and item.links() != 1:
                    number = item.volume, item.file
                    self.linked[number] = self.linked.get(number, 0) + 1
                    return []
                self.close(item, rel)
                inside = item.is_dir and not item.tag & NAME_SURROGATE
            return self.api.children(path) if inside else []
        except (OSError, ValueError):
            self.leave(rel)
            return []

    def visit_linked(self, path: str, rel: str) -> list[str]:
        """再走一次，只管有別的名稱的檔：全部的名稱都在裡面才改，少一個就表示外面也有。"""
        try:
            with self.api.open_item(path, CHANGE) as item:
                if item.final != path or item.tag & NAME_SURROGATE:
                    return []
                number = item.volume, item.file
                seen = 0 if item.is_dir else self.linked.get(number, 0)
                if seen and item.links() == seen:
                    self.close(item, rel)
                    self.linked[number] = 0
                elif seen:
                    self.leave(rel)
                    self.linked[number] = -1
                inside = item.is_dir
            return self.api.children(path) if inside else []
        except (OSError, ValueError):
            # 第一次就打不開的已經記過；這次才打不開的，裡面的檔會算成沒有走到
            return []


def tidy_folder(
    api: CageApi, folder: str, opened: Table, closed: Table
) -> tuple[tuple[str, ...], int]:
    """籠子作廢之後，把它留下的東西改成收回版。回傳要人知道的（前幾個名稱、總數）。

    ``folder`` 是拿著根目錄的把手問到的最終路徑。籠子能在有內容的資料夾上設別種標籤來裝成連結，
    那種照樣往裡面走。
    """
    tidy = _Tidy(api=api, opened=opened, closed=closed)
    walk(folder, tidy.visit)
    if tidy.linked:
        walk(folder, tidy.visit_linked)
        # 第二次沒有走到的：名稱不知道搬去哪了
        tidy.count += sum(seen > 0 for seen in tidy.linked.values())
    return tuple(tidy.names), tidy.count


def place_to_run(api: CageApi, path: str) -> str:
    """要跑的位置現在真的是資料夾、不是連結，就在那裡；回磁碟上真的那個寫法。"""
    with contextlib.suppress(OSError):
        if not is_too_long(path):
            with api.open_item(path, LOOK) as item:
                if item.is_dir and not item.tag and same_path(item.final, path):
                    return item.final
    raise Refused("run_no_subfolder")


class SharedFolder:
    """全部的籠子都只能讀的資料夾，裡面剛好只有這幾個檔（ADR-0353 PR 4c-2）。

    放的是公開的程式碼，沒有秘密。多一個檔都不行：Python 會先載入這裡的，蓋過標準的模組。
    核對過就一直開著，到小幫手結束：籠子不能改寫，也不能「不分享」地占住它。每次重新打開的話，籠子
    裡的程式可以讓那一步一直等，別的籠子跟著停擺。
    """

    def __init__(self, api: CageApi, folder: Path, user: str, files: Mapping[str, bytes]) -> None:
        """``files`` 是檔名與內容。"""
        self._api, self._folder, self._user, self._files = api, folder, user, files
        self._held = contextlib.ExitStack()
        self._where = ""

    def ready(self) -> str:
        """核對過的位置；要跑之前叫，一次一個。不對就整個重放，還是不對就不跑。"""
        if not self._where:
            try:
                self._where = self._hold()
            except (OSError, Refused) as exc:
                # 第一次要跑時本來就還沒有
                if self._folder.exists():
                    logger.warning(
                        "putting back the files every caged program reads: %s", _why(exc)
                    )
                self._where = self._put_back()
        return self._where

    def _put_back(self) -> str:
        try:
            place_files(self._folder, self._files)
            # 剛放好的沿用上一層的權限，籠子還讀不到；設好才讀得到
            with self._api.open_item(str(self._folder), LOOK) as item:
                final = item.final
            lock_folder(self._api, final, self._table(), Progress(lambda _rel: None))
            where = self._hold()
        except (OSError, Refused) as exc:
            logger.warning("the files every caged program reads are not in place: %s", _why(exc))
            raise Refused("run_patch_folder") from exc
        # 換下來的籠子還讀得到；刪不掉就等下次重放
        with contextlib.suppress(OSError):
            clear(previous_path(self._folder))
        return where

    def _table(self) -> Table:
        people = (("FA", self._user), ("FA", "SY"), ("FA", "BA"), (_READ, _RESTRICTED))

        def text(kind: str, flags: str) -> str:
            listed = "".join(f"(A;{flags};{rights};;;{who})" for rights, who in people)
            return self._api.canonical(f"O:{self._user}D:{kind}{listed}")

        # 裡面只有檔案，沒有資料夾
        inside = text("AI", "ID")
        return Table(root=text("PAI", "OICI"), folder=inside, file=inside)

    def _hold(self) -> str:
        """每一項先開著再看；全部對才留著。"""
        table = self._table()

        def wrong(item: Item, path: str, wanted: str) -> str:
            if item.permissions() != wanted or item.final != path:
                return "permissions"
            return _problem(item, table.owner) or ""

        with contextlib.ExitStack() as held:
            root = held.enter_context(self._api.open_item(str(self._folder), HOLD))
            why = wrong(root, root.final, table.root)
            for name, data in self._files.items():
                path = f"{root.final}\\{name}"
                item = held.enter_context(self._api.open_item(path, CHECK))
                why = why or wrong(item, path, table.file)
                if not why and Path(root.final, name).read_bytes() != data:
                    why = "content"
            if not why and sorted(self._api.children(root.final)) != sorted(self._files):
                why = "more files"
            if why:
                raise Refused("scan_changed", why)
            self._held = held.pop_all()
            return root.final


def _why(exc: OSError | Refused) -> str:
    """寫進紀錄檔的原因：不帶路徑與內容。"""
    return f"{exc.code} {exc.detail}" if isinstance(exc, Refused) else type(exc).__name__
