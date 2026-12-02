"""在沙盒跑真的 git（和讀 git 的結果比對用），不受開發機的設定影響.

不讀使用者與系統的 git 設定（``GIT_CONFIG_GLOBAL`` 指到沙盒裡的空檔、``GIT_CONFIG_NOSYSTEM``、
``HOME`` 指沙盒），清掉會改變 repo 位置的 ``GIT_*`` 環境變數；每次執行另外關掉 hook
（指到空資料夾）、簽章、範本與 fsmonitor，免得跑到開發機的 hook 或程式。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
from src.services import execution_broker

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path

GIT = shutil.which("git")
_CLEARED = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_TEMPLATE_DIR",
    "GIT_CEILING_DIRECTORIES",
)


@dataclass(frozen=True)
class RealGit:
    """``git -C <repo> <設定> <參數>``；``settings`` 是每次都加的 ``-c`` 設定."""

    exe: str
    settings: tuple[str, ...]

    def __call__(self, repo: Path, *args: str, **kwargs: Any) -> subprocess.CompletedProcess:
        """在 ``repo`` 跑一次；``kwargs`` 轉給 ``execution_broker.run_sync``（預設檢查結束碼）."""
        command = [self.exe, "-C", str(repo)]
        for setting in self.settings:
            command += ["-c", setting]
        kwargs.setdefault("check", True)
        return execution_broker.run_sync([*command, *args], capture_output=True, **kwargs)


def real_git(
    monkeypatch: pytest.MonkeyPatch, sandbox: Path, settings: tuple[str, ...] = ()
) -> RealGit:
    """隔離環境後回執行器；機器上沒有 git 就跳過這個測試."""
    if GIT is None:
        pytest.skip("git is not installed here")
    hooks = sandbox / "no-hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    empty = sandbox / "empty.gitconfig"
    empty.write_bytes(b"")
    for name in _CLEARED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("HOME", str(sandbox))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(sandbox))
    fixed = (
        f"core.hooksPath={hooks}",
        "core.fsmonitor=false",
        "commit.gpgSign=false",
        "tag.gpgSign=false",
        "init.templateDir=",
        "user.name=t",
        "user.email=t@t",
    )
    return RealGit(GIT, fixed + settings)
