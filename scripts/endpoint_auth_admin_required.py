"""端點 Admin 等級註冊表 (Endpoint Admin-Level Registry — SSOT).

列出所有「必須 admin 級守衛」的端點。guard_endpoint_auth.py 以此做**等級辨識**
（早期 ADR 守衛缺口 E05/E06/E07 家族④治本）：

- 舊守衛只驗「有認證 Depends」——``_AUTH_KEYWORDS`` 把 ``get_verified_identity``
  視為足夠，故 ``require_admin → get_verified_identity`` 的**降級**全綠通過
  （實證：ADR-0035 sliding_window、ADR-0053 setup/embedding 皆如此）。
- 本註冊表與守衛做**雙向同步**：
  1. 表列端點必須存在且帶 admin 級 Depends（含 ``require_admin`` 子串——涵蓋
     ``require_admin``／``_require_admin``／``_require_admin_only``／
     ``_require_admin_role`` 四種現行拼法）→ 降級或改名未更新即 FAIL。
  2. 帶 admin 級 Depends 的端點必須列於本表 → 新增 admin 端點須同步登記，
     防清單靜默漂移（同 NOQA registry 模式）。

每個條目格式：{"method": "<http verb>", "path": "<router prefix + route path>"}
（**精確匹配**，非 prefix——admin 等級不該被前綴吞掉）。

注意：接 ``require_admin_authority`` 但沿用舊名的別名（``_require_owner_role``、
``_require_creation_role``、``_require_bots_role``、``_require_reset_role``）名稱不含
``require_admin``，本守衛認不出，不列在本表；由 ``test_soul_switch_authority_security.py``
釘住（ADR-0377）。
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 必須 admin 級的端點（方法 + 精確路徑）
# ---------------------------------------------------------------------------

ADMIN_REQUIRED: list[dict[str, str]] = [
    # ── MCP OAuth 非秘密 profile 治理（human admin only）──────────────────
    {"method": "get", "path": "/admin/mcp/oauth/profiles"},
    {"method": "put", "path": "/admin/mcp/oauth/profiles/{profile_id}"},
    {"method": "delete", "path": "/admin/mcp/oauth/profiles/{profile_id}"},
    {"method": "get", "path": "/admin/mcp/oauth/keys/rotation"},
    {"method": "post", "path": "/admin/mcp/oauth/keys/rotation"},
    # ── MCP workload OAuth profile/credential/recovery（ADR-0207）───────────
    {"method": "get", "path": "/admin/mcp/oauth/workload/profiles"},
    {"method": "put", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}"},
    {"method": "delete", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}"},
    {"method": "get", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}/credential"},
    {"method": "put", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}/credential"},
    {"method": "post", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}/credential/revoke"},
    {"method": "post", "path": "/admin/mcp/oauth/workload/profiles/{profile_id}/metadata/refresh"},
    {"method": "get", "path": "/admin/mcp/oauth/workload/recovery"},
    {"method": "post", "path": "/admin/mcp/oauth/workload/recovery/retry"},
    {
        "method": "post",
        "path": "/admin/mcp/oauth/workload/recovery/transitions/{operation_id}/reconcile",
    },
    {"method": "get", "path": "/admin/mcp/oauth/workload/keys/rotation"},
    {"method": "post", "path": "/admin/mcp/oauth/workload/keys/rotation"},
    # ── 使用者管理（admin.py）────────────────────────────────────────────────
    {"method": "get", "path": "/admin/users"},
    {"method": "get", "path": "/admin/users/{user_id}"},
    {"method": "post", "path": "/admin/users"},
    {"method": "patch", "path": "/admin/users/{user_id}"},
    {"method": "delete", "path": "/admin/users/{user_id}"},
    {"method": "put", "path": "/admin/registration"},  # 人類 admin（ADR-0381）
    {"method": "post", "path": "/admin/agents/{target}/reset"},
    {"method": "get", "path": "/admin/agents/reset/last"},  # 人類 admin（ADR-0289）

    # ── 身分映射／權限矩陣（identity.py／permissions.py）───────────────────
    {"method": "post", "path": "/identity"},
    {"method": "get", "path": "/heartbeat/test"},  # 心跳連通測試（2026-11-09 起要管理員）
    {"method": "get", "path": "/permissions"},
    {"method": "post", "path": "/permissions"},

    # ── 首次設定精靈與嵌入模型（setup.py，ADR-0053/0118；E07）──────────────
    {"method": "get", "path": "/admin/setup/status"},
    {"method": "post", "path": "/admin/setup/apply"},
    {"method": "post", "path": "/admin/setup/embedding/download"},
    {"method": "get", "path": "/admin/setup/embedding/download-status"},
    {"method": "post", "path": "/admin/setup/embedding/switch"},

    # ── 系統運維：備份／設定快照／滑動視窗（system.py；E06）─────────────────
    {"method": "get", "path": "/system/backups"},
    {"method": "post", "path": "/system/backup/run"},
    {"method": "get", "path": "/system/backups/stats"},
    {"method": "get", "path": "/system/restore/status"},
    {"method": "delete", "path": "/system/backups/{filename}"},
    {"method": "post", "path": "/system/backups/{filename}/download"},
    {"method": "get", "path": "/system/backup/schedule"},
    {"method": "post", "path": "/system/backup/schedule"},
    {"method": "post", "path": "/system/settings/export"},
    {"method": "post", "path": "/system/sliding_window"},

    # ── Hook 設定與執行紀錄（hooks.py，人類 admin，ADR-0292）──────────────────
    {"method": "get", "path": "/hooks"},
    {"method": "put", "path": "/hooks"},
    {"method": "get", "path": "/hooks/runs"},

    # ── 本機小幫手的配對與狀態（local_bridge.py，人類 admin，ADR-0312）
    {"method": "post", "path": "/local-bridge/pairing"},
    {"method": "delete", "path": "/local-bridge/pairing"},
    {"method": "get", "path": "/local-bridge/status"},
    # 從設定頁請小幫手開放資料夾（ADR-0320）
    {"method": "post", "path": "/local-bridge/open-requests"},
    # 送一整份工作區設定，小幫手跳一個視窗（ADR-0384）
    {"method": "post", "path": "/local-bridge/workspaces"},
    # 配對的人看開放名單（含完整路徑，ADR-0330）
    {"method": "get", "path": "/local-bridge/folders"},
    # 配對的人在設定頁拿掉或改成只能讀（ADR-0330 2b）
    {"method": "post", "path": "/local-bridge/folders/revoke"},
    # 配對的人挑哪些靈魂能用一個開放的資料夾（ADR-0376；拿掉只會縮小，不驗本人驗證）
    {"method": "post", "path": "/local-bridge/folders/souls"},
    {"method": "post", "path": "/local-bridge/folders/souls/remove"},
    # 配對的人看小幫手回報的租約、要求結束（協議第 5 版；收回租約不驗本人驗證）
    {"method": "get", "path": "/local-bridge/lease"},
    {"method": "post", "path": "/local-bridge/lease/end"},
    # 配對的人看正在跑與最近跑完的程式、停掉一個（ADR-0353 PR 7a；停下來只會縮小，不驗本人驗證）
    {"method": "get", "path": "/local-bridge/runs"},
    {"method": "post", "path": "/local-bridge/runs/stop"},

    # ── 舊的終端核准與事件串流（terminal.py，人類 admin，ADR-0033 修訂 2026-11-24）
    {"method": "get", "path": "/terminal/stream"},
    {"method": "post", "path": "/terminal/approve/{exec_id}"},
    {"method": "post", "path": "/terminal/reject/{exec_id}"},
    {"method": "get", "path": "/terminal/history"},

    # ── 工作區設定（ui_sessions.py）─────────────────────────────────────────
    {"method": "post", "path": "/ui/settings/workspace"},
    # ── 開發者通道（dev_channel.py，人類 admin，ADR-0335）
    {"method": "get", "path": "/dev-channel/admin/status"},
    {"method": "post", "path": "/dev-channel/admin/switch"},
    {"method": "post", "path": "/dev-channel/admin/credential"},
    {"method": "delete", "path": "/dev-channel/admin/credential"},
    {"method": "get", "path": "/dev-channel/admin/history"},
    # ── 核准卡統計（stats.py，人類 admin，ADR-0355）
    {"method": "get", "path": "/stats/approvals"},
]
