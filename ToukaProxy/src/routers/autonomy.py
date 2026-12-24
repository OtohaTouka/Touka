"""自主權管理路由器 (Autonomy Router).

提供 API 端點用於查詢與更新代理人的自主權配置 (SSOT)。
"""

import logging

from fastapi import APIRouter, Depends

from src.core.exceptions import ErrorCode, ToukaException
from src.models.autonomy import (
    AutonomyConfigModel,
    AwayPermitConfig,
    RelaxationsConfig,
    ReviewerModelOption,
    ReviewerModelsResponse,
)
from src.models.identity import AgentIdentity  # noqa: TC001
from src.services.authorization_gateway import require_admin_human, require_privileged
from src.services.autonomy import autonomy_service
from src.services.away_permits import away_permits
from src.services.hooks.lifecycle import notify_config_change
from src.services.models import model_manager
from src.services.providers import registry

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/autonomy", tags=["autonomy"])

# Require Owner/Debugger/admin to manage autonomy configuration.
_require_autonomy_role = require_privileged
# 審查員設定（auto_review）只給人類 admin（R-2c ③ #1）：model 決定 Auto 的資料送到哪家廠商，
# headless_terminal 會讓所有靈魂無人在場的終端指令改成送審（ADR-0246 決定 8，要人類決定才開）。
# 一輪花費上限（turn_cap，ADR-0372）也是。
_require_reviewer_admin = require_admin_human
# 放寬類的開關（第二批 C 段，ADR-0370）同樣只給人類 admin：關掉才回到原本的行為
_require_relaxation_admin = require_admin_human


def _current_config() -> AutonomyConfigModel:
    """目前生效的設定：放寬開關與離開許可照實際生效的值（讀不到或寫壞時是關，ADR-0370）."""
    permit = autonomy_service.away_permit() or AwayPermitConfig()
    return AutonomyConfigModel.model_validate(
        {
            **autonomy_service.config,
            "relaxations": autonomy_service.relaxations().model_dump(),
            "away_permit": permit.model_dump(),
        }
    )


def _shown_permit(permit: AwayPermitConfig, identity: AgentIdentity) -> AwayPermitConfig:
    """這個人看得到的那一份：名單只給人類管理員（特權角色的靈魂也讀得到這個端點）."""
    return permit if identity.is_admin_human() else permit.model_copy(update={"accounts": {}})


def _wanted_permit(
    sent: AwayPermitConfig, current: AwayPermitConfig, identity: AgentIdentity
) -> AwayPermitConfig:
    """要存的離開許可設定：沒送的欄位（或整段）沿用現值；和他看得到的不同就是要改，只有人類管理員能."""
    seen = _shown_permit(current, identity)
    wanted = AwayPermitConfig.model_validate(
        {**seen.model_dump(), **sent.model_dump(exclude_unset=True)}
    )
    if wanted == seen:
        return current
    require_admin_human(identity)  # 打開之後，名單上的人離開時靈魂還能跑指令、花錢
    return wanted


@router.get("", response_model=AutonomyConfigModel)
async def get_autonomy_config(
    _identity: AgentIdentity = Depends(_require_autonomy_role),  # noqa: B008
) -> AutonomyConfigModel:
    """獲取目前的自主行為設定 (SSOT 來源).

    Returns:
        AutonomyConfigModel: 目前生效的自主權配置。
    """
    shown = _current_config()
    shown.away_permit = _shown_permit(shown.away_permit, _identity)
    return shown


def _has_provider_key(owned_by: str) -> bool:
    """供應商有登錄金鑰才算；靈魂、自訂模型、不用金鑰的端點型供應商都不算。"""
    spec = registry.spec_by_owned_by(owned_by)
    return bool(spec and spec.key_attrs and registry.get_key(spec))


def _reviewer_options() -> list[ReviewerModelOption]:
    """審查員選單與 POST 驗證共用同一份清單（R-2c ③ #1）。"""
    options = [
        ReviewerModelOption(
            id=m["id"], name=m.get("name") or m["id"], provider=m.get("owned_by", "")
        )
        for m in model_manager.get_models()
        if m.get("id")
        and not m.get("is_agent")
        and m.get("enabled", True) is not False
        and _has_provider_key(m.get("owned_by", ""))
    ]
    return sorted(options, key=lambda option: option.id)


@router.get("/reviewer-models", response_model=ReviewerModelsResponse)
async def list_reviewer_models(
    _identity: AgentIdentity = Depends(_require_autonomy_role),  # noqa: B008
) -> ReviewerModelsResponse:
    """Auto 審查員可選的模型：供應商金鑰已設定、啟用中的一般模型（ADR-0246）。"""
    return ReviewerModelsResponse(models=_reviewer_options())


@router.post("")
async def update_autonomy_config(
    new_config: AutonomyConfigModel,
    _identity: AgentIdentity = Depends(_require_autonomy_role),  # noqa: B008
) -> dict:
    """更新全域自主行為設定.

    Args:
        new_config (AutonomyConfigModel): 符合 Pydantic 模型驗證的新配置。

    Raises:
        HTTPException: 若持久化儲存失敗則拋出 500 錯誤。

    Returns:
        dict[str, str]: 成功狀態訊息。
    """
    # Pydantic 會自動驗證 new_config；auto_review 有變更時另外驗（前端整份送回原值不算變更）
    effective = _current_config()
    current = effective.auto_review
    if "turn_cap" not in new_config.model_fields_set:  # 更新前開著的分頁不知道這段：保留現值
        new_config.turn_cap = effective.turn_cap
    if new_config.turn_cap != effective.turn_cap:  # 靈魂不能調高自己這一輪的上限
        _require_reviewer_admin(_identity)
    if new_config.auto_review != current:
        _require_reviewer_admin(_identity)
        model = new_config.auto_review.model
        if model != current.model and model not in {"", *(o.id for o in _reviewer_options())}:
            raise ToukaException(ErrorCode.VALIDATION_ERROR, field="auto_review.model")
    # 放寬類的開關（ADR-0370）：沒送的鍵（或整段）沿用生效中的值；有變只有人類管理員能改
    sent = new_config.relaxations.model_dump(exclude_unset=True)
    relaxations = RelaxationsConfig.model_validate({**effective.relaxations.model_dump(), **sent})
    if relaxations != effective.relaxations:
        _require_relaxation_admin(_identity)
    permit_before = autonomy_service.away_permit()
    permit = _wanted_permit(new_config.away_permit, effective.away_permit, _identity)
    success = autonomy_service.update_config(
        {
            **new_config.model_dump(),
            "relaxations": relaxations.model_dump(),
            "away_permit": permit.model_dump(),
        }
    )
    if success:
        if relaxations != effective.relaxations:
            logger.warning(
                "AUDIT: relaxations changed by %s: %s -> %s",
                _identity.agent_id,
                effective.relaxations.model_dump(),
                relaxations.model_dump(),
            )
        if permit != permit_before:  # 寫壞的（None）被換成「關」也要記
            logger.warning(  # 特權身分的靈魂也讀得到系統 log：名單上是誰、多少錢都不寫
                "AUDIT: away permit settings (on, accounts) changed by %s: %s -> %s",
                _identity.agent_id,
                permit_before and (permit_before.enabled, len(permit_before.accounts)),
                (permit.enabled, len(permit.accounts)),
            )
        notify_config_change("autonomy")
        sent_permit = "away_permit" in new_config.model_fields_set and _identity.is_admin_human()
        # 誰存的、有沒有變都查一次：上次可能結束到一半失敗。失敗時設定已存好，再存一次會重試
        if not await away_permits.end_not_allowed() and sent_permit:
            raise ToukaException(ErrorCode.PERSISTENCE_ERROR)
        return {"status": "success", "message": "Autonomy configuration updated and saved."}
    
    raise ToukaException(ErrorCode.CONFIG_SAVE_FAILED)