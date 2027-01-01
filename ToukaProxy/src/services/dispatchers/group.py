import contextlib
import copy
import functools
import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any

from src.adapters.content_normalize import append_to_last_user
from src.adapters.schemas import AnthropicMessage, OpenAIChatRequest, OpenAIMessage
from src.config import get_config_dir
from src.core.exceptions import ErrorCode, ToukaException
from src.models.context import PipelineContext  # noqa: TC001
from src.models.identity import AgentIdentity
from src.services.auth_service import AuthService
from src.services.authorization_gateway import can_drive_soul
from src.services.client_system import CLIENT_SYSTEM_KEY
from src.services.continuity_events import note_group_member_spoke
from src.services.continuity_lines import build_group_member_continuity
from src.services.dispatchers.factory import get_stream_generator
from src.services.dispatchers.utils import strip_redundant_labels
from src.services.group_router import make_alias_resolver, parse_group_roster
from src.services.mainline_service import inject_mainline
from src.services.model_manager import model_manager
from src.services.project_rules_context import PROJECT_RULES_KEY
from src.services.prompt_blocks import IDE_CONTEXT, wrap_block
from src.services.resource_manager import resource_manager
from src.services.soul_service import soul_service
from src.services.turn_spend import turn_spend
from src.utils.ask_user_stop import UNANSWERED_KEY
from src.utils.brain_persistence import get_active_brain, record_working_brain
from src.utils.group_member_view import (
    MEMBER_SEPARATOR,
    LabelGuard,
    SpokenTurn,
    awareness_note,
    member_failed_mark,
    member_label,
    member_messages,
    neutralize_system_markers,
)
from src.utils.local_bridge_gate import LOCAL_TALK_KEY, LOCAL_TURN_KEY
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.owner_message import SENT_STATE_KEY
from src.utils.progress_events import TURN_SPEND_CAP, group_event
from src.utils.sns_reach import sns_may_reach
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)

# 成員回覆開頭先留這麼多字（或到第一個換行）找它自己加的標籤
OWN_LABEL_SCAN_CHARS = 50

# SNS 外人點到機器人擁有者以外的靈魂、或讀不到使用者清單時（ADR-0327）；不寫出擁有者是誰
SNS_GROUP_REFUSAL = "群聊只限這個機器人的擁有者的靈魂。"
# 沒有呼叫者身分、也不是 SNS 閘道進來的群聊（ADR-0327）
NO_IDENTITY_REFUSAL = "群聊需要身分，這一輪不派發。"


def _refusal(roster: list[dict[str, str]], context: PipelineContext) -> str | None:
    """名單裡有一位叫不到就回拒絕的說明，整輪不派發；都可以回 None.

    有呼叫者身分：每位都要 ``can_drive_soul``（ADR-0245 修補）。沒有身分時只剩 SNS 閘道進來的，
    照閘道寫入的 ``sns_soul`` 用 ``sns_may_reach`` 檢查（ADR-0327）；使用者清單只在名單裡有
    別的靈魂時才讀，讀不到也拒絕。
    """
    caller = context.get("identity")
    if caller is not None:
        denied = next(
            (e for e in roster if not can_drive_soul(caller, AgentIdentity(agent_id=e["id"]))),
            None,
        )
        if denied is None:
            return None
        return f"沒有權限和『@{denied['name']}』對話，只限靈魂本身、擁有者或管理員。"
    source = context.get("sns_soul")
    if not source:
        logger.warning("Group round without an identity or an SNS soul was not dispatched")
        return NO_IDENTITY_REFUSAL
    others = [entry["id"] for entry in roster if entry["id"] != source]
    if not others:
        return None
    try:
        users = AuthService().get_all_users()
    except Exception:
        logger.warning("Group round from SNS not dispatched: users unreadable", exc_info=True)
        return SNS_GROUP_REFUSAL
    if all(sns_may_reach(source, member, users) for member in others):
        return None
    return SNS_GROUP_REFUSAL


def _member_brains(roster: list[dict[str, str]]) -> tuple[dict[str, str], str | None]:
    """每位成員送出用的模型名（ADR-0250 A3／A5）；有一位沒設或名字模糊就回點名的錯誤訊息。"""
    brains: dict[str, str] = {}
    for entry in roster:
        brain = get_active_brain(AgentIdentity(agent_id=entry["id"]))
        code = ErrorCode.AGENT_BRAIN_NOT_SET
        if brain:
            try:
                brains[entry["id"]] = model_manager.request_model_name(brain)
                continue
            except ToukaException as exc:
                code = exc.code
        logger.warning("Group member '%s' not dispatched: %s", entry["id"], code.name)
        reason = (
            "還沒設定主要模型"
            if code is ErrorCode.AGENT_BRAIN_NOT_SET
            else "的主要模型名稱只差大小寫、無法判斷"
        )
        return {}, f"『@{entry['name']}』{reason}，請先到靈魂設定選擇主要模型。"
    return brains, None


async def dispatch_group_stream(
    request: Any,
    request_id: str,
    start_time: float,
    context: PipelineContext,
) -> AsyncGenerator[str]:
    """Multi-agent group chat dispatcher (members are souls only, ADR-0245)."""
    turn_spend(context)  # 先開帳：成員複製 ctx 時共用同一本（ADR-0372）
    registry_path = get_config_dir() / "agents_registry.json"
    data = resource_manager.read_json(str(registry_path))
    registry = data if data else {}  # fallback: empty registry (no agents configured)

    roster = parse_group_roster(request.messages, registry)
    if isinstance(roster, list):  # 有一位成員叫不到，整輪不派發（ADR-0245 修補、ADR-0327）
        refusal = _refusal(roster, context)
        if refusal:
            roster = {"error": refusal}
    brains: dict[str, str] = {}
    if isinstance(roster, list):  # ADR-0250 A3：有一位沒有可用的主要模型，整輪不派發
        brains, brain_error = _member_brains(roster)
        if brain_error:
            roster = {"error": brain_error}

    if isinstance(roster, dict) and "error" in roster:
        error_msg = roster["error"]
        is_openai_req = isinstance(request, OpenAIChatRequest)
        if context.get("is_native", False) and not is_openai_req:
            payload = {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": f"❌ **系統提示**：{error_msg}\n\n"},
            }
            yield f"data: {json.dumps(payload)}\n\n"
        else:
            payload = {
                "id": str(uuid.uuid4()),
                "object": "chat.completion.chunk",
                "created": int(get_current_epoch()),
                "model": "ToukaGroup",
                "choices": [
                    {"index": 0, "delta": {"content": f"❌ **系統提示**：{error_msg}\n\n"}}
                ],
                "system_fingerprint": None,
            }
            yield f"data: {json.dumps(payload)}\n\n"
        return

    if not roster:
        error_msg = "群組對話中未指定任何代理人，請使用 @名稱 標記要對話的對象。"
        is_openai_req = isinstance(request, OpenAIChatRequest)
        if context.get("is_native", False) and not is_openai_req:
            payload = {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": f"❌ **系統提示**：{error_msg}\n\n"},
            }
            yield f"data: {json.dumps(payload)}\n\n"
        else:
            payload = {
                "id": str(uuid.uuid4()),
                "object": "chat.completion.chunk",
                "created": int(get_current_epoch()),
                "model": "ToukaGroup",
                "choices": [
                    {"index": 0, "delta": {"content": f"❌ **系統提示**：{error_msg}\n\n"}}
                ],
                "system_fingerprint": None,
            }
            yield f"data: {json.dumps(payload)}\n\n"
        return

    is_openai_req = isinstance(request, OpenAIChatRequest)
    msg_cls = OpenAIMessage if is_openai_req else AnthropicMessage
    # 標籤與分隔照舊依 is_native；成員文字照收到的片段格式重組（還沒收到片段時依請求種類）
    label_native = bool(context.get("is_native", False)) and not is_openai_req
    text_native = not is_openai_req
    resolve_alias = _alias_resolver(roster, registry)
    aliases = [entry["name"] for entry in roster]
    carried = any(entry.get("carried") for entry in roster)
    spoken: list[SpokenTurn] = []

    for idx, entry in enumerate(roster):
        alias_name = entry["name"]
        target_agent = entry["id"]

        # P1 結構化進度：群聊正在處理第 (idx+1)/len(roster) 位成員（@alias 顯示名）
        yield (
            f"data: {json.dumps(group_event(index=idx + 1, total=len(roster), agent=alias_name))}\n\n"
        )

        # 這位成員看到的訊息：自己說的算 assistant，別人說的包成群聊成員發言放在 user 那側；
        # 只對請求原本的訊息與這一輪已說過的人做，在套靈魂與主線之前（ADR-0322）
        current_request = copy.deepcopy(request)
        current_request.messages = member_messages(
            current_request.messages,
            self_id=target_agent,
            self_alias=alias_name,
            resolve=resolve_alias,
            spoken=spoken,
            make=functools.partial(_message, msg_cls),
        )

        # 成員一律是靈魂：parse_group_roster 只回 agents_registry 的鍵（ADR-0245）
        target_identity = AgentIdentity(agent_id=target_agent)
        brain_model = brains[target_agent]
        current_request.model = brain_model
        soul_service.apply_soul_to_request(
            current_request, target_identity, client_system=context.get(CLIENT_SYSTEM_KEY)
        )
        await inject_mainline(  # 前情＋家原文（ADR-0305）；無痕都不帶
            current_request,
            target_identity,
            mode="incognito" if context.get("incognito") else "group",
            sns=bool(context.get("sns_source")),
            notes_ctx=context,
        )
        neutralize_system_markers(current_request)  # 前情裡也假造不了群聊成員發言

        ide_ctx = getattr(request, "ide_context", None)
        ide_note = ""
        if ide_ctx:
            fn = ide_ctx.get("fileName", "Unknown")
            ln = ide_ctx.get("line", "?")
            ide_note = "\n" + wrap_block(IDE_CONTEXT, f"📄 {fn} | 📍 Line {ln}")

        append_to_last_user(
            current_request,
            awareness_note(
                brain=brain_model,
                aliases=aliases,
                index=idx,
                carried=carried,
                sns=bool(context.get("sns_source")),
                ide_note=ide_note,
            ),
        )
        # 成員也知道現在幾點、這是群聊（精簡版，不讀家也不寫事件；ADR-0323）
        append_to_last_user(
            current_request,
            "\n\n" + build_group_member_continuity(incognito=bool(context.get("incognito"))),
        )

        # UI Label Prefix
        yield _text_chunk(member_label(alias_name), native=label_native)

        member = _MemberText(alias_name, native=text_native)

        # Nested context for individual agent call
        nested_ctx = context.model_copy()
        nested_ctx["is_toukasoul"] = True
        # 成員的 ctx 看起來和直接跟靈魂聊天一樣：標成群聊，執行器才不讓它用使用者各自授權的 MCP
        nested_ctx[GROUP_MEMBER_FLAG] = True
        nested_ctx[SENT_STATE_KEY] = None  # 人的話是對整個群聊說的，成員不拿來當授權依據
        # 成員碰不到使用者的電腦：不能跑程式（ADR-0353），也看不到檔案
        nested_ctx[LOCAL_TURN_KEY] = nested_ctx[LOCAL_TALK_KEY] = None
        nested_ctx[PROJECT_RULES_KEY] = None  # 專案的 AGENTS.md 不進群聊（ADR-0363 PR 4）
        # 失敗句不混進成員的話：由這裡補給外面，下一位只看到「這一輪出錯」（ADR-0322）
        nested_ctx["caller_sends_failure_text"] = True

        stream_gen = await get_stream_generator(
            brain_model,
            current_request,
            target_identity,
            request_id,
            start_time,
            nested_ctx,
            # 不傳的話非 Claude 成員的 ctx 對話編號會被設成 None，按停止停不了它（ADR-0323）
            session_id=context.get("session_id"),
        )
        sns = bool(context.get("sns_source"))

        # 這一輪被系統結束時外面關掉的是這一層：成員的生成也要馬上關（ADR-0372）
        async with contextlib.aclosing(stream_gen):
            async for chunk in stream_gen:
                if chunk.strip() == "data: [DONE]":
                    tail = member.finish(_failure_text(nested_ctx, alias_name, sns=sns))
                    if tail:
                        yield _text_chunk(tail, native=member.native)
                    yield chunk
                    continue

                if chunk.startswith("data: "):
                    try:
                        data = json.loads(chunk[6:])
                        text_delta, is_tool_call = _delta_of(data)

                        if not text_delta and not is_tool_call:
                            yield chunk
                            continue

                        member.native = "choices" not in data
                        if is_tool_call:
                            released = member.before_tool_call()
                            if released:
                                yield _text_chunk(released, native=member.native)
                            member.full += text_delta
                            yield chunk
                            continue

                        released = member.text(text_delta)
                        if released == text_delta:
                            yield chunk  # 沒有留字也沒有改字：原樣轉送（保留片段的其他欄位）
                        elif released:
                            yield _text_chunk(released, native=member.native)
                        continue
                    except Exception:
                        if member.started:
                            yield chunk
                        continue

                if member.started or not chunk.startswith("data: "):
                    yield chunk

        tail = member.finish(_failure_text(nested_ctx, alias_name, sns=sns))
        if tail:
            yield _text_chunk(tail, native=member.native)

        # 說完了就記在哪裡說過（失敗不算；只記在哪、不記內容，ADR-0323）
        if not nested_ctx.get("model_failed"):
            note_group_member_spoke(context, target_identity)

        # 這位成員問的問題沒等到回答，或這一輪花到上限：整輪停下，下一位成員不再呼叫模型
        #（ADR-0308、ADR-0372）
        if nested_ctx.get(UNANSWERED_KEY) or nested_ctx.get("model_error_type") == TURN_SPEND_CAP:
            record_working_brain(target_identity, brain_model)  # 這位的模型呼叫是成功的
            break

        if idx < len(roster) - 1:
            yield _text_chunk(MEMBER_SEPARATOR, native=label_native)

        spoken.append(
            SpokenTurn(
                alias=alias_name,
                soul_id=target_agent,
                text=strip_redundant_labels(member.full, alias_name),
                failed=bool(nested_ctx.get("model_failed")),
            )
        )
        record_working_brain(target_identity, brain_model)


@dataclass
class _MemberText:
    """一位成員串流出來的文字：先拿掉開頭自己加的標籤，再經守門換掉偽造的成員標籤。"""

    alias: str
    native: bool = False  # 重組片段用的格式：照最近收到的片段（Anthropic 原生或 OpenAI）
    guard: LabelGuard = field(default_factory=LabelGuard)
    buffer: str = ""
    full: str = ""
    started: bool = False
    finished: bool = False

    def _strip_own_label(self, text: str) -> str:
        pattern = (
            rf"^\s*(\*\*|__)?\s*[【\[\(]?\s*{re.escape(self.alias)}"
            rf"\s*[】\]\)]?\s*(\*\*|__)?\s*[:：\s-]*\n*"
        )
        return re.sub(pattern, "", text, count=1, flags=re.IGNORECASE)

    def text(self, delta: str) -> str:
        """收一段文字，回傳現在可以送出的部分（開頭幾十字內或第一個換行前先留著找標籤）。"""
        self.full += delta
        if self.started:
            return self.guard.feed(delta)
        self.buffer += delta
        if len(self.buffer) > OWN_LABEL_SCAN_CHARS or "\n" in self.buffer:
            self.started = True
            return self.guard.feed(self._strip_own_label(self.buffer))
        return ""

    def before_tool_call(self) -> str:
        """工具呼叫前：開頭還留著的文字先處理掉。"""
        if self.started:
            return ""
        self.started = True
        return self.guard.feed(self._strip_own_label(self.buffer)) if self.buffer else ""

    def finish(self, failure: str | None) -> str:
        """收尾（只做一次）：開頭還留著的、守門留著的尾巴，失敗時再接失敗句。"""
        if self.finished:
            return ""
        self.finished = True
        out = self.before_tool_call() + self.guard.flush()
        if failure:
            out += ("\n\n" if self.full.strip() else "") + failure
        return out


def _delta_of(data: dict[str, Any]) -> tuple[str, bool]:
    """一個串流片段裡的文字，以及它是不是工具呼叫（OpenAI 與 Anthropic 兩種格式）。"""
    if "choices" in data and len(data["choices"]) > 0:
        delta = data["choices"][0].get("delta", {})
        return delta.get("content", "") or "", bool(delta.get("tool_calls"))
    if data.get("type") == "content_block_delta":
        return data["delta"].get("text", "") or "", False
    if data.get("type") in ["content_block_start", "message_start"]:
        return "", data.get("content_block", {}).get("type") != "text"
    return "", False


def _failure_text(nested_ctx: PipelineContext, alias: str, *, sns: bool) -> str | None:
    """成員模型失敗時接在它段落最後的文字。

    ``react_core`` 記下的失敗句已遮罩；SNS 是給外人的固定文字、照原樣送。一般群聊包成出錯記號，
    自己送歷史的 API 用戶端下一輪送回來時認得出是出錯、不是這位成員說的話（ADR-0323）。
    """
    if not nested_ctx.get("model_failed"):
        return None
    text = nested_ctx.get("model_failure_text")
    if not text or sns:
        return text
    return member_failed_mark(alias, text)


def _message(msg_cls: type[Any], role: str, content: Any) -> Any:
    return msg_cls(role=role, content=content)


def _text_chunk(text: str, *, native: bool) -> str:
    """一段文字的串流片段（Anthropic 原生或 OpenAI 格式）。"""
    if native:
        payload: dict[str, Any] = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        }
    else:
        payload = {"choices": [{"delta": {"content": text}, "index": 0}]}
    return f"data: {json.dumps(payload)}\n\n"


def _alias_resolver(roster: list[dict[str, Any]], registry: dict) -> Callable[[str], str | None]:
    """舊回合標籤的別名 → 靈魂 ID：先看這一輪的名單，再看白名單（用到才讀，ADR-0322）。"""
    this_round = {entry["name"].lower(): entry["id"] for entry in roster}
    whitelist: list[Callable[[str], str | None]] = []

    def resolve(alias: str) -> str | None:
        found = this_round.get(alias.lower())
        if found is not None:
            return found
        if not whitelist:
            whitelist.append(make_alias_resolver(registry))
        return whitelist[0](alias)

    return resolve
