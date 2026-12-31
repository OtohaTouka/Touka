"""一則訊息的文字以外還跟著什麼：附件、插話、用過的工具（ADR-0277 修訂）；純函式.

來源有兩個：存在那一則自己身上的（對話或舊對話庫的附註），和完整紀錄（ADR-0382）。工具的步驟以完整
紀錄為準，那裡沒有的才用那一則自己存的：可能是縮短過的，也還沒遮金鑰，拿出來之前先遮。告訴過它哪些
設定改過（ADR-0397）只存了參數，字在這裡組。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import Beside, Section

from src.utils.environment_note import kept_lines
from src.utils.interjection_notes import with_interjection_notes
from src.utils.interrupted_turn import NOT_RUN_FIELD, RESULT_UNKNOWN_FIELD, STEPS_DROPPED_FIELD
from src.utils.secrets import redact_secrets_from_content
from src.utils.step_redaction import mask_step, mask_text
from src.utils.tool_records import UNFINISHED_STATUSES, VERIFY_ID, step_outcome
from src.utils.turn_notices import NOTICE_RECORD_NOT_KEPT, NOTICES_FIELD
from src.utils.turn_record_body import unpack

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from memory_server.models.conversation_search import ConversationRow

TOOL: Final = "工具"
PHOTO: Final = "圖片"
MOST: Final = 5  # 另外找到的，他給的與工具的各最多這麼多則
# 照說話的人要找哪幾種：附件與插話是他給的（False），步驟是助理的（True）。分開數、各找滿：一起數的
# 話，他附的檔會被比較新的步驟擠掉
WANTED: Final = {"user": (False,), "assistant": (True,), None: (False, True)}
# 標題是系統加的、仿不出來：不寫第幾步，他說的時候靈魂沒有聽到（ADR-0364 2026-12-28 修訂）
NOT_HEARD: Final = "他說了、但當時沒有送到你的話"
REPLACED: Final = "他改過那一句、或重新回答過之前的版本"
KEPT_ON_MESSAGE: Final = "（完整紀錄裡沒有這一步；這是對話裡存的，可能縮短過）\n"
IMAGE_NOT_HERE: Final = (
    "（圖片的內容不在這段文字裡。使用者在的時候，用這一則的 message_ref 加 photo=true 就看得到；"
    "看不到的話請他再傳一次，或加 around=1 看當時的回覆怎麼描述它。）"
)
VERIFYING: Final = "互審時跑的驗證指令"  # 不是它自己叫的
TOLD: Final = "系統當時告知"  # 哪些設定改過，不帶資料夾的名稱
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


def _printed(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "" if value is None else json.dumps(value, ensure_ascii=False)


def _values(value: Any) -> Iterator[str]:
    if isinstance(value, (dict, list)):
        for one in value.values() if isinstance(value, dict) else value:
            yield from _values(one)
    else:
        yield _printed(value)


def own_words(step: Mapping[str, Any]) -> bytes:
    """找的時候比的：參數的值、結果、交回的字、表單問的話；欄位名與系統加的說明不比."""
    form = step.get("interaction")
    asked = form.get("message") if isinstance(form, dict) else None
    said = [*(step.get(key) for key in ("args", "result", "text")), asked]
    return ascii_lower("\n".join(_values(said)))


def _step(step: Mapping[str, Any]) -> str:
    args = step.get("args")
    said = f"參數：{json.dumps(args, ensure_ascii=False)}\n" if args else ""
    status = str(step.get("status"))
    # 這一輪先停下的步驟：有沒有執行、結果明不明，照工具紀錄的說法，不寫成空的結果
    ended = step_outcome(step)[0] if status in UNFINISHED_STATUSES else _ENDED.get(status, "結果")
    return f"{said}{ended}：\n{_printed(step.get('result'))}"


def _kept(step: Mapping[str, Any], note: str = KEPT_ON_MESSAGE) -> Section:
    """只存在對話裡的一步，已經遮過；工具跳出來問他的表單寫問了什麼、他怎麼答."""
    name, form = str(step.get("tool") or ""), step.get("interaction")
    if isinstance(form, dict):
        answer = _ANSWERED.get(str(form.get("decision")), "他沒有回答")
        return Section("表單", name, f"問他：{form.get('message') or ''}\n{answer}")
    kind = VERIFYING if VERIFY_ID in str(step.get("id")) else TOOL
    return Section(kind, name, note + _step(step))


def _masked(text: str) -> str:
    return redact_secrets_from_content(text)[0]


def masked(one: Section) -> Section:
    """附件、插話與沒走的版本給之前：檔名與內文都遮."""
    return Section(one.kind, _masked(one.name), _masked(one.text))


def still_there(said: str, needle: bytes) -> bool:
    """原本的字裡有整句，遮過金鑰還在：拿被遮掉的來查，和沒有這串字一樣."""
    return needle in ascii_lower(said) and needle in ascii_lower(_masked(said))


def _apart(row: ConversationRow) -> bool:
    """還在對話裡、沒走的版本：查詢不會列出它自己."""
    return row.source == "ui" and row.session_id != row.base_key[0]


def says(row: ConversationRow, needle: bytes) -> bool:
    """它的文字裡就有整句，旁邊的不必再列；沒走的版本要遮過金鑰還在，不然它自己不會列出來."""
    return still_there(row.content, needle) if _apart(row) else needle in ascii_lower(row.content)


def _attached(node: Mapping[str, Any], content: str) -> Iterator[tuple[Section, str]]:
    """他附的檔與插話，還沒遮金鑰；後一個是他自己的字，找的時候只比這個（不含系統加的說明）.

    換家存的 ``content`` 已經併過插話，不再給一次。
    """
    if isinstance(one := node.get("attachment"), dict):
        name, text, path = (str(one.get(key) or "") for key in ("name", "text", "relpath"))
        saved = f"（內容不在這裡；檔案存在你的個人空間 {path}）" if path else ""
        own = f"{name}\n{path}\n{text}"
        if one.get("type") == "image":
            yield Section(PHOTO, name, IMAGE_NOT_HERE), own
        else:
            yield Section("附件", name, text or saved), own
    notes = with_interjection_notes("", node.get("interjections")).strip()
    said = [*_listed(node, "interjections")]
    if notes and notes not in content:
        heard = (str(one.get("text")) for one in said if one.get("status") == "delivered")
        yield Section("插話", "", notes), "\n".join(heard)
    for one in said:
        if one.get("status") == "undelivered" and one.get("text"):
            yield Section(NOT_HEARD, "", str(one["text"])), str(one["text"])


def _listed(node: Mapping[str, Any], key: str) -> Iterator[Mapping[str, Any]]:
    held = node.get(key)
    return (one for one in (held if isinstance(held, list) else ()) if isinstance(one, dict))


def recorded(record: Mapping[str, Any], own: Mapping[Any, Mapping[str, Any]]) -> Section:
    """完整紀錄的一筆，存的時候已經遮過；``own``：那一則自己存著的步驟."""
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
    thought = [recorded(one, own) for one in records if one["kind"] == "thinking"]
    if not thought and isinstance(text := node.get("thinking"), str) and text:
        thought = [Section(_KINDS["thinking"], "", mask_text(text))]
    missing, told = _missing(node, records, own), "\n".join(kept_lines(node))
    return [
        *(masked(one) for one, _ in _attached(node, content)),
        *(recorded(one, own) for one in files),
        *([Section(TOLD, "", told)] if told else []),
        *([Section("少了的步驟", "", missing)] if missing else []),
        *(recorded(one, own) for one in records if one["kind"] in {"step", "report"}),
        *(_kept(mask_step(step)) for step in left),
        *thought,
    ]


def _found(
    row: ConversationRow, node: Mapping[str, Any], needle: bytes, role: str | None, tools: set[bool]
) -> Iterator[Beside]:
    """這一則旁邊有整句的，``tools`` 的每一種最多一份，已經遮過；它自己會列出來的不算."""
    if role in (None, row.role) and says(row, needle):
        if False in tools and _apart(row):
            yield Beside(row, masked(Section(REPLACED, "", row.content)), row.timestamp_ms)
        return
    if False in tools and role != "assistant":
        for one, said in _attached(node, ""):
            if still_there(said, needle):
                yield Beside(row, masked(one), row.timestamp_ms)
                break
    if True not in tools:
        return
    if needle in ascii_lower(told := "\n".join(kept_lines(node))):
        yield Beside(row, Section(TOLD, "", told), row.timestamp_ms, tool=True)
        return
    for step in _listed(node, "steps"):
        if step.get("tool") == "memory_tools" or needle not in own_words(step):
            continue  # 查對話的工具自己的結果是以前的查詢結果，不是原文
        if needle in own_words(safe := mask_step(step)):
            yield Beside(row, _kept(safe, ""), row.timestamp_ms, tool=True)
            break


def look_through(
    held: Iterable[tuple[ConversationRow, Mapping[str, Any]]],
    needle: bytes,
    role: str | None,
    above: Collection[tuple[str, str]] = (),
) -> tuple[Beside, ...]:
    """每一則（由新到舊）和它的附件、插話、步驟裡有整句的；每一種找滿 ``MOST`` 則就停."""
    found: tuple[Beside, ...] = ()
    tools = {False, *WANTED[role]}  # 只看助理說的時，也要找它沒走的版本
    for row, node in held:
        if hits := [*_found(row, node, needle, role, tools)]:
            found = newest((*found, *hits), above)
        tools -= {tool for tool in tools if sum(one.tool == tool for one in found) >= MOST}
        if not tools:
            break
    return found


def newest(found: Iterable[Beside], above: Collection[tuple[str, str]] = ()) -> tuple[Beside, ...]:
    """幾個地方找到的合起來：他給的與工具的各取最近幾則，一則各最多一份；``above``：列過了，不算."""
    kept: dict[tuple[bool, str, str], Beside] = {}
    left = (one for one in found if one.row.base_key not in above)
    for one in sorted(left, key=lambda one: one.at or 0, reverse=True):
        key = one.tool, *one.row.base_key
        if key not in kept and sum(tool == one.tool for tool, *_ in kept) < MOST:
            kept[key] = one
    return tuple(kept.values())
