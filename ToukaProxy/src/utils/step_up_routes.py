"""路由驗證等級表（ADR-0352 PR 2a）：每個 HTTP 路由要多新的本人驗證，只在這裡定義（SSOT）.

鍵是端點函式的 ``__module__`` 加 ``__qualname__``（``/v1`` 與根路徑共用同一個函式與鍵）；
執行時由驗證閘從 ``scope["route"].endpoint`` 算出鍵。GET 沒列就是 ``VIEW``；會改東西的方法
（POST／PUT／PATCH／DELETE）一定要列，守衛測試擋沒列的
（``tests/unit/test_step_up_route_levels.py``）。

這裡只放純資料與純函式：不讀檔、不讀時間、不碰請求。
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


class StepUpLevel(StrEnum):
    """路由要多新的本人驗證（打開了本人驗證的人類才檢查；見 ADR-0352）."""

    PUBLIC = "public"  # 不收人類的登入卡（登入、token 端點、公開的 GET、WebSocket）
    NONE = "none"  # 保護性的動作與少數必要的讀取：沒驗證也能做
    VIEW = "view"  # 看畫面：24 小時內驗證過
    ACTION = "action"  # 動作：1 小時內驗證過
    FRESH = "fresh"  # 每次當下驗證：帶綁這處、綁這個請求的單次票
    SELF = "self"  # /auth/step-up/*：端點自己處理，閘道不檢查


MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_R = "src.routers."
_F = StepUpLevel.FRESH
_A = StepUpLevel.ACTION
_N = StepUpLevel.NONE
_P = StepUpLevel.PUBLIC
_S = StepUpLevel.SELF


def _levels(level: StepUpLevel, *names: str) -> dict[str, StepUpLevel]:
    return {(name if name.startswith("src.") else _R + name): level for name in names}


# ── 每次當下驗證（有管理員登記時，沒打開的帳號除「只影響自己」外一律擋）──
_FRESH = _levels(
    _F,
    # 帳號
    "admin.create_user", "admin.update_user", "admin.delete_user", "admin.reset_agent",
    "admin.set_registration",
    "auth.change_password", "auth.clear_my_data", "auth.export_my_data",
    # 權限與規則
    "autonomy.update_autonomy_config", "permissions.update_permissions",
    "identity.update_identity_map", "hooks.save_hooks_config",
    "project_rules.save_reviewer_rules", "group_settings.update_whitelist",
    # 金鑰、.env 與全域設定
    "config.update_env", "setup.apply_setup", "setup.switch_embedding_model",
    "ui_sessions.update_workspace_settings",
    # 模型與連線
    "connections.save_connections", "custom_models.update_custom_model",
    "custom_models.rename_custom_model", "custom_models.delete_custom_model",
    "models.update_model_settings", "models.delete_model",
    # 心跳排程
    "heartbeat.upsert_human_heartbeat_schedule", "heartbeat.delete_human_heartbeat_schedule",
    "heartbeat.confirm_human_heartbeat_schedules",
    # 技能與 MCP（能以 Touka 權限跑程式）
    "skills.update_skill", "skills.delete_skill", "skills.install_skill",
    "skills.install_catalog_skill", "creation.create_skill_endpoint",
    "creation.create_mcp_endpoint", "creation.scaffold_mcp_endpoint", "mcp.save_mcp_config",
    "mcp.put_mcp_isolation", "mcp.install_mcp_from_hub",
    # OAuth 與憑證
    "mcp_oauth.start_mcp_oauth", "mcp_oauth.put_mcp_oauth_profile",
    "mcp_oauth.delete_mcp_oauth_profile", "mcp_oauth.start_mcp_oauth_key_rotation",
    "mcp_oauth_workload.put_workload_profile", "mcp_oauth_workload.delete_workload_profile",
    "mcp_oauth_workload.set_workload_credential",
    "mcp_oauth_workload.start_workload_key_rotation", "mcp_oauth_workload.put_owner_delegation",
    # 靈魂與 bot
    "souls.create_soul", "souls.update_soul", "souls.delete_soul", "bots.save_bots_config",
    # 離開許可：開了之後主人不在也能跑指令、花錢（ADR-0374）
    "away_permit.open_away_permit",
    # 還原與備份
    "system.run_restore", "system.download_backup", "system.delete_backup",
    "system.update_backup_schedule",
    # 除錯
    "debug.debug_execute_tool", "debug.debug_reset",
    # 小幫手、開發者通道
    "local_bridge.create_pairing", "local_bridge.request_open", "local_bridge.add_folder_souls",
    "local_bridge.request_workspace",
    "dev_channel.set_switch", "dev_channel.create_credential",
    # 舊的核准通道（只剩無人在場的非同步終端、技能安裝、建立能力）
    "terminal.approve_command",
)

# ── 1 小時（有管理員登記時，沒打開的管理員除「只影響自己」外擋）──
_ACTION = _levels(
    _A,
    # 聊天
    "proxy.proxy_anthropic_messages", "proxy.proxy_chat_completions",
    "ui_interjections.add_interjection", "ui_interjections.confirm_presence",
    "ui_continue.continue_interrupted_turn",
    "ui_sessions.save_session",
    "ui_sessions.set_home_session", "ui_sessions.delete_session", "ui_split.split_session",
    "ui_sessions.delete_project", "ui_sessions.save_project", "chat_upload.upload_chat_file",
    "project_creation.create_in_new_folder",
    "closed_talks.open_closed_talks",
    "waiting_list.clear_waiting_items",  # 刪對話也會刪掉這份清單：兩條路的門檻一樣（ADR-0374）
    # 核准與回答（隔離外、碰到底線的卡在 PR 2c 升級）
    "tools_approval.approve_tool_call", "ask_user.submit_answer", "heartbeat.retrigger_heartbeat",
    # 個人資料
    "auth.update_me", "auth.upload_avatar", "auth.remove_avatar",
    "avatar.put_avatar_source", "avatar.delete_avatar_source", "feedback.submit_feedback",
    # 維運
    "system.run_backup", "system.export_settings", "system.import_settings",
    "system.update_sliding_window_config", "setup.download_embedding_model",
    "models.refresh_models", "models.check_model_health", "mcp.restart_mcp_server",
    "mcp.read_server_resource", "mcp.get_server_prompt", "mcp.sync_mcp_hub",
    "mcp_oauth_workload.refresh_workload_metadata", "mcp_oauth_workload.retry_workload_recovery",
    "mcp_oauth_workload.reconcile_workload_transition", "stats.trigger_legacy_sync",
    "debug.scorecard_run",
    # 會寫東西的 GET
    "debug.export_context_snapshot", "heartbeat.test_heartbeat_connectivity",
)

# ── 不用驗：停止、拒絕、取消、收回、切回 Manual、撤銷類與兩個必要的讀取 ──
_NONE = _levels(
    _N,
    "ui_sessions.stop_session_tasks", "ui_sessions.stop_session_command",
    "ui_sessions.downgrade_session_to_manual",
    "tools_approval.reject_tool_call", "tools_approval.cancel_tool_interaction",
    "terminal.reject_command", "ui_interjections.retract_interjection",
    "ui_interjections.leave_for_now",
    "away_permit.end_away_permit",
    "dev_channel.revoke_credential", "local_bridge.delete_pairing", "local_bridge.revoke_folder",
    "local_bridge.end_lease", "local_bridge.stop_run", "local_bridge.remove_folder_souls",
    "mcp_oauth.disconnect_mcp_oauth",
    "mcp_oauth_workload.revoke_workload_credential", "mcp_oauth_workload.delete_owner_delegation",
    "auth.get_me", "system.get_restore_status", "review_grants.delete_review_grant",
)

# ── 做完回的是整頁內容：和看那一頁一樣新（ADR-0403）──
_VIEW = _levels(StepUpLevel.VIEW, "soul_notes.change_soul_note")

# ── 不收人類的登入卡 ──
_PUBLIC = _levels(
    _P,
    "auth.register", "auth.login", "auth.refresh", "auth.logout", "auth.logout_all",
    # token 端點
    "heartbeat.awaken_agent", "local_bridge.hello", "local_bridge.poll",
    "local_bridge.report_folders", "local_bridge.report_network", "local_bridge.report_runs",
    "local_bridge.confirm_job", "local_bridge.submit_result",
    "dev_channel.list_reports", "dev_channel.get_report", "dev_channel.activity",
    "dev_channel.set_report_status", "dev_channel.add_announcement",
    "dispatch_callback.receive_dispatch_callback",
    "mcp_oauth.complete_mcp_oauth_form_post", "mcp_oauth.complete_mcp_oauth_query",
    # 公開的 GET；模型清單那三個沒帶卡也能讀，帶了卡只驗有沒有效（ADR-0034 修訂）
    "observability.health_check", "observability.get_system_health",
    "proxy.proxy_models_list", "models.search_models", "models.get_model",
    "src.main.get_user_avatar", "src.main.root_identity",
)

# ── /auth/step-up/*：要票的端點已掛 require_fresh_verification ──
_SELF = _levels(
    _S,
    "step_up.step_up_status", "step_up.step_up_totp_begin", "step_up.step_up_totp_confirm",
    "step_up.step_up_webauthn_begin", "step_up.step_up_webauthn_confirm",
    "step_up.step_up_webauthn_options", "step_up.step_up_verify", "step_up.step_up_recovery",
    "step_up.step_up_recovery_webauthn", "step_up.step_up_recovery_webauthn_retry",
    "step_up.step_up_regenerate_codes", "step_up.step_up_reconfirm_begin",
    "step_up.step_up_reconfirm_confirm", "step_up.step_up_totp_remove",
    "step_up.step_up_webauthn_remove", "step_up.step_up_turn_off",
)

ROUTE_LEVELS: dict[str, StepUpLevel] = {**_FRESH, **_ACTION, **_VIEW, **_NONE, **_PUBLIC, **_SELF}

# 表裡列 ACTION、端點裡依內容再升級成當下驗證的五個（ADR-0352 PR 2a D7）
UPGRADES_IN_ENDPOINT = frozenset(
    _R + name
    for name in (
        "ui_sessions.save_session",  # 把對話的模式往上切到 Auto／YOLO
        "system.import_settings",  # 真的套用（dry_run 只預覽）
        "ui_sessions.save_project",  # 新建專案、換資料夾、多加一個電腦上的（ADR-0378）
        "project_creation.create_in_new_folder",  # 先看能不能建才驗證（ADR-0395）
        "mcp.restart_mcp_server",  # 帶 isolation_ack（同意降低隔離）
    )
)

# 「只影響自己」（D6）：有管理員登記時，沒打開的帳號不受擋；打開了的照等級驗證
SELF_ONLY_ROUTES = frozenset(
    _R + name
    for name in (
        "auth.change_password", "auth.export_my_data", "auth.clear_my_data",
        "auth.update_me", "auth.upload_avatar", "auth.remove_avatar",
    )
)


def route_key(endpoint: Callable[..., object]) -> str:
    """端點函式的鍵：``__module__`` 加 ``__qualname__``."""
    return f"{endpoint.__module__}.{endpoint.__qualname__}"


def level_for(method: str, key: str) -> StepUpLevel | None:
    """這個路由的等級；GET 沒列是 ``VIEW``.

    會改東西的方法沒列回 ``None``（閘道當 ``ACTION`` 並記警告）。
    """
    level = ROUTE_LEVELS.get(key)
    if level is not None:
        return level
    return None if method.upper() in MUTATING_METHODS else StepUpLevel.VIEW
