"""靈魂看 git 的工具 ``git``（ADR-0341 PR 4b）：status、diff、log、branches；只讀、不跑 git.

專案只來自 ctx／session（禁令 66 ③），過共用專案根閘門（``structural=True``）；讀取經
``services/git_read``，一次呼叫只讀一次（一個 ObjectStore，工作量上限才算數）。三種模式都直接放行
（``read_only``，不看 ``auth_level``，也不做別的核准），子代理（含只能看的）也能用。

輸出：檔名、分支、作者、commit 訊息與 diff 的每一行先跳脫不可印的字元（diff 留 tab），整份截到
``MAX_OUTPUT_BYTES``，再在執行緒裡分段把疑似金鑰換成 ``<redacted>``（不卡住 proxy）；``.env`` 類、
私鑰類、Touka 密碼檔只說隱藏。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.services import git_read
from src.services.isolation.policy import session_project_id
from src.services.project_root_gate import check_project_root
from src.services.tool_errors import (
    INTERNAL_ERROR,
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    TIMEOUT_EXCEEDED,
    VALIDATION_ERROR,
    build_tool_error,
)
from src.utils.git_diff import MAX_DIFF_LINES
from src.utils.hidden_text import escape_hidden
from src.utils.one_at_a_time import KeyBusyError, OneAtATime
from src.utils.secrets import SecretScanIncompleteError, mask_found_secrets
from src.utils.time_utils import format_epoch_to_taipei

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

ACTIONS = ("status", "diff", "log", "branches")
DEFAULT_LOG = 20
MAX_OUTPUT_BYTES = 60 * 1024
CUT_NOTE = "\n[output cut at 60 KB]"
_TIME_CHARS = len("2026-01-01 00:00")
# 畫面與工具共用 2 個名額：每個靈魂同時一個（同時跑的子代理佔不滿，ADR-0341 PR 2 的每人一個）
_PER_SOUL = OneAtATime()


def _name(text: str | None) -> str:
    """檔名、分支、worktree：連 tab、全形空白、表情符號的選擇符也跳脫."""
    return escape_hidden(text or "", name=True)


def _text(text: str | None) -> str:
    """作者、commit 訊息、diff 的行."""
    return escape_hidden(text or "")


def _commit_line(commit: git_read.CommitInfo) -> str:
    when = format_epoch_to_taipei(commit.time)[0][:_TIME_CHARS] if commit.time else "?"
    return f"{commit.short} {when} {_text(commit.author)}: {_text(commit.subject)}"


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
        lines.append("Note: this repo has settings Touka does not apply; git may show differently.")
    counts = found.counts
    lines.append(
        f"Staged {counts.get('staged', 0)}, unstaged {counts.get('unstaged', 0)}, untracked "
        f"{counts.get('untracked', 0)}, conflicts {counts.get('conflicts', 0)}."
    )
    if not found.untracked_listed:
        lines.append("New files are not listed: the ignore rules are over Touka's limit.")
    if found.files:
        lines.append("Files (XY path; X staged, Y working tree, . unchanged, ? untracked):")
        lines += [f"{f.staged}{f.worktree} {_name(f.path)}" for f in found.files]
    if found.truncated:
        lines.append(f"Only the first {git_read.MAX_STATUS_FILES} files are listed.")
    if found.recent_commits:
        lines += ["Recent commits:", *(_commit_line(c) for c in found.recent_commits)]
    lines += [
        f"Worktree {_name(w.name)} on {_name(w.branch) or '?'} at {_name(w.path)}"
        for w in found.worktrees
    ]
    return lines


async def _changed_files(root: str, staged: bool) -> list[str]:
    """沒給 path：列出有改動的檔（和 ``git diff --name-only`` 一樣不含新檔）."""
    found = await git_read.status(root)
    _checked(found.state, found.reason)
    names = [
        _name(f.path) for f in found.files if (f.staged if staged else f.worktree) not in {".", "?"}
    ]
    which = "staged" if staged else "unstaged"
    if not names:
        return [f"No {which} changes."]
    return [f"Files with {which} changes (pass path to see one):", *names]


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
    size, crlf = 0, False
    for line in found.lines:  # 超過上限就不用再跳脫（最後整份還會再截一次）
        if size > MAX_OUTPUT_BYTES:
            break
        crlf |= line.endswith("\r")
        lines.append(_text(line[:MAX_OUTPUT_BYTES].removesuffix("\r")))
        size += len(lines[-1])
    if crlf:
        lines.insert(2, "(CRLF line endings: the CR at the end of each line is not shown)")
    if found.truncated:
        lines.append(f"[diff cut at {args.get('max_lines') or MAX_DIFF_LINES} lines]")
    return lines


async def _log(root: str, args: dict[str, Any]) -> list[str]:
    found = await git_read.log(root, args.get("limit") or DEFAULT_LOG)
    return [_commit_line(c) for c in found] or ["No commits yet."]


async def _branches(root: str, _args: dict[str, Any]) -> list[str]:
    current, found = await git_read.branches(root)
    lines = [f"{'*' if name == current else ' '} {_name(name)} {oid[: git_read.SHORT_ID]}"
             for name, oid in found]  # fmt: skip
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
    return build_tool_error(error_class, message, state=exc.state, reason=exc.reason)


async def _project_root(kwargs: dict[str, Any], identity: AgentIdentity) -> str | None:
    """專案只來自 ctx 或 session 綁的專案（不收參數）；要過共用閘門."""
    project_id = await session_project_id(kwargs.get("_ctx") or {}, kwargs.get("session_id"))
    if not project_id:
        return None
    verdict = await check_project_root(project_id, identity, structural=True)
    return None if verdict.reason or not verdict.root else str(verdict.root)


def _cut(text: str) -> str:
    data = text.encode("utf-8")
    if len(data) <= MAX_OUTPUT_BYTES:
        return text
    keep = MAX_OUTPUT_BYTES - len(CUT_NOTE.encode("utf-8"))
    return data[:keep].decode("utf-8", "ignore") + CUT_NOTE


async def git(action: str = "", **kwargs: Any) -> str:
    """看這段對話的專案的 git：status、diff、log、branches（只讀）."""
    if action not in ACTIONS:
        return build_tool_error(
            VALIDATION_ERROR, "Use status, diff, log or branches.", reason="bad_action"
        )
    identity = kwargs.get("identity")
    root = await _project_root(kwargs, identity) if isinstance(identity, AgentIdentity) else None
    if root is None:
        return build_tool_error(
            PERMISSION_DENIED,
            "This conversation has no project whose git can be read.",
            reason="no_project",
        )
    try:
        lines = await _PER_SOUL.run(identity.agent_id, _RUN[action](root, kwargs))
    except (KeyBusyError, git_read.GitBusyError):
        return build_tool_error(
            INTERNAL_ERROR, "Git reading is busy.", suggestion="Retry once.", reason="busy"
        )
    except git_read.GitStateError as exc:
        return _state_error(exc)
    try:
        return await asyncio.to_thread(mask_found_secrets, _cut("\n".join(lines)))
    except SecretScanIncompleteError:
        return build_tool_error(
            PERMISSION_DENIED,
            "The output was withheld: too many parts look like secrets.",
            reason="secret_scan",
        )
