"""Discord 適配器模組."""
import asyncio
import contextlib
import logging

import discord

from src.models.sns import SNSAttachment, SNSIncomingEvent
from src.protocols.sns_base import BaseSNSAdapter
from src.services.sns_gateway import sns_gateway
from src.utils.sns_sender import discord_sender_fields

logger = logging.getLogger(__name__)

# 再試也不會好的：金鑰錯、沒開「訊息內容」權限、Discord 明確關掉連線（設定要人改）
_NOT_RETRIED = (discord.LoginFailure, discord.PrivilegedIntentsRequired, discord.ConnectionClosed)


class DiscordAdapter(BaseSNSAdapter):
    """Discord 平台的 SNS 適配器 (SOLID - SRP)."""

    def __init__(
        self,
        token: str,
        agent_id: str,
        is_multi_agent: bool = False,
        session_mode: str = "independent",
    ) -> None:
        """初始化 Discord 適配器.

        Args:
            token: Discord Bot Token。
            agent_id: 預設代理人 ID。
            is_multi_agent: 是否啟用多代理人自動偵測。
            session_mode: 對話模式。
        """
        super().__init__(token, agent_id)
        self.is_multi_agent = is_multi_agent
        self.session_mode = session_mode
        self.client: discord.Client | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """啟動 Discord 機器人背景任務；已停用的不啟動（ADR-0326）."""
        if self.retired:
            return

        async def run_bot() -> bool:
            """連線一次（關閉過的 client 不能再用，每次重建）；要不要再試."""
            # 開出 task 之後、還沒跑之前被停用：還沒有 client，停用那次的 stop() 關不到
            if self.retired:
                return False
            try:
                intents = discord.Intents.default()
                intents.message_content = True
                self.client = discord.Client(intents=intents)

                @self.client.event
                async def on_ready() -> None:
                    logger.info(f"Discord Bot {self.client.user} is ready. (Gateway Mode)")

                @self.client.event
                async def on_message(message: discord.Message) -> None:
                    if message.author.bot:  # 自己、別的機器人、webhook：不回，免得互相叫不停
                        return

                    is_mentioned = self.client.user in message.mentions
                    is_dm = isinstance(message.channel, discord.DMChannel)

                    if not is_mentioned and not is_dm:
                        return

                    content = message.content.replace(f"<@{self.client.user.id}>", "").strip()
                    if not content:
                        return

                    # 1. 建立標準化事件 (SSOT)
                    attachments = []
                    for attachment in message.attachments:
                        attachments.append(
                            SNSAttachment(
                                type="file",
                                url=attachment.url,
                                content_type=attachment.content_type,
                            )
                        )

                    event = SNSIncomingEvent(
                        platform="discord",
                        sender_id=str(message.author.id),
                        channel_id=str(message.channel.id),
                        content=content,
                        attachments=attachments,
                        raw_event=message,
                        # 經平台驗證的 bot 連線收到（gateway），不是 webhook（ADR-0324）
                        is_verified=True,
                        **discord_sender_fields(message.author, is_dm=is_dm),
                    )

                    # 2. 交給 Gateway 處理 (SRP)
                    try:
                        await sns_gateway.on_event(self, event, self.session_mode)
                    except Exception:
                        logger.exception("Discord Gateway error during message processing")
                        await message.reply("❌ 內部錯誤，請稍後再試。")

                await self.client.start(self.token)
            except asyncio.CancelledError:
                logger.info("Discord Bot task cancelled.")
            except _NOT_RETRIED as exc:
                why = type(exc).__name__
                logger.warning("Discord refused the bot for %s (%s); check it", self.agent_id, why)
            except Exception as exc:
                # 連不上的樣子很多（套件有時丟 AttributeError），其他的一律再試
                why = type(exc).__name__
                logger.warning("Discord bot for %s is not connected (%s)", self.agent_id, why)
                return True
            finally:
                if self.client and not self.client.is_closed():
                    await self.client.close()
            return False

        self._task = asyncio.create_task(self._keep_trying(run_bot))

    async def stop(self) -> None:
        """停止 Discord 機器人並清理任務."""
        if self.client and not self.client.is_closed():
            await self.client.close()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _send_text(self, channel_id: str, text: str) -> None:
        """送一則到 Discord."""
        if not self.client:
            raise ConnectionError
        channel = self.client.get_channel(int(channel_id))
        if not channel:
            channel = await self.client.fetch_channel(int(channel_id))
        await channel.send(text)

    async def show_typing(self, channel_id: str) -> None:
        """在 Discord 頻道顯示輸入狀態."""
        if not self.client:
            return
        try:
            channel = self.client.get_channel(int(channel_id))
            if not channel:
                channel = await self.client.fetch_channel(int(channel_id))
            if channel:
                async with channel.typing():
                    # typing 是一個 context manager，但我們這裡只需要觸發一次
                    pass
        except Exception:
            logger.debug(f"Failed to show typing on Discord channel {channel_id}")
