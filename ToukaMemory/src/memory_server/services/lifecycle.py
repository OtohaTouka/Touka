"""記憶的生命週期：新內容的寫入檢查、改與補充、收起來與放回（ADR-0401）.

- ``check_new_memory``：每一次新內容共用的檢查——消毒（長度上限、注入
  樣式記 log）、安全標記、找一字不差的那一筆、找很像的幾筆。很像的不擋：照存，列給靈魂看。
  只看得到這位主人可以知道的（``Teller.may_see``）。
- ``said_again``：一字不差的不多存一筆，加上這次的來源；本文不動。
- ``update_note``：同一件事再接一段、只改標籤，或把收起來的放回；舊的一字不動，做完把整條給靈魂看。
- ``forget_note``：收起來，字都留著，放得回來。來源與誰說的只由系統帶入。
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from memory_server.config_utils import get_embedding_model_name
from memory_server.factual import FactStatus, PartKind, SupersedeTargetError
from memory_server.models.source_ref import SourceKind
from memory_server.models.teller import Teller
from memory_server.services.event_recorder import note_done, record_memory_event
from memory_server.services.front import how_long
from memory_server.services.index_state import archive_in_index, index_new_fact
from memory_server.services.notes import NOT_AN_ID, is_hidden, locate, read_notes, show
from memory_server.utils.content_guard import cut_note, memory_safety_flags, sanitize_memory_content
from memory_server.utils.historical_data import wrap_historical_data
from memory_server.utils.legacy_time import format_taipei
from memory_server.utils.words import every_word, uncommon
from memory_server.vector import SemanticSearchUnavailableError, embedding_family

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

    from memory_server.factual import FactualStore
    from memory_server.models.source_ref import SourceRef
    from memory_server.services.manager import MemoryManager
    from memory_server.services.notes import Note
    from memory_server.vector import VectorStore

logger = logging.getLogger(__name__)

# 語意查重：相似度超過門檻就列出來。分數分布每個嵌入模型家族不同，依 embedding_family（和前綴同一套
# 判斷）查表，其他用預設值；e5 的值由人工 probe 用 e5-base 校準
# （tests/smoke/manual/embedding_threshold_probe.py）。
DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD = 0.92
DUPLICATE_SIMILARITY_THRESHOLDS: dict[str | None, float] = {"e5": 0.93}
# 語意查重與重複掃描：每筆事實取回的相似候選數。
DUPLICATE_CANDIDATES_PER_FACT = 5
# 重複記憶掃描：每次最多從最近的這麼多筆找起（每筆一次向量查詢，和全部有效記憶比）。
MAX_DUPLICATE_SCAN_FACTS = 200
SCAN_RANGE_NOTE = (
    f"\n(Checked from the newest {MAX_DUPLICATE_SCAN_FACTS} memories only: pairs where both are"
    " older are not listed.)"
)
SAVED_FLAGGED_NOTE = (
    " It contains instruction-like text, so it is flagged: queries list it last with a note"
    " and random recall skips it."
)
SEMANTIC_DEDUP_SKIPPED_NOTE = (
    "（語意查重暫時無法使用：這次只照字比，換句話說的舊記憶可能沒列出來。）"
)
# 很像的最多列幾條、每條幾個字；一個詞比這麼多條還常見，光靠它不算像
SIMILAR_MOST = 5
SIMILAR_CHARS = 40
_SIMILAR_NEXT = (
    "這次的另外存了。和哪一筆是同一件事，就用 update 併成一條：fact_id 填那一筆，content 照抄"
    "這次的；那一筆不算了用 changed，還算用 added。哪一筆因此不對了，用 changed 寫它現在的樣子。"
    "分不清就問他。"
)
_CHANGED_NEXT = "哪一筆因此不對了，就用 update 的 changed 改成現在的樣子。"
_CARRIED = ("tags", "importance", "emotions", "lasting")  # 改和補充時沒給就沿用的


def duplicate_similarity_threshold(model_name: str) -> float:
    """這個嵌入模型的語意查重門檻；表裡沒有的家族用預設值."""
    return DUPLICATE_SIMILARITY_THRESHOLDS.get(
        embedding_family(model_name), DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD
    )


@dataclass(frozen=True)
class CheckedContent:
    """新內容檢查完的結果；``same`` 是一字不差的那一筆，``similar`` 是很像的幾筆.

    ``semantic_checked`` 是 False 時語意查重沒做成（取不到向量庫或查詢失敗）：照常存，回覆要說。
    """

    content: str
    safety_flags: list[str]
    vector: VectorStore | None = None
    same: dict[str, Any] | None = None
    similar: tuple[dict[str, Any], ...] = ()
    semantic_checked: bool = True

    def saved_note(self, teller: Teller, content: str, similar_next: str = _SIMILAR_NEXT) -> str:
        """存成功的回覆尾端；``content`` 是原本的內容（切掉了要說）."""
        lines = [SAVED_FLAGGED_NOTE if self.safety_flags else ""]
        if not self.semantic_checked:
            lines.append(SEMANTIC_DEDUP_SKIPPED_NOTE)
        if self.similar:
            lines += ["很像、或提到同一件事的：", *map(_similar_line, self.similar), similar_next]
        if teller.note:
            lines.append(teller.note)
        return "\n".join(lines) + cut_note(content)


def _similar_line(fact: dict[str, Any]) -> str:
    """很像的其中一筆；有安全標記的不列本文."""
    text = " ".join(fact["content"].split()).replace(*NOT_AN_ID)
    text = f"「{text[:SIMILAR_CHARS]}{'…' if len(text) > SIMILAR_CHARS else ''}」"
    shown = "（含疑似指令的文字，用 query 看）" if fact.get("safety_flags") else text
    return f"- ({format_taipei(fact['created_at'], with_time=False)}) [ID: {fact['id']}]{shown}"


def _similar(
    content: str, notes: list[Note], hits: list[dict[str, Any]]
) -> tuple[dict[str, Any], ...]:
    """意思很近的先放，再放有不常見的詞一樣的：共同的詞越少條有，越前面；一條只列最像的那段."""
    threshold = duplicate_similarity_threshold(get_embedding_model_name())
    close = [hit.get("fact_id") for hit in hits if hit.get("_score", 0) > threshold]
    words = uncommon(content)
    parts = {part["id"]: (at, part) for at, note in enumerate(notes) for part in note.current}
    shared = {key: words & every_word(part["content"] or "") for key, (_, part) in parts.items()}
    often = Counter(w for _, w in {(parts[key][0], w) for key in shared for w in shared[key]})
    weight = {
        key: sum(1 / often[word] for word in has if often[word] <= SIMILAR_MOST)
        for key, has in shared.items()
    }
    ranked = sorted(filter(weight.get, weight), key=lambda key: -weight[key])
    best: dict[int, dict[str, Any]] = {}  # 第幾條 → 最像的那段
    for key in filter(parts.get, [*close, *ranked]):
        best.setdefault(*parts[key])
    return tuple(best.values())[:SIMILAR_MOST]


def check_new_memory(
    manager: MemoryManager,
    identity: AgentIdentity,
    content: str,
    notes: list[Note],
    *,
    within: Note | None = None,
) -> CheckedContent:
    """新內容共用的寫入檢查；``notes`` 是他看得到的，``within`` 是要接的那一條，不列在很像的裡."""
    # H3 fix: sanitize content before any storage operation
    sanitized, was_modified = sanitize_memory_content(content)
    if was_modified:
        logger.warning(
            "⚠️ [Manager] Memory content was modified by ContentGuard for agent '%s'.",
            identity.agent_id,
        )
    flags = memory_safety_flags(sanitized)

    # 事實庫是正本：先在這裡比（向量庫壞了也比得到），要接的那一條先看；改掉的、收起來的不算
    nearest = sorted(notes, key=lambda note: note is not within)
    current = [part for note in nearest for part in note.current]
    same = next((part for part in current if part["content"] == sanitized.strip()), None)
    if same is not None and within is None:  # 不會多存一筆，不必再比
        return CheckedContent(sanitized, flags, same=same)
    others = [note for note in notes if note is not within and same not in note.parts]

    vector, hits = None, None
    try:
        vector = manager.get_vector_store()
        hits = vector.query_vectors(
            identity=identity, query=sanitized, limit=DUPLICATE_CANDIDATES_PER_FACT
        )
    except SemanticSearchUnavailableError:
        logger.warning("Semantic duplicate check skipped for %s", identity.agent_id)
    except Exception:
        logger.exception("Vector store unavailable; the fact is kept and indexed later.")
    similar = _similar(sanitized, others, hits or [])
    return CheckedContent(sanitized, flags, vector, same, similar, hits is not None)


def confirmed(
    fact: dict[str, Any], source: SourceRef | None, origin: str | None, teller: Teller
) -> dict[str, Any]:
    """同一句又來一次，這三欄要改成什麼（None＝不動）；記憶庫不是目前版本時都不動."""
    new: dict[str, Any] = {"sources": None, "origin": None, "told_by": None}
    if "sources" not in fact:
        return new
    # 只加對話裡的另一則：同一則再叫一次、自己醒來的不算；舊的來源壞掉（空清單）就別蓋掉
    old = fact["sources"]
    if source is not None and source.kind is SourceKind.CONVERSATION and old != []:
        here = (source.session_id, source.message_id)
        if here not in {(one["session_id"], one["message_id"]) for one in old or []}:
            new["sources"] = [*(old or []), source.model_dump(mode="json")]
    if origin == "he_said" or not fact["origin"]:
        new["origin"] = origin if origin != fact["origin"] else None
    if not fact["told_by"]:
        new["told_by"] = teller.person
    return new


def said_again(
    factual: FactualStore,
    identity: AgentIdentity,
    fact: dict[str, Any],
    new: dict[str, Any],
    content: str,
) -> str:
    """一字不差的那一筆已經在了：補上 ``new``（``confirmed`` 算好的），不多存一筆."""
    if any(new.values()):
        factual.confirm_fact(identity, fact["id"], **new)
    note_done("known", fact["id"])
    date = format_taipei(fact["created_at"], with_time=False)
    said = f"這句已經記過了（{date}），沒有另外記一筆"
    if new["sources"]:
        said = f"這句以前記過（{date}），這次的日子加上去了"
    return f"{said}，標籤和重要性照舊 (ID: {fact['id']}).{cut_note(content)}"


def update_note(
    manager: MemoryManager,
    identity: AgentIdentity,
    fact_id: str,
    kind: str,
    content: str | None = None,
    *,
    tags: list[str] | None = None,
    importance: str | None = None,
    emotions: list[str] | None = None,
    origin: str | None = None,
    title: str | None = None,
    lasting: str | None = None,
    source_context: SourceRef | None = None,
    teller: Teller | None = None,
) -> str:
    """同一件事再接一段（``changed``：``fact_id`` 那段不算了；``added``：還算），或整條放回.

    沒給的標籤（``_CARRIED``）沿用這一條最新那段的（``tags=[]`` 才清空）；``origin``、``title`` 沒給
    就是沒記。這句已經另外存了一筆時，那一筆也接進來，用它的標籤。``tidy`` 只改最新那段的標籤。
    改過的、收起來的不猜要接哪裡，丟 ``SupersedeTargetError``。
    """
    who = teller or Teller()
    factual = manager.get_factual_store()
    notes = read_notes(factual, identity, who)
    note, part = locate(notes, fact_id)
    fact_id = part["id"]
    if kind == "bring_back":
        if not _bring_back(manager, identity, note, part):
            return f"這一條沒有收起來，沒有改動 (ID: {fact_id})。"
        note_done("changed", fact_id)
        return _whole_note(factual, identity, who, fact_id, "放回來了")
    if is_hidden(part) or not note.current:
        raise SupersedeTargetError("put_away")
    newest = note.current[-1]
    if kind == "tidy":
        new = {"title": title, "lasting": lasting, "tags": tags, "importance": importance}
        factual.relabel(identity, newest["id"], **new)
        return _whole_note(factual, identity, who, newest["id"], "標籤這些改好了")
    if kind == PartKind.CHANGED and part["archived"]:
        raise SupersedeTargetError("replaced")

    checked = check_new_memory(manager, identity, content or "", notes, within=note)
    twin = checked.same
    labels = {name: newest.get(name) for name in _CARRIED}
    if twin is not None:
        new = confirmed(twin, source_context, origin, who)
        if twin["id"] == fact_id or (kind == PartKind.ADDED and twin in note.parts):
            return said_again(factual, identity, twin, new, content or "")
        twin = twin | {name: value for name, value in new.items() if value}
        labels |= {name: twin[name] for name in _CARRIED if twin.get(name)}
        origin, title = twin.get("origin"), title or twin.get("title")

    head = note.current[0]
    result = factual.add_part(
        identity,
        fact_id,
        checked.content,
        labels["tags"] if tags is None else tags,
        labels["importance"] if importance is None else importance,
        labels["emotions"] if emotions is None else emotions,
        kind=PartKind(kind),
        thread=head.get("thread_id") or head["id"],
        source=source_context,
        safety_flags=checked.safety_flags,
        origin=origin,
        told_by=who.person,
        title=title,
        lasting=lasting or labels["lasting"],
        twin=twin,
    )
    if result["status"] == "error":
        return f"❌ 存儲失敗：{result['message']}"

    new_id = result["id"]  # 已提交
    note_done("changed", new_id)
    if kind == PartKind.CHANGED:
        record_memory_event(identity, "memory_superseded", fact_id, new_fact_id=new_id)
        archive_in_index(factual, checked.vector, identity, fact_id)
    else:
        record_memory_event(identity, "memory_saved", new_id)
    if twin is not None:
        archive_in_index(factual, checked.vector, identity, twin["id"])
    index_new_fact(factual, checked.vector, identity, result["record"])
    whole = _whole_note(factual, identity, who, new_id, "接好了")
    return whole + checked.saved_note(who, content or "", _CHANGED_NEXT)


def _bring_back(
    manager: MemoryManager, identity: AgentIdentity, note: Note, part: dict[str, Any]
) -> bool:
    """整條收起來的，頭全部放回；現在的還在、只收了一段舊的，就放回那一段；沒得放回 False."""
    factual = manager.get_factual_store()
    if note.current and is_hidden(part) and part["superseded_by"]:
        factual.mark_parts(identity, [part["id"]], archived=True, status=FactStatus.SUPERSEDED)
    elif heads := note.put_away:
        factual.mark_parts(identity, [head["id"] for head in heads], archived=False, status=None)
        vector = _vector_or_none(manager)
        for head in heads:  # 改掉的舊段本來就不在索引裡
            index_new_fact(factual, vector, identity, head)
    else:
        return False
    return True


def _whole_note(
    factual: FactualStore, identity: AgentIdentity, teller: Teller, fact_id: str, said: str
) -> str:
    """做完再讀一次，整條給靈魂看（以前的字，包在界線裡）."""
    note, _ = locate(read_notes(factual, identity, teller), fact_id)
    said += f" (ID: {fact_id})。現在整條是：\n"
    return said + wrap_historical_data("memory_update", show(note))


def _vector_or_none(manager: MemoryManager) -> VectorStore | None:
    try:
        return manager.get_vector_store()
    except Exception:  # 事實庫已寫好為準；索引之後補
        logger.exception("Vector store unavailable; the index waits for reindex")
        return None


def forget_note(
    manager: MemoryManager,
    identity: AgentIdentity,
    fact_id: str,
    *,
    he_asked: bool = False,
    teller: Teller | None = None,
) -> str:
    """收起來：給還算數的那段收整條，給改掉的舊段只收那一段；記下是他叫的還是靈魂自己的.

    收過的再叫一次，只有這次是他叫的才改記。記憶庫不是目前版本時照樣收，只是放不回來。
    """
    factual = manager.get_factual_store()
    note, part = locate(read_notes(factual, identity, teller or Teller()), fact_id)
    fact_id = part["id"]  # 先另外存、再接上的：回覆要寫放得回來的那個
    whole = not note.current or not part["archived"]
    parts = (note.current or note.put_away) if whole else [part]
    status = FactStatus.HIDDEN_BY_HIM if he_asked else FactStatus.HIDDEN_BY_SOUL
    if all(one.get("status") == status if he_asked else is_hidden(one) for one in parts):
        return f"這一條早就收起來了，沒有改動 (ID: {fact_id})。"
    ids = [one["id"] for one in parts]
    returns = factual.mark_parts(identity, ids, archived=True, status=status)
    standing = whole and how_long(parts)[0] == "always"
    note_done("away_always" if standing else "away", fact_id)  # 已提交
    record_memory_event(identity, "memory_archived", fact_id)
    vector = _vector_or_none(manager)
    for one in parts:
        if not one["archived"]:
            archive_in_index(factual, vector, identity, one["id"])
    which = f"整條 {len(note.told)} 段都不再列內容" if whole else "只收這一段和更早的，現在的照舊"
    back = "他要的話，用 update 的 bring_back 放回。" if returns else ""
    return (
        f"收起來了，{which} (ID: {fact_id})。{back}"
        "以前對話的原話還在，別說以後絕不會再提到。"
    )
