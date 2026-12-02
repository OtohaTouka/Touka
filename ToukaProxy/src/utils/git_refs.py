"""讀 git 的 refs：HEAD、loose 與 packed-refs、分支清單、``.git`` 檔案的 gitdir、worktrees.

和 ``git_objects`` 一樣只讀不可信的資料、不跑 git，I/O 經 ``GitFiles``，錯誤是 ``GitReadError``。

主分支保護的前提在這裡：HEAD 只接受 ``ref: refs/heads/<合法名稱>``（detached 的編號只給畫面用），
讀分支時那個 ref 是符號 ref 就丟 ``GIT_SYMBOLIC``、是連結由 RM 丟 ``GIT_LINK``——不然
``refs/heads/alias`` 寫 ``ref: refs/heads/main`` 就能讓「改 alias」改到 main。名稱照
``git check-ref-format``，另外不能以 ``-`` 開頭。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.utils.git_objects import (
    GIT_INVALID,
    GIT_TOO_LARGE,
    GIT_UNSUPPORTED,
    GitReadError,
    check_oid,
    controlled,
)
from src.utils.repo_paths import is_repo_part, is_safe_part

if TYPE_CHECKING:
    from collections.abc import Iterator

    from src.utils.git_objects import GitFiles

GIT_SYMBOLIC = "git_symbolic_ref"
# ``.git`` 的狀態（``ResourceManager.git_dir_of``）；no_git、git_is_link 沿用 ``git_index``
GITDIR_OK = "ok"
GITDIR_OUTSIDE = "outside"  # gitdir 或 commondir 在專案根外（專案本身是別的 repo 的 worktree）
GITDIR_INVALID = "invalid"

MAX_REF_BYTES = 4096  # HEAD、loose ref、.git 檔案、commondir
MAX_PACKED_REFS_BYTES = 8 * 1024 * 1024
MAX_REFS = 10_000
MAX_REF_DEPTH = 16  # refs/heads 底下的資料夾層數
MAX_REF_NAME = 255
MAX_WORKTREES = 64
MAX_SHOWN_PATH = 1024

_HEADS = "refs/heads/"
_BAD_REF_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")
_LIST_SLACK = 2  # 列資料夾時多收幾項，才分得出「剛好」和「超過」
_WALK_PER_REF = 4  # 走 refs/heads 時看過的項目最多是 ref 上限的幾倍


@dataclass(frozen=True)
class Head:
    """HEAD：指分支時 ``branch`` 是名稱（不含 ``refs/heads/``），detached 時 ``detached`` 是編號."""

    branch: str | None
    detached: str | None


@dataclass(frozen=True)
class Worktree:
    """``worktrees/<名稱>``：分支（讀不懂或 detached 是 None）與 gitdir 指的位置（只顯示）."""

    name: str
    branch: str | None
    path: str


@dataclass(frozen=True)
class GitDirs:
    """專案的 git 資料夾：``state`` 是 ``ok`` 時才有段落（相對專案根）."""

    state: str
    git_dir: tuple[str, ...] = ()
    common_dir: tuple[str, ...] = ()


def is_branch_name(name: str) -> bool:
    """``refs/heads/<name>`` 是不是合法的 ref（``git check-ref-format``），另外不能以 ``-`` 開頭."""
    if not name or len(name.encode("utf-8", "surrogatepass")) > MAX_REF_NAME:
        return False
    if name.startswith("-") or name == "@" or "@{" in name or ".." in name:
        return False
    if _BAD_REF_CHARS.search(name) or name.endswith("."):
        return False
    parts = name.split("/")
    return all(part and not part.startswith(".") and not part.endswith(".lock") for part in parts)


def _usable_branch(name: str) -> bool:
    """合法的分支名稱，而且每一段在 Windows 上也是同一個檔名（loose、packed 都照這個列與讀）."""
    return is_branch_name(name) and all(is_safe_part(part) for part in name.split("/"))


def _single_line(data: bytes) -> str:
    """去掉結尾空白與換行（git 讀 ref 也是）的一行 UTF-8；多行、NUL、解不開都是 ``GIT_INVALID``."""
    text = data.rstrip(b" \t\r\n")
    if not text or b"\n" in text or b"\0" in text:
        raise GitReadError(GIT_INVALID)
    try:
        return text.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GitReadError(GIT_INVALID) from exc


def parse_head(data: bytes) -> Head:
    """HEAD 的內容；指分支以外的 ref 是 ``GIT_UNSUPPORTED``，名稱不合法是 ``GIT_INVALID``."""
    text = _single_line(data)
    if not text.startswith("ref:"):
        return Head(None, check_oid(text))
    target = text[len("ref:") :].lstrip(" \t")  # 冒號後的空白可有可無（照 git）
    if not target.startswith(_HEADS):
        raise GitReadError(GIT_UNSUPPORTED)
    name = target[len(_HEADS) :]
    if not is_branch_name(name):
        raise GitReadError(GIT_INVALID)
    return Head(name, None)


def parse_ref(data: bytes) -> str:
    """解析 loose ref 的內容（一個編號）；符號 ref 丟 ``GIT_SYMBOLIC``."""
    text = _single_line(data)
    if text.startswith("ref:"):
        raise GitReadError(GIT_SYMBOLIC)
    return check_oid(text)


def parse_packed_refs(data: bytes, *, max_refs: int = MAX_REFS) -> dict[str, str]:
    """``packed-refs``：完整名稱 → 編號；``#`` 開頭的說明與 ``^`` 開頭的 peeled 行略過."""
    refs: dict[str, str] = {}
    for name, oid in _packed_lines(data):
        refs[name] = oid
        if len(refs) > max_refs:
            raise GitReadError(GIT_TOO_LARGE)
    return refs


def _packed_lines(data: bytes) -> Iterator[tuple[str, str]]:
    """``packed-refs`` 逐行的（完整名稱, 編號）；只受檔案大小限制（讀單一分支用）."""
    previous = False
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r")
        if not line or line.startswith(b"#"):
            continue
        if line.startswith(b"^"):
            if not previous:
                raise GitReadError(GIT_INVALID)
            check_oid(line[1:].decode("ascii", "replace"))
            previous = False
            continue
        oid, _space, name = _single_line(line).partition(" ")
        if not name.startswith("refs/") or not is_branch_name(name[len("refs/") :]):
            raise GitReadError(GIT_INVALID)
        yield name, check_oid(oid)
        previous = True


def _location(data: bytes, prefix: str) -> str:
    """位置那一行：git 只去掉結尾的換行與 CR，還有其他空白（兩邊會讀到不同位置）就不猜."""
    text = _single_line(data)
    place = text[len(prefix) :]
    exact = data.rstrip(b"\r\n") == text.encode("utf-8")
    if not text.startswith(prefix) or not place or not exact or place[0] in " \t":
        raise GitReadError(GIT_INVALID)
    return place


@controlled
def parse_gitdir_file(data: bytes) -> str:
    """``.git`` 是檔案時的內容 ``gitdir: <位置>``."""
    return _location(data, "gitdir: ")


@controlled
def parse_commondir(data: bytes) -> str:
    """``commondir`` 的內容（相對 gitdir 或絕對的位置）."""
    return _location(data, "")


def resolve_inside(root: Path, base: tuple[str, ...], text: str) -> tuple[str, ...] | None:
    """``text``（絕對，或相對 ``root/base``）字面整理 ``..`` 後在 ``root`` 裡面時回段落，否則 None.

    只收開頭的 ``..``：呼叫端已確認 ``root/base`` 路上沒有連結，不會經連結走到別處；回來的段落
    還要由 RM 不跟隨連結地確認存在。專案根、不安全、像 8.3 短名的段落（``.git`` 可以）回 None。
    """
    candidate, steps = Path(text), Path(text).parts
    if ".." in steps[steps.count("..") :] or (candidate.drive and not candidate.root):
        return None  # 中間的 ..：前一段是連結時 git 走到別處；C:gd：git 看那顆磁碟的目前位置
    full = candidate if candidate.is_absolute() else root.joinpath(*base, candidate)
    normal = Path(os.path.normpath(full))
    if normal == root or not normal.is_relative_to(root):
        return None
    parts = normal.relative_to(root).parts
    return parts if all(part == ".git" or is_repo_part(part) for part in parts) else None


@controlled
def read_head(files: GitFiles, root: Path | str, git_dir: tuple[str, ...]) -> Head:
    """讀 gitdir 的 HEAD；沒有 HEAD 是 ``GIT_INVALID``."""
    data = files.git_read(root, (*git_dir, "HEAD"), MAX_REF_BYTES)
    if data is None:
        raise GitReadError(GIT_INVALID)
    return parse_head(data)


def _packed(files: GitFiles, root: Path | str, common: tuple[str, ...]) -> bytes:
    return files.git_read(root, (*common, "packed-refs"), MAX_PACKED_REFS_BYTES) or b""


@controlled
def read_branch(
    files: GitFiles, root: Path | str, common: tuple[str, ...], name: str
) -> str | None:
    """分支指的 commit：先看 loose、再看 packed-refs；都沒有（還沒有 commit）回 None.

    loose ref 是符號 ref 丟 ``GIT_SYMBOLIC``、是連結丟 ``GIT_LINK``（由 RM）。packed-refs 逐行找，
    ref 再多也讀得到（只受檔案大小限制）。
    """
    if not _usable_branch(name):
        raise GitReadError(GIT_INVALID)
    parts = tuple(name.split("/"))
    data = files.git_read(root, (*common, "refs", "heads", *parts), MAX_REF_BYTES)
    if data is not None:
        return parse_ref(data)
    found = None
    for ref, oid in _packed_lines(_packed(files, root, common)):
        found = oid if ref == _HEADS + name else found
    return found


def _loose_heads(
    files: GitFiles, root: Path | str, common: tuple[str, ...], max_refs: int
) -> dict[str, str]:
    """``refs/heads`` 底下的 loose ref（名稱 → 編號）；符號 ref、連結與不合法的名稱不列."""
    found: dict[str, str] = {}
    stack: list[tuple[str, ...]] = [()]
    walked = 0
    while stack:
        prefix = stack.pop()
        listed = (
            files.git_list(root, (*common, "refs", "heads", *prefix), max_refs + _LIST_SLACK) or []
        )
        walked += len(listed)
        if walked > _WALK_PER_REF * max_refs + _LIST_SLACK:  # 資料夾、略過的項目也算
            raise GitReadError(GIT_TOO_LARGE)
        for name, kind in listed:
            parts = (*prefix, name)
            if not is_safe_part(name):
                continue
            if kind == "dir" and len(parts) < MAX_REF_DEPTH:
                stack.append(parts)
            elif kind == "file" and _usable_branch("/".join(parts)):
                _add_loose(
                    files, (root, (*common, "refs", "heads", *parts)), found, "/".join(parts)
                )
            if len(found) > max_refs:
                raise GitReadError(GIT_TOO_LARGE)
    return found


def _add_loose(
    files: GitFiles, where: tuple[Path | str, tuple[str, ...]], found: dict[str, str], name: str
) -> None:
    data = files.git_read(*where, MAX_REF_BYTES)
    if data is None:
        return
    try:
        found[name] = parse_ref(data)
    except GitReadError as exc:
        if exc.reason != GIT_SYMBOLIC:
            raise


@controlled
def list_branches(
    files: GitFiles, root: Path | str, common: tuple[str, ...], *, max_refs: int = MAX_REFS
) -> list[tuple[str, str]]:
    """（分支名稱, 編號），依名稱排序；loose 蓋過 packed-refs；Windows 上不安全的名稱兩邊都不列."""
    branches = {
        name[len(_HEADS) :]: oid
        for name, oid in parse_packed_refs(_packed(files, root, common)).items()
        if name.startswith(_HEADS) and _usable_branch(name[len(_HEADS) :])
    }
    branches.update(_loose_heads(files, root, common, max_refs))
    if len(branches) > max_refs:
        raise GitReadError(GIT_TOO_LARGE)
    return sorted(branches.items())


def _worktree(files: GitFiles, root: Path | str, folder: tuple[str, ...], name: str) -> Worktree:
    branch = None
    head = files.git_read(root, (*folder, "HEAD"), MAX_REF_BYTES)
    try:
        branch = parse_head(head).branch if head is not None else None
    except GitReadError:
        branch = None
    gitdir = files.git_read(root, (*folder, "gitdir"), MAX_REF_BYTES)
    shown = gitdir.decode("utf-8", "replace").strip()[:MAX_SHOWN_PATH] if gitdir else ""
    if shown.endswith("/.git"):
        shown = shown[: -len("/.git")]
    return Worktree(name, branch, shown)


@controlled
def list_worktrees(
    files: GitFiles,
    root: Path | str,
    common: tuple[str, ...],
    *,
    max_worktrees: int = MAX_WORKTREES,
) -> list[Worktree]:
    """``<commondir>/worktrees/*``：只顯示，不檢查那些位置在不在."""
    listed = files.git_list(root, (*common, "worktrees"), max_worktrees + _LIST_SLACK) or []
    names = sorted(name for name, kind in listed if kind == "dir" and is_safe_part(name))
    if len(names) > max_worktrees:
        raise GitReadError(GIT_TOO_LARGE)
    return [_worktree(files, root, (*common, "worktrees", name), name) for name in names]
