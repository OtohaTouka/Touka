"""靈魂查不到、也想不起來的舊對話，由對話的主人自己打開（ADR-0277）.

範圍標記是 0 的：2026-10 以前的、從備份還原的、換過靈魂的。系統分不出是哪一種，所以只有主人能決定；
打開把標記記成 ``OPENED``：查得到、想得起來，其他地方（換家回報、離開時沒存完的一輪）照舊當它是 0。
標記一降回 0（換靈魂、同名重建、還原）就失效，要再打開一次。
"""

from __future__ import annotations

import asyncio
import logging
from functools import cache
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services import recall_service
from src.services.agent_service import agent_service
from src.services.authorization_gateway import (
    can_access_session,
    can_drive_soul,
    souls_of_others,
)
from src.services.recall_talks import Viewer
from src.services.ui_conversation_reader import project_conversation
from src.utils.async_db import canonical_agent_id, guarded_db
from src.utils.session_scope import is_retired_session, is_sns_channel, require_session_scope

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

logger = logging.getLogger(__name__)

_CLOSED: Final = (
    "SELECT id, title, messages, agent_id, owner_user_id, is_home, home_for_agent "
    "FROM user_sessions WHERE session_scope_version = 0 AND agent_id IS NOT NULL "
    "AND (owner_user_id = ? OR owner_user_id IS NULL)"
)
# 列出來之後換了靈魂的、已經打開的都不動
_OPEN: Final = (
    "UPDATE user_sessions SET session_scope_version = 2 "
    "WHERE id = ? AND agent_id = ? AND session_scope_version = 0"
)


class ClosedTalks(NamedTuple):
    """``ready``：能打開的（編號, 綁的靈魂）；``left_out``：不能打開、但他看得到的有幾段."""

    ready: list[tuple[str, str]]
    left_out: int


async def closed_talks(human: AgentIdentity) -> ClosedTalks:
    """他和他的靈魂聊過、現在想不起來的對話；只給人類本人，代打不行."""
    if not human.is_human:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    async with guarded_db() as db:
        rows = await db.execute_fetchall(_CLOSED, (human.agent_id,))
    return await asyncio.to_thread(_sorted_out, human, [dict(row) for row in rows])


def _sorted_out(human: AgentIdentity, rows: Iterable[dict[str, Any]]) -> ClosedTalks:
    others, ready, left_out = souls_of_others(human.agent_id), [], 0
    identify = cache(agent_service.identify_agent)  # 認一次要讀資料夾和設定，同一個靈魂只認一次
    for row in rows:
        passport = identify(row["agent_id"])
        if not passport or not passport["is_toukasoul"]:
            continue  # 一般模型的對話，本來就不屬於哪個靈魂
        soul = AgentIdentity(agent_id=passport["agent_id"])
        outside = is_sns_channel(row["id"]) or is_retired_session(row["id"])  # 有外面的人說的話
        if outside or not can_drive_soul(human, soul):
            continue
        viewer, owner = Viewer(soul, human.agent_id, soul.agent_id in others), row["owner_user_id"]
        # 沒有主人又綁著舊寫法的，他的對話清單裡沒有：畫面列不出名稱
        his = viewer.owns(owner) and can_access_session(human, row["agent_id"], owner)
        said = _said(row, soul) if his else None
        if said:
            ready.append((row["id"], row["agent_id"]))
        elif said is None:
            left_out += 1
    return ClosedTalks(ready, left_out)


def _said(row: dict[str, Any], soul: AgentIdentity) -> int | None:
    """目前這條線上有幾則話；None：搜尋讀不了的，放進去會讓這個靈魂的每一次搜尋都失敗."""
    try:
        home = row["home_for_agent"]
        home = home and canonical_agent_id(AgentIdentity(agent_id=home))
        require_session_scope(row, soul.agent_id, soul.agent_id, home)
        return len(project_conversation(row))
    except Exception as exc:
        logger.info("Conversation %s cannot be opened: %s", row["id"], type(exc).__name__)
        return None


async def open_talks(human: AgentIdentity, session_ids: Collection[str]) -> int:
    """打開他挑的；不能打開的跳過，回真的打開了幾段."""
    chosen = [talk for talk in (await closed_talks(human)).ready if talk[0] in session_ids]
    async with guarded_db() as db:  # 列清單的時候可能已經開始還原
        opened = (await db.executemany(_OPEN, chosen)).rowcount
        await db.commit()
    for name in {name for _, name in chosen}:
        soul = canonical_agent_id(AgentIdentity(agent_id=name))
        his = [session_id for session_id, bound in chosen if bound == name]
        recall_service.after_change(*his, only=(soul, human.agent_id))
    return opened
