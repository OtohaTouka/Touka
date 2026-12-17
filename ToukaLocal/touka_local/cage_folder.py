"""籠子的資料夾權限（ADR-0353 PR 4b）：識別碼、權限表、逐項設定與整理。

只有規則，系統呼叫在 ``cage_api.py``。每一項都用一個把手看清楚是什麼，再用**同一個把手**改：
路徑中途被換成連結時，改到的也只會是核對過的那一個。設定用不會往下傳的系統呼叫，還沒看過的
東西不會先被改到。
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from touka_local.errors import InUse, Refused
from touka_local.paths import same_path

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

# 打開一項的三種方式（要求哪些權限在 cage_api.py）
HOLD: Final = "hold"
CHECK: Final = "check"
CHANGE: Final = "change"
# 代表別的名稱的重新剖析點（junction、符號連結都是）：不往裡面走
NAME_SURROGATE: Final = 0x20000000
MAX_LEFT_NAMES: Final = 20
_MAX_LEFT_CHARS: Final = 200
_NAME_PREFIX: Final = "Touka.Cage."
_NAME: Final = re.compile(re.escape(_NAME_PREFIX) + r"[0-9a-f]{32}")
# 修改，不含改權限、改擁有者、刪子項；根目錄另外少了刪除，籠子刪不掉也改不了它的名字
_MODIFY: Final = "0x1301bf"
_MODIFY_ROOT: Final = "0x1201bf"


class Item(Protocol):
    """打開著的一項。"""

    final: str
    is_dir: bool
    tag: int
    volume: int
    file: int

    def links(self) -> int:
        """現在的硬連結數。"""

    def permissions(self) -> str:
        """擁有者與權限表（SDDL 的標準寫法）。"""

    def set_permissions(self, text: str) -> None:
        """換掉這一項的權限表，不往下傳。"""


class CageApi(Protocol):
    """要用到的系統呼叫。``open_item`` 遇到別人占著時丟 ``InUse``，其他錯誤丟 ``OSError``。"""

    def create_identity(self, name: str) -> str:
        """建身分，回傳識別碼；已經有了就失敗。"""

    def delete_identity(self, name: str) -> None:
        """刪身分；本來就沒有也算好了。"""

    def open_item(self, path: str, how: str) -> AbstractContextManager[Item]:
        """打開一項，不跟隨連結。"""

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱；名稱再長、結尾是點的也列得到。"""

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


def _below(path: str, rel: str, names: list[str]) -> list[tuple[str, str]]:
    return [(f"{path}\\{name}", f"{rel}\\{name}" if rel else name) for name in names]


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
                    if item.permissions() != wanted or (rel and item.final != path):
                        problem = "folder_busy"
        except InUse as exc:
            raise Refused("in_use", rel) from exc
        except OSError as exc:
            raise Refused("unreadable", rel) from exc
        if problem is not None:
            raise Refused(problem, rel)

    return check


def lock_folder(api: CageApi, folder: str, table: Table, step: Callable[[str], None]) -> None:
    """由上往下把每一項設成 ``table``。任何一項不對就停，丟 ``Refused``；已經設好的不改回去。

    資料夾設好才列裡面的：列完之後別的帳號已經進不來。
    """
    stack = [(folder, "")]
    while stack:
        path, rel = stack.pop()
        step(rel)
        try:
            with api.open_item(path, CHANGE) as item:
                if not rel and same_path(item.final, path):
                    path = item.final
                problem = "scan_changed" if item.final != path else _problem(item, table.owner)
                if problem is not None:
                    raise Refused(problem, rel)
                item.set_permissions(table.of(root=not rel, is_dir=item.is_dir))
                is_dir = item.is_dir
                if not is_dir and item.links() != 1:
                    raise Refused("hard_link", rel)
            if is_dir:
                stack += _below(path, rel, api.children(path))
        except OSError as exc:
            raise Refused("unreadable", rel) from exc


@dataclass
class _Tidy:
    """整理：能改的都改回收回版，改不到的記下來，不停。"""

    api: CageApi
    opened: Table
    closed: Table
    step: Callable[[str], None]
    names: list[str] = field(default_factory=list)
    count: int = 0
    # 檔案編號 → （硬連結數、看到的名稱）：全部看到了才知道沒有一個在外面
    linked: dict[tuple[int, int], tuple[int, list[tuple[str, str]]]] = field(default_factory=dict)

    def leave(self, rel: str) -> None:
        self.count += 1
        if len(self.names) < MAX_LEFT_NAMES:
            self.names.append(rel[:_MAX_LEFT_CHARS])

    def run(self, folder: str) -> None:
        stack = [(folder, "")]
        while stack:
            path, rel = stack.pop()
            self.step(rel)
            # 名稱與權限都是籠子留下的：任何一項出什麼錯，都不能讓其他的沒人整理
            try:
                if not rel:
                    with self.api.open_item(path, HOLD) as root:
                        path = root.final
                if self.one(path, rel):
                    stack += _below(path, rel, self.api.children(path))
            except (OSError, ValueError):
                self.leave(rel)
        for links, seen in self.linked.values():
            if len(seen) != links:
                for _path, rel in seen:
                    self.leave(rel)
                continue
            path, rel = seen[0]
            try:
                self.one(path, rel, all_inside=True)
            except (OSError, ValueError):
                self.leave(rel)

    def one(self, path: str, rel: str, *, all_inside: bool = False) -> bool:
        """整理一項；回傳要不要往裡面走。"""
        with self.api.open_item(path, CHANGE) as item:
            before = item.permissions()
            if item.final != path or owner_of(before) != self.closed.owner:
                self.leave(rel)
                return False
            links = 1 if item.is_dir else item.links()
            if links != 1 and not all_inside:
                _links, seen = self.linked.setdefault((item.volume, item.file), (links, []))
                seen.append((path, rel))
                return False
            shape = {"root": not rel, "is_dir": item.is_dir}
            item.set_permissions(self.closed.of(**shape))
            inside = item.is_dir and not item.tag & NAME_SURROGATE
            own = before not in (self.opened.of(**shape), self.closed.of(**shape))
        if own and not shape["is_dir"]:
            # 籠子自己開放過的檔：別人先打開了準備寫的話，權限改了也擋不住那一個
            with self.api.open_item(path, CHECK):
                pass
        return inside


def tidy_folder(
    api: CageApi, folder: str, opened: Table, closed: Table, step: Callable[[str], None]
) -> tuple[tuple[str, ...], int]:
    """籠子作廢之後，把它留下的東西改回收回版。回傳沒整理到的（前幾個名稱、總數）。

    連結改的是它自己，不往裡面走；籠子能在有內容的資料夾上設別種標籤來裝成連結，那種照樣往裡面走。
    """
    tidy = _Tidy(api=api, opened=opened, closed=closed, step=step)
    tidy.run(folder)
    return tuple(tidy.names), tidy.count
