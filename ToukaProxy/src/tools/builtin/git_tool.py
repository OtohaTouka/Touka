"""靈魂看 git 的工具 ``git``（ADR-0341 PR 4b）：status、diff、log、branches；只讀、不跑 git.

專案只來自 ctx／session（禁令 66 ③），過共用專案根閘門（``structural=True``）；讀取經
``services/git_read``，一次呼叫只讀一次（一個 ObjectStore，工作量上限才算數）。三種模式都直接放行
（``read_only``，不看 ``auth_level``，也不做別的核准），子代理（含只能看的）也能用。

輸出：檔名、分支、作者、commit 訊息與 diff 的每一行先跳脫不可印的字元（diff 留 tab），組到
``MAX_OUTPUT_BYTES`` 就停（後面反正會被截掉，跳脫在事件迴圈上做）；再在執行緒裡分段把疑似金鑰換成
``<redacted>``（不卡住 proxy；私鑰從開頭標記遮到最後），最後才截到 ``MAX_OUTPUT_BYTES``
（截斷點上的金鑰先整個遮掉）。``.env`` 類、私鑰類、Touka 密碼檔只說隱藏。
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.services import git_read
from src.services.isolation.policy import project_error, session_project_id
from src.services.project_root_gate import RootRefusal, check_project_root, root_refusal
from src.services.tool_errors import (
    INTERNAL_ERROR,
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    TIMEOUT_EXCEEDED,
    VALIDATION_ERROR,
    build_tool_error,
)
from src.utils.git_diff import MAX_DIFF_LINES, NO_NEWLINE
from src.utils.git_objects import GIT_OTHER_PROJECTS
from src.utils.hidden_text import escape_hidden
from src.utils.one_at_a_time import KeyBusyError, OneAtATime
from src.utils.presence import PARENT_IDENTITY
from src.utils.secrets import SecretScanIncompleteError, mask_found_secrets
from src.utils.time_utils import format_epoch_to_taipei

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

ACTIONS = ("status", "diff", "log", "branches")
MAX_OUTPUT_BYTES = 60 * 1024
# 遮金鑰時多看截斷點之後這麼多：截斷點上的金鑰先整個遮掉（先截的話，剩下的字比不到樣式，前面幾個字
# 會露出來）
MASK_LOOKAHEAD_BYTES = 8 * 1024
CUT_NOTE = "\n[output cut at 60 KB]"
_TIME_CHARS = len("2026-01-01 00:00")
# 金鑰樣式會用到的字：多看那段的尾端一串這種字，可能是切在中間的金鑰
_KEY_CHARS = re.compile(r"[A-Za-z0-9_.~+/=-]*")
_DIFF_CONTENT = (" ", "+", "-")  # diff 內容的行；hunk 標頭是 @@，沒有換行的標記是反斜線
# 畫面與工具共用 2 個名額：每個靈魂同時一個（同時跑的子代理佔不滿，ADR-0341 PR 2 的每人一個）
_PER_SOUL = OneAtATime()


def _name(text: str | None) -> str:
    """檔名、分支、worktree：連 tab、全形空白、表情符號的選擇符也跳脫."""
    return escape_hidden(text or "", name=True)


def _text(text: str | None) -> str:
    """作者、commit 訊息、diff 的行."""
    return escape_hidden(text or "")


def _when(epoch: int | None) -> str:
    """顯示的 commit 時間（台北）；沒有或換算不了（很遠的未來）是問號."""
    if not epoch:
        return "?"
    try:
        return format_epoch_to_taipei(epoch)[0][:_TIME_CHARS]
    except (OverflowError, OSError, ValueError):
        return "?"


def _commit_line(commit: git_read.CommitInfo) -> str:
    return f"{commit.short} {_when(commit.time)} {_text(commit.author)}: {_text(commit.subject)}"


def _fill(lines: list[str], more: Iterable[str]) -> list[str]:
    """把 ``more`` 一行一行接到 ``lines``，累計超過 ``MAX_OUTPUT_BYTES`` 字就停（不再組、不再跳脫）.

    停下來時整份的字數已超過上限（位元組只會更多），``_shown`` 一定會截並加上 ``CUT_NOTE``；
    沒組的行都在截斷點之後。
    """
    size = sum(len(line) + 1 for line in lines)
    items = iter(more)
    while size <= MAX_OUTPUT_BYTES + 1 and (line := next(items, None)) is not None:
        lines.append(line)
        size += len(line) + 1
    return lines


def _checked(state: str, reason: str | None) -> None:
    if state != git_read.OK:
        raise git_read.GitStateError(state, reason)


async def _status(root: str, _args: dict[str, Any]) -> list[str]:
    found = await git_read.status(root)
    _checked(found.state, found.reason)
    if found.detached:
        lines = [f"HEAD detached at {found.detached[: git_read.SHORT_ID]}"]
    else:
        at = f" at {_commit_line(found.head)}" if found.head else " (no commits yet)"
        lines = [f"On branch {_name(found.branch)}{at}"]
    if found.approximate:
        lines.append("Note: some settings or other projects' folders are not read; git may differ.")
    counts = found.counts
    lines.append(
        f"Staged {counts.get('staged', 0)}, unstaged {counts.get('unstaged', 0)}, untracked "
        f"{counts.get('untracked', 0)}, conflicts {counts.get('conflicts', 0)}."
    )
    if not found.untracked_listed:
        lines.append("New files are not listed: the ignore rules are over Touka's limit.")
    if found.files:
        lines.append("Files (XY path; X staged, Y working tree, . unchanged, ? untracked):")
        _fill(lines, (f"{f.staged}{f.worktree} {_name(f.path)}" for f in found.files))
    if found.truncated:
        lines.append(f"Only the first {git_read.MAX_STATUS_FILES} files are listed.")
    if found.recent_commits:
        lines.append("Recent commits:")
        _fill(lines, (_commit_line(c) for c in found.recent_commits))
    worktrees = (
        f"Worktree {_name(w.name)} on {_name(w.branch) or '?'} at {_name(w.path)}"
        for w in found.worktrees
    )
    return _fill(lines, worktrees)


async def _changed_files(root: str, staged: bool) -> list[str]:
    """沒給 path：列出有改動的檔（和 ``git diff --name-only`` 一樣不含新檔）.

    只能從 status 列出的前 ``MAX_STATUS_FILES`` 個檔裡挑（新檔也佔名額）：被截斷時明說可能還有。
    """
    found = await git_read.status(root)
    _checked(found.state, found.reason)
    which, limit = ("staged" if staged else "unstaged"), git_read.MAX_STATUS_FILES
    changed = [
        f.path for f in found.files if (f.staged if staged else f.worktree) not in {".", "?"}
    ]
    if not changed:
        if found.truncated:
            return [
                f"No {which} changes in the first {limit} files of the status; there may be more."
            ]
        return [f"No {which} changes."]
    header = f"Files with {which} changes (pass path to see one):"
    lines = _fill([header], (_name(path) for path in changed))
    if found.truncated:
        lines.append(f"Only the first {limit} files of the status were checked; there may be more.")
    return lines


def _diff_line(line: str, crlf: bool) -> str:
    if line == NO_NEWLINE:  # diff 自己的標記，原樣給（內容的行都以空白、+、- 開頭）
        return line
    line = line[:MAX_OUTPUT_BYTES]
    return _text(line.removesuffix("\r") if crlf else line)


async def _diff(root: str, args: dict[str, Any]) -> list[str]:
    staged = args.get("staged") is True
    path = args.get("path")
    if not path:
        return await _changed_files(root, staged)
    base, against, side = (
        (git_read.BASE_HEAD, git_read.AGAINST_INDEX, "staged: HEAD -> index")
        if staged
        else (git_read.BASE_INDEX, git_read.AGAINST_WORKTREE, "unstaged: index -> working tree")
    )
    found = await git_read.file_diff(
        root, path, base=base, against=against, max_lines=args.get("max_lines") or MAX_DIFF_LINES
    )
    lines = [f"{_name(found.path)}: {found.status} ({side})"]
    if found.hidden:
        return [*lines, "Content not shown: a secret-like file (.env, private key, credentials)."]
    if found.binary:
        return [*lines, "Binary file: no text diff."]
    if found.too_large:
        return [*lines, "Too large to compare (2,000 lines and 256 KiB per side at most)."]
    if found.status == "unchanged":
        return [*lines, "No changes."]
    lines.append(f"+{found.additions} -{found.deletions}")
    # 每行都是 CRLF 才拿掉 CR、整份說一次；只有部分行是（或改動只是加了 CR）就每個 CR 都寫出來
    content = [line for line in found.lines if line.startswith(_DIFF_CONTENT)]
    crlf = bool(content) and all(line.endswith("\r") for line in content)
    if crlf:
        lines.append("(CRLF line endings: the CR at the end of each line is not shown)")
    _fill(lines, (_diff_line(line, crlf) for line in found.lines))
    if found.truncated:
        lines.append(f"[diff cut at {args.get('max_lines') or MAX_DIFF_LINES} lines]")
    return lines


async def _log(root: str, args: dict[str, Any]) -> list[str]:
    found = await git_read.log(root, args.get("limit") or git_read.DEFAULT_LOG)
    return _fill([], (_commit_line(c) for c in found)) or ["No commits yet."]


async def _branches(root: str, _args: dict[str, Any]) -> list[str]:
    current, found = await git_read.branches(root)
    shown = (
        f"{'*' if name == current else ' '} {_name(name)} {oid[: git_read.SHORT_ID]}"
        for name, oid in found
    )
    lines = _fill([], shown)
    if current and current not in {name for name, _oid in found}:
        lines.append(f"* {_name(current)} (no commits yet)")
    return lines or ["No branches yet."]


_RUN: dict[str, Callable[[str, dict[str, Any]], Awaitable[list[str]]]] = {
    "status": _status,
    "diff": _diff,
    "log": _log,
    "branches": _branches,
}


def _state_error(exc: git_read.GitStateError) -> str:
    if exc.state == git_read.BAD_REQUEST:
        return build_tool_error(
            VALIDATION_ERROR,
            f"Bad {exc.reason}: give a file path inside the repository, with / between folders.",
            reason=exc.reason,
        )
    error_class, message = {
        git_read.NO_GIT: (RESOURCE_NOT_FOUND, "This project has no git repository."),
        git_read.TIMEOUT: (TIMEOUT_EXCEEDED, "Reading git took too long."),
    }.get(exc.state, (PERMISSION_DENIED, "Touka cannot read this repository."))
    if exc.reason == GIT_OTHER_PROJECTS:
        message = "That is in the project space, where other projects keep their own folders."
    return build_tool_error(error_class, message, state=exc.state, reason=exc.reason)


async def _project_root(
    kwargs: dict[str, Any], identity: AgentIdentity
) -> str | RootRefusal | None:
    """專案只來自 ctx 或 session 綁的專案（不收參數）；要過共用閘門。不能用時回原因或 None."""
    project_id = await session_project_id(kwargs.get("_ctx") or {}, kwargs.get("session_id"))
    if not project_id:
        return None
    verdict = await check_project_root(project_id, identity, structural=True)
    if verdict.reason or not verdict.root:
        return await root_refusal(project_id, verdict)
    return str(verdict.root)


def _soul_of(identity: AgentIdentity, ctx: Any) -> str:
    """名額算在誰頭上：子代理每次派出都有新的 agent_id，算在派它的靈魂頭上（伺服器寫的 ctx）."""
    parent = ctx.get(PARENT_IDENTITY) if ctx.get("subagent_run") is True else None
    return parent.agent_id if isinstance(parent, AgentIdentity) else identity.agent_id


def _shown(text: str) -> str:
    """遮金鑰再截到 ``MAX_OUTPUT_BYTES``（在執行緒裡跑）.

    超過上限時只遮前 ``MAX_OUTPUT_BYTES + MASK_LOOKAHEAD_BYTES``：截斷點上的金鑰整個在裡面，
    先遮掉才截。
    原本就超過上限的一定加 ``CUT_NOTE``（遮完變短也一樣：後面的行沒有組）。
    """
    data = text.encode("utf-8")
    if len(data) <= MAX_OUTPUT_BYTES:
        masked = mask_found_secrets(text)
        if len(masked.encode("utf-8")) <= MAX_OUTPUT_BYTES:
            return masked
    else:
        window = data[: MAX_OUTPUT_BYTES + MASK_LOOKAHEAD_BYTES].decode("utf-8", "ignore")
        masked = mask_found_secrets(window)
        if len(data) > MAX_OUTPUT_BYTES + MASK_LOOKAHEAD_BYTES:
            # 多看那段被切到：遮完後尾端那串像金鑰的字可能是切在金鑰中間、沒遮到的半把（前面遮掉
            # 很多時會整段被顯示），最多拿掉 8 KB（先遮才拿：拿掉的地方不會再切出新的半把）
            tail = _KEY_CHARS.match(masked[::-1]).end()
            masked = masked[: len(masked) - min(tail, MASK_LOOKAHEAD_BYTES)]
    keep = MAX_OUTPUT_BYTES - len(CUT_NOTE.encode("utf-8"))
    return masked.encode("utf-8")[:keep].decode("utf-8", "ignore") + CUT_NOTE


async def git(action: str = "", **kwargs: Any) -> str:
    """看這段對話的專案的 git：status、diff、log、branches（只讀）."""
    if action not in ACTIONS:
        return build_tool_error(
            VALIDATION_ERROR, "Use status, diff, log or branches.", reason="bad_action"
        )
    ctx, session_id = kwargs.get("_ctx") or {}, kwargs.get("session_id")
    if refused := await project_error(ctx, session_id):
        return refused
    identity = kwargs.get("identity")
    root = await _project_root(kwargs, identity) if isinstance(identity, AgentIdentity) else None
    if isinstance(root, RootRefusal):
        return root.as_tool_error()
    if root is None:
        # 上面兩個查詢讀不到時也回 None：和讀得到的對一遍，不說成沒有專案（ADR-0378）
        return await project_error(ctx, session_id, found=(None, None)) or build_tool_error(
            PERMISSION_DENIED,
            "This conversation has no project whose git can be read.",
            reason="no_project",
        )
    soul = _soul_of(identity, ctx)
    try:
        lines = await _PER_SOUL.run(soul, _RUN[action](root, kwargs))
    except (KeyBusyError, git_read.GitBusyError):
        return build_tool_error(
            INTERNAL_ERROR, "Git reading is busy.", suggestion="Retry once.", reason="busy"
        )
    except git_read.GitStateError as exc:
        return _state_error(exc)
    try:
        return await asyncio.to_thread(_shown, "\n".join(lines))
    except SecretScanIncompleteError:
        return build_tool_error(
            PERMISSION_DENIED,
            "The output was withheld: too many parts look like secrets.",
            reason="secret_scan",
        )
