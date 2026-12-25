"""SNS 通訊協議基底模組."""
import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, NamedTuple

from src.models.sns import SNSOutgoingMessage
from src.services.reply_in_flight import in_turn
from src.utils.sns_split import split_message

logger = logging.getLogger(__name__)

# 啟動時連不上：第一次隔幾秒再試，之後每次加倍，最多隔這麼久
RETRY_FIRST_SECONDS = 5.0
RETRY_MAX_SECONDS = 300.0


def retry_waits() -> Iterator[float]:
    """每次重試前要等幾秒."""
    wait = RETRY_FIRST_SECONDS
    while True:
        yield wait
        wait = min(wait * 2, RETRY_MAX_SECONDS)


class SentParts(NamedTuple):
    """送到幾段、一共幾段、後面有沒有因為太長而省略."""

    sent: int
    total: int
    omitted: bool = False


class BaseSNSAdapter(ABC):
    """SNS 適配器的抽象基底類別.

    所有通訊軟體處理器 (Discord, Telegram, etc.) 都必須實作此介面 (SOLID - DIP)。
    """

    # 機器人服務停用它（綁的靈魂被刪除或建立同名靈魂）或整批重載後設 True：閘道不再處理它轉來的
    # 訊息，還在啟動的也不再啟動（ADR-0326）。類別屬性，不靠子類呼叫 super().__init__。
    retired: bool = False
    # 平台一則訊息的上限（用 UTF-16 算），各平台自己寫
    max_chars: int = 2_000

    def __init__(self, token: str, agent_id: str, **kwargs: Any) -> None:
        """初始化適配器.

        Args:
            token: 平台的 API Token。
            agent_id: 綁定的代理人 ID。
            **kwargs: 平台特定的額外參數。
        """
        self.token = token
        self.agent_id = agent_id
        self.kwargs = kwargs

    @abstractmethod
    async def start(self) -> None:
        """啟動機器人監聽."""

    async def _keep_trying(self, connect: Callable[[], Awaitable[bool]]) -> None:
        """連不上就隔一段時間再試；``connect`` 回 ``False`` 是不用再試了."""
        for wait in retry_waits():
            if not await connect():
                return
            await asyncio.sleep(wait)

    @abstractmethod
    async def stop(self) -> None:
        """停止機器人."""

    async def _send_text(self, channel_id: str, text: str) -> None:
        """送一則不超過上限的文字，送不出去就丟例外；真的平台都要實作."""
        raise NotImplementedError

    async def send_parts(self, channel_id: str, text: str, *, is_reply: bool = False) -> SentParts:
        """切段照順序送，有一段送不出去就停（不丟例外）；同一個頻道一次只送一則.

        送到一半機器人停用時，正在寫的回覆照樣送完；靈魂主動發的停在那裡：這台可能已經改綁別的靈魂。
        """
        parts, omitted = split_message(text, self.max_chars)
        async with in_turn("send", str(id(self)), channel_id):
            for done, part in enumerate(parts):
                if self.retired and not is_reply:
                    return SentParts(done, len(parts), omitted)
                try:
                    await self._send_text(channel_id, part)
                except Exception as exc:
                    # 只寫種類：平台的錯誤原文可能帶金鑰
                    logger.warning(
                        "SNS message stopped after %d of %d parts (%s)",
                        done, len(parts), type(exc).__name__,
                    )
                    return SentParts(done, len(parts), omitted)
        return SentParts(len(parts), len(parts), omitted)

    async def send_message(self, channel_id: str, response: SNSOutgoingMessage) -> bool:
        """將 AI 回應發送至物理平台；每一段都送到、後面也沒有省略才算成功."""
        result = await self.send_parts(channel_id, response.text, is_reply=True)
        return result.sent == result.total and not result.omitted

    @abstractmethod
    async def show_typing(self, channel_id: str) -> None:
        """在物理平台上顯示『正在輸入中...』."""
