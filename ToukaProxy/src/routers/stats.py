"""統計與指標路由 (Stats Router).

提供系統使用率與舊對話資料庫 (Legacy Vault) 的統計與同步介面。
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Query, Request  # noqa: TC002
from memory_server.utils.memory_worker import run_memory_job
from pydantic import ValidationError

from src.core.exceptions import ErrorCode, ToukaException
from src.models.approval_stats import ApprovalStatsResponse
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.subagent_origin import ORIGIN_FILE, SubagentOrigin
from src.services.activity_registry import activity_registry
from src.services.agent_service import agent_service
from src.services.approval_stats import approval_stats
from src.services.authorization_gateway import (
    can_access_session,
    require_admin_human,
    require_own_soul,
)
from src.services.autonomy import autonomy_service
from src.services.identity_router import get_verified_identity
from src.services.models.pricing_status import pricing_status
from src.services.resource_manager import resource_manager
from src.services.telemetry import cache_hit_rates
from src.services.turn_checkpoints import interrupted_turns_for
from src.utils.activity_visibility import agent_visibility, record_agent
from src.utils.home_handover_db import list_failed_handovers
from src.utils.presence import SUBAGENT_ID_PREFIX

if TYPE_CHECKING:
    from src.services.models.pricing_status import PricingStatus

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/stats", tags=["stats"])


def _subagent_origin(stats_dir: str) -> dict[str, object] | None:
    """子代理派出時寫的 ``subagent.json``（ADR-0342）；沒有或看不懂是 None，畫面顯示「舊紀錄」."""
    data = resource_manager.read_json(Path(stats_dir) / ORIGIN_FILE)
    if data is None:
        return None
    try:
        return SubagentOrigin.model_validate(data).model_dump()
    except ValidationError:
        logger.warning("Ignoring an unreadable subagent origin in %s", stats_dir)
        return None


async def _failed_handovers() -> list[dict[str, object]]:
    """讀不到就回空清單：統計頁其他欄位照舊."""
    try:
        return await list_failed_handovers()
    except Exception:
        logger.warning("Failed handovers unavailable", exc_info=True)
        return []


async def _pricing_status(identity: AgentIdentity) -> PricingStatus | None:
    """要讀幾個設定檔，放到執行緒；失敗回 None：統計頁其他欄位照舊."""
    try:
        return await asyncio.to_thread(pricing_status, identity)
    except Exception:
        logger.warning("Pricing status unavailable", exc_info=True)
        return None


@router.get("/approvals", response_model=ApprovalStatsResponse)
async def get_approval_stats(
    _admin: Annotated[AgentIdentity, Depends(require_admin_human)],
    days: Annotated[int, Query(ge=1, le=30)] = 7,
) -> ApprovalStatsResponse:
    """核准卡統計（最近 ``days`` 天，只給人類管理員；ADR-0355）.

    只有固定分類與工具名，不帶對話、使用者或任何文字；讀不到或逾時回 503。
    """
    return ApprovalStatsResponse.model_validate(await approval_stats.summary(days))


@router.get("")
async def get_touka_stats(
    request: Request,
    identity: Annotated[AgentIdentity, Depends(get_verified_identity)],
) -> dict[str, Any]:
    """讀取 usage_audit.csv 與其他統計數據 (Identity SSOT).

    Grandfather Batch-3 fix: added None identity check to prevent anonymous access.
    Previously had Depends but did not check if identity is None.
    """
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

    # 依身分過濾（2026-10-28、10-29）：背景紀錄與 token 用量只列 can_access_session 放行的靈魂，
    # 全域用量紀錄與派工伺服器的 pid 只給 admin（含代打）。
    # 這次請求內每個靈魂只判斷一次；對不到靈魂的紀錄只給 admin／Debugger
    _can_see = agent_visibility(lambda agent: can_access_session(identity, agent))

    is_admin = identity.is_admin_authority()
    stats_data = {"total_usage": 0, "usage_history": []}
    stats_path = Path(resource_manager.get_base_path()) / "stats" / "usage_audit.csv"
    if is_admin and stats_path.exists():
        try:
            content = resource_manager.read_file_text(stats_path)
            if content:
                reader = csv.DictReader(io.StringIO(content))
                rows = list(reader)
                total_rows = len(rows)
                stats_data["total_usage"] = total_rows
                # Ensure we only take the last 50 if they exist
                stats_data["usage_history"] = rows[-50:] if total_rows >= 50 else rows
        except Exception:
            logger.exception("Error reading stats")

    # 讀取各 Agent 的 Token 消耗 (動態掃描)；只讀看得到的靈魂（2026-10-29：Owner 代理只看自己）
    token_stats = {}
    cache_hits = {}
    subagents: dict[str, dict[str, object]] = {}
    agent_stats_list = resource_manager.list_all_agent_stats(identity)
    for agent, stats_dir in agent_stats_list:
        if not _can_see(agent):
            continue
        # 只看子代理的資料夾：靈魂的資料夾裡就算有 subagent.json 也不當成子代理
        origin = (
            _subagent_origin(stats_dir) if agent.lower().startswith(SUBAGENT_ID_PREFIX) else None
        )
        if origin is not None:
            subagents[agent] = origin
        tpath = Path(stats_dir) / "token_usage.json"
        try:
            data = resource_manager.read_json(tpath)
            if data is not None:
                token_stats[agent] = data
                cache_hits[agent] = cache_hit_rates(data)
        except Exception:
            logger.debug("Failed to load token usage for %s", agent)
    stats_data["token_usage"] = token_stats
    stats_data["subagents"] = subagents  # 子代理是誰派的、做什麼（ADR-0342）
    stats_data["cache_hit_rates"] = cache_hits  # 近 7 天，範圍和 token_usage 一樣（ADR-0311）
    stats_data["pricing"] = await _pricing_status(identity)

    # P3：本人今日自主配額狀態（daily_count / daily_max / remaining）
    stats_data["daily_quota"] = autonomy_service.get_daily_quota(identity)

    # P4：背景活動（背景心跳脈衝進度等），供 UI「背景跑中」顯示
    stats_data["background_activity"] = {
        session_id: record
        for session_id, record in activity_registry.snapshot().items()
        if _can_see(record_agent(record))
    }

    # P5c：上次沒做完的事（當機復原可見化），供系統面板「上次沒做完的事」通知；
    # 網頁那一輪（kind=turn，ADR-0364）只給那一輪的請求者本人看
    stats_data["interrupted_runs"] = [
        run for run in autonomy_service.get_interrupted_runs() if _can_see(record_agent(run))
    ] + await interrupted_turns_for(identity)

    # 交接失敗的紀錄（ADR-0307）：舊家留在唯讀、會自動重試，要看得到
    stats_data["failed_handovers"] = [
        row for row in await _failed_handovers() if _can_see(record_agent(row))
    ]

    # ADR-0082：dispatch supervisor 觀測（status/pid/restarts）——dict-fold 免動 openapi
    supervisor = getattr(request.app.state, "dispatch_supervisor", None)
    supervisor_status = (
        supervisor.status()
        if supervisor is not None
        else {"status": "unavailable", "pid": None, "restarts": 0}
    )
    if not is_admin:
        supervisor_status = {**supervisor_status, "pid": None}
    stats_data["dispatch_supervisor"] = supervisor_status

    return stats_data


@router.get("/legacy/{agent_id}")
async def get_legacy_sync_stats(
    agent_id: str,  # noqa: IDENTITY_SSOT — FastAPI URL path param; AgentIdentity.from_str() conversion in body
    identity: Annotated[AgentIdentity, Depends(get_verified_identity)],
) -> dict[str, Any]:
    """獲取指定代理人的舊對話資料庫統計 (Identity SSOT: URL agent_id 為唯一事實來源)."""
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    target = AgentIdentity.from_str(agent_id)
    # 名稱先確認（sec-9 PR 1b）：不是單一段 422、不認得 403，之後才拼舊對話資料夾的路徑
    await asyncio.to_thread(agent_service.check_known_target, target, identity)
    if not resource_manager.is_owner(target, identity):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    require_own_soul(identity, target)
    try:
        from memory_server.services.manager import MemoryManager

        manager = MemoryManager()

        sync_service = manager.get_legacy_sync_service()
        # 讀資料庫與檔案雜湊都在記憶工作者上做，不卡住主迴圈（ADR-0288）
        store = await run_memory_job(sync_service.get_store, target)
        stats = await run_memory_job(store.get_stats)
        # 已處理的同步來源數、目錄裡還沒處理的 JSON 數（同步不搬檔，不再數 backup/）
        files = await run_memory_job(sync_service.file_status, target)

        return {
            "status": "success",
            "agent_id": agent_id,
            "message_count": stats["message_count"],
            "session_count": stats["session_count"],
            "archived_files": files["processed"],
            "pending_files": files["pending"],
            "db_path": str(store.db_path) if hasattr(store, "db_path") else "unknown",
        }
    except ToukaException:
        raise
    except Exception:
        logger.exception("Error getting legacy stats for %s", agent_id)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from None


@router.post("/legacy/{agent_id}/sync")
async def trigger_legacy_sync(
    agent_id: str,  # noqa: IDENTITY_SSOT — FastAPI URL path param; AgentIdentity.from_str() conversion in body
    identity: Annotated[AgentIdentity, Depends(get_verified_identity)],
) -> dict[str, Any]:
    """手動觸發舊對話同步 (JSON -> DB) (Identity SSOT: URL agent_id 為唯一事實來源)."""
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    target = AgentIdentity.from_str(agent_id)
    # 同上（sec-9 PR 1b）
    await asyncio.to_thread(agent_service.check_known_target, target, identity)
    if not resource_manager.is_owner(target, identity):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    require_own_soul(identity, target)
    try:
        from memory_server.services.manager import MemoryManager

        manager = MemoryManager()

        sync_service = manager.get_legacy_sync_service()
        result = await run_memory_job(sync_service.sync_all_json_to_db, target)
    except ToukaException:
        raise
    except Exception:
        logger.exception("Error syncing legacy for %s", agent_id)
        raise ToukaException(ErrorCode.SYNC_FAILED) from None
    if result.get("errors"):
        # 有檔案寫入失敗：那些 JSON 原地保留，不算同步成功。
        raise ToukaException(
            ErrorCode.SYNC_FAILED, synced=result.get("synced", 0), errors=result["errors"]
        )
    return {"status": "success", "result": result}
