"""對話裡還沒結束、或 10 分鐘內結束的背景指令：列給看得到這段對話的人，一條一條停.

ADR-0363 PR 2b；結束的多留一陣子、標成功或失敗、停不了（ADR-0365）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.models.session_activity import BackgroundCommand
from src.tools import terminal
from src.utils.command_preview import READ_CHARS, last_line, shown_command

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

_MS_PER_SECOND = 1000
_STOPPABLE = ("running", "approval_pending")  # 還沒結束的；結束的不能再停（ADR-0363 決定 29）


def sessions_with_commands(can_see: Callable[[object], bool]) -> list[str]:
    """哪些對話有；看得到那個靈魂的人才知道."""
    shown = (record["_shown_in"] for record in terminal.listed_commands().values())
    return sorted({session for session, agent in shown if can_see(agent)})


def _in_session(
    session_id: str, can_see: Callable[[object], bool]
) -> Iterator[tuple[str, dict[str, Any]]]:
    """這段對話的（含它派的子代理）；看不到那個靈魂的不給：對話編號是送請求的人填的."""
    for execution_id, record in terminal.listed_commands().items():
        shown_in, agent = record["_shown_in"]
        if shown_in == session_id and can_see(agent):
            yield execution_id, record


def commands_of(session_id: str, can_see: Callable[[object], bool]) -> list[BackgroundCommand]:
    """先開的在前；對話的權限由端點先查."""
    rows = sorted(_in_session(session_id, can_see), key=lambda row: row[1]["started_at"])
    return [_row(execution_id, record) for execution_id, record in rows]


def _row(execution_id: str, record: dict[str, Any]) -> BackgroundCommand:
    """結束的看 ``outcome``（唯一來源）：成功以外都算失敗；輸出緩衝已放掉，最後一行用記下的."""
    outcome = record.get("outcome")
    if outcome is None:
        output = record.get("output")  # 等核准的還沒有
        # 跑完了、結果還在記（存檔中）的那一下：照舊當成還在跑
        status = record["status"] if record["status"] in _STOPPABLE else "running"
        line = last_line(output.tail(READ_CHARS)) if output is not None else None
        finished_at = None
    else:
        status = "succeeded" if outcome == "succeeded" else "failed"
        line = record.get("last_line")
        finished_at = round(record["finished_at"] * _MS_PER_SECOND)
    return BackgroundCommand(
        execution_id=execution_id,
        command=shown_command(record["command"]),
        status=status,
        started_at=round(record["started_at"] * _MS_PER_SECOND),
        last_line=line,
        exit_code=None if outcome is None else record.get("exit_code"),  # 結束的才有
        finished_at=finished_at,
    )


async def stop_command_in(
    session_id: str, execution_id: str, can_see: Callable[[object], bool]
) -> None:
    """人停掉一條；不是這段對話的、已經結束的不動。人停的會告訴靈魂是使用者停的（ADR-0365）."""
    record = dict(_in_session(session_id, can_see)).get(execution_id)
    if record is not None and record["status"] in _STOPPABLE:
        record["_notify_stop"] = True
        await terminal.stop_recorded(execution_id, record, "Command stopped by the user")
