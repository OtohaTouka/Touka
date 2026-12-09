"""Setup Router — First-Run Setup Wizard endpoints.

Provides:
  GET  /admin/setup/status  — returns current setup state (admin only)
  POST /admin/setup/apply   — writes config values to .env (admin only)
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request  # noqa: TC002
from memory_server.utils.memory_worker import run_memory_job
from pydantic import BaseModel, field_validator

from src.core.exceptions import ErrorCode, ToukaException
from src.routers.admin import require_admin
from src.services import embedding_service
from src.services.auth_service import AuthService
from src.services.authorization_gateway import acting_user_id
from src.services.hooks.lifecycle import notify_config_change
from src.services.setup_service import SetupService, SetupStatus
from src.services.step_up_service import check_global_change
from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity

router = APIRouter(prefix="/admin/setup", tags=["setup"])
logger = logging.getLogger(__name__)


def get_setup_service() -> SetupService:
    """Dependency for SetupService."""
    return SetupService()


class SetupApplyRequest(BaseModel):
    """Request body for POST /admin/setup/apply."""

    dispatch_token: str | None = None
    auth_secret: str | None = None
    data_path: str | None = None
    workspace_root: str | None = None
    embedding_model: str | None = None

    @field_validator(
        "dispatch_token", "auth_secret", "data_path", "workspace_root", "embedding_model"
    )
    @classmethod
    def _reject_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            msg = "must not be empty or whitespace-only"
            raise ValueError(msg)
        return v


@router.get("/status", response_model=SetupStatus)
async def get_setup_status(
    _admin: AgentIdentity = Depends(require_admin),  # noqa: B008
    svc: SetupService = Depends(get_setup_service),  # noqa: B008
) -> SetupStatus:
    """Return current first-run setup status. Admin only."""
    return svc.get_status()


@router.post("/apply")
async def apply_setup(
    body: SetupApplyRequest,
    request: Request,
    _admin: AgentIdentity = Depends(require_admin),  # noqa: B008
    svc: SetupService = Depends(get_setup_service),  # noqa: B008
) -> dict[str, str]:
    """Write provided setup values to .env. Admin only.

    會換掉設定檔裡的嵌入模型時，先在記憶工作者上用和精靈一樣的規則評估（ADR-0315）；要確認的
    整筆拒絕、什麼都不寫。評估在拿設定檔鎖之前做；鎖內由 ``SetupService.apply`` 重讀再核對。
    換認證金鑰會讓所有人的驗證碼 App 失效：有人打開了本人驗證，執行者自己也要打開（ADR-0352）。
    """
    if body.auth_secret is not None:
        check_global_change(AuthService().get_all_users(), await acting_user_id(request, _admin))
    switch_checked = False
    if body.embedding_model is not None and not svc.uses_embedding_model(body.embedding_model):
        if await run_memory_job(
            embedding_service.model_change_requires_confirmation, (body.embedding_model,)
        ):
            raise ToukaException(ErrorCode.EMBEDDING_MODEL_SWITCH_NEEDS_CONFIRMATION)
        switch_checked = True
    try:
        svc.apply(
            dispatch_token=body.dispatch_token,
            auth_secret=body.auth_secret,
            data_path=body.data_path,
            workspace_root=body.workspace_root,
            embedding_model=body.embedding_model,
            embedding_switch_checked=switch_checked,
        )
    except ValueError as e:
        # 宿主目錄驗證失敗（原生模式路徑不存在等）→ 乾淨的在地化 422，避免未捕捉例外變 500。
        raise ToukaException(ErrorCode.VALIDATION_ERROR, detail_override=str(e)) from e
    notify_config_change("setup")
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# 嵌入模型：立即下載（背景＋輪詢進度）＋ 切換防呆（bug①）
# ---------------------------------------------------------------------------


class EmbeddingModelRequest(BaseModel):
    """觸發嵌入模型下載的請求。"""

    model: str


class EmbeddingSwitchRequest(BaseModel):
    """切換嵌入模型的請求；force=True 表示使用者已確認既有記憶失效風險。"""

    model: str
    force: bool = False


@router.post("/embedding/download")
async def download_embedding_model(
    body: EmbeddingModelRequest,
    _admin: AgentIdentity = Depends(require_admin),  # noqa: B008
) -> dict:
    """觸發嵌入模型下載（背景執行、additive）。回目前狀態；已快取/下載中則不重啟（防呆）。"""
    state, should_spawn = embedding_service.begin_download(body.model)
    if should_spawn:
        spawn_logged(
            asyncio.to_thread(embedding_service.perform_download, body.model),
            name=f"embedding-download:{body.model}",
        )
    return state


@router.get("/embedding/download-status")
async def embedding_download_status(
    model: str,
    _admin: AgentIdentity = Depends(require_admin),  # noqa: B008
) -> dict:
    """輪詢某嵌入模型的下載進度。"""
    return embedding_service.get_download_state(model)


@router.post("/embedding/switch")
async def switch_embedding_model(
    body: EmbeddingSwitchRequest,
    _admin: AgentIdentity = Depends(require_admin),  # noqa: B008
) -> dict:
    """切換嵌入模型。偵測到既有記憶且換不同模型時，未 force 則回 confirmation_required（不寫入）。

    force=True（使用者已確認）才寫入 EMBEDDING_MODEL 並重置向量單例；**絕不自動 re-embed**。
    """
    # 偵測要讀事實庫、重置要等向量庫的鎖：在記憶工作者上做成一個工作，
    # 偵測和套用之間不會插進別的記憶操作（ADR-0288）
    result = await run_memory_job(embedding_service.switch_model, body.model, force=body.force)
    if result.get("status") == "ok":
        notify_config_change("embedding")
    return result
