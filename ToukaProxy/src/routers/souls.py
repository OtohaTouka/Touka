"""Souls router for managing agent personalities and configurations."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends
from memory_server.utils.zone_paths import is_zone_segment

from src.config import get_config_dir
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.souls import (  # noqa: TC001
    SoulCreateRequest,
    SoulDeleteRequest,
    SoulUpdateRequest,
)
from src.routers.system import restore_in_progress
from src.services import agent_leftovers, destructive_ops, memory_collection_guard, mission_boards
from src.services.agent_reset.delete_guard import (
    assert_memory_cleared,
    assert_prelude_cleared,
    assert_timeline_cleared,
)
from src.services.agent_reset.orchestrator import destructive_op, refuse_linked_drive
from src.services.auth_service import AuthService
from src.services.authorization_gateway import require_own_soul
from src.services.dispatchers.route_family import is_selectable_brain
from src.services.identity_router import get_verified_identity
from src.services.isolation.home_wipe import HomeWipeError, wipe_agent_homes
from src.services.models import model_manager
from src.services.password_work import SignInCard, confirm_password  # noqa: TC001
from src.services.permission_service import permission_service
from src.services.resource_manager import resource_manager
from src.services.user_service import UserService
from src.tools import terminal
from src.utils import config_document, custom_io, soul_io
from src.utils.agent_spellings import legacy_spellings
from src.utils.async_db import session_service
from src.utils.brain_persistence import (
    clear_agent,
    get_active_brain,
    normalize_model_choice,
    set_active_brain,
    should_set_active_brain,
)
from src.utils.path_security import validate_no_symlink_escape

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/souls", tags=["souls"])

# DebugAgent＝系統除錯身分，不可經此端點刪除（ADR-0142 D5）；比對不分大小寫（sec-9 PR 1b）。
_UNDELETABLE_SOULS = frozenset({"DebugAgent"})
_UNDELETABLE_FOLDED = frozenset(name.casefold() for name in _UNDELETABLE_SOULS)


async def _verify_admin_stepup(
    identity: AgentIdentity,
    password: str,
    action: str,
    target: str,
    *,
    card: SignInCard = None,
    refuse_during_restore: bool = False,
) -> None:
    """Admin 步升重驗（ADR-0142 D2）：呼叫者須為**登入的人類 admin** 且重新提供密碼。

    敏感的靈魂資料變更（編輯／刪除）即使持有 admin JWT 也須步升——被竊或忘記登出的
    session 無法靜默摧毀靈魂資料。只有 is_human 的真人有密碼可驗（assumed-admin 代打／
    agent 一律過不了）。成功／失敗皆留 AUDIT log（不記密碼本身）。

    ``refuse_during_restore``：還原中回 409（ADR-0304，和重置一樣）。驗密碼在執行緒裡，這段時間
    還原可能開始了，所以驗之前、驗之後各查一次；呼叫端到取破壞性操作鎖之間不能有 await。
    """
    if not identity.is_human or identity.human_role != "admin":
        raise ToukaException(ErrorCode.AUTH_ADMIN_REQUIRED)
    if refuse_during_restore and restore_in_progress():
        raise ToukaException(ErrorCode.SYSTEM_RESTORE_IN_PROGRESS)
    auth_service = AuthService()
    user = auth_service.get_user_by_id(identity.agent_id)
    if user is None:  # 認完身分之後帳號被刪了
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    try:
        await confirm_password(card, user, password, auth_service=auth_service, admin=True)
    except ToukaException:
        logger.warning(
            "AUDIT: soul %s step-up FAILED for admin %s on %s", action, identity.agent_id, target
        )
        raise
    if refuse_during_restore and restore_in_progress():
        raise ToukaException(ErrorCode.SYSTEM_RESTORE_IN_PROGRESS)
    logger.warning(
        "AUDIT: admin %s performed soul %s on %s (step-up ok)", identity.agent_id, action, target
    )


def _refuse_human_id(identity: AgentIdentity) -> None:
    """靈魂編號不能和人類帳號同名（ADR-0147 Decision 1a）.

    verify_token 先查 user_by_id，命中就當人類（is_human=True、agent_role=None）；撞名會讓帶這個
    編號的 token 永遠解析成人類、拿不到靈魂的角色。建立與用編輯建立都擋（ADR-0326）。
    """
    agent_id = identity.agent_id
    if any(u.id == agent_id for u in AuthService().get_all_users()):
        raise ToukaException(
            ErrorCode.VALIDATION_ERROR,
            detail_override=(
                f"agent_id '{agent_id}' collides with an existing user id; "
                "choose a different soul id."
            ),
        )


def _refuse_custom_model_id(identity: AgentIdentity) -> None:
    """靈魂編號不能和既有的自訂模型完全同名（舊審查報告丙-2；用編輯建立也擋，ADR-0326）.

    collection 撞名檢查不算完全相同的編號；同名時兩者共用擁有清單、看板、統計與記憶，自訂模型的
    主人會一起變成這個靈魂的擁有者。只看有 config.json 的模型；沒有的是個人空間之類的殘留。
    """
    if identity.agent_id in custom_io.list_custom_ids() and custom_io.custom_file_exists(
        identity, "config.json"
    ):
        raise ToukaException(ErrorCode.MODEL_ALREADY_EXISTS, model_id=identity.agent_id)


async def _edit_create_unclaimed(identity: AgentIdentity) -> bool:
    """用編輯建立新資料夾時，名字是否不屬於任何代理人（ADR-0326）.

    除了看板用的判斷，名字還在某人的擁有清單或模型清單（``models.json``）裡，就是在修復資料夾
    不見的既有靈魂：舊東西是它的，不清。模型清單看全部，停用、離線的也算。
    """
    if not await mission_boards.new_board_unclaimed(identity, refuse_claimed=False):
        return False
    spellings = legacy_spellings(identity.agent_id)
    if any(identity.agent_id in u.owned_agents for u in AuthService().get_all_users()):
        return False
    return not any(model.get("id") in spellings for model in model_manager.get_models())


@router.post("")
async def create_soul(
    req: SoulCreateRequest,
    identity: Annotated[AgentIdentity, Depends(get_verified_identity)],
) -> dict[str, str]:
    """建立新的靈魂: 建立資料夾、初始化設定、更新 models.json 與 registry"""
    if not identity.is_human or identity.human_role != "admin":
        raise ToukaException(ErrorCode.AUTH_ADMIN_REQUIRED)

    agent_id = req.agent_id
    if agent_id.casefold().startswith("toukasoul"):
        raise ToukaException(ErrorCode.VALIDATION_ERROR)
    # 名稱是單一段（sec-9 PR 1b）：先於撞名檢查與任何檔案系統呼叫（Windows 的 \\主機\分享）
    if not is_zone_segment(agent_id):
        raise ToukaException(ErrorCode.VALIDATION_ERROR)
    persona = req.persona or f"我是 {agent_id}，一個由 Touka 驅動的代理人。"
    config_data = req.config.model_dump()
    # 比照存檔（ADR-0250 A1）：None、空字串、只有空白都當沒指定，有值時去掉前後空白
    base_model = normalize_model_choice(req.config.base_model)
    config_data["base_model"] = base_model

    _refuse_human_id(AgentIdentity(agent_id=agent_id))

    # 新 ID 會和既有 ID 共用向量 collection（a-b 與 a_b、只差大小寫）就拒絕；放在任何檔案系統
    # 檢查之前，Windows 與 Linux 的結果才一致。讀不到事實庫就拒絕（不能確認就不建立）。
    new_identity = AgentIdentity(agent_id=agent_id)
    await asyncio.to_thread(memory_collection_guard.assert_id_free, new_identity)
    # 不是任何代理人資料夾的別名（8.3 短檔名等，撞名檢查抓不到的）；列不完整就不建立
    soul_io.check_new_agent_name(new_identity)

    soul_root_str = resource_manager.get_vault_root("soul", identity)
    if not soul_root_str:
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)

    soul_root = Path(soul_root_str)
    soul_path = soul_root / agent_id
    # 路徑監獄（先於任何建立動作）：agent_id 含 ../ 等逃逸會把目錄建到 soul/ 之外，
    # 且恰好繞過只認 soul/legacy 底下的 Soul Protection——一律拒絕。
    if (
        not validate_no_symlink_escape(soul_path, soul_root)
        or soul_path.resolve() == soul_root.resolve()
    ):
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)
    if soul_path.exists():
        raise ToukaException(ErrorCode.SOUL_ALREADY_EXISTS)
    _refuse_custom_model_id(new_identity)
    # 主要模型比照存檔先驗（先於任何建立動作）：不能用就 404；只差大小寫分不出時
    # resolve_custom_route 直接拋 409 MODEL_NAME_AMBIGUOUS。
    if base_model and not is_selectable_brain(base_model, manager=model_manager):
        logger.warning("Soul %s create rejected: model %r is not selectable", agent_id, base_model)
        raise ToukaException(ErrorCode.MODEL_NOT_FOUND)

    drive = resource_manager.soul_drive(new_identity)  # 個人空間走區內方法（ADR-0293）
    if drive is None:
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)
    # 拒絕檢查都過了、第一個寫入之前：名字不屬於任何代理人時，清掉殘留的排程、身分設定、
    # 統計、舊對話（ADR-0326）與看板（ADR-0325）。同一次判斷給兩邊用。
    unclaimed = await mission_boards.new_board_unclaimed(new_identity, refuse_claimed=False)
    if unclaimed:
        await agent_leftovers.clear_for_new_soul(new_identity)
    await mission_boards.prepare_new_board(
        new_identity, refuse_claimed=False, unclaimed=unclaimed
    )
    await session_service.invalidate_agent_sessions(new_identity)
    app_data_dir = Path(resource_manager.get_base_path())
    dir_specs = {"soul": soul_path, "legacy": app_data_dir / "legacy" / agent_id}
    # D6 回滾範圍＝本次「新建」的目錄；personal_drive/legacy 可能先於本次即存在
    # （舊資料），失敗回滾絕不誤刪既有資料。名字沒人用時，殘留的已在上面清掉（ADR-0328），
    # 這裡會算成新建。
    newly_created = [name for name, d in dir_specs.items() if not d.exists()]
    if resource_manager.zone_kind(drive) == "missing":
        newly_created.append("personal_drive")

    try:
        for d in dir_specs.values():
            resource_manager.make_dir(d)
        resource_manager.zone_make_dir(drive)

        # 寫入人格＋設定：走 soul_io 受認可通道（_safe_target 監獄＋原子寫＋自動備份）。
        # 不弱化 resource_manager 的 Soul Protection 原語——它照擋其他一切呼叫者。
        soul_identity = AgentIdentity(agent_id=agent_id, agent_role="Owner")
        _persist_soul_files(soul_identity, persona, config_data)
        await session_service.invalidate_agent_sessions(soul_identity)

        # SSOT 註冊
        _update_models_config(agent_id, action="add")
        _update_agents_registry(agent_id, aliases=[agent_id], action="add")

        # 自動歸屬（ADR-0158）：建立者（登入的人類 admin）即擁有者——寫 users.json
        # owned_agents，與 custom_models 建立路徑同型。owned_agents 是心跳喚醒
        # （守衛 B：孤兒即拒、無 admin 旁路）／前景代打／Auto、YOLO 模式授權／審批解算的授權面；
        # 過去建立側漏寫（刪除側反而會清＝不對稱），新靈魂在手動歸屬前心跳全滅。
        # 角色面毋須寫 identity_map——tag_rules is_toukasoul→Owner（ADR-0147）已涵蓋，
        # 寫 override 反而有蓋掉 tag_rules 的降級風險。
        # 舊審查報告丙-2：用認領，別人清單裡同一個 ID 的殘留（刪掉的自訂模型留下的）一併拿掉，
        # 不然殘留的主人會變成這個新靈魂的擁有者。
        UserService().claim_owned_agent(soul_identity, identity.agent_id)

        # 如果有大腦型號，就立刻寫入設定紀錄 (SSOT 原子化建立)
        if base_model:
            set_active_brain(soul_identity, base_model)
            logger.info("🧠 Initialized brain for new soul %s -> %s", agent_id, base_model)
    except Exception:
        # D6 回滾：任何一步失敗 → best-effort 撤銷本次建立（不留孤兒、同 id 可重試；
        # 註冊/brain 清除皆冪等），再原樣拋出。每步各自吞錯——導致建立失敗的那一步
        # 在 remove 側很可能再失敗，不得因此中斷其餘撤銷。
        with contextlib.suppress(Exception):
            _update_models_config(agent_id, action="remove")
        with contextlib.suppress(Exception):
            _update_agents_registry(agent_id, action="remove")
        with contextlib.suppress(Exception):
            clear_agent(AgentIdentity(agent_id=agent_id))
        with contextlib.suppress(Exception):
            # 歸屬回滾（冪等：尚未歸屬即 no-op）——失敗不得留下指向不存在靈魂的歸屬
            UserService().remove_owned_agent(identity.agent_id, AgentIdentity(agent_id=agent_id))
        for name in newly_created:
            soul_io.remove_soul_storage_dir(name, agent_id)  # 自身即 best-effort 不拋
        logger.warning("↩️ create_soul rolled back for %s", agent_id)
        raise

    return {"status": "success", "agent_id": agent_id}


def _stored_config(soul_dir: Path) -> tuple[dict[str, Any], str | None]:
    """靈魂已存的設定，和讀不出來的原因（ADR-0361）：``broken``、``locked`` 見 ``read_for_page``。

    ``missing``：登記過的靈魂，資料夾還在、設定檔不見了；沒登記的分不出來，照舊當成還不是靈魂。
    """
    path = soul_dir / "config.json"
    config, problem = config_document.read_for_page(path)
    gone = problem is None and soul_dir.is_dir() and not resource_manager.exists(path)
    if gone and model_manager.has_soul_model(AgentIdentity(agent_id=soul_dir.name)):
        problem = "missing"
    return config, problem


def _config_before_save(soul_dir: Path) -> tuple[dict[str, Any], str | None]:
    """存檔前的設定，和讀不出來的原因；暫時打不開就不存。"""
    stored, problem = _stored_config(soul_dir)
    if problem == "locked":
        raise ToukaException(ErrorCode.PERSISTENCE_ERROR)
    return stored, problem


@router.get("")
async def list_souls(
    identity: Annotated[AgentIdentity, Depends(get_verified_identity)],
) -> dict[str, list[dict[str, Any]]]:
    """列出所有可用的靈魂"""
    try:
        soul_dir_str = resource_manager.get_vault_root("soul", identity)
        if not soul_dir_str:
            return {"souls": []}
            
        soul_dir = Path(soul_dir_str)
        if not soul_dir.is_dir():
            return {"souls": []}

        # 一般使用者看到自己擁有的；靈魂只看到自己（ADR-0377）
        visible = identity.owned_agents if identity.is_human else [identity.agent_id]
        souls = []
        for folder_path in soul_dir.iterdir():
            if not folder_path.is_dir():
                continue

            folder = folder_path.name

            # RBAC 過濾 (Gate 2 — 資料存取主權)：管理員與 Debugger 看全部
            if not identity.is_admin_or_debugger() and folder not in visible:
                continue
            persona_path = folder_path / "soul.md"
            persona = ""
            try:
                if resource_manager.exists(persona_path):
                    persona = resource_manager.read_file_text(persona_path)
                else:
                    persona = ""
            except Exception:
                logger.exception("Error reading persona for %s", folder)

            config, config_problem = _stored_config(folder_path)

            # 沒設或讀取出錯都回 null，畫面自己翻譯「未配置」（ADR-0250 A4）
            try:
                active_brain = get_active_brain(AgentIdentity(agent_id=folder))
            except Exception:
                logger.exception("Error getting active brain for %s", folder)
                active_brain = None

            souls.append(
                {
                    "id": folder,
                    "config": config,
                    "config_problem": config_problem,
                    "persona": persona,
                    "active_brain": active_brain,
                }
            )
    except Exception as e:
        logger.exception("Critical error in list_souls")
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e
    else:
        return {"souls": souls}


@router.post("/{soul_id}")
async def update_soul(
    soul_id: str,  # noqa: IDENTITY_SSOT
    data: SoulUpdateRequest,
    verified: Annotated[AgentIdentity, Depends(get_verified_identity)],
    card: SignInCard = None,
) -> dict[str, str]:
    """更新靈魂的設定與 Persona (Identity SSOT).

    Grandfather Batch-1 fix: replaced hardcoded AgentIdentity bypass with
    Depends(get_verified_identity). Only Owner/Debugger/admin may update souls.
    """
    if not verified:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # ADR-0142 D3：人類編輯靈魂資料一律步升重驗密碼；agent（含自我演化）走原本的
    # 角色＋擁有權閘、不受步升影響（agent 無密碼可打，自我演化另由 edit_soul 工具管控）。
    if verified.is_human:
        password = data.admin_password or ""
        await _verify_admin_stepup(verified, password, "update", soul_id, card=card)
    else:
        if not verified.is_privileged():
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        # IDOR fix: the role gate alone let any Owner overwrite ANY soul_id's
        # config/persona (soul_id is an attacker-controlled path param). Scope writes to
        # ownership of the target soul (admin/Debugger bypass inside is_owner). Self-access
        # (the caller IS the soul) is always allowed — an agent must not be locked out of
        # its own soul by the autonomy-grace window inside is_owner; the caller's agent_id
        # is token-derived, so it can only equal soul_id for a legitimate self/owner.
        target = AgentIdentity(agent_id=soul_id, agent_role="Owner")
        if verified.agent_id != soul_id and not resource_manager.is_owner(target, verified):
            logger.warning(
                "🚫 Cross-owner soul update denied: %s → %s", verified.agent_id, soul_id
            )
            raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
        require_own_soul(verified, target)  # ADR-0303、ADR-0377：沒有擁有者的也不行
    # Use an Owner identity for vault access (permission already decided above).
    identity = AgentIdentity(agent_id=soul_id, agent_role="Owner")
    # 名稱是單一段、soul/<id> 不是別名（sec-9 PR 1b）：先於任何路徑操作。
    # 用編輯建立或轉換靈魂時，下面再查其他位置（check_new_agent_name）。
    soul_io.check_soul_folder_name(identity)
    soul_dir_str = resource_manager.get_vault_root("soul", identity)
    if not soul_dir_str:
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)
        
    soul_dir = Path(soul_dir_str)
    agent_dir = soul_dir / soul_id
    # 路徑監獄（與 create 對齊）：soul_id 逃逸會把寫入導到 soul/ 之外並繞過 Soul Protection。
    if (
        not validate_no_symlink_escape(agent_dir, soul_dir)
        or agent_dir.resolve() == soul_dir.resolve()
    ):
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)

    # 主要模型兩欄（ADR-0250 A1）：寫入前先讀出已存的「你指定的」與目前在用的主要模型；
    # 要換時先驗證，不能用就 404，config.json 與 soul.md 都不寫。
    stored, problem = _config_before_save(agent_dir)
    old_model = stored.get("base_model")
    config_data = data.config.model_dump() if data.config is not None else None

    was_soul = stored.get("is_toukasoul", stored.get("is_soul", False))
    # 設定壞了但資料夾還在：是在修同一個靈魂，不是新建；舊對話照樣是它的（ADR-0361）
    creating_soul = bool(
        config_data and config_data["is_toukasoul"] and not was_soul and problem != "broken"
    )
    # 名稱已確認不是別名，exists() 就是逐字的結果
    new_dir = not agent_dir.exists()
    # 舊對話失效：新的資料夾，或把不是靈魂的資料夾變成靈魂。只是設定檔不見的，還是同一個靈魂
    drops_sessions = new_dir or (creating_soul and problem != "missing")
    # ADR-0303：非人類只能編輯逐字存在、已標成靈魂的資料夾；建立、轉換只有重新輸入密碼的管理員能做。
    # 先於模型驗證：被拒的請求不會因為模型不能用先回 404
    if not verified.is_human and (new_dir or not was_soul or creating_soul):
        logger.warning(
            "🚫 Only a re-authenticated admin may create or convert a soul by editing: %s → %s",
            verified.agent_id,
            soul_id,
        )
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    if new_dir or creating_soul:
        # 和 create_soul 一樣：新 ID 不能是任何代理人資料夾的別名，也不能和既有 ID 共用向量
        # collection（不能確認就不建立）；也不能和人類帳號、自訂模型同名（ADR-0326）
        soul_io.check_new_agent_name(identity)
        await asyncio.to_thread(memory_collection_guard.assert_id_free, identity)
        _refuse_human_id(identity)
        _refuse_custom_model_id(identity)

    new_model = normalize_model_choice(config_data["base_model"] if config_data else None)
    switch = should_set_active_brain(
        is_human=verified.is_human,
        old=normalize_model_choice(old_model),
        new=new_model,
        has_brain=get_active_brain(identity) is not None,
    )
    switch_to = new_model if switch else None
    if switch_to is not None and not is_selectable_brain(switch_to, manager=model_manager):
        logger.warning("Soul %s save rejected: model %r is not selectable", soul_id, switch_to)
        raise ToukaException(ErrorCode.MODEL_NOT_FOUND)

    if creating_soul and soul_id.casefold().startswith("toukasoul"):
        raise ToukaException(ErrorCode.VALIDATION_ERROR)
    if new_dir:
        # 拒絕檢查都過了、第一個寫入之前：名字不屬於任何代理人時清殘留的排程、身分設定、統計、
        # 舊對話（ADR-0326）與看板（ADR-0325）。轉換既有資料夾、修復擁有清單或模型清單裡還有的靈魂
        # 不清（是它自己的）。
        unclaimed = await _edit_create_unclaimed(identity)
        if unclaimed:
            await agent_leftovers.clear_for_new_soul(identity)
        await mission_boards.prepare_new_board(identity, refuse_claimed=False, unclaimed=unclaimed)
    if drops_sessions:
        await session_service.invalidate_agent_sessions(identity)
    # 先換模型再建資料夾、寫設定檔：換不成時「你指定的」還是舊值，再存一次才會真的再換（ADR-0361）。
    if switch_to is not None:
        set_active_brain(identity, switch_to)
        logger.info("🧠 Brain for soul %s set to chosen model %s", soul_id, switch_to)
    had_config = resource_manager.exists(agent_dir / "config.json")
    resource_manager.make_dir(agent_dir)
    # 寫入走 soul_io 受認可通道（原子寫＋自動 .bak 備份；Soul Protection 原語不弱化）。
    if config_data is not None:
        config_data["base_model"] = new_model
        if not soul_io.write_soul_json(identity, "config.json", config_data):
            raise ToukaException(ErrorCode.SOUL_WRITE_FAILED)
        if creating_soul and drops_sessions:
            try:
                await session_service.invalidate_agent_sessions(identity)
            except Exception:
                if new_dir:
                    soul_io.remove_soul_storage_dir("soul", soul_id)
                elif had_config:
                    soul_io.undo_soul_edit(identity, "config.json")
                else:
                    soul_io.delete_soul_file(identity, "config.json")
                raise

    if data.persona is not None and not soul_io.write_soul_file(
        identity, "soul.md", data.persona
    ):
        raise ToukaException(ErrorCode.SOUL_WRITE_FAILED)

    logger.info("✨ Updated soul data for %s", soul_id)
    return {"status": "success", "soul_id": soul_id}


@router.delete("/{soul_id}")
async def delete_soul(
    soul_id: str,  # noqa: IDENTITY_SSOT
    req: SoulDeleteRequest,
    verified: Annotated[AgentIdentity, Depends(get_verified_identity)],
    card: SignInCard = None,
) -> dict[str, Any]:
    """刪除靈魂及其全部 SSOT 面（ADR-0142 D2/D4/D5）：admin 步升＋冪等清除。

    清除範圍：三實體目錄（soul／legacy／personal_drive）＋models.json／agents_registry／
    brain_settings／各使用者 owned_agents／identity_map override（兩種寫法）＋任務看板
    （ADR-0325）＋統計 ``data/stats/<id>``＋還綁著它的舊對話（取消註冊之後、鎖內解除綁定，自己的
    頻道刪掉；ADR-0326 決定 10）＋綁著它的 SNS 機器人（放開鎖之後關掉、停掉，不看名字有沒有人用）
    ＋心跳排程（放開鎖之後；ADR-0326）＋它在電腦上能用的資料夾（ADR-0376）；統計、對話、機器人、
    排程、資料夾沒清成的列進 skipped（``stats``、``sessions``、``bots``、
    ``schedules``、``local_folders``）。**冪等**——孤兒（空目錄、零註冊）照清、清完
    agent_id 可重用（直解「建立失敗連清都清不掉」）。記憶 vault 與聊天 sessions 本身由既有的
    per-agent 破壞性重置清（刪除前要求記憶已清，用過的靈魂一定先重置；重置會刪掉它的對話）。

    舊審查報告丙-4（ADR-0287）：從檢查到取消註冊整段持有破壞性操作鎖並標記目標（和重置、
    清除互斥，期間心跳不開跑）；還有心跳在跑就叫它停下、回 409，什麼都不清。
    """
    await _verify_admin_stepup(
        verified, req.admin_password, "delete", soul_id, card=card, refuse_during_restore=True
    )
    # 任何大小寫都算（不分大小寫的檔案系統上 debugagent 就是 DebugAgent 的資料夾；sec-9 PR 1b）
    if soul_id.casefold() in _UNDELETABLE_FOLDED:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    # 名稱是單一段、不是任何 base 裡既有資料夾的別名（8.3 短檔名等）：先於任何路徑操作
    soul_io.check_soul_name(AgentIdentity(agent_id=soul_id))

    # 路徑監獄：soul_id 逃逸不得清到 soul/ 之外（purge_soul_storage 內部逐 base 亦過監獄，
    # 此處先擋提早 fail-loud）。
    soul_base = Path(resource_manager.get_base_path()) / "soul"
    if (
        not validate_no_symlink_escape(soul_base / soul_id, soul_base)
        or (soul_base / soul_id).resolve() == soul_base.resolve()
    ):
        raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)
    identity = AgentIdentity(agent_id=soul_id)
    async with destructive_op(identity):
        # 設標記和查心跳之間沒有 await：查完之後新開跑的心跳會看到標記、不開跑。
        if destructive_ops.stop_heartbeats(identity):
            logger.warning("Soul %s not deleted: heartbeat running (asked to stop)", soul_id)
            raise ToukaException(ErrorCode.SOUL_HEARTBEAT_RUNNING)
        # 還有記憶就 409 擋下、什麼都不刪，要先重置（避免孤兒記憶與同名新靈魂接手舊記憶）。
        await assert_memory_cleared(identity)
        await assert_timeline_cleared(identity)  # 活動紀錄也屬記憶
        await assert_prelude_cleared(identity)  # 前情也屬記憶（ADR-0305）
        # R11（ADR-0293）：個人空間根是連結就 409、什麼都不刪；動手前停這個靈魂的全部指令，
        # 標記期間也不會開新的。
        refuse_linked_drive(resource_manager.soul_drive(identity))
        killed = await terminal.stop_agent_commands(identity)
        if killed:
            logger.info("Soul %s: stopped %d command(s) before deleting", soul_id, killed)
        # 隔離暫存區的 HOME／TMP 也要清（同名新靈魂不沿用舊檔案）；清不掉就 503、什麼都不刪。
        # Owner 身分：soul/ 已不在的孤兒也要解析到 personal_drive（不是 custom 的 drive）。
        try:
            await wipe_agent_homes(AgentIdentity(agent_id=soul_id, agent_role="Owner"))
        except HomeWipeError as exc:
            logger.warning(
                "Soul %s not deleted: sandbox home not cleared (%s)", soul_id, exc.reason
            )
            raise ToukaException(ErrorCode.SOUL_SANDBOX_HOME_NOT_CLEARED) from exc
        # 清家目錄要好幾秒；這段期間寫進來的（例如前景聊天）再查一次。
        await assert_memory_cleared(identity)
        await assert_timeline_cleared(identity)
        await assert_prelude_cleared(identity)

        # 看板不在個人空間裡（ADR-0325），要明著刪；刪不掉就什麼都不刪
        if not await mission_boards.remove_board(identity):
            raise ToukaException(ErrorCode.SOUL_VAULT_ERROR)
        # 統計（ADR-0326）：刪不掉不擋，列進 skipped；建立同名靈魂時會再清一次
        stats_removed = agent_leftovers.remove_stats_on_soul_delete(identity)
        folders_forgotten = await agent_leftovers.forget_folders_on_soul_delete(identity)
        storage = soul_io.purge_soul_storage(soul_id)
        failed = _unregister_soul(identity)
        # 舊對話（ADR-0326 決定 10）：取消註冊之後、還在鎖內，只動本機資料庫。正常流程下重置已經
        # 刪光它的對話，這裡是安全網；名字有人用（刪除沒做完）或任何錯誤都列進 skipped
        sessions_released = await agent_leftovers.release_sessions_on_soul_delete(identity)
    # 機器人與排程在鎖外（停機器人、刪排程都會連網路）：放開鎖之後、回應之前；取消註冊沒做完也照做。
    # 不往外丟，沒清成的列進 skipped。
    after_delete = await agent_leftovers.clean_up_after_delete(identity)

    removed = [f"{base}" for base, status in storage.items() if status == "removed"]
    skipped = [f"{base}:{status}" for base, status in storage.items() if status != "removed"]
    if not stats_removed:
        skipped.append("stats")
    if not folders_forgotten:
        skipped.append("local_folders")
    if not sessions_released:
        skipped.append("sessions")
    skipped.extend(after_delete)
    if failed:
        # 資料已刪；登記各步都冪等，再刪一次會補清。
        logger.error(
            "Soul %s deleted but unregister steps failed: %s (skipped=%s)", soul_id, failed, skipped
        )
        raise ToukaException(ErrorCode.SOUL_UNREGISTER_INCOMPLETE, failed_steps=failed)
    logger.info("🗑️ Deleted soul %s (removed=%s, skipped=%s)", soul_id, removed, skipped)
    return {"status": "success", "soul_id": soul_id, "removed": removed, "skipped": skipped}


def _unregister_soul(identity: AgentIdentity) -> list[str]:
    """取消註冊五步（皆冪等）：每步都做，回傳失敗的步驟名稱（原始例外只進 log）."""
    soul_id = identity.agent_id
    steps: list[tuple[str, Callable[[], object]]] = [
        ("models", lambda: _update_models_config(soul_id, action="remove")),
        ("agents_registry", lambda: _update_agents_registry(soul_id, action="remove")),
        ("brain", lambda: clear_agent(identity)),
        ("owners", lambda: _remove_from_all_owned_agents(soul_id)),
        ("identity_override", lambda: _remove_identity_override(soul_id)),
    ]
    failed: list[str] = []
    for name, step in steps:
        try:
            step()
        except Exception:
            logger.exception("Soul %s unregister step %s failed", soul_id, name)
            failed.append(name)
    return failed


def _remove_from_all_owned_agents(soul_id: str) -> None:  # noqa: IDENTITY_SSOT
    """把 soul_id 從所有使用者的 owned_agents 清單移除（冪等、一次原子寫入）。"""
    UserService().remove_owned_agent_from_all(AgentIdentity(agent_id=soul_id))


def _remove_identity_override(soul_id: str) -> None:  # noqa: IDENTITY_SSOT
    """移除 identity_map 的 agent_overrides（兩種寫法；冪等，正常建立的靈魂本就無此條目）.

    鎖內從磁碟重讀、寫完立刻生效（ADR-0326）；讀不出來或寫不進去就丟例外，取消註冊會把
    ``identity_override`` 列為失敗的步驟。
    """
    if not permission_service.remove_agent_overrides(legacy_spellings(soul_id)):
        raise ToukaException(ErrorCode.SYSTEM_ERROR)


def _persist_soul_files(
    soul_identity: AgentIdentity, persona: str, config_data: dict[str, Any]
) -> None:
    """寫入 soul.md＋config.json（soul_io 受認可通道）；任一失敗即 fail-loud。"""
    if not soul_io.write_soul_file(soul_identity, "soul.md", persona):
        raise ToukaException(ErrorCode.SOUL_WRITE_FAILED)
    if not soul_io.write_soul_json(soul_identity, "config.json", config_data):
        raise ToukaException(ErrorCode.SOUL_WRITE_FAILED)


def _update_models_config(soul_id: str, action: str = "add") -> None: # noqa: IDENTITY_SSOT
    """更新 models.json 以註冊靈魂路由（改走 model_manager，快取與磁碟一致；ADR-0145）。

    過去此處以 resource_manager 直接寫檔、繞過 model_manager 的記憶體快取，導致啟動時的
    check_models_health 等背景 _save_config 會以過時快取整包覆蓋、抹掉剛註冊的 ToukaSoul<id>
    （隨機次序 flake 與正式環境靈魂模型註冊靜默流失的根因）。改由單例為權威 SSOT。
    """
    if action == "add":
        model_manager.register_soul_model(soul_id)
    elif action == "remove":
        model_manager.unregister_soul_model(soul_id)


def _update_agents_registry(
    soul_id: str, # noqa: IDENTITY_SSOT
    aliases: list[str] | None = None,
    action: str = "add"
) -> None:
    """更新 agents_registry.json 以支援別名解析 (SSOT)"""
    registry_path = Path(get_config_dir()) / "agents_registry.json"
    registry = resource_manager.read_json(registry_path)
    if registry is None:
        # 同 _update_models_config：僅缺失/損毀略過，空 {} 照常寫入（fresh install）。
        return

    try:

        if action == "add":
            registry[soul_id] = aliases or [soul_id]
        elif action == "remove" and soul_id in registry:
            del registry[soul_id]

        resource_manager.write_json(registry_path, registry)
    except Exception:
        logger.exception("Error updating agents_registry.json")
