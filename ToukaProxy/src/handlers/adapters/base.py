"""Provider Adapter 合約（react-core-extraction；`typing.Protocol`＝DIP 鐵則）。

核心（react_core）唯一消費本合約；adapter 之間互不相識。設計不變式：

- ``Turn.raw_assistant`` 對核心**不透明**——歷史寫回一律把 provider 原形交回
  adapter（claude thinking/tool_use blocks、gemini parts 的 id 配對不得被核心
  以正規化資料重建）。
- ``send_round`` 失敗一律回 ``RoundError(user_message)``（不拋例外）——訊息文字
  屬 wire 方言（各供應商錯誤格式不同），核心只負責 yield＋收流。
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

from src.services.context_room import cleared_text, result_clearable
from src.utils.secret_text import sanitize_error_text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from src.models.interjection import Interjection
    from src.services.tool_images import SentImage, ToolImage

    from .usage import PartialUsage

# 正規化停止原因（ADR-0244）：end＝模型自己正常收尾（含工具輪）；max_tokens＝輸出被截斷；
# refusal＝模型拒答；safety＝廠商安全過濾；error＝其他一切（未知值、缺欄、形狀異常）；
# context_too_long＝模型讀到 context window 上限、回覆被切斷（Claude
# ``model_context_window_exceeded``，ADR-0368）。
StopReason = Literal["end", "max_tokens", "refusal", "safety", "error", "context_too_long"]

# 思考強度（r55）：只讓 Claude 5.5 少想；不影響路由、工具、權限、花費上限、身分。主迴圈由
# routers/proxy.py、complete_once 由用途表放進 adapter context 的同一個鍵，只有 ClaudeAdapter 讀。
ThinkingProfile = Literal["minimal"]
THINKING_PROFILE_KEY = "thinking_profile"

# 插話範本（ADR-0249 第 4a 段）：事實陳述，四家共用；多則依序各成一段。
INTERJECTION_TEMPLATE = "使用者在工具執行期間補充：{text}"
# 第 4b 段：Ctrl+Enter 打斷回答（或一輪開始前就搶先）時用這句（4a 裁定 6：事實陳述）
INTERRUPT_TEMPLATE = "使用者打斷了正在寫的回答並補充：{text}"


def interjection_text(items: Iterable[Interjection], *, interrupted: bool = False) -> str:
    """把取出的插話照範本組成一段文字（各家共用）；``interrupted`` 用打斷的範本。"""
    template = INTERRUPT_TEMPLATE if interrupted else INTERJECTION_TEMPLATE
    return "\n\n".join(template.format(text=item.text) for item in items)


def hold_key(holder: dict[str, Any], key: str) -> Callable[[], None]:
    """記下 ``holder[key]`` 的現值（或不存在），回傳還原函式（hold_tool_choice 用）。"""
    had, old = key in holder, copy.deepcopy(holder.get(key))

    def restore() -> None:
        if had:
            holder[key] = old
        else:
            holder.pop(key, None)

    return restore


def round_has_tools(holder: dict[str, Any]) -> bool:
    """這一輪實際送出的請求有沒有工具（四家的 tools 都在同一個 dict；空的不送）."""
    return bool(holder.get("tools"))


def hold_tool_setting(
    holder: dict[str, Any], key: str, apply: Callable[[], None]
) -> Callable[[], None]:
    """暫時套用 ``apply``（設 tool_choice）並回傳還原函式；這一輪沒有 tools 時什麼都不改。

    沒有 tools 卻送 tool_choice 會被廠商拒絕（M9-R1a）；四家的 tools 和 tool_choice 在同一個 dict。
    """
    if not round_has_tools(holder):
        return lambda: None
    restore = hold_key(holder, key)
    apply()
    return restore


def only_keys(messages: list[Any], keys: frozenset[str]) -> list[Any]:
    """外送前逐則白名單：每則 dict 訊息只留 ``keys`` 的欄位（新 dict；非 dict 原樣）。"""
    return [{k: v for k, v in m.items() if k in keys} if isinstance(m, dict) else m
            for m in messages]


def text_setter(holder: dict[str, Any], key: str) -> Callable[[str], None]:
    """``holder[key]`` 換成一句話（工具結果的文字在哪一格，各家不同）."""

    def put(note: str) -> None:
        holder[key] = note

    return put


@dataclass
class ResultSlots:
    """這一輪放進請求的工具結果，舊的在前；清掉時換成 CLEARED_RESULT_NOTE，清過的不再清（ADR-0368）.

    不能清的（``result_clearable`` 為假）記 None，和 ``ContextRoom`` 保持同樣的順序。接在結果
    後面的背景指令通知（``ToolResult.notices``）清掉時留著：取走就算看過，不會再給。
    """

    _puts: list[tuple[Callable[[str], None], str] | None] = field(default_factory=list)
    _cleared: int = 0
    # 一輪內整理（ADR-0369）：每一步開頭的訊息位置、在那之前的結果數與圖數；換進去的摘要在哪
    steps: list[tuple[int, int, int]] = field(default_factory=list)
    images: int = 0
    summary_at: int | None = None
    # 思考區塊綁定歷史的型號：這一輪的訊息（改了較早的結果或圖，之後的思考區塊拿掉；ADR-0369）
    bound: list[Any] | None = None

    def add(self, put: Callable[[str], None], result: ToolResult) -> None:
        """記下一個結果怎麼換成一句話（和要留著的通知）；不能清的記 None."""
        clearable = result_clearable(result.name, result.text, result.notices)
        self._puts.append((put, result.notices) if clearable else None)
        self.images += len(result.images)

    @property
    def count(self) -> int:
        """登記了幾個結果."""
        return len(self._puts)

    def mark_step(self, position: int) -> None:
        """模型這一步的訊息要寫在 ``position``（之後接這一步的工具結果）."""
        self.steps.append((position, self.count, self.images))

    def skip_to(self, count: int) -> None:
        """前 ``count`` 個結果已經不在請求裡：之後不再清，也不算清掉."""
        self._cleared = max(self._cleared, count)

    def clear(self, keep_last: int) -> int:
        """最新的 ``keep_last`` 個以外、還沒清的可清結果換成一句話；回清了幾個."""
        end = max(len(self._puts) - keep_last, 0)  # 要留的比登記的多就全部留著（同 ContextRoom）
        puts = [(index, slot) for index, slot in enumerate(self._puts[self._cleared:end],
                                                           self._cleared) if slot is not None]
        for _, (put, notices) in puts:
            put(cleared_text(notices))
        self._cleared = max(self._cleared, end)
        if puts:
            self.edited(puts[0][0])
        return len(puts)

    def watch(self, put: Callable[[str], None]) -> Callable[[str], None]:
        """最新那個結果裡的圖：換成一句話時也算改了那一步."""
        index = self.count - 1

        def swap(note: str) -> None:
            put(note)
            self.edited(index)

        return swap

    def edited(self, index: int) -> None:
        """第 ``index`` 個結果改了：``bound`` 時那一步之後的思考區塊全部拿掉（ADR-0369）.

        官方（preserved thinking）：改了較早的內容，之後的思考區塊都失效；拿掉最後一段思考區塊，
        前面的仍然有效。那一步的模型訊息在被改的結果之前，留著。沒記到步就全部拿掉。
        """
        if self.bound is not None:
            step = max((at for at, before, _ in self.steps if before <= index), default=-1)
            drop_thinking(self.bound, step + 1)


_TEXT_PARTS = frozenset({"text", "input_text", "output_text"})
_FILE_PARTS = frozenset({"image", "document", "image_url", "input_image", "input_file", "file"})
_DROPPED_THINKING = frozenset({"thinking", "redacted_thinking"})


@dataclass(frozen=True)
class HistoryItem:
    """請求裡的一則攤平成文字（ADR-0369）：圖與文件只記張數，思考不收，developer 算 system."""

    role: Literal["user", "assistant", "tool", "system", "summary"]
    text: str
    tool: str | None = None
    args: Mapping[str, Any] | None = None
    attachments: int = 0


@dataclass
class HistoryCut:
    """要換掉的那一段（由舊到新）；``replace(text)`` 才改請求、換成一則 user（只呼叫一次）."""

    items: list[HistoryItem]
    dropped_results: int
    dropped_images: int
    replace: Callable[[str], None]


def field_of(obj: Any, key: str) -> Any:
    """取 dict 的鍵或物件的屬性（SDK 物件與 dict 都讀得到）."""
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)


def _args(raw: Any) -> Mapping[str, Any] | None:
    if isinstance(raw, Mapping):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {"arguments": raw}


def parts_text(content: Any) -> tuple[str, int]:
    """字串或區塊清單 → (文字, 圖與文件張數)."""
    if isinstance(content, str):
        return content, 0
    texts, files = [], 0
    for part in content if isinstance(content, list) else ():
        kind = field_of(part, "type")
        if kind in _TEXT_PARTS and isinstance(field_of(part, "text"), str):
            texts.append(field_of(part, "text"))
        files += kind in _FILE_PARTS
    return "\n".join(texts), files


def _call(name: Any, args: Any) -> HistoryItem:
    return HistoryItem("assistant", "", name if isinstance(name, str) else None, _args(args))


def message_items(message: Any) -> list[HistoryItem]:
    """Claude、相容 Chat、Responses 的一則訊息（或 input item）攤平（三家的區塊名稱不衝突）."""
    kind = field_of(message, "type")
    if kind == "function_call":
        return [_call(field_of(message, "name"), field_of(message, "arguments"))]
    if kind == "function_call_output":
        text, files = parts_text(field_of(message, "output"))
        return [HistoryItem("tool", text, attachments=files)]
    role = {"assistant": "assistant", "tool": "tool", "system": "system",
            "developer": "system"}.get(field_of(message, "role"), "user")
    content = field_of(message, "content")
    calls: list[HistoryItem] = []
    for block in content if isinstance(content, list) else ():
        if field_of(block, "type") == "tool_use":
            calls.append(_call(field_of(block, "name"), field_of(block, "input")))
        elif field_of(block, "type") == "tool_result":
            text, files = parts_text(field_of(block, "content"))
            calls.append(HistoryItem("tool", text, attachments=files))
    for call in field_of(message, "tool_calls") or ():
        function = field_of(call, "function")
        calls.append(_call(field_of(function, "name"), field_of(function, "arguments")))
    text, files = parts_text(content)
    head = [HistoryItem(role, text, attachments=files)] if text or files else []
    return head + calls


def user_text_message(text: str) -> dict[str, Any]:
    """Claude、相容 Chat、Responses 共用的一則 user 文字訊息."""
    return {"role": "user", "content": text}


def drop_thinking(messages: list[Any], start: int) -> None:
    """``start`` 之後的 assistant 訊息拿掉思考區塊（文字與工具呼叫留著；ADR-0369）."""
    for message in messages[start:]:
        content = field_of(message, "content")
        if field_of(message, "role") == "assistant" and isinstance(content, list):
            message["content"] = [
                b for b in content if field_of(b, "type") not in _DROPPED_THINKING]


def cut_history(
    messages: list[Any], results: ResultSlots, keep_steps: int, *, head: int,
    normalize: Callable[[Any], list[HistoryItem]], user_message: Callable[[str], Any],
) -> HistoryCut | None:
    """從哪裡切（ADR-0369）；切點不大於 ``head``（系統提示之後）回 None.

    超過 ``keep_steps`` 步切在倒數第 ``keep_steps`` 步的開頭，不超過切在第一步的開頭，一步都沒有
    整段換掉。
    """
    steps = results.steps
    end = (len(messages), results.count, results.images)
    if len(steps) > keep_steps:
        cut, dropped, images = steps[len(steps) - keep_steps] if keep_steps > 0 else end
    else:
        cut, dropped, images = steps[0] if steps else end
    if cut <= head:
        return None
    items: list[HistoryItem] = []
    for index in range(head, cut):
        flat = normalize(messages[index])
        if index == results.summary_at:
            flat = [HistoryItem("summary", "\n".join(item.text for item in flat))]
        items += flat

    def apply(text: str) -> None:
        messages[head:cut] = [user_message(text)]
        shift = cut - head - 1
        results.steps = [(at - shift, r, i) for at, r, i in results.steps if at >= cut]
        results.summary_at = head
        results.skip_to(dropped)
        if results.bound is not None:  # 思考區塊綁定歷史：保留步驟的思考拿掉
            drop_thinking(messages, head + 1)

    return HistoryCut(items, dropped, images, apply)


def tool_args(raw: Any) -> Any:
    """工具參數的 JSON 文字 → 值；空白算沒有參數，解不開就原樣回傳（``ToolCall`` 會當成讀不懂）。"""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw) if raw.strip() else None
    except (ValueError, RecursionError):
        return raw


def tool_name(raw: Any) -> str:
    """廠商給的工具名；不是文字當成沒有名稱，主迴圈會請模型重來。"""
    return raw if isinstance(raw, str) else ""


def history_args(raw: Any) -> Any:
    """放回歷史的參數原文；不是物件就換成空物件，嚴格的伺服器才不會退回整個請求。"""
    return raw if isinstance(tool_args(raw), dict) else "{}"


@dataclass
class ToolCall:
    """正規化的工具呼叫（fan-out 用；歷史寫回不用它——見 raw_assistant 不變式）。

    參數只收物件：null 當成沒有參數；清單、數字、多包一層的字串等都算讀不懂，``args`` 留空、
    主迴圈不執行它（ADR-0254 2026-12-23 修訂）。四家 adapter 都給廠商的原值，規則只有這一份；
    名稱先經 ``tool_name``。
    """

    id: str | None
    name: str
    args: dict
    unreadable: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.args = tool_args(self.args)
        if not isinstance(self.args, dict):
            self.unreadable = self.args is not None
            self.args = {}


class ToolResult(NamedTuple):
    """一個工具的結果：給模型的文字，和它帶回的圖（ADR-0363 PR 3a）。

    ``notices``：``text`` 尾端接上的背景指令通知（ADR-0365），由 tool_executor 交出來；這個結果
    被清掉時留著（ADR-0368）。不從 ``text`` 裡找：工具輸出可以自己寫一段假的。
    """

    call_id: str | None
    name: str
    text: str
    images: tuple[ToolImage, ...] = ()
    notices: str = ""


@dataclass
class Turn:
    """一輪模型回合的正規化視圖。"""

    reasoning_text: str = ""  # 全部 reasoning（joined；資訊性視圖）
    # 逐段 reasoning（核心逐段 yield＝保真 claude 多 thinking block 的 chunk 邊界；
    # openai 單段、gemini 無〔拍板 K3〕）。空 list＝本輪無 reasoning。
    reasoning_parts: list[str] = field(default_factory=list)
    visible_text: str = ""  # 全部可見文字（joined；guard/累積用）
    # 逐段可見文字（核心逐段 yield＝保真 gemini 多 text part 的 chunk 邊界；
    # openai/claude 單段）。空 list＝本輪無文字。
    text_parts: list[str] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_assistant: Any = None  # provider 原形 assistant 訊息（歷史寫回專用、不透明）
    empty: bool = False  # 無 choices/candidates（上游異常形狀）→ 核心以 raw 作結
    refusal_text: str = ""  # 模型自己給的拒答文字（OpenAI／Responses；核心收尾時顯示）
    # 最後一個內容區塊是文字；會把思考原樣送回的 Claude、Responses 才填（ADR-0373）
    ends_with_text: bool = True


@dataclass
class MidLoopAction:
    """mid_loop_hook 的指示：先送出小提示事件、再重入迴圈（不 break）。

    警告是畫面上的小提示，不混進回覆文字（ADR-0322 PR 2b）。
    """

    notices: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RoundError:
    """上游回合失敗（傳輸/非 200）：user_message 為 wire 方言的使用者可read訊息。

    可重試時 adapter 另標 ``retry_note``（重試狀態文字的前半）與 ``retry_after``（秒；
    廠商要求的等待），由核心退避重送（3b-U5a，見 retry.py）；``error_type`` 是給 StopFailure
    hook 的固定類型（名稱照 Claude Code，對不上的是 ``unknown``，見 retry.py）；``busy``＝廠商
    開始做之前就因為忙線擋下（ADR-0373）；這幾欄不參與比較。

    這幾段文字都可能帶著廠商的錯誤原文，建立時就遮罩與限長：這裡是所有廠商的共同入口。
    ``dataclasses.replace`` 會再跑一次，遮兩次結果不變。
    """

    user_message: str
    retry_note: str | None = field(default=None, compare=False)
    retry_after: float | None = field(default=None, compare=False)
    error_type: str = field(default="unknown", compare=False)
    busy: bool = field(default=False, compare=False)
    detail: str | None = field(default=None, compare=False)  # 廠商的錯誤原文（給畫面）

    def __post_init__(self) -> None:
        self.user_message = sanitize_error_text(self.user_message)
        if self.detail is not None:
            self.detail = sanitize_error_text(self.detail) or None
        if self.retry_note is not None:
            self.retry_note = sanitize_error_text(self.retry_note)


# 回覆寫到輸出上限時接在那一段後面的說明（ADR-0373）；只在這一輪送出的請求裡，不進對話
CONTINUE_WRITING_NOTE = (
    "（系統）你的回覆寫到一次能輸出的上限被切斷了。從斷掉的地方接著寫，"
    "不要重複已經寫過的，也不要加開場白。"
)


class ProviderAdapter(Protocol):
    """供應商 wire 職責合約（契約測試＝tests/unit/test_adapter_contract.py）。"""

    # token_usage 遙測事件是否附 context_breakdown（分解 v1 僅 Claude 有值——
    # ADR-0092 Phase B；餘家 False＝事件形狀凍結不變）。
    emits_context_breakdown: bool
    # extract_final_text 已經是跨輪累積的全文（gemini）；其餘只有最後一段（ADR-0373）
    cumulative_final_text: bool

    async def prepare_request(self, request: Any, context: dict[str, Any]) -> Any:
        """整備 provider payload → 回傳 state（core 只透傳、不窺探其內部）。"""
        ...

    def send_round(self, state: Any) -> Any:
        """送出一輪（async generator）。

        可先 yield SSE 事件字串（如 503 重試的 touka_status，維持即時性），
        終端 yield 一個非 str 項＝raw response 或 RoundError。核心逐項轉發
        字串、以最後的非 str 項為本輪結果。
        """
        ...

    def parse_round(self, state: Any, raw: Any) -> Turn:
        """解析 raw → 正規化 Turn。

        reasoning 分頻方言、合成 call_id、跨輪文字累積等每請求狀態歸 state。
        """
        ...

    def append_assistant_turn(self, state: Any, turn: Turn) -> None:
        """把本輪 assistant 原形寫回歷史（raw 透傳不變式）。"""
        ...

    async def append_tool_results(
        self, state: Any, results: list[ToolResult]
    ) -> list[SentImage]:
        """把工具結果寫回歷史（wire 方言形狀），回傳放進去的圖（核心太多時換成文字）。

        async 介面保留給需要在此做 I/O 的方言；gemini 於此處做條件式
        tool_config AUTO 重置；assistant 原形若該方言慣例是「與結果同時寫回」
        （gemini），append_assistant_turn 可為 no-op、由本方法一併寫回。
        """
        ...

    def clear_old_tool_results(self, state: Any, keep_last: int) -> int:
        """只改這一輪要送出的請求：最新 keep_last 個以外的工具結果換成一句話.

        回清了幾個；存檔與畫面不動（ADR-0368）。
        """
        ...

    def replace_history(self, state: Any, keep_steps: int) -> HistoryCut | None:
        """這一輪的請求裡，最近 keep_steps 步以前（系統提示除外）換成一則 user 訊息（ADR-0369）."""
        ...

    def build_denied_turn(self, state: Any, turn: Turn, reason: str) -> None:
        """耗盡輪：assistant 原形＋denied 佔位結果＋WRAP_UP_NOTE 寫回歷史。"""
        ...

    def append_continuation(self, state: Any, turn: Turn) -> None:
        """寫到輸出上限的這一段原樣放回歷史，後面接 ``CONTINUE_WRITING_NOTE``（ADR-0373）。

        先標成一步：不標的話，這一輪沒用過工具時整理會把整段歷史連同它一起換掉。
        """
        ...

    def set_tool_choice(self, state: Any, mode: str) -> None:
        """設定下一輪工具許可（"auto"/"none"；gemini 另有 "any"）。"""
        ...

    def append_interjection(self, state: Any, items: list[Interjection], *,
                            interrupted: bool = False) -> None:
        """把使用者插話接在最後一則使用者側訊息之後（ADR-0249；形狀見各家方言）。

        第 4a 段是這一輪的工具結果；第 4b 段被 Ctrl+Enter 打斷時也可能是原本的提問，
        這時 ``interrupted=True``，文字改用 ``INTERRUPT_TEMPLATE``。
        """
        ...

    def hold_tool_choice(self, state: Any, mode: str) -> Callable[[], None]:
        """這一輪暫時改成 ``mode``，回傳還原原本值的函式（插話 urgent，ADR-0249）。

        這一輪沒有 tools 時什麼都不改（M9-R1a）。
        """
        ...

    def extract_usage(self, state: Any, raw: Any) -> tuple[dict, int, int]:
        """擷取 raw → ``(四欄 usage dict, 本輪總輸入, 輸出)``（ADR-0244 用量正規化）。

        四欄一律經 ``usage.normalized_usage`` 組出，鍵名＝token_usage.json 既有鍵：
        ``prompt_tokens``＝未快取輸入、``cache_read_input_tokens``＝快取讀、
        ``cache_creation_input_tokens``＝快取寫、``completion_tokens``＝輸出。
        本輪總輸入＝三種輸入相加（context 佔用）。

        核心每輪 parse 後就以此入帳（ADR-0244）。空 usage dict＝上游沒回報用量，該輪不入帳。
        """
        ...

    def partial_usage(self, state: Any) -> PartialUsage | None:
        """一輪沒完成（RoundError、取消）時要記的用量（3b 裁定 6）；串流沒開始或非串流＝None。"""
        ...

    def emits_usage_event(self, state: Any) -> bool:
        """是否送 Touka 的 token_usage SSE 事件（ADR-0244）。

        claude 的 native Anthropic egress 回 False：照常入帳，但串流不多出 Touka 事件
        （原生出口 wire 不變）；其餘回 True。
        """
        ...

    def stop_reason(self, state: Any, raw: Any) -> StopReason:
        """把 raw 正規化成停止原因（ADR-0244；complete_once 據此判斷成敗）。

        拒答與截斷**不得**回 ``end``；廠商回報的值不在對照表內、缺欄或形狀異常，
        一律回 ``error``（fail-closed）。
        """
        ...

    def telemetry_model(self, state: Any, request: Any) -> str:
        """遙測/計費用模型名（accumulate/audit/estimate_cost/context_breakdown）。

        claude＝ingress 轉換**後**的 kwargs.model（轉小寫、去 -thinking 的實名）；
        openai/gemini＝request.model（凍結舊制）。
        """
        ...

    def extract_final_text(self, state: Any, raw: Any) -> str:
        """防幻覺檢查的輸入文字（openai＝終端回應；gemini＝跨輪累積文字，方言各異）。"""
        ...

    def mid_loop_hook(self, state: Any, turn: Turn, actually_used_tools: set[str],
                      allow_react: bool) -> MidLoopAction | None:
        """純文字輪收尾前的方言介入點（gemini Honesty Guard 專用，拍板 K2）。

        回 MidLoopAction＝核心先 yield 其 deltas、然後 continue（不 break）；
        回 None＝照常收尾。預設實作應回 None。
        """
        ...

    def finalize(self, state: Any, raw: Any, request_id: str, latency_info: dict) -> dict:
        """包裝 raw → 終端 SSE chunk dict（id/telemetry/finish_reason 重整形）。"""
        ...

    def context_breakdown_args(self, state: Any) -> tuple:
        """compute_context_breakdown 的前三參數（分解 v1 僅 Claude，餘家回 None 三元組）。"""
        ...

    async def close(self, state: Any) -> None:
        """釋放傳輸資源（httpx client 等）；核心以 finally 保證呼叫。"""
        ...
