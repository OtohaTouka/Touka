"""社交網路服務 (SNS) 控制工具模組.

負責將 Agent 的訊息主動發送至外部平台 (如 Discord, Telegram)。
這是 ToukaProxy 跨平台交互能力的一部分，可用於廣播通知或向外部系統回報狀態.
"""

import logging
from typing import TYPE_CHECKING, Any

from src.services.bot_service import bot_service
from src.services.tool_errors import (
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    build_tool_error,
)

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

PLATFORM_NAMES = {"discord": "Discord", "telegram": "Telegram"}


async def send_message(
    platform: str,
    channel_id: str,
    content: str,
    identity: "AgentIdentity | None" = None,
    **_kwargs: Any,
) -> str:
    """SNS 主動訊息發送（Tier 3：動詞＋名詞，取代 sns_control 的假 action enum）.

    只用說話的靈魂自己的機器人；太長的分段送。失敗回結構化錯誤（``tool_errors``）。

    Args:
        platform (str): 目標平台 (如 'discord', 'telegram')。
        channel_id (str): 目標頻道或群組的唯一識別碼.
        content (str): 要發送的訊息內文.
        identity (AgentIdentity | None): 執行器帶進來的靈魂身分.
        **_kwargs (Any): 其他擴充參數.

    Returns:
        str: 發送結果描述或錯誤訊息.
    """
    if identity is None:
        return build_tool_error(PERMISSION_DENIED, "send_message needs the identity of a soul.")
    where, channel, text = str(platform).lower(), str(channel_id).strip(), str(content or "")
    name = PLATFORM_NAMES.get(where)
    if not name or not text.strip() or not channel or (
        where == "discord" and not channel.isdecimal()
    ):
        return build_tool_error(
            VALIDATION_ERROR,
            "Nothing was sent. platform must be 'discord' or 'telegram', content must not be "
            "blank, and a Discord channel_id is digits only.",
        )

    result = await bot_service.send_external_message(identity, where, channel, text)
    if result is None:
        return build_tool_error(
            RESOURCE_NOT_FOUND,
            f"Nothing was sent: you have no {name} bot of your own running. "
            "A soul can only speak through its own bot.",
            suggestion="Do not retry. Tell the user to add a bot for you, or turn yours on, "
            "in Settings > SNS bots (needs an administrator account).",
        )
    if result.sent < result.total:
        logger.warning("SNS: %d of %d parts sent to %s", result.sent, result.total, where)
        return build_tool_error(
            UPSTREAM_ERROR,
            f"{name} confirmed {result.sent} of {result.total} parts of the message. The next "
            "part may still have arrived if the answer was only late.",
            suggestion="Do not send the whole message again. If nothing arrived, check the "
            "channel_id, that your bot is in that channel and that it is connected.",
            sent_parts=result.sent,
            total_parts=result.total,
        )
    logger.info("✅ SNS: %d part(s) sent to %s", result.sent, where)
    cut = " It was too long: the end was left out." if result.omitted else ""
    return (
        f"✅ Successfully sent message to {name} channel {channel} "
        f"in {result.sent} part(s).{cut}"
    )


async def sns_control(
    action: str,
    platform: str,
    channel_id: str,
    content: str,
    **kwargs: Any,
) -> str:
    """舊名 shim（Tier 3 雙軌）：轉呼 :func:`send_message`，不再廣告。"""
    if action == "send_message":
        return await send_message(platform, channel_id, content, **kwargs)
    return build_tool_error(VALIDATION_ERROR, "sns_control only knows the action 'send_message'.")
