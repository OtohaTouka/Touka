"""記憶管理核心服務 (Memory Manager).

作為 ToukaMemory 的總調度中心, 負責管理事實庫、向量庫的生命週期,
並確保記憶操作的原子性與防撞檢查。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from memory_server import get_app_data_dir
from memory_server.config_utils import (
    get_current_epoch,
    get_embedding_model_name,
    get_resource_proxy,
)
from memory_server.factual import ArchiveResult, FactualStore
from memory_server.models.source_ref import describe_sources
from memory_server.models.teller import ORIGIN_LABELS, Teller
from memory_server.services.event_recorder import record_memory_event
from memory_server.services.index_check import check_after_model_load
from memory_server.services.index_state import (
    archive_in_index,
    index_new_fact,
    live_semantic_hits,
)
from memory_server.services.legacy_sync import LegacySyncService
from memory_server.services.lifecycle import (
    DUPLICATE_CANDIDATES_PER_FACT,
    MAX_DUPLICATE_SCAN_FACTS,
    SAFETY_FLAG_NOTE,
    SCAN_RANGE_NOTE,
    SEMANTIC_DOWN_NOTE,
    check_new_memory,
    confirmed,
    describe_history,
    duplicate_similarity_threshold,
    flagged_last,
    said_again,
)
from memory_server.utils.historical_data import wrap_historical_data
from memory_server.utils.legacy_time import format_taipei, taipei_day_start
from memory_server.utils.memory_worker import run_memory_job
from memory_server.utils.zone_paths import is_zone_segment
from memory_server.vector import SemanticSearchUnavailableError, VectorStore

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

    from memory_server.models.source_ref import SourceRef
    from memory_server.protocols import IResourceProxy, ISourceResolver
    from memory_server.utils.zone_paths import ZonePath

logger = logging.getLogger(__name__)

_AS_LABEL = str.maketrans("[]\r\n", "［］  ")  # 靈魂填的標籤不能長得像系統寫的 [主人說的]
# 向量庫單例的建立與重置（換嵌入模型）互斥：不會建出兩個、也不會在重置後留下舊模型的那個
_VECTOR_STORE_LOCK = threading.Lock()


class VaultPathRefusedError(ValueError):
    """代理人名稱不能拼成資料夾路徑（不是單一段，或 proxy 拒絕給路徑）；訊息固定（sec-9 PR 1b）."""

    def __init__(self) -> None:
        super().__init__("The agent name cannot be used as a folder name")


class MemoryManager:
    """記憶與知識庫總管.

    Attributes:
        _factual_store (FactualStore | None): 事實存儲實例。
        _vector_store (VectorStore | None): 向量存儲實例。
    """

    _factual_store_singleton: FactualStore | None = None  # 測試替換用；平常是共用的事實庫
    _vector_store_singleton: VectorStore | None = None

    @classmethod
    def reset_singletons(cls) -> None:
        """重置全域單例 (主要用於測試環境隔離)."""
        cls._factual_store_singleton = None
        with _VECTOR_STORE_LOCK:
            cls._vector_store_singleton = None
        FactualStore.reset_shared()

    def __init__(self) -> None:
        """初始化記憶管理器並設定快取機制."""
        self._legacy_sync_service: LegacySyncService | None = None

    def get_legacy_dir(self, identity: AgentIdentity, resource_proxy: Any = None) -> Path:
        r"""獲取指定代理人的 Legacy 目錄路徑 (SSOT).

        Raises:
            VaultPathRefusedError: proxy 不給路徑，或名稱不是單一段（sec-9 PR 1b）。不再用原本的
                名稱自己拼路徑：Windows 上 ``\\主機\分享`` 拼上去會連出去，還會在對方的分享上
                建資料夾。
        """
        if resource_proxy and hasattr(resource_proxy, "get_vault_path"):
            path_str = resource_proxy.get_vault_path("legacy", identity)
            if path_str:
                return Path(path_str)
            raise VaultPathRefusedError

        # 備援邏輯 (SSOT 糾偏)：只給沒注入 proxy 的獨立模式，名稱一樣先檢查
        if not is_zone_segment(identity.agent_id):
            raise VaultPathRefusedError
        path = Path(get_app_data_dir()) / "legacy" / identity.agent_id
        if resource_proxy and hasattr(resource_proxy, "make_dir"):
            resource_proxy.make_dir(str(path))
        else:
            path.mkdir(parents=True, exist_ok=True)  # noqa: IO_PRISON_VIOLATION
        return path

    def get_personal_drive_dir(
        self, identity: AgentIdentity, resource_proxy: IResourceProxy | None = None
    ) -> ZonePath | None:
        """代理人的個人空間（``ZonePath``，ADR-0293；不建資料夾）；id 不能當一段時回 None."""
        return (resource_proxy or get_resource_proxy()).agent_drive(identity)

    def get_soul_dir(self, identity: AgentIdentity, resource_proxy: Any = None) -> Path | None:
        """獲取指定代理人的靈魂腳本目錄路徑 (SSOT)；proxy 不給路徑或名稱不是單一段時回 None."""
        if resource_proxy and hasattr(resource_proxy, "get_vault_path"):
            path_str = resource_proxy.get_vault_path("soul", identity)
            return Path(path_str) if path_str else None

        if not is_zone_segment(identity.agent_id):
            return None
        path = Path(get_app_data_dir()) / "soul" / identity.agent_id
        return path if path.exists() else None

    def get_legacy_sync_service(self) -> LegacySyncService:
        """獲取遺產同步服務實例."""
        if self._legacy_sync_service is None:
            self._legacy_sync_service = LegacySyncService(self)
        return self._legacy_sync_service

    def get_factual_store(self) -> FactualStore:
        """獲取事實庫實例：Proxy 啟動時建好的共用實例（FactualStore.shared）."""
        return MemoryManager._factual_store_singleton or FactualStore.shared()

    def get_vector_store(self) -> VectorStore:
        """獲取向量庫實例 (Singleton)；兩條執行緒同時第一次取用也只建一個."""
        with _VECTOR_STORE_LOCK:
            if MemoryManager._vector_store_singleton is None:
                model = get_embedding_model_name()
                store = VectorStore(model_name=model)
                store.set_model_loaded_hook(self._check_index_after_load)
                MemoryManager._vector_store_singleton = store
            return MemoryManager._vector_store_singleton

    @staticmethod
    def _check_index_after_load(vector_store: VectorStore) -> None:
        """模型第一次載入後抽查舊索引（ADR-0315）；用已存在的事實庫，不建構."""
        factual = MemoryManager._factual_store_singleton or FactualStore.existing_shared()
        check_after_model_load(vector_store, factual)

    def purge_agent(self, identity: AgentIdentity) -> dict[str, int]:
        """破壞性清除某 agent 的全部記憶（事實＋向量）。回各 store 刪除數（Batch 6）。"""
        return {
            "facts": self.get_factual_store().delete_agent_facts(identity),
            "vectors": self.get_vector_store().drop_agent(identity),
        }

    def count_agent_memory(self, identity: AgentIdentity) -> dict[str, int]:
        """某 agent 的記憶殘留數（完整性自檢）。"""
        return {
            "facts": self.get_factual_store().count_agent_facts(identity),
            "vectors": self.get_vector_store().agent_point_count(identity),
        }

    async def save_memory(
        self,
        identity: AgentIdentity,
        content: str,
        tags: list[str] | None = None,
        importance: str | None = None,
        emotions: list[str] | None = None,
        origin: str | None = None,
        source_context: SourceRef | None = None,
        teller: Teller | None = None,
    ) -> str:
        """永久存儲一條記憶內容；一字不差的不多存一筆，很像的照存並列出來.

        H3 fix: content is sanitized before persistence to prevent prompt-injection
        attacks that could poison the knowledge base for future retrievals.
        寫入檢查（消毒、安全標記、找一字不差的與很像的）和 supersede 共用
        ``lifecycle.check_new_memory``。
        ``source_context``、``teller`` 是可信參數：只由 Proxy 記憶閘道組成，模型帶了會被拒絕。
        查重到寫入整段是記憶工作者上的一個工作，中間不會插進別的記憶操作（ADR-0288）。
        """
        who = teller or Teller()

        def save() -> str:
            checked = check_new_memory(self, identity, content, teller=who)
            factual = self.get_factual_store()
            if checked.same is not None:
                new = confirmed(checked.same, source_context, origin, who)
                return said_again(factual, identity, checked.same, new, content)

            fact_res = factual.save_fact(
                identity,
                checked.content,
                tags,
                importance,
                emotions,
                source=source_context,
                safety_flags=checked.safety_flags,
                origin=origin,
                told_by=who.person,
            )
            if fact_res.get("status") == "error":
                return f"❌ 存儲失敗：{fact_res.get('message')}"

            fact_id = fact_res["id"]
            record_memory_event(identity, "memory_saved", fact_id)  # 事實已提交（可信活動事件）
            note = checked.saved_note(who, content)
            if index_new_fact(factual, checked.vector, identity, fact_res["record"]):
                return f"Memory successfully saved (ID: {fact_id}).{note}"

            # 向量寫不進去不刪事實：標成待補，之後用 reindex 補上（保留 (ID: …) 格式）
            logger.error("❌ [Manager] Vector write failed; fact kept for reindex: %s", fact_id)
            return f"已存，語意索引稍後補上 (ID: {fact_id}).{note}"

        return await run_memory_job(save)

    def normalize_time_range(
        self, date_start: str | None = None, date_end: str | None = None, is_recent: bool = False
    ) -> tuple[int | None, int | None]:
        """內部方法：日期字串當成台北的一整天，換成 Unix 秒範圍（事實庫與向量庫用秒）."""
        start_ts = None
        end_ts = None

        if is_recent:
            start_ts = int(get_current_epoch()) - (7 * 24 * 3600)

        for date_str, is_start in [(date_start, True), (date_end, False)]:
            if not date_str:
                continue
            try:
                ts = taipei_day_start(date_str)
                if is_start:
                    if start_ts is None or ts > start_ts:
                        start_ts = ts
                else:
                    end_ts = ts + (24 * 3600 - 1)
            except ValueError:
                logger.warning("Invalid date format: %s", date_str)

        return start_ts, end_ts

    async def query_memory(
        self,
        identity: AgentIdentity,
        query: str = "",
        limit: int = 5,
        tags: list[str] | None = None,
        importance: str | None = None,
        importance_min: str | None = None,
        emotions: list[str] | None = None,
        date_start: str | None = None,
        date_end: str | None = None,
        is_recent: bool = False,
        include_sources: bool = False,
        include_history: bool = False,
        source_resolver: ISourceResolver | None = None,
        teller: Teller | None = None,
    ) -> str:
        """綜合執行向量與事實庫檢索；include_sources 時每筆附一行來源（只講狀態，唯讀）.

        include_history 時每筆附上被新記憶取代前的版本（只從這次的有效結果往回）。有安全標記
        的記憶附一行提示、排在沒標記的後面。向量庫取不到時只回事實庫的結果並註明。
        ``source_resolver``、``teller`` 是可信參數：只由 Proxy 記憶閘道傳入，模型帶了會被拒絕。
        事實庫、向量庫與舊版本在記憶工作者上讀；來源行要 await，留在主迴圈（ADR-0288）。
        """
        _ = teller  # 先收得下；照他篩在下一個 commit
        start_ts, end_ts = self.normalize_time_range(date_start, date_end, is_recent)

        def find() -> tuple[list[dict[str, Any]], dict[str, str], bool]:
            factual = self.get_factual_store()
            q_lower = query.lower().strip()
            auto_recent = not q_lower or any(k in q_lower for k in ["recent", "最新", "最近"])

            facts = factual.query_facts(
                identity=identity,
                query="" if auto_recent else query,
                tags_any=tags,
                importance=importance or importance_min,
                emotions_any=emotions,
                date_start=start_ts,
                date_end=end_ts,
            )

            vectors = []
            semantic_down = False
            if query and not auto_recent:
                try:
                    hits = self.get_vector_store().query_vectors(
                        identity=identity,
                        query=query,
                        limit=limit,
                        tags_any=tags,
                        importance=importance or importance_min,
                        emotions_any=emotions,
                        date_start=start_ts,
                        date_end=end_ts,
                    )
                except Exception:  # 向量庫取不到：只回事實庫（同樣只有有效的）並註明
                    logger.exception("Vector store unavailable; answering from the fact store only")
                    hits, semantic_down = [], True
                vectors = live_semantic_hits(factual, identity, hits)  # 封存或不存在的不回傳

            seen_ids = set()
            candidates = []

            # 排序：將標記為 recent 或 5 的提前；有安全標記的排到最後才補位
            prio_keys = ["recent", "5"]
            sorted_facts = sorted(
                facts, key=lambda x: x.get("importance") in prio_keys, reverse=True
            )
            for f in sorted_facts:
                if f["id"] not in seen_ids:
                    seen_ids.add(f["id"])
                    candidates.append(f)

            for v in vectors:
                f_id = v.get("fact_id")
                if f_id and f_id not in seen_ids:
                    seen_ids.add(f_id)
                    candidates.append(v)
            found = flagged_last(candidates)[:limit]
            asked = found if include_history else []
            history = {res["id"]: describe_history(factual, identity, res) for res in asked}
            return found, history, semantic_down

        merged, histories, semantic_down = await run_memory_job(find)
        down_note = f"\n{SEMANTIC_DOWN_NOTE}" if semantic_down else ""

        if not merged:
            return "No relevant memories found." + down_note

        output = ["=== 🧠 檢索到的記憶 ==="]
        for i, res in enumerate(merged, 1):
            d_str = format_taipei(res["created_at"], with_time=False)  # 與 continuity 同時區
            if again := (res.get("sources") or [])[1:]:  # 一字不差又說過
                last = format_taipei(again[-1]["captured_at"], with_time=False)
                d_str += f"，最近 {last}" * (last > d_str)
            imp = res.get("importance") or "3"
            tags = ", ".join(res.get("tags") or []).translate(_AS_LABEL)
            moods = ",".join(res.get("emotions") or []).translate(_AS_LABEL)
            told = ORIGIN_LABELS.get(res.get("origin") or "", "")
            sc = f" (信心度: {res['_score']:.2f})" if "_score" in res else ""
            meta = f"({d_str}) [重要度:{imp}]" + f" [標籤: {tags}]" * bool(tags)
            meta += f" [情感:{moods}]" * bool(moods) + f" [{told}]" * bool(told)
            line = f"{i}. {meta} [ID: {res['id']}]\n   「{res['content']}」{sc}"
            if res.get("safety_flags"):
                line += f"\n   {SAFETY_FLAG_NOTE}"
            if include_sources:
                line += "\n   " + await describe_sources(res, identity, source_resolver)
            if include_history:
                line += histories[res["id"]]
            output.append(line)

        # 來源行與舊版本都在界線裡（整段是歷史資料）；語意半失效的註明在界線外
        return wrap_historical_data("memory_query", "\n".join(output)) + down_note

    def find_duplicates(self, identity: AgentIdentity) -> list[dict[str, Any]]:
        """掃描最近的事實，列出向量相似度達門檻的重複候選（每對只列一次）.

        取不到向量庫或查詢失敗丟 ``SemanticSearchUnavailableError``：沒掃成不能說成沒有重複。
        """
        factual_facts = self.get_factual_store().query_facts(identity=identity)
        active = {fact["id"]: fact for fact in factual_facts}  # 候選回查事實庫用
        facts = factual_facts[:MAX_DUPLICATE_SCAN_FACTS]
        if not facts:
            return []
        try:
            vector = self.get_vector_store()
        except Exception as exc:
            logger.exception("Vector store unavailable; the duplicate scan cannot run")
            raise SemanticSearchUnavailableError from exc
        duplicates: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()

        for fact in facts:
            similar_items = vector.query_vectors(
                identity=identity, query=fact["content"], limit=DUPLICATE_CANDIDATES_PER_FACT
            )
            for similar in similar_items:
                similar_id = similar.get("fact_id")
                score = similar.get("_score", 0)
                if not similar_id or similar_id == fact["id"] or similar_id not in active:
                    continue  # 自己、已封存或事實庫沒有的候選都不列
                if score < duplicate_similarity_threshold(get_embedding_model_name()):
                    continue
                pair = (min(fact["id"], similar_id), max(fact["id"], similar_id))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                duplicates.append(
                    {
                        "id1": fact["id"],
                        "content1": fact["content"],
                        "importance1": fact.get("importance"),
                        "emotions1": fact.get("emotions"),
                        "id2": similar_id,
                        "content2": similar.get("content", ""),
                        "importance2": similar.get("importance"),
                        "emotions2": similar.get("emotions"),
                        "score": round(score, 3),
                    }
                )
        return duplicates

    def scan_range_note(self, identity: AgentIdentity) -> str:
        """記憶太多、沒有全部找起時說一聲；全部都找過就是空字串."""
        states = self.get_factual_store().count_embedding_states(identity)  # 只算還有效的
        return SCAN_RANGE_NOTE if sum(states.values()) > MAX_DUPLICATE_SCAN_FACTS else ""

    def resolve_duplicate(self, identity: AgentIdentity, fact_id_to_archive: str) -> str:
        """解決重複記憶：封存其中一項（已被取代的舊版本會一併從歷史拿掉）.

        資料庫寫入失敗丟 ``FactWriteError``（閘道回結構化錯誤），不說成查無。本來就封存、
        也不在歷史裡的回資訊性的成功：沒有改動，不記事件、不動索引。
        """
        factual = self.get_factual_store()
        result = factual.archive_fact(identity, fact_id_to_archive)
        if result is ArchiveResult.NOT_FOUND:
            return f"❌ Fact ID '{fact_id_to_archive}' not found."
        if result is ArchiveResult.ALREADY_ARCHIVED:
            return f"Memory {fact_id_to_archive} was already archived; nothing changed."
        record_memory_event(identity, "memory_archived", fact_id_to_archive)  # 封存已提交

        try:
            vector = self.get_vector_store()
        except Exception:  # 事實庫已封存為準；語意結果一律回查事實庫，舊向量不會再出現
            logger.exception("Vector store unavailable; %s waits for reindex", fact_id_to_archive)
            vector = None
        archive_in_index(factual, vector, identity, fact_id_to_archive)  # 沒封存到就等 reindex
        if result is ArchiveResult.DETACHED:
            return (
                f"✅ Memory {fact_id_to_archive} was an archived older version; it has been"
                " removed from the version history."
            )
        return f"✅ Memory {fact_id_to_archive} has been archived."
