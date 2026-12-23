"""系統設定路由器，提供對環境變數檔案的讀寫接口。"""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from memory_server.utils.memory_worker import run_memory_job
from pydantic import BaseModel, field_validator

from src.config import ENV_FILE_LOCK, apply_runtime_env, resolve_env_file_path
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services import embedding_service
from src.services.auth_service import AuthService
from src.services.authorization_gateway import acting_user_id, require_admin_authority
from src.services.hooks.lifecycle import notify_config_change
from src.services.model_manager import model_manager
from src.services.providers import registry
from src.services.step_up_service import check_global_change
from src.utils.atomic_file import read_env_text as _read_env_text
from src.utils.atomic_file import replace_env_text
from src.utils.env_line import merge_env_text, safe_env_key, safe_env_value
from src.utils.secrets import MASK as _MASK  # 遮罩 SSOT（向後相容別名）
from src.utils.secrets import mask_value as _mask_value

router = APIRouter(prefix="/config", tags=["config"])
logger = logging.getLogger(__name__)


# DA1: reading/writing .env (incl. TOUKA_AUTH_SECRET) requires admin.
_require_config_role = require_admin_authority


def _env_file_paths() -> tuple[Path, Path]:
    """回傳 (live .env, .env.example) 路徑（SSOT：一律經 ``resolve_env_file_path``）。

    root-cause-A：舊版硬編碼 cwd 相對 ``".env"`` → docker 下寫入容器暫存層
    ``/app/ToukaProxy/.env``（非 compose ``env_file`` 讀的宿主 .env、重建即失）。改走與
    ``Settings`` / ``SetupService`` 相同的解析器，讀寫同源、且可經 ``TOUKA_ENV_FILE`` 指向
    持久化路徑。範本為 live .env 的同目錄 sibling。
    """
    env = resolve_env_file_path()
    return env, env.with_name(".env.example")


class EnvUpdate(BaseModel):
    """環境變數更新請求模型。"""

    settings: dict[str, str]

    @field_validator("settings")
    @classmethod
    def _one_line_each(cls, v: dict[str, str]) -> dict[str, str]:
        """鍵只收一般的變數名稱；值要讓兩個讀者讀成同一個（ADR-0352 PR 1a 審查）.

        不加引號寫入，兩個讀者（python-dotenv、Docker compose）讀法不同時會多出別的設定或換掉值。
        """
        if not all(safe_env_key(key) and safe_env_value(val) for key, val in v.items()):
            msg = (
                "keys must be variable names; values must be plain text without line breaks "
                "or NUL, not starting with a quote, without '$' or a '#' after a space"
            )
            raise ValueError(msg)
        return v

@router.get("/env")
async def get_env_settings(_identity: AgentIdentity = Depends(_require_config_role)):
    """讀取 .env.example 作為欄位定義，並從 .env 獲取目前值"""
    env_path, example_path = _env_file_paths()
    definitions = []
    current_values = {}

    # 讀取現有 .env
    if env_path.exists():
        with env_path.open(encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.strip().startswith("#"):
                    key, val = line.strip().split("=", 1)
                    current_values[key] = val

    # 讀取 .env.example
    if not example_path.exists():
        return {"error": "Missing .env.example template"}

    with example_path.open(encoding="utf-8") as f:
        group = "General"
        for line in f:
            line = line.strip()
            if line.startswith("# ---"):
                group = line.replace("#", "").replace("-", "").strip()
            elif "=" in line and not line.startswith("#"):
                key = line.split("=", 1)[0]
                definitions.append({
                    "key": key,
                    "value": _mask_value(key, current_values.get(key, "")),
                    "group": group
                })
                
    return {"definitions": definitions}

def _unchecked_model_change(
    text: str, settings: dict[str, str], checked: tuple[str, ...] | None
) -> bool:
    """照現在的設定檔寫入會換模型，卻不是先前評估過的那個換法。"""
    change = embedding_service.env_model_change(text, merge_env_text(text, settings))
    if change is None:
        return False
    return checked is None or not embedding_service.same_models(change, checked)


@router.post("/env")
async def update_env(
    update: EnvUpdate,
    request: Request,
    _identity: AgentIdentity = Depends(_require_config_role),
):
    """更新 .env 檔案內容。注意：這不會立即重啟服務。

    寫入會換掉設定檔裡的嵌入模型時，先在記憶工作者上用和精靈一樣的規則評估（ADR-0315）：要確認
    的整筆拒絕、什麼都不寫。評估在拿鎖之前（持鎖不能等，ADR-0288）；鎖內重讀，出現沒評估過的
    換法也拒絕。沒改到模型的寫入（例如只存金鑰）不看記憶。
    .env 也存認證金鑰（寫新值或寫空字串都會讓重啟後換金鑰）：有人打開了本人驗證，執行者自己也要
    打開（ADR-0352）。
    """
    check_global_change(AuthService().get_all_users(), await acting_user_id(request, _identity))
    env_path, _ = _env_file_paths()
    before = _read_env_text(env_path)
    checked = embedding_service.env_model_change(before, merge_env_text(before, update.settings))
    if checked is not None and await run_memory_job(
        embedding_service.model_change_requires_confirmation, checked
    ):
        raise ToukaException(ErrorCode.EMBEDDING_MODEL_SWITCH_NEEDS_CONFIRMATION)
    refused = False
    try:
        # 讀改寫整段持共用鎖：切換嵌入模型在記憶工作者上同時寫 .env（ADR-0288）
        with ENV_FILE_LOCK:
            current = _read_env_text(env_path)
            refused = _unchecked_model_change(current, update.settings, checked)
            if not refused:
                replace_env_text(env_path, merge_env_text(current, update.settings))
    except Exception as e:
        # E#21：原始例外（含檔案系統路徑等內部細節）只進 server log（exception 附完整 traceback），
        # 不回傳給呼叫端。
        logger.exception("Failed to update .env")
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e
    if refused:
        raise ToukaException(ErrorCode.EMBEDDING_MODEL_SWITCH_NEEDS_CONFIRMATION)
    logger.info(f"⚙️ .env file updated via UI ({env_path}). {len(update.settings)} keys modified.")

    notify_config_change("env")
    # .env 寫入成功 → provider 金鑰即時生效＋探測（免重啟）；非 provider 設定要重建容器。
    # best-effort：即時套用/探測失敗不影響「已存檔」結果。值為空＝清除（探測回 "cleared"，
    # 其模型由 get_models 的 health 邏輯自動標離線——反向生命週期）。
    provider_keys = {
        k: v
        for k, v in update.settings.items()
        if v != _MASK and k in registry.known_provider_key_names()
    }
    if not provider_keys:
        return {
            "status": "success",
            "message": "Settings saved. Recreate the container (docker compose up -d; GHCR "
            "installs add -f docker-compose.ghcr.yml) to apply.",
        }
    try:
        apply_runtime_env(provider_keys)
        key_probe = await model_manager.probe_provider_keys(set(provider_keys))
    except Exception:
        logger.exception("Provider key live-apply/probe failed")
        return {
            "status": "success",
            "message": "金鑰已儲存，但即時套用/探測失敗；重啟後仍會生效。",
        }
    return {
        "status": "success",
        "message": "金鑰已即時生效；其餘設定變更要重建容器才生效"
        "（docker compose up -d；GHCR 安裝要加 -f docker-compose.ghcr.yml）。",
        "key_probe": key_probe,
    }
