"""專案 git 畫面端點的回應（ADR-0341 PR 2）.

欄位照 ``services/git_read`` 的結果，不多給：路徑與 commit 訊息原樣（可能有控制字元，畫面顯示時
跳脫）；隱藏的檔（``.env`` 類、私鑰、Touka 的密碼檔名）沒有內容、行數與編號。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GitCommitView(BaseModel):
    """一個 commit：``time`` 是 committer 的 epoch 秒，``author`` 只有名字."""

    id: str
    short: str
    subject: str
    time: int | None
    author: str


class GitWorktreeView(BaseModel):
    """repo 另外開的 worktree：分支讀不懂或 detached 時是 None；``path`` 只顯示."""

    name: str
    branch: str | None
    path: str


class GitHeadView(BaseModel):
    """頂列：``state`` 是 ok、no_git、unsupported、outside、too_large 或 timeout.

    ``state`` 不是 ok 時其他欄位是空的；``reason`` 是更細的原因（例如 ``git_zone``）。
    ``push_to_main``：照 repo 自己的設定，不帶參數的 ``git push`` 會推到 main 或 master。
    """

    state: str
    reason: str | None = None
    branch: str | None = None
    detached: str | None = None
    head: GitCommitView | None = None
    worktrees: list[GitWorktreeView] = Field(default_factory=list)
    push_to_main: bool = False


class GitFileView(BaseModel):
    """``staged``／``worktree`` 照 ``git status --porcelain=v2`` 的 XY；新檔兩個都是 ``?``."""

    path: str
    staged: str
    worktree: str


class GitStatusView(GitHeadView):
    """側欄：``files`` 依路徑排序、最多 500 個（``truncated``），``counts`` 是全部的.

    ``approximate``：repo 有 Touka 不讀的設定（換行轉換、include 等），可能和 git 算的不同；
    ``untracked_listed`` 是 False 時忽略規則太多，新檔不列。
    """

    recent_commits: list[GitCommitView] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    files: list[GitFileView] = Field(default_factory=list)
    truncated: bool = False
    approximate: bool = False
    untracked_listed: bool = True


class GitDiffView(BaseModel):
    """一個檔和上次 commit（或指定的 commit）比；``hash`` 是現在內容的編號.

    ``changed_since``：和請求帶的 ``expect`` 不同（看過之後又改了）。``hidden`` 時沒有內容。
    """

    path: str
    status: str
    binary: bool = False
    too_large: bool = False
    hidden: bool = False
    additions: int | None = None
    deletions: int | None = None
    lines: list[str] = Field(default_factory=list)
    truncated: bool = False
    changed_since: bool = False
    hash: str | None = None
