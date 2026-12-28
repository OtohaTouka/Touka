"""一則訊息的文字以外還跟著什麼：附件、插話、用過的工具（ADR-0277 修訂）；純函式.

來源有兩個：存在那一則自己身上的（對話或舊對話庫的附註），和完整紀錄（ADR-0382）。工具的步驟以完整
紀錄為準，那裡沒有的才用那一則自己存的：可能是縮短過的，也還沒遮金鑰，拿出來之前先遮。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import Section

from src.utils.interjection_notes import with_interjection_notes
from src.utils.interrupted_turn import NOT_RUN_FIELD, RESULT_UNKNOWN_FIELD, STEPS_DROPPED_FIELD
from src.utils.secrets import redact_secrets_from_content
from src.utils.step_redaction import mask_step, mask_text
from src.utils.tool_records import UNFINISHED_STATUSES, VERIFY_ID, step_outcome
from src.utils.turn_notices import NOTICE_RECORD_NOT_KEPT, NOTICES_FIELD
from src.utils.turn_record_body import unpack

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

TOOL: Final = "工具"
# 標題是系統加的、仿不出來：不寫第幾步，他說的時候靈魂沒有聽到（ADR-0364 2026-12-28 修訂）
NOT_HEARD: Final = "他說了、但當時沒有送到你的話"
KEPT_ON_MESSAGE: Final = "（完整紀錄裡沒有這一步；這是對話裡存的，可能縮短過）\n"
IMAGE_NOT_HERE: Final = (
    "（圖片的內容這裡讀不到。需要看的話請他再傳一次；"
    "或用這一則的 message_ref 加 around=1，看當時的回覆怎麼描述它。）"
)
VERIFYING: Final = "互審時跑的驗證指令"  # 不是它自己叫的
_KINDS: Final = {"step": TOOL, "report": "子代理交回的全文", "thinking": "想法", "file": "附上的檔"}
_ENDED: Final = {"error": "失敗", "unfinished": "沒做完，已經印出來的"}
_ANSWERED: Final = {
    "accepted": "他填好送出了（填的內容不在這裡）",
    "declined": "他拒絕了",
    "cancelled": "他取消了",
}
_STOPPED_AT: Final = frozenset({"status", NOT_RUN_FIELD, RESULT_UNKNOWN_FIELD})


def ascii_lower(text: str) -> bytes:
    """只折 ASCII 大小寫，和 SQLite 的 LIKE 一樣；比 ``str.translate`` 快幾十倍."""
    return text.encode("utf-8", "surrogatepass").lower()


def _step(step: Mapping[str, Any]) -> str:
    args, result = step.get("args"), step.get("result")
    said = f"參數：{json.dumps(args, ensure_ascii=False)}\n" if args else ""
    if not isinstance(result, str):
        result = "" if result is None else json.dumps(result, ensure_ascii=False)
    status = str(step.get("status"))
    # 這一輪先停下的步驟：有沒有執行、結果明不明，照工具紀錄的說法，不寫成空的結果
    ended = step_outcome(step)[0] if status in UNFINISHED_STATUSES else _ENDED.get(status, "結果")
    return f"{said}{ended}：\n{result}"


def _kept(step: Mapping[str, Any]) -> Section:
    """只存在對話裡的一步，已經遮過；工具跳出來問他的表單寫問了什麼、他怎麼答."""
    name, form = str(step.get("tool") or ""), step.get("interaction")
    if isinstance(form, dict):
        answer = _ANSWERED.get(str(form.get("decision")), "他沒有回答")
        return Section("表單", name, f"問他：{form.get('message') or ''}\n{answer}")
    kind = VERIFYING if VERIFY_ID in str(step.get("id")) else TOOL
    return Section(kind, name, KEPT_ON_MESSAGE + _step(step))


def attached(node: Mapping[str, Any], content: str) -> Iterator[Section]:
    """他附的檔與插話，還沒遮金鑰. 換家存的 ``content`` 已經併過插話，不再給一次."""
    if isinstance(one := node.get("attachment"), dict):
        name, text, path = (str(one.get(key) or "") for key in ("name", "text", "relpath"))
        saved = f"（內容不在這裡；檔案存在你的個人空間 {path}）" if path else ""
        if one.get("type") == "image":
            yield Section("圖片", name, IMAGE_NOT_HERE)
        else:
            yield Section("附件", name, text or saved)
    notes = with_interjection_notes("", node.get("interjections")).strip()
    if notes and notes not in content:
        yield Section("插話", "", notes)
    for one in _listed(node, "interjections"):
        if one.get("status") == "undelivered" and one.get("text"):
            yield Section(NOT_HEARD, "", str(one["text"]))


def _listed(node: Mapping[str, Any], key: str) -> Iterator[Mapping[str, Any]]:
    held = node.get(key)
    return (one for one in (held if isinstance(held, list) else ()) if isinstance(one, dict))


def _recorded(record: Mapping[str, Any], own: Mapping[Any, Mapping[str, Any]]) -> Section:
    fields = unpack(record["body"], record["size"]) or {}
    kept = {} if record["run_id"] else own.get(record["call_id"], {})
    if fields.get("status") == "unfinished" and kept.get("status") in UNFINISHED_STATUSES:
        # 紀錄只知道沒做完；是沒有執行還是結果不明，那一則自己有記
        fields |= {key: value for key, value in kept.items() if key in _STOPPED_AT}
    kind = _KINDS.get(record["kind"], record["kind"])
    text = _step(fields) if fields and kind == TOOL else str(fields.get("text") or "")
    if VERIFY_ID in str(record["call_id"]):
        kind = VERIFYING
    if record["run_id"] and record["kind"] != "report":
        kind = f"子代理的{kind}"
    return Section(kind, record["name"] or "", text)


def _missing(
    node: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    own: Mapping[Any, Mapping[str, Any]],
) -> str:
    """哪些步驟兩邊都沒有：不說的話，留下的第一步會被當成第 1 步."""
    main = [one for one in records if one["kind"] == "step" and not one["run_id"]]
    dropped = node.get(STEPS_DROPPED_FIELD)
    lost = (dropped if isinstance(dropped, int) else 0) - sum(
        one["call_id"] not in own for one in main
    )
    kinds = {one.get("kind") for one in _listed(node, NOTICES_FIELD)}
    said = f"有 {lost} 步沒有存下來；下面的編號只照留下的算。" * (lost > 0)
    return said + "這一輪的完整紀錄可能沒有存齊。" * (NOTICE_RECORD_NOT_KEPT in kinds)


def sections(
    node: Mapping[str, Any], content: str, records: Sequence[Mapping[str, Any]]
) -> list[Section]:
    """讀一則時接在文字後面的，照先後，想法放最後；``records`` 是它的完整紀錄，由舊到新."""
    files = [one for one in records if one["kind"] == "file"][-1:]  # 重新產生過：最後一次給的
    done = {one["call_id"] for one in records if one["kind"] == "step" and not one["run_id"]}
    own = {step.get("id"): step for step in _listed(node, "steps")}
    left = [step for step in _listed(node, "steps") if step.get("id") not in done]
    thought = [_recorded(one, own) for one in records if one["kind"] == "thinking"]
    if not thought and isinstance(text := node.get("thinking"), str) and text:
        thought = [Section(_KINDS["thinking"], "", mask_text(text))]
    missing = _missing(node, records, own)
    return [
        *(
            Section(one.kind, *(redact_secrets_from_content(s)[0] for s in (one.name, one.text)))
            for one in attached(node, content)
        ),
        *(_recorded(one, own) for one in files),
        *([Section("少了的步驟", "", missing)] if missing else []),
        *(_recorded(one, own) for one in records if one["kind"] in {"step", "report"}),
        *(_kept(mask_step(step)) for step in left),
        *thought,
    ]
