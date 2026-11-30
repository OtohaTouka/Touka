"""開發者通道的公告提醒（ADR-0335，暫時功能）.

放在 ToolLayer 之後：這一輪有列出 ``dev_channel``、不是子代理、最後一則 user 訊息是人或心跳送的文字
（不是工具結果回合）、還有沒看的公告時，在最後一則 user 訊息尾端附一行 ``<dev_channel_notice>``。
只有則數，不放公告內容（公告要用工具打開，在工具結果裡當資料）。只在這一次請求、不進歷史
（REQUEST_TAIL_TAGS）。出錯就不附，同一種錯誤只記一次，不讓對話失敗。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from src.adapters.content_normalize import append_to_last_user
from src.middleware.base import ProxyLayer
from src.models.advertised_tools import AdvertisedTools
from src.models.identity import AgentIdentity
from src.services.dev_channel_store import get_dev_channel_store
from src.services.hooks.events import last_user_prompt
from src.services.prompt_blocks import DEV_CHANNEL_NOTICE, wrap_block

if TYPE_CHECKING:
    from src.models.context import PipelineContext

logger = logging.getLogger(__name__)

DEV_CHANNEL_TOOL: Final = "dev_channel"
NOTICE_TEMPLATE: Final = (
    "System notice (not a message from the user): there are {count} unread announcements from "
    'the Touka developers. Open them with dev_channel action "read_announcements" when convenient.'
)
_logged_errors: set[str] = set()


def _offers_the_tool(ctx: Any) -> bool:
    """伺服器這一輪真的列出了（ToolLayer 記的清單；客戶端自己送的同名工具不算）。"""
    advertised = ctx.get("advertised_tools")
    return isinstance(advertised, AdvertisedTools) and DEV_CHANNEL_TOOL in advertised.native


def notice_text(request: Any, ctx: Any) -> str | None:
    """要附的那一行；不用附時回 None。"""
    identity = ctx.get("identity")
    if (
        ctx.get("subagent_run")
        or not isinstance(identity, AgentIdentity)
        or not _offers_the_tool(ctx)
        or last_user_prompt(request) is None
    ):
        return None
    count = get_dev_channel_store().unread_count(identity)
    return NOTICE_TEMPLATE.format(count=count) if count > 0 else None


class DevChannelLayer(ProxyLayer):
    """有沒看的開發者公告時，附一行提醒。"""

    async def process(self, request: Any, ctx: PipelineContext) -> None:
        """附提醒；出錯就不附。"""
        try:
            note = notice_text(request, ctx)
        except Exception as exc:
            kind = type(exc).__name__
            if kind not in _logged_errors:
                _logged_errors.add(kind)
                logger.exception("Could not check dev channel announcements (%s).", kind)
            return
        if note:
            append_to_last_user(request, "\n\n" + wrap_block(DEV_CHANNEL_NOTICE, note))
