"""Telegram 適配器模組."""
import asyncio
import contextlib
import logging

from telegram import Update
from telegram.error import InvalidToken, RetryAfter, TelegramError
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.models.sns import SNSIncomingEvent
from src.protocols.sns_base import BaseSNSAdapter
from src.services.sns_gateway import sns_gateway
from src.utils.sns_sender import telegram_sender_fields

logger = logging.getLogger(__name__)

# 送得太快時 Telegram 會說要等幾秒；不超過這麼久就等一次再送
FLOOD_WAIT_MAX_SECONDS = 30


class TelegramAdapter(BaseSNSAdapter):
    """Telegram 平台的 SNS 適配器 (SOLID - SRP)."""

    max_chars = 4_096

    def __init__(
        self,
        token: str,
        agent_id: str,
        is_multi_agent: bool = False,
        session_mode: str = "independent",
    ) -> None:
        """初始化 Telegram 適配器.

        Args:
            token: Telegram Bot Token。
            agent_id: 預設代理人 ID。
            is_multi_agent: 是否啟用多代理人自動偵測。
            session_mode: 對話模式。
        """
        super().__init__(token, agent_id)
        self.is_multi_agent = is_multi_agent
        self.session_mode = session_mode
        self._starting: asyncio.Task[None] | None = None

        # 套件預設回完一則才交下一則，一個人連發時別人要等他全部回完；先後交給閘道排
        self.application = ApplicationBuilder().token(self.token).concurrent_updates(True).build()

        async def start_command(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
            """處理 /start 指令."""
            if update.message:
                await update.message.reply_text("Hello! I am your Touka proxy bot (Unified Mode).")

        # 沒有 /switch：任何外人都能用它把整台機器人換到任何代理人（ADR-0327）。
        # 要找同一位擁有者的別的靈魂，在訊息裡寫它的名字或「@名字」。
        async def respond_to_message(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
            """處理一般文字訊息."""
            if not update.message or not update.message.text:
                return
            # 頻道貼文自動轉進討論群的不回（可能是靈魂自己發的）；別的機器人不回；
            # 匿名管理員與用頻道發言的也標成機器人，但會帶 sender_chat，照樣回
            author, message = update.effective_user, update.message
            other_bot = author and author.is_bot and not message.sender_chat
            if other_bot or message.is_automatic_forward:
                return

            content = update.message.text

            try:
                # 1. 建立標準化事件 (SSOT)
                sender_id = (
                    str(update.effective_user.id) if update.effective_user else "unknown"
                )
                channel_id = (
                    str(update.effective_chat.id) if update.effective_chat else "unknown"
                )

                event = SNSIncomingEvent(
                    platform="telegram",
                    sender_id=sender_id,
                    channel_id=channel_id,
                    content=content,
                    raw_event=update,
                    # 經平台驗證的 bot 連線收到（long polling），不是 webhook（ADR-0324）
                    is_verified=True,
                    **telegram_sender_fields(update),
                )

                # 2. 交給 Gateway 處理 (SRP)；一律用機器人綁的靈魂
                await sns_gateway.on_event(self, event, self.session_mode)

            except Exception:
                logger.exception("Telegram Gateway error during message processing")
                await update.message.reply_text("❌ 內部錯誤，請稍後再試。")

        self.application.add_handler(CommandHandler("start", start_command))
        self.application.add_handler(
            MessageHandler(filters.TEXT & (~filters.COMMAND), respond_to_message)
        )

    async def _connect(self) -> bool:
        """連上 Telegram；網路不通回 ``True``（再試），金鑰無效照樣往外丟."""
        try:
            if not self.retired:
                await self.application.initialize()
        except InvalidToken:
            raise
        except TelegramError as exc:
            why = str(exc).replace(self.token, "***")  # 套件的錯誤原文可能帶整把金鑰
            logger.warning("Telegram bot for %s is not connected (%s)", self.agent_id, why)
            return True
        return False

    async def start(self) -> None:
        """啟動 Telegram 機器人輪詢；已停用的不啟動，啟動途中被停用的自己停下（ADR-0326）."""
        if self.retired:
            return
        self._starting = asyncio.current_task()
        try:
            await self._keep_trying(self._connect)
            if not self.retired:
                await self.application.start()
                await self.application.updater.start_polling(drop_pending_updates=True)
                logger.info("Telegram Bot is ready. (Gateway Mode)")
        except InvalidToken:  # 例外文字裡有整把金鑰，不能記下來
            logger.warning("Telegram rejected the token of the bot for %s; check it", self.agent_id)
        except Exception:
            logger.exception("Failed to start Telegram bot polling")
        finally:
            self._starting = None
        # 啟動途中被停用時，停用那次的 stop() 還停不到（還沒在跑），這裡補停
        if self.retired:
            await self.stop()

    async def stop(self) -> None:
        """停止 Telegram 機器人服務；還在連線或等著再試的，先取消那一段."""
        starting = self._starting
        if starting and starting is not asyncio.current_task():
            starting.cancel()
            await asyncio.wait({starting})
        try:
            if self.application.updater and self.application.updater.running:
                await self.application.updater.stop()
            if self.application.running:
                await self.application.stop()
            await self.application.shutdown()
        except Exception:
            logger.exception("Error while stopping Telegram bot")

    async def _send_text(self, channel_id: str, text: str) -> None:
        """送一則到 Telegram；平台要求等一下時照等一次（分段後比較容易遇到）."""
        bot = self.application.bot
        try:
            await bot.send_message(chat_id=channel_id, text=text)
        except RetryAfter as exc:
            if exc.retry_after > FLOOD_WAIT_MAX_SECONDS:
                raise
            await asyncio.sleep(exc.retry_after)
            await bot.send_message(chat_id=channel_id, text=text)

    async def show_typing(self, channel_id: str) -> None:
        """在 Telegram 對話中顯示正在輸入狀態."""
        try:
            await self.application.bot.send_chat_action(chat_id=channel_id, action="typing")
        except Exception:
            with contextlib.suppress(Exception):
                logger.debug(f"Failed to show typing on Telegram chat {channel_id}")
