"""WSL 終端只讓 bash 讀一次指令（ADR-0346 修訂）.

沒加 ``--exec`` 時，wsl.exe 把剩下的整段命令列交給發行版的預設 shell（``$SHELL -c``），指令
被讀兩次：單引號裡的 ``$(…)``、反引號會被執行，``$HOME`` 被展開，成對的反斜線少一半，引號
heredoc 的內文也會執行。審批卡、Auto 審查員與底線照「bash 讀一次」判斷，就和實際執行對不上
（2026-12-05 在真的 WSL 上用 echo／printf 實測過；那個發行版沒有 bash，內層用 sh 示範同一個機制）。

這裡釘住 WSL 分支的完整啟動參數：``--cd`` 先、``--exec`` 緊接、最後才是 ``bash -c <指令>``
（``--exec`` 之後 wsl.exe 不再解析選項；``--`` 只停止解析選項，仍經預設 shell）。不真的 spawn
（替身記下參數），隔離 runner 用 conftest 的替身，Linux CI 也能跑。
"""

from __future__ import annotations

from typing import Any

import pytest
from src.tools import terminal

# 單一 bash 讀起來是文字、多讀一次就會變的寫法（實測時現行寫法各自出錯）。
_DOUBLE_READ_SENSITIVE = (
    "echo '$HOME'",
    "echo 'A $(echo X) B'",
    "echo 'A `echo X` B'",
    "printf '%s|' 'c" + "\\" * 2 + "d'",
    ": <<'EOF'\n$(echo X)\nEOF",
    "echo${IFS}'$HOME'",
)


class _DoneProc:
    """馬上結束、沒有輸出的子行程替身。"""

    returncode = 0
    pid = None

    def __init__(self) -> None:
        self.stdout = self

    async def read(self, _size: int = -1) -> bytes:
        return b""

    async def wait(self) -> int:
        return 0


@pytest.mark.parametrize("command", _DOUBLE_READ_SENSITIVE)
async def test_wsl_hands_the_command_to_bash_without_the_default_shell(
    monkeypatch: pytest.MonkeyPatch, zone_drive: Any, zone_data_root: Any, command: str
) -> None:
    spawned: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def _spawn(*argv: Any, **kwargs: Any) -> _DoneProc:
        spawned.append((argv, kwargs))
        return _DoneProc()

    monkeypatch.setattr(terminal, "spawn_exec", _spawn)
    monkeypatch.setattr(terminal, "effective_shell", lambda _env: "wsl")
    exit_code, _output, _ms = await terminal._execute_core(command, "wsl", zone_drive, "s-wsl")

    drive = terminal.win_to_wsl_path(str(zone_data_root / "personal_drive" / "Alice"))
    assert exit_code == 0
    assert [argv for argv, _kwargs in spawned] == [
        ("wsl", "--cd", drive, "--exec", "bash", "-c", command)
    ]
    assert spawned[0][1]["cwd"] is None  # 工作目錄只靠 --cd 指定
