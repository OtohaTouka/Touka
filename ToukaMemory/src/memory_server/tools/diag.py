"""記憶庫診斷工具 (Memory Diagnostics).

提供代理人記憶空間分析、向量庫健康檢查以及冗餘記憶掃描等功能。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from memory_server import get_app_data_dir
from memory_server.config_utils import get_resource_proxy
from memory_server.factual import EmbeddingState, PartKind, find_unmigrated_jsonl_agents
from memory_server.models.teller import Teller
from memory_server.services.index_state import reindex_facts
from memory_server.services.lifecycle import forget_note, update_note
from memory_server.utils.memory_worker import run_memory_job
from memory_server.utils.no_follow import LinkRefusedError, WalkReport

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

    from memory_server.models.source_ref import SourceRef
    from memory_server.services.manager import MemoryManager

logger = logging.getLogger(__name__)

_MB = 1024 * 1024


def personal_drive_bytes(identity: AgentIdentity, manager: MemoryManager) -> int | None:
    """個人空間裡一般檔案的總大小（不進入連結；ADR-0293）；根本身是連結時回 None."""
    drive = manager.get_personal_drive_dir(identity)
    if drive is None:
        return 0
    report = WalkReport()
    try:
        with contextlib.closing(get_resource_proxy().zone_walk(drive, report)) as walk:
            return sum(entry.info.st_size for entry in walk if entry.kind == "file")
    except LinkRefusedError:
        return None


async def memory_diagnostics(
    identity: AgentIdentity, manager: MemoryManager, **kwargs: Any
) -> str:
    """獲取您的記憶庫健康與空間分析報告。"""
    _ = kwargs  # 避免 Unused argument 警告
    agent_id = identity.agent_id
    parts = [f"=== Memory & Storage Diagnostics for [ {agent_id} ] ==="]

    # 下面幾個走資料夾或讀檔，用 asyncio.to_thread 跑，不卡主迴圈（ADR-0288）
    def get_dir_size(path: Path) -> float:
        """計算目錄總大小 (MB)。"""
        if not path.exists():
            return 0.0
        total_size = sum(
            f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink()
        )
        return total_size / _MB

    def storage_lines() -> list[str]:
        """舊對話庫與個人空間的大小."""
        app_data = Path(get_app_data_dir())
        drive = personal_drive_bytes(identity, manager)
        shown = "unavailable (the folder is a link)" if drive is None else f"{drive / _MB:.2f} MB"
        return [
            f"Legacy Vault Size: {get_dir_size(app_data / 'legacy' / agent_id):.2f} MB",
            f"Personal Drive Size: {shown}",
        ]

    def has_unmigrated_jsonl() -> bool:
        """還留著舊版 facts.jsonl 嗎."""
        return agent_id in find_unmigrated_jsonl_agents()

    parts.extend(await asyncio.to_thread(storage_lines))

    try:
        count = await run_memory_job(
            lambda: manager.get_vector_store().agent_point_count(identity)
        )
        parts.append(f"[Brain] Active Memory Nodes (Vector Count): {count}")
    except Exception as e:
        parts.append(f"[Brain] Active Memory Nodes: (Check Failed: {e})")

    # 只列事實庫記的各狀態筆數，不抽查向量庫
    try:
        counts = await run_memory_job(
            lambda: manager.get_factual_store().count_embedding_states(identity)
        )
    except Exception:
        logger.warning("[Diag] cannot count semantic index states", exc_info=True)
        parts.append("[Index] Semantic index state: unavailable (memory store not readable)")
    else:
        summary = ", ".join(f"{state} {count}" for state, count in sorted(counts.items()))
        parts.append(f"[Index] Semantic index of active facts: {summary or 'no active facts'}")
        pending = sum(count for state, count in counts.items() if state != EmbeddingState.READY)
        if pending:
            parts.append(
                f"[Index] {pending} fact(s) not confirmed in the semantic index; "
                'memory_tools(action="reindex") checks them and fills in what is missing.'
            )

    # 安全標記：只列有效記憶的筆數（查詢排後並附註、隨機回想略過）
    try:
        flagged = await run_memory_job(
            lambda: manager.get_factual_store().count_flagged_facts(identity)
        )
    except Exception:
        logger.warning("[Diag] cannot count flagged memories", exc_info=True)
        parts.append(
            "[Safety] Flagged memories: unavailable (memory store schema not current or not "
            "readable)"
        )
    else:
        parts.append(
            f"[Safety] Active memories flagged as containing instruction-like text: {flagged}"
        )
        if flagged:
            parts.append(
                "[Safety] Queries list them last with a note; random recall skips them."
            )

    if await asyncio.to_thread(has_unmigrated_jsonl):
        parts.append(
            "[Legacy Facts] An old fact/facts.jsonl was never moved into the memory "
            "database; the file is left untouched."
        )

    return "\n".join(parts)


async def reindex_memories(
    identity: AgentIdentity, manager: MemoryManager, **kwargs: Any
) -> str:
    """手動補語意索引：只處理您自己、還沒確認在索引裡的記憶。"""
    _ = kwargs
    report = await run_memory_job(
        lambda: reindex_facts(manager.get_factual_store(), manager.get_vector_store(), identity)
    )
    reply = (
        f"Reindex checked {report.checked} fact(s): {report.already_indexed} already indexed, "
        f"{report.embedded} re-embedded, {report.failed} could not be indexed; "
        f"{report.remaining} still waiting."
    )
    if report.archived_synced or report.archived_failed:
        reply += (
            f" Archived memories left active in the index: {report.archived_synced} archived "
            f"there now, {report.archived_failed} could not be synced."
        )
    return reply


async def manage_duplicate_memories(
    identity: AgentIdentity,
    manager: MemoryManager,
    action: str = "scan",
    target_id: str | None = None,  # noqa: IDENTITY_SSOT
    content: str | None = None,
    tags: list[str] | None = None,
    importance: str | None = None,
    emotions: list[str] | None = None,
    origin: str | None = None,
    source_context: SourceRef | None = None,
    teller: Teller | None = None,
    **kwargs: Any,
) -> str:
    """找重複的；supersede 等於 update 的 changed，resolve 等於 forget（舊的呼叫照樣收）。

    ``source_context``、``teller`` 是可信參數：只由 Proxy 記憶閘道依執行資訊組成，模型帶了會被拒絕。
    """
    _ = kwargs

    if action == "supersede":
        if not target_id or not content:
            return "Error: supersede needs 'target_id' and 'content'."
        return await run_memory_job(
            update_note,
            manager,
            identity,
            target_id,
            PartKind.CHANGED,
            content,
            tags=tags,
            importance=importance,
            emotions=emotions,
            origin=origin,
            source_context=source_context,
            teller=teller,
        )

    if action == "scan":
        who = teller or Teller()
        dups = await run_memory_job(manager.find_duplicates, identity, who)
        note = await run_memory_job(manager.scan_range_note, identity, who)
        if not dups:
            return f"Scan complete: No significant duplicates found.{note}"

        output = [f"=== Detected {len(dups)} Potential Duplicate Pair(s) ==="]
        for i, pair in enumerate(dups, 1):
            output.append(f"Match Group {i} (Similarity: {pair['score']:.2f})")

            # Helper to format metadata
            def fmt_meta(imp: Any, emo: Any) -> str:
                """格式化重要性與情緒後設資料。"""
                parts = []
                if imp:
                    parts.append(f"Importance: {imp}")
                if emo:
                    emo_str = ", ".join(emo) if isinstance(emo, list) else str(emo)
                    parts.append(f"Emotions: {emo_str}")
                return f" [{' | '.join(parts)}]" if parts else ""

            meta_a = fmt_meta(pair.get("importance1"), pair.get("emotions1"))
            output.append(f"  - [A] ID: {pair['id1']}{meta_a}\n    Content: {pair['content1']}")
            
            meta_b = fmt_meta(pair.get("importance2"), pair.get("emotions2"))
            output.append(f"  - [B] ID: {pair['id2']}{meta_b}\n    Content: {pair['content2']}")
        return "\n".join(output) + note

    if action == "resolve":
        if not target_id:
            return "Error: You must provide a 'target_id'."
        return await run_memory_job(forget_note, manager, identity, target_id, teller=teller)

    return f"Error: Unknown action '{action}'."
