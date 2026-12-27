"""SNS 閘道器服務模組."""
import json
import logging
import uuid
from typing import TYPE_CHECKING, Any, NamedTuple

from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.core.exceptions import ErrorCode, ToukaException
from src.handlers.react_core import SNS_FAILURE_NOTICE
from src.models.context import PipelineContext
from src.models.sns import SNSIncomingEvent, SNSOutgoingMessage  # noqa: TC001
from src.protocols.sns_base import BaseSNSAdapter  # noqa: TC001
from src.services.agent_detector import detect_target_agent
from src.services.agent_service import agent_service
from src.services.auth_service import AuthService
from src.services.continuity_events import group_spoken_souls, record_sns_turn
from src.services.group_router import load_whitelist
from src.services.identity_service import identity_service
from src.services.proxy_service import process_proxy_request
from src.services.reply_in_flight import in_turn, replying
from src.services.running_commands import TURN_MARK_KEY, running_commands
from src.services.turn_records import close_records, start_records
from src.utils.async_db import SessionPersistenceError, session_service
from src.utils.sns_address import group_mentions_only, without_addresses
from src.utils.sns_reach import sns_may_reach
from src.utils.sns_sender import sns_message_content
from src.utils.text_position import utf16_len
from src.utils.tool_step_collector import ToolStepCollector

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)


# M3 fix: maximum allowed content length before regex processing.
# Prevents excessively long strings from being fed to the alias regex.
MAX_SNS_CONTENT_LENGTH: int = 10_000
# 一台機器人同時最多回幾則；SNS 認不出誰有 Touka 帳號，全部當外人，擁有者自己傳的也算
MAX_REPLIES_AT_ONCE: int = 4


class _Route(NamedTuple):
    """這則外人訊息由誰回答：機器人綁的靈魂、回答的靈魂、交給模型的內文、是不是群聊."""

    source: str
    target: str
    content: str
    is_group: bool

    def turn_key(self, event: SNSIncomingEvent, session_mode: str) -> tuple[str, ...]:
        """會寫進同一段對話的排同一隊：家模式不分頻道、平台與機器人，獨立模式各頻道分開."""
        if session_mode == "home" and not self.is_group:
            return ("home", self.target)
        who = f"group:{self.source}" if self.is_group else f"soul:{self.target}"
        return ("channel", event.platform, event.channel_id, who)


class SNSGatewayService:
    """大一統 SNS 通訊閘道器.

    負責標準化不同平台的通訊邏輯，並對接代理人執行層 (SOLID - SRP)。
    支援 @alias 語法自動切換至 ToukaGroup 群聊分發器（成員只限靈魂，ADR-0245）。
    """

    def __init__(self) -> None:
        """初始化閘道器."""
        self.last_session_id: str | None = None
        self.last_target_agent: str | None = None
        self.context: dict[str, Any] = {}

    def _guard_content_length(self, content: str) -> str:
        """Truncate content that exceeds MAX_SNS_CONTENT_LENGTH (M3 fix).

        Prevents excessively long strings from being fed into the alias regex,
        defending against ReDoS via crafted inputs.

        Args:
            content: Raw SNS message content.

        Returns:
            Content truncated to MAX_SNS_CONTENT_LENGTH if necessary.
        """
        if len(content) > MAX_SNS_CONTENT_LENGTH:
            logger.warning(
                "⚠️ [SNSGateway] Content truncated from %d to %d chars (ReDoS guard).",
                len(content),
                MAX_SNS_CONTENT_LENGTH,
            )
            return content[:MAX_SNS_CONTENT_LENGTH]
        return content

    @staticmethod
    async def _save_user_message(
        session_id: str | None, content: str, identity: "AgentIdentity"
    ) -> None:
        """有對話時把外人訊息寫進去；寫不進去回 ``SESSION_SAVE_FAILED``."""
        if session_id and not await session_service.append_message_to_session(
            session_id, "user", content, identity=identity
        ):
            raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)

    @staticmethod
    async def _collect_reply(response: Any, tool_steps: ToolStepCollector) -> str:
        """把串流回應的 SSE 片段接成完整文字，工具步驟一併交給收集器（ADR-0319 PR 2）."""
        full_text = ""
        async for chunk in response.body_iterator:
            if isinstance(chunk, bytes):
                chunk = chunk.decode("utf-8")
            tool_steps.feed_sse(chunk)

            lines = chunk.split("\n\n")
            for line in lines:
                line = line.strip()
                if not line.startswith("data: "):
                    continue
                data_str = line[6:]
                if data_str == "[DONE]":
                    continue
                try:
                    data = json.loads(data_str)
                    delta = data.get("choices", [{}])[0].get("delta", {})
                    if "content" in delta:
                        full_text += delta["content"]
                except Exception:
                    logger.exception("Failed to parse SSE chunk")
                    continue
        return full_text

    def _warn_if_unverified(self, event: SNSIncomingEvent) -> None:
        """Log a warning when processing an SNS event that has not been signature-verified.

        C7 fix: every incoming SNS event should be authenticated by the platform
        SDK before being processed. Platform adapters MUST set event.is_verified=True
        only after successful HMAC/signature validation.
        """
        if not event.is_verified:
            logger.warning(
                "⚠️  [C7] Processing unverified SNS event from platform=%s channel=%s. "
                "Platform adapter should validate webhook signature and set is_verified=True.",
                event.platform,
                event.channel_id,
            )

    @staticmethod
    def _named_soul(own: str, content: str) -> str:
        """沒有加 @ 時叫到的靈魂；不是靈魂、不是同一位擁有者的、查不出來，都由 ``own`` 自己回答.

        換到別的靈魂要 ``sns_may_reach``（ADR-0276 §4）；使用者清單只在換目標時讀。
        """
        text = without_addresses(content)
        try:
            named = detect_target_agent([{"role": "user", "content": text}], "")
            passport = agent_service.identify_agent(named) if named else None
            if not passport or not passport["is_toukasoul"] or passport["agent_id"] == own:
                return own
            target = passport["agent_id"]
            return target if sns_may_reach(own, target, AuthService().get_all_users()) else own
        except Exception as exc:
            logger.warning("SNS: who was named is unclear (%s)", type(exc).__name__)
            return own

    def _route(self, adapter: BaseSNSAdapter, event: SNSIncomingEvent) -> _Route:
        """決定由誰回答（沒有 await，排隊照抵達順序）；停用的、綁的不是靈魂的一律拒絕."""
        # 停用或整批重載後的機器人（ADR-0326）：停不下來也不再轉訊息，任何讀寫之前就拒絕
        try:
            source = None if adapter.retired else agent_service.identify_agent(adapter.agent_id)
        except Exception:
            source = None
        if not source or not source["is_toukasoul"]:
            raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
        own = source["agent_id"]
        # 點到群聊白名單裡的名字才進群聊；信箱、<@編號>、@everyone 不算
        souls = {str(alias).lower(): str(soul) for alias, soul in load_whitelist().items()}
        mentions = group_mentions_only(event.content, souls)
        if mentions is not None:
            return _Route(own, own, mentions, is_group=True)
        return _Route(own, self._named_soul(own, event.content), event.content, is_group=False)

    async def on_event(
        self,
        adapter: BaseSNSAdapter,
        event: SNSIncomingEvent,
        session_mode: str = "independent",
    ) -> str:
        """處理來自任何 SNS 適配器的統一事件；會寫進同一段對話的一次一則（ADR-0276 修訂）.

        Args:
            adapter: 發送事件的適配器實例。
            event: 標準化的輸入事件。
            session_mode: 對話模式 ('independent' 或 'home')。

        Returns:
            str: AI 生成的最終回覆內容。
        """
        turn_mark = running_commands.mark()  # 指令從這裡起算（ADR-0363）
        # M3 fix: guard content length before any regex processing
        event = event.model_copy(
            update={"content": self._guard_content_length(event.content)}
        )
        route = self._route(adapter, event)
        # C7 fix: warn if event has not been signature-verified by the platform adapter
        self._warn_if_unverified(event)
        key = route.turn_key(event, session_mode)
        # 同一個外人的先自己排：連發時別人最多只等他一則；排太久的不接（不會一起湧進下面那一隊）
        async with in_turn("sender", event.platform, event.sender_id, *key) as in_time:
            if not in_time:
                raise ToukaException(ErrorCode.SESSION_TURN_RUNNING)
            # 輪到自己才拿名額（拿著名額的不再等輪到，不會互等）；滿了就等，不丟。
            # 名額照平台與綁的靈魂算，不跟著 adapter：重載後，舊的還沒回完的照算、回完就還。
            # Telegram 以前就是一則一則回，等再久都照順序；Discord 等太久就不等了
            async with (
                in_turn(*key, patient=event.platform == "telegram"),
                in_turn("bot", event.platform, route.source,
                        at_once=MAX_REPLIES_AT_ONCE, patient=True),
            ):
                # 等的時候可能被停用、換主人或改了名單：和剛才不一樣就拒絕
                if self._route(adapter, event) != route:
                    raise ToukaException(ErrorCode.SESSION_SCOPE_MISMATCH)
                return await self._answer(adapter, event, route, session_mode, turn_mark)

    @staticmethod
    async def _conversation(
        route: _Route, event: SNSIncomingEvent, identity: "AgentIdentity", session_mode: str
    ) -> tuple[str | None, bool]:
        """這則存進哪段對話、那段是不是家；群聊不存."""
        if route.is_group:
            return None, False
        if session_mode == "home":
            home = await session_service.read_home_snapshot(identity)
            if home is not None:
                return home.session["id"], True
        return await session_service.open_channel_session(
            "sns", identity, event.platform, event.channel_id,
            title=f"{event.platform.capitalize()}: {event.channel_id}",
        ), False

    async def _answer(
        self,
        adapter: BaseSNSAdapter,
        event: SNSIncomingEvent,
        route: _Route,
        session_mode: str,
        turn_mark: int,
    ) -> str:
        """輪到這一則：選好對話、交給模型、送出、存檔；回送出去的文字."""
        self.last_session_id = None
        is_group, target_agent_id = route.is_group, route.target
        event = event.model_copy(update={"content": route.content})
        identity = identity_service.get_identity(target_agent_id)
        self.last_target_agent = "ToukaGroup" if is_group else target_agent_id
        session_id, at_home = await self._conversation(route, event, identity, session_mode)
        self.last_session_id = session_id

        # 外人訊息加固定開頭（存檔與送出一致），Auto 審查員的使用者原意不會把它當成人類原話
        #    （R-2c ① #3）；下一行寫平台與發言者（ADR-0322 PR 3）
        content = sns_message_content(event)

        # 4. 呼叫 Proxy 執行層
        # 外人訊息不帶靈魂身分進 pipeline：技能與特權維持零，只固定目標靈魂與對話。
        ctx = PipelineContext(**{
            **self.context,
            "is_native": False,
            "session_id": session_id,
            "agent_id": identity.agent_id,
            "sns_source": True,
            # 機器人綁的靈魂（正式化過）：群聊沒有呼叫者身分時照它檢查成員（ADR-0327）
            "sns_soul": route.source,
            # 失敗句由這裡接在外送文字後面，不當成回覆文字存進對話（ADR-0322 PR 2）
            "caller_sends_failure_text": True,
            TURN_MARK_KEY: turn_mark,
        })

        # 4a. 決定模型：@alias → ToukaGroup 群聊分發器，否則單 Agent
        model_name = (
            "ToukaGroup"
            if is_group
            else target_agent_id
        )

        request = OpenAIChatRequest(
            model=model_name,
            messages=[OpenAIMessage(role="user", content=content)],
            stream=True,
            session_id=session_id,
        )

        # 顯示正在輸入中
        await adapter.show_typing(event.channel_id)

        # 4b. 紀錄 User 訊息：pipeline 跑完才存，UserPromptSubmit hook 擋下的不寫進對話、
        #     也不回覆外人（擋下原因是設定的一部分，不給外人看；ADR-0292），只記一筆 log；
        #     擁有者按停止時訊息照存、不回覆外人，也不往外丟（平台那邊才不會回「內部錯誤」）；
        #     其他錯誤照舊先存再往外丟。回覆是串流，存好之前不會讀，存不進去就不呼叫模型。
        reply_id = str(uuid.uuid4())  # 完整紀錄邊跑邊寫，先定好這則的編號（ADR-0382）
        records = start_records(ctx, session_id, reply_id)
        try:
            response = await process_proxy_request(request, ctx, is_anthropic=False)
        except ToukaException as exc:
            if exc.code == ErrorCode.HOOK_PROMPT_BLOCKED:
                logger.info(
                    "SNS message from platform=%s channel=%s was blocked by a hook",
                    event.platform,
                    event.channel_id,
                )
                return ""
            if exc.code == ErrorCode.SESSION_OLD_HOME_READ_ONLY:  # 家剛被換走：不存進舊家
                raise
            await self._save_user_message(session_id, content, identity)
            if exc.code == ErrorCode.PROMPT_STOPPED:
                logger.info(
                    "SNS message from platform=%s channel=%s was stopped before a reply",
                    event.platform,
                    event.channel_id,
                )
                return ""
            raise
        except Exception:
            await self._save_user_message(session_id, content, identity)
            raise
        await self._save_user_message(session_id, content, identity)

        # 5. 聚合回應、先送再存（ADR-0322 PR 2）：存好之前這段對話算有回覆在跑，換家交接要等
        #    （ADR-0307；外人訊息剛存好，中間沒有 await）。外送的是模型寫的文字，模型失敗時再接
        #    固定失敗文字；存下的只有模型寫的文字，節點標出錯或沒送到。
        with replying(session_id):
            tool_steps = ToolStepCollector(records)
            full_text = await self._collect_reply(response, tool_steps)
            failed = bool(ctx.get("model_failed"))
            outgoing = full_text
            if failed:
                outgoing = "\n\n".join(part for part in (full_text, SNS_FAILURE_NOTICE) if part)
            if session_id:
                # 送出前先確認這段對話還在、還歸這個靈魂（串流期間可能被刪掉或改掉）；
                # 不對就照舊拒絕、不送。外人訊息剛存好，對話不在只可能是被刪掉了
                snapshot = await session_service.read_execution_snapshot(session_id, identity)
                if snapshot.session is None:
                    raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)
            # 只有空白的回覆平台會拒收，不送也不算沒送到
            delivered = (
                await self._deliver(adapter, event.channel_id, outgoing)
                if outgoing.strip()
                else True
            )
            # 送到了才記在哪裡說過（ADR-0323）：群聊照分發器記下的名單；
            # 單人在家模式不記（回合在家裡）
            if delivered and is_group:
                for member in group_spoken_souls(ctx):
                    record_sns_turn(member, event.platform, event.channel_id, session_id=None)
            elif delivered and not failed and full_text.strip() and not at_home:
                record_sns_turn(identity, event.platform, event.channel_id, session_id=session_id)
            # 只用了工具或只有小提示、沒有文字的也存（留給下一輪的工具紀錄與網頁），但不往外送
            await close_records(tool_steps)
            fields = tool_steps.node_fields(text_length=utf16_len(full_text))
            if failed:
                fields["generationFailed"] = True
            if session_id and (full_text or fields):
                if not delivered:
                    fields.update(deliveryFailed=True, deliveryPlatform=event.platform)
                await self._save_reply(session_id, full_text, identity, fields, reply_id)

        return outgoing

    @staticmethod
    async def _save_reply(
        session_id: str,
        text: str,
        identity: "AgentIdentity",
        fields: dict[str, Any],
        reply_id: str | None = None,
    ) -> None:
        """外人已經收到回覆之後才存.

        存不進去只記 log，不往 adapter 丟：平台才不會再回外人一句內部錯誤。
        """
        try:
            saved = await session_service.append_message_to_session(
                session_id, "assistant", text, name=identity.agent_id, identity=identity,
                extra_fields=fields, reply_id=reply_id,
            )
        except ToukaException as exc:
            logger.warning("%s", exc.code.name)
            return
        except SessionPersistenceError:
            logger.warning("%s", ErrorCode.SESSION_SAVE_FAILED.name)
            return
        if not saved:
            logger.warning("%s", ErrorCode.SESSION_SAVE_FAILED.name)

    @staticmethod
    async def _deliver(adapter: BaseSNSAdapter, channel_id: str, text: str) -> bool:
        """送出一則回覆；adapter 回 ``False`` 或丟例外都算沒送到（只記 log）."""
        try:
            sent = await adapter.send_message(channel_id, SNSOutgoingMessage(text=text))
        except Exception:
            logger.exception("SNS reply could not be delivered")
            return False
        return sent is not False


# Singleton 實例
sns_gateway = SNSGatewayService()
