"""審查本機指令時，審查員看得到的人話（ADR-0353 PR 5；禁令 64 ③）.

在使用者電腦上跑的指令不用「預設放行」的那一套（``attended_review``）：只看伺服器核對過、這一輪的人親自
送出的話，沒有授權清單，也沒有引用。核對不了就回 ``None``，由人決定，不退回別的標準。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.services.attended_review import full_intent, own_latest, own_web_turn
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.async_db import session_service
from src.utils.owner_message import SENT_STATE_KEY, said_by
from src.utils.presence import TURN_STREAM_ID

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.utils.owner_message import OwnMessage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LocalReview:
    """審查員看得到的話，和問模型前後要再查的兩件事（同 ``AttendedContext``）."""

    latest: OwnMessage
    earlier: tuple[OwnMessage, ...]  # 新的在前，中間沒有看不到的
    missing_earlier: bool
    human_inputs: Callable[[], int | None]  # 這一輪進行中人又說了幾次話；None＝那一輪已經結束
    still_owned: Callable[[], Awaitable[bool]]  # 那則的送出紀錄還在；讀不到當成不在
    offline: bool = False  # 小幫手確定說那個資料夾裡的程式不能上網（ADR-0382）

    def said(self) -> dict[str, Any]:
        """放進原意區塊的內容."""
        return {
            "latest": _shown(self.latest),
            "earlier": [_shown(one) for one in reversed(self.earlier)],
            "missing_earlier": self.missing_earlier,
        }


def _shown(message: OwnMessage) -> dict[str, Any]:
    return {"text": message.text, "unseen_attachment": message.has_attachment}


async def local_review_for(ctx: Any, session_id: str | None) -> LocalReview | None:
    """這一輪是本人從網頁開始、那則是他說的、之後他沒有再開口，才有."""
    intent, sent = full_intent(ctx), ctx.get(SENT_STATE_KEY)
    if session_id is None or intent is None or intent.latest is None or not own_web_turn(ctx):
        return None
    person = ctx["ui_requester"].agent_id
    if not said_by(sent, person) or sent.unbroken is None:
        return None
    latest = own_latest(ctx, sent, intent.latest)
    stream_id = ctx.get(TURN_STREAM_ID)

    def human_inputs() -> int | None:
        return stream_buffer_service.human_inputs(session_id, stream_id)

    async def still_owned() -> bool:
        # 不比專案世代：本機執行不一定綁專案（ADR-0357 決定 4 的例外）
        try:
            return await session_service.still_sent(session_id, person, latest)
        except Exception:
            logger.warning("The sent-message record could not be read", exc_info=True)
            return False

    if not await still_owned() or human_inputs() != 0:
        return None
    return LocalReview(latest, sent.unbroken, sent.missing_earlier, human_inputs, still_owned)
