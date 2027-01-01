"""畫面上的小提示（ADR-0322 PR 2b）.

工具計時、攔截、工具輪額度、中斷、拒答與各種警告這類系統說明，以前是一行文字混在 AI 的回覆裡：
存成 AI 說的話，下一輪 AI 以為是自己寫的，SNS 還把它們送到外面。現在改送一個 ``turn_notice``
事件，不進回覆文字、不送給模型（只有兩種各有一行會：``recalled``，``utils/recalled_note``；
``environment_changed``，``utils/environment_note``）：

- 網頁照種類（固定列舉）用 i18n 顯示，存在助理節點的 ``notices``（每則只存種類與參數）；
  心跳、網頁文字版存檔與 SNS 由 ``utils/tool_step_collector`` 存同一個欄位。
- VS Code 擴充不再寫第三份種類對照，直接顯示事件帶的 ``text``（後端組好、已截短）。

舊對話 content 裡的這些行，組歷史送給模型時拿掉（``strip_legacy_log_lines``）。樣式清單記的是
舊對話裡實際有的格式，不跟著目前的提示文字改；和前端 ``ToukaChat/src/lib/chat/turnNotices.ts``
同名常數一字不差（測試比對），黃金案例前後端共用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.utils.review_codes import GRANT_CREATED, GRANT_REVOKED
from src.utils.secret_text import sanitize_error_text

if TYPE_CHECKING:
    from memory_server.services.event_recorder import Done, DoneKind

    from src.services.review_grants import GrantChange

TURN_NOTICE_EVENT = "turn_notice"
NOTICES_FIELD = "notices"
MAX_NOTICES_PER_NODE = 50
MAX_NOTICE_CHARS = 300

NOTICE_TOOL_FINISHED = "tool_finished"
NOTICE_TOOL_FAILED = "tool_failed"
NOTICE_TOOL_EXCEPTION = "tool_exception"
NOTICE_TOOL_BLOCKED = "tool_blocked"
NOTICE_HOOK_DENIED = "hook_denied"
NOTICE_APPROVAL_BLOCKED = "approval_blocked"
# chat-readability A2：審查員不准（以前和「攔截未授權調用」共用一種，畫面分不出來）
NOTICE_REVIEW_DENIED = "review_denied"
NOTICE_ROUNDS_EXHAUSTED = "rounds_exhausted"
NOTICE_COST_EXHAUSTED = "cost_exhausted"
NOTICE_INTERRUPTED = "interrupted"
NOTICE_REFUSAL = "refusal"
NOTICE_SAFETY = "safety_filtered"
NOTICE_TOOL_HALLUCINATION = "tool_hallucination"
NOTICE_RECORD_IMITATION = "record_imitation"
NOTICE_MEMORY_HALLUCINATION = "memory_hallucination"
NOTICE_HONESTY = "honesty_warning"
# 審查員改了授權清單（ADR-0357）；參數帶編號，畫面展開時去取完整原話
NOTICE_GRANT_CREATED = "review_grant_created"
NOTICE_GRANT_REVOKED = "review_grant_revoked"
# 「在場」（ADR-0366）：超過 1 小時沒操作改用沒人在場的規則、操作後恢復、降級後的工具輪用完
NOTICE_PRESENCE_LAPSED = "presence_lapsed"
NOTICE_PRESENCE_RESTORED = "presence_restored"
NOTICE_PRESENCE_ROUNDS_EXHAUSTED = "presence_rounds_exhausted"
# 一輪裡清掉較早的工具結果以騰出空間（ADR-0368）；參數 count＝這一輪到目前為止清掉的總數
# （i18next 用 count 選單複數）；整回合的提示，一輪只留一則
NOTICE_CONTEXT_TRIMMED = "context_trimmed"
CONTEXT_TRIMMED_TEXT = "🧹 已清掉較早的工具結果以騰出空間。"
# 一輪裡把較早的內容換成摘要（ADR-0369）；參數 before_k、after_k＝前後的千 token；畫成分隔線
NOTICE_CONTEXT_COMPACTED = "context_compacted"
CONTEXT_COMPACTED_TEXT = "🧹 較早的內容已整理。"
# 這一輪整理過、廠商仍說太長：失敗前送出
NOTICE_CONTEXT_STUCK = "context_compaction_stuck"
CONTEXT_STUCK_TEXT = "⚠️ 整理過較早的內容仍然放不下，這一輪先停在這裡。"
# 純文字的回覆寫到輸出上限，後面沒寫完（ADR-0254 修訂）
NOTICE_OUTPUT_TRUNCATED = "output_truncated"
OUTPUT_TRUNCATED_TEXT = "✂️ 回覆到了輸出上限，後面沒有寫完。"
NOTICE_AUTO_CONTINUED = "auto_continued"  # 寫到輸出上限，自動接著寫（ADR-0373）；帶第幾次與上限
NOTICE_REVIEWER_STOPPED = "reviewer_stopped"  # 照離開許可做事時審查員擋太多次，先收尾（ADR-0374）
NOTICE_RECORD_NOT_KEPT = "record_not_kept"  # 完整紀錄可能沒有存齊（ADR-0382）；整回合的提示
RECORD_NOT_KEPT_TEXT = "⚠️ 這一輪的完整工具紀錄可能沒有存齊，之後可能查不到全部內容。"
NOTICE_RECALLED = "recalled"  # 這一輪想起了以前的對話（ADR-0385）
NOTICE_PERSON_FIRST = "person_first"  # 心跳做到一半有人說了話，先接他的（ADR-0393）；畫成分隔線
NOTICE_ENVIRONMENT_CHANGED = "environment_changed"  # 這一輪告訴它哪些設定改過（ADR-0397）
# 靈魂真的記下、改了、收起一件自己的筆記（ADR-0403）：一件一則，只有做了什麼和編號；網頁合成一行
NOTICE_OWN_NOTES = "own_notes"
OWN_NOTES_TEXTS: dict[DoneKind, str] = {
    "saved": "記下 1 件",
    "changed": "更動 1 件",
    "away": "收起 1 件",
    "away_always": "收起 1 件一直有效的事",
    "known": "早就記得 1 件",
}
NOTICE_KINDS = (
    NOTICE_TOOL_FINISHED,
    NOTICE_TOOL_FAILED,
    NOTICE_TOOL_EXCEPTION,
    NOTICE_TOOL_BLOCKED,
    NOTICE_HOOK_DENIED,
    NOTICE_APPROVAL_BLOCKED,
    NOTICE_REVIEW_DENIED,
    NOTICE_ROUNDS_EXHAUSTED,
    NOTICE_COST_EXHAUSTED,
    NOTICE_INTERRUPTED,
    NOTICE_REFUSAL,
    NOTICE_SAFETY,
    NOTICE_TOOL_HALLUCINATION,
    NOTICE_RECORD_IMITATION,
    NOTICE_MEMORY_HALLUCINATION,
    NOTICE_HONESTY,
    NOTICE_GRANT_CREATED,
    NOTICE_GRANT_REVOKED,
    NOTICE_PRESENCE_LAPSED,
    NOTICE_PRESENCE_RESTORED,
    NOTICE_PRESENCE_ROUNDS_EXHAUSTED,
    NOTICE_CONTEXT_TRIMMED,
    NOTICE_CONTEXT_COMPACTED,
    NOTICE_CONTEXT_STUCK,
    NOTICE_OUTPUT_TRUNCATED,
    NOTICE_AUTO_CONTINUED,
    NOTICE_REVIEWER_STOPPED,
    NOTICE_RECORD_NOT_KEPT,
    NOTICE_RECALLED,
    NOTICE_PERSON_FIRST,
    NOTICE_ENVIRONMENT_CHANGED,
    NOTICE_OWN_NOTES,
)
# 只講單一工具的小提示（帶 ``call_id``）：畫面上那個工具已經有一列時不重複列出；其他種類是整回合的
# 警告，醒目顯示。和前端 ``turnNotices.ts`` 同名常數一字不差（測試比對）。
PER_TOOL_NOTICE_KINDS = (
    NOTICE_TOOL_FINISHED,
    NOTICE_TOOL_FAILED,
    NOTICE_TOOL_EXCEPTION,
    NOTICE_TOOL_BLOCKED,
    NOTICE_HOOK_DENIED,
    NOTICE_APPROVAL_BLOCKED,
    NOTICE_REVIEW_DENIED,
)

# 後一則帶到目前為止的總數，蓋掉同種類的前一則（位置不變，滿了也照樣更新）：一輪只留一則。
# 和前端 ``turnNotices.ts`` 同名常數一字不差（測試比對）。
REPLACED_NOTICE_KINDS = (NOTICE_CONTEXT_TRIMMED, NOTICE_AUTO_CONTINUED)

# 舊對話裡的日誌行：(開頭, 結尾)。從開頭比對到它產生時自帶的結尾為止（不比到行尾，模型在同一行
# 引用時後面自己寫的字才不會被吃掉），不要求在行首（模型先寫字再呼叫工具時，日誌行直接黏在後面）。
# 中間不能換行、不能有結尾的第一個字、不能超過 LEGACY_LOG_MAX_MIDDLE；結尾空字串表示開頭就是整段。
# 結尾是換行的，在全文最後少了那個換行也算（心跳寫回前會去掉前後空白）。固定的整行寫兩筆：
# 帶換行的與不帶換行的，同一行後面模型自己寫的字不會被吃掉。
LEGACY_LOG_LINES: tuple[tuple[str, str], ...] = (
    ("🚫 攔截未授權調用: ", "\n"),
    ("🚫 hook 拒絕: ", "\n"),
    ("🖐️ 待審批攔截（fail-closed）: ", "\n"),
    ("✅ `時間記錄：", "`\n"),
    ("❌ `工具執行失敗`\n", ""),
    ("❌ `工具執行失敗`", ""),
    ("❌ 執行發生例外：", "\n"),
    ("⏹️ 已由使用者中斷。", ""),
    ("⚠️ 已達總量上限（累計成本），進行最後總結。\n", ""),
    ("⚠️ 已達總量上限（累計成本），進行最後總結。", ""),
    ("⚠️ 工具輪額度已盡（", "），進行最後總結。\n"),
    ("⚠️ 模型拒絕回答。", ""),
    ("⚠️ 模型拒絕回答：", ""),
    ("⚠️ 回應被廠商的安全過濾擋下。", ""),
    ("⚠️ **[工具幻覺警告]** ", "。"),
    ("⚠️ **[記憶幻覺警告]** ", "。"),
    ("⚠️ **[誠實度警報]** ", "不要憑空編造。"),
)
LEGACY_LOG_MAX_MIDDLE = 300


def _capped(text: str) -> str:
    return text[:MAX_NOTICE_CHARS]


def _clean_params(params: dict[Any, Any]) -> dict[str, str | int]:
    """只收字串與整數（布林不算），字串截短."""
    return {
        _capped(str(key)): _capped(value) if isinstance(value, str) else value
        for key, value in params.items()
        if isinstance(value, (str, int)) and not isinstance(value, bool)
    }


def turn_notice_event(kind: str, text: str, **params: Any) -> dict[str, Any]:
    """一則小提示事件；``text`` 是給擴充顯示的那一行（前後換行不留），參數與文字都截短."""
    return {
        "type": TURN_NOTICE_EVENT,
        "kind": kind,
        "params": _clean_params(params),
        "text": _capped(text.strip("\n")),
    }


def tool_exception_notice(tool: str, detail: str, call_id: str = "") -> dict[str, Any]:
    """工具出例外：例外原文先消毒才放進小提示（會被存下、畫面看得到）."""
    safe = sanitize_error_text(detail)
    ids = {"call_id": call_id} if call_id else {}
    return turn_notice_event(
        NOTICE_TOOL_EXCEPTION, f"❌ 執行發生例外：{safe}", tool=tool, detail=safe, **ids
    )


def own_notes_notice(soul: str, done: Done) -> dict[str, Any]:
    """靈魂真的寫成一件的提示；內容打開時才查，忘掉以後這裡不會再說出來."""
    return turn_notice_event(
        NOTICE_OWN_NOTES, OWN_NOTES_TEXTS[done.kind], soul=soul, done=done.kind, id=done.fact_id
    )


def review_grant_notice(change: GrantChange) -> dict[str, Any] | None:
    """審查員記下或撤銷一筆授權的提示；沒動到清單的（已經有、條件不符）沒有提示."""
    kinds = {
        GRANT_CREATED: (NOTICE_GRANT_CREATED, "🔑 記下了以後不用再問的事"),
        GRANT_REVOKED: (NOTICE_GRANT_REVOKED, "🔑 取消了一筆授權"),
    }
    if change.code not in kinds:
        return None
    kind, title = kinds[change.code]
    return turn_notice_event(
        kind,
        f"{title}：{change.scope}",
        project_id=change.project_id,
        grant_id=change.grant_id,
        scope=change.scope,
        quote=change.quote,
        quote_cut=int(len(change.quote) > MAX_NOTICE_CHARS),
    )


def add_notice(notices: list[dict[str, Any]], notice: dict[str, Any]) -> None:
    """收進一個節點的小提示，有上限；滿了只有整回合的種類還進得去，先擠計時、再擠單一工具的、再擠灰字.

    用過 50 次工具、記了 50 件之後，截斷、降級、整理、授權清單的變動這些仍看得到；「收起一直有效的」
    也是，而且不被擠掉。``REPLACED_NOTICE_KINDS`` 的種類蓋掉同種類的前一則，不另加一則。
    """
    if notice["kind"] in REPLACED_NOTICE_KINDS:
        for index, kept in enumerate(notices):
            if kept["kind"] == notice["kind"]:
                notices[index] = notice
                return
    if len(notices) >= MAX_NOTICES_PER_NODE:
        kinds = [kept["kind"] for kept in notices]
        spare = [i for i, kind in enumerate(kinds) if kind in PER_TOOL_NOTICE_KINDS] or [
            i for i, kept in enumerate(notices)
            if kept["kind"] == NOTICE_OWN_NOTES and kept["params"].get("done") != "away_always"
        ]
        if notice["kind"] in PER_TOOL_NOTICE_KINDS or not spare:
            return
        timing = kinds.index(NOTICE_TOOL_FINISHED) if NOTICE_TOOL_FINISHED in kinds else spare[0]
        del notices[timing]
    notices.append(notice)


def stored_notice(event: dict[str, Any]) -> dict[str, Any] | None:
    """事件存進節點的樣子（種類與參數）；種類不認得或參數不是物件就不存."""
    kind = event.get("kind")
    params = event.get("params")
    if kind not in NOTICE_KINDS or not isinstance(params, dict):
        return None
    return {"kind": kind, "params": _clean_params(params)}


def _strip_one(text: str, start: str, end: str) -> str:
    out: list[str] = []
    pos = 0
    while True:
        found = text.find(start, pos)
        if found < 0:
            out.append(text[pos:])
            return "".join(out)
        after = found + len(start)
        stop = after
        if end:
            closing, length = text.find(end, after), len(end)
            bare = end.rstrip("\n")
            at_end = len(text) - len(bare)
            if closing < 0 and bare != end and text.endswith(bare) and at_end >= after:
                closing, length = at_end, len(bare)
            middle = text[after:closing] if closing >= 0 else ""
            if (
                closing < 0
                or len(middle) > LEGACY_LOG_MAX_MIDDLE
                or "\n" in middle
                or end[0] in middle
            ):
                out.append(text[pos:after])
                pos = after
                continue
            stop = closing + length
        out.append(text[pos:found])
        pos = stop


def strip_legacy_log_lines(text: str) -> str:
    """拿掉舊日誌行；有拿掉才去掉前後多出來的換行，沒有就原樣返回."""
    stripped = text
    for start, end in LEGACY_LOG_LINES:
        stripped = _strip_one(stripped, start, end)
    return text if stripped == text else stripped.strip("\n")
