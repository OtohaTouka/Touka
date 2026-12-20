"""對話裡還沒結束的背景指令：列給看得到這段對話的人，一條一條停（ADR-0363 PR 2b）."""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.models.session_activity import BackgroundCommand
from src.tools import terminal
from src.utils.command_preview import READ_CHARS, last_line, shown_command

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

_MS_PER_SECOND = 1000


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
    rows = []
    for execution_id, record in _in_session(session_id, can_see):
        output = record.get("output")  # 等核准的還沒有
        rows.append(
            BackgroundCommand(
                execution_id=execution_id,
                command=shown_command(record["command"]),
                status=record["status"],
                started_at=round(record["started_at"] * _MS_PER_SECOND),
                last_line=last_line(output.tail(READ_CHARS)) if output is not None else None,
            )
        )
    return rows


async def stop_command_in(
    session_id: str, execution_id: str, can_see: Callable[[object], bool]
) -> None:
    """人停掉一條；不是這段對話的、已經結束的不動."""
    record = dict(_in_session(session_id, can_see)).get(execution_id)
    if record is not None:
        await terminal.stop_recorded(execution_id, record, "Command stopped by the user")
