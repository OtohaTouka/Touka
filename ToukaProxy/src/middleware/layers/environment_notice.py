"""設定改過了就告訴靈魂（ADR-0397 第 2 步）：附在使用者這則最尾端，也存成這則回覆的小提示.

放在最後：固定說明寫的是「最尾端」。上次說到哪裡看這段對話存著的小提示，不另外記。查不到、等太久就不附，
也不說「沒有變動」，下一輪再說。這裡只給靈魂知道，能不能做什麼的判斷不看這裡。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from memory_server.utils.legacy_time import to_epoch_ms
from src.adapters.content_normalize import append_to_last_user
from src.middleware.base import ProxyLayer
from src.models.environment import NONE, ChangeKind
from src.services.authorization_gateway import has_another_owner
from src.services.environment_record import get_environment_record
from src.services.hooks.events import last_user_prompt
from src.services.local_folder_access import LOCAL_BASIS_KEY, Basis, folders_by
from src.services.local_folder_souls import folder_key
from src.services.prompt_blocks import ENVIRONMENT_CHANGES, wrap_block
from src.utils import environment_changes_db, sent_messages_db
from src.utils.async_db import get_async_db
from src.utils.environment_note import environment_notice, gather, tail_text, told_up_to, written
from src.utils.history_manager import TreeMessageManager
from src.utils.local_bridge_gate import (
    LOCAL_TALK_KEY,
    Whose,
    local_files_allowed,
    wants_local_tools,
)
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_current_epoch_ms
from src.utils.tool_records import RECORD_BRIEF, render_tool_record
from src.utils.turn_notices import strip_legacy_log_lines

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.models.context import PipelineContext
    from src.models.environment import EnvironmentChange

logger = logging.getLogger(__name__)

WAIT_SECONDS: Final = 1.0
SINCE_MS: Final = 7 * 24 * 60 * 60 * 1000  # 資料夾那一行只寫這麼久以內改的
LINE_KEY: Final = "environment_line"  # ``Line``：SoulLayer 確定綁對之後放
NOTICE_KEY: Final = "environment_notice"  # 真的附上了才有；``dispatcher`` 送出並存進回覆
_KNOWN_KEY: Final = "environment_known"


class Line(NamedTuple):
    """現在這條線上，對這個靈魂說到哪裡."""

    upto: int | None  # 沒有說過是 ``None``
    failed_from: int | None  # 上一則回覆有失敗的步驟時，那一輪什麼時候開始（不知道是 0）
    first: tuple[str, int | None]  # 使用者的第一則：編號、瀏覽器寫的時間（正在說的這一則不看）
    project: str


class Known(NamedTuple):
    """這個人的變動，由舊到新；發出過的最大號碼；這段對話什麼時候開始的."""

    rows: list[EnvironmentChange]
    latest: int
    began: int | None


def line_of(session: Mapping[str, Any], soul: str) -> Line:
    """從存著的對話算。沒寫出字、也沒做事的回覆不算說過：下一輪的歷史裡沒有那一行."""
    upto = failed_from = first = None
    asked_at = 0
    path = TreeMessageManager.get_linear_path(session.get("messages") or {})
    for node in path:
        steps = node["steps"] if isinstance(node.get("steps"), list) else ()
        if node.get("role") == "user":
            at = to_epoch_ms(node.get("timestamp"))
            first = first or (str(node.get("id")), None if node is path[-1] else at)
            asked_at = at or 0
        elif node.get("role") == "assistant" and (
            strip_legacy_log_lines(str(node.get("content") or ""))
            or render_tool_record(node.get("steps"), RECORD_BRIEF)
        ):
            failed = any(isinstance(s, dict) and s.get("status") == "error" for s in steps)
            failed_from = asked_at if failed else None
            told = told_up_to(node, soul)
            upto = upto if told is None else told
    return Line(upto, failed_from, first or ("", None), session.get("project_id") or "")


def hears_changes(ctx: Any, request_model: str | None) -> bool:
    """這一輪會不會告訴它設定的變動：本人和它一對一、有存檔，而且它有勾用得到這台電腦的工具."""
    return (
        ctx.get("session_bound") is True
        and wants_local_tools(ctx.get("desired_tools"))
        and local_files_allowed(ctx, request_model=request_model)
    )


async def changes_known(request: Any, ctx: Any) -> Known | None:
    """一輪只查一次，最多等 1 秒；不該聽的、查不到的是 ``None``."""
    if last_user_prompt(request) is None or not hears_changes(ctx, getattr(request, "model", None)):
        return None
    if _KNOWN_KEY not in ctx:
        task = spawn_logged(_read(ctx), name="environment-notice")
        done, _ = await asyncio.wait({task}, timeout=WAIT_SECONDS)
        if not done:
            logger.warning("Setting changes could not be read in time; the next turn tells them")
        ctx[_KNOWN_KEY] = task.result() if done and not task.cancelled() else None
    return ctx[_KNOWN_KEY]


async def _read(ctx: Any) -> Known | None:
    try:
        await get_environment_record().look()
        node_id, at = ctx[LINE_KEY].first
        async with get_async_db() as db:
            rows, latest = await environment_changes_db.recent(db, ctx["human_principal_id"])
            sent = await sent_messages_db.sent_at(db, ctx["session_id"], node_id)
        return Known(rows, latest, sent or at)
    except Exception as exc:  # 只寫是哪一種錯：訊息裡可能有名稱
        logger.warning("Setting changes could not be read (%s)", type(exc).__name__)
        return None


def since(known: Known | None, kind: ChangeKind, path: str, value: str) -> str:
    """資料夾那一行的「從什麼時候起」；時間不準、太久以前、和現在對不上的不寫."""
    place = kind, folder_key(path)
    rows = known.rows if known else []
    last = next((one for one in reversed(rows) if (one.kind, one.subject) == place), None)
    if last is None or last.value != value or last.after_ms is not None:
        return ""
    recent = 0 <= get_current_epoch_ms() - last.since_ms <= SINCE_MS
    return f" (since {written(last.since_ms)})" if recent else ""


def _heard(known: Known, line: Line, ctx: Any) -> list[EnvironmentChange]:
    """還沒說過、而且它該聽到的。不要求現在還連著、還給它用：收回的也要說."""
    if line.upto is not None and line.upto <= known.latest:
        new = {one.seq for one in known.rows if one.seq > line.upto}
    else:  # 沒有說過，或記著的號碼從來沒有發出過：從這段對話開始之後算起
        new = {one.seq for one in known.rows if known.began and one.since_ms > known.began}
    if not new:
        return []
    identity, basis = ctx["identity"], ctx.get(LOCAL_BASIS_KEY)
    shared = has_another_owner(identity, ctx["human_principal_id"])
    project = line.project if ctx[LOCAL_TALK_KEY].whose is Whose.OWN else ""
    mine = folders_by(basis) if isinstance(basis, Basis) else None
    runs = mine is not None and any(one.executable for one in mine.entries)
    heard, its = [], set()
    for one in known.rows:
        souls, projects = (one.told.souls, one.told.projects) if one.told else ([one.soul], [])
        if one.kind is ChangeKind.FOLDER and one.value == NONE and not souls and not projects:
            for_it = one.subject in its  # 先收回、再關掉，記的時候沒有人要告訴：以前聽過它的照樣說
        else:
            for_it = identity.agent_id in souls or project in projects
            its |= {one.subject} if for_it else set()
        for_it = for_it or (one.kind is ChangeKind.LEASE and runs)
        if for_it and one.seq in new and (one.kind is ChangeKind.SHARED or not shared):
            heard.append(one)
    return heard


class EnvironmentChangesLayer(ProxyLayer):
    """附上還沒告訴它的設定變動."""

    async def process(self, request: Any, ctx: PipelineContext) -> None:
        """附上；出錯就不附，不讓對話失敗."""
        try:
            if not (known := await changes_known(request, ctx)):
                return
            line, soul = ctx[LINE_KEY], ctx["identity"].agent_id
            items, more = gather(_heard(known, line, ctx), failed_from=line.failed_from)
            if not items:
                return
            notice = environment_notice(items, more, soul=soul, upto=known.rows[-1].seq)
            text = wrap_block(ENVIRONMENT_CHANGES, tail_text(notice["params"]))
            if append_to_last_user(request, "\n\n" + text):
                ctx[NOTICE_KEY] = notice
        except Exception as exc:
            logger.warning("Setting changes could not be told (%s)", type(exc).__name__)
