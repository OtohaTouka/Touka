"""ADR-0110：使用者自助 GDPR 完整資料匯出（建構加密 ZIP）。

收集呼叫者本人的個資（脫敏白名單）＋ 其自有 agent 的對話、事實記憶與個人硬碟檔案，
組成明文 ZIP 後即時 AES-256 加密（沿用 ADR-0108 的 ``encrypt_backup_zip``）。
**純唯讀**——完全不修改任何既有資料（含 agent / soul），符合常駐約束。

排除：帳號機密（密碼雜湊／所有 token/JTI）、向量嵌入（衍生、不可攜）、全域系統設定。

IOPrison：僅用 ``tempfile.mkstemp`` / ``os.close`` / ``zipfile``（非禁令清單），明文暫存
清理走 ResourceManager（SSOT）。時間走 ``get_current_epoch``（TIME_SSOT），非 datetime.now。
個人硬碟走區內方法、不跟隨連結（ADR-0293）：走訪與寫入在同一個迴圈，一次開一個檔案。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from memory_server.services.mission_manager import MissionBookUnreadableError, MissionManager
from memory_server.utils.no_follow import LinkRefusedError, WalkReport, zip_open_file
from starlette.concurrency import run_in_threadpool

from src.models.identity import AgentIdentity
from src.services.avatar_service import find_avatar
from src.services.backup_crypto import encrypt_backup_zip
from src.services.project_workspaces import names_of
from src.services.resource_manager import resource_manager
from src.services.tool_errors import is_tool_error
from src.tools.builtin.memory import memory_tools
from src.utils import schedules_db
from src.utils.async_db import SessionPersistenceError, guarded_db, session_service
from src.utils.avatar_sources_db import list_person_sources
from src.utils.continuity_events_db import list_agent_events
from src.utils.environment_changes_db import of_person
from src.utils.soul_prelude_db import list_agent_segments
from src.utils.time_utils import format_epoch_to_taipei, get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from memory_server.utils.zone_paths import ZonePath

    from src.models.user import User

logger = logging.getLogger(__name__)

# 明文建構 + 加密為 CPU／暫存磁碟密集；限制同時匯出數，避免（並發/誤觸）執行緒與暫存暴衝
# （比照 ADR-0108 下載端點的信號量）。
EXPORT_ENCRYPT_SEMAPHORE = asyncio.Semaphore(2)

SCHEMA_VERSION = 1

# manifest 的「不含」清單：明確揭露，不只寫在 ADR
EXPORT_EXCLUDED: tuple[str, ...] = (
    "password_hash_and_tokens (security)",
    "vector_embeddings (derived, non-portable)",
    "agent_persona_soul_config (system configuration)",
    "global_system_settings (not personal data)",
    "dispatch_results (sub-agent result cache in system temp, kept up to 7 days; ADR-0324)",
    "subagent_outputs (full sub-agent output in system temp, kept up to 7 days; ADR-0359)",
    "subagent_runs (sub-agent step records in system temp, unreadable after 7 days; ADR-0359)",
    "turn_records (full tool results, thinking, sub-agent reports and @files per reply; ADR-0382)",
    "environment_seen (how the computer settings looked last time, only to compare; ADR-0397)",
    "project_folder_owners (who last had a project folder, kept to refuse others; ADR-0332)",
    "legacy_conversations (old messages trimmed, split off or imported into the archive; ADR-0264)",
)

# 個人硬碟檔案大小上限（複審：加密時逐條目讀入記憶體 → 上限 bound 峰值，防 OOM DoS）。
# 寬鬆預設，避免截斷正常匯出；超限者略過並列入 manifest（不靜默丟棄）。
_MAX_FILE_BYTES = 100 * 1024 * 1024  # 單檔 100 MiB
_MAX_TOTAL_FILE_BYTES = 1024 * 1024 * 1024  # 個人硬碟總量 1 GiB

# zip arcname 片段淨化用：只留安全字元，中和 ../ 與絕對/磁碟前綴（防消費端 zip-slip）。
_UNSAFE_SEG_RE = re.compile(r"[^A-Za-z0-9_.\- ]")


def _safe_seg(raw: str) -> str:
    """把 agent_id 淨化成安全的 zip arcname 片段（複審：未驗證 agent_id → 消費端 zip-slip）。"""
    seg = _UNSAFE_SEG_RE.sub("_", raw).replace("..", "_")
    return seg or "_"


def _sanitize_user(user: User) -> dict[str, Any]:
    """脫敏**白名單**：只含可攜個資。明確排除密碼雜湊／所有 token/JTI／is_temp_password。

    用顯式 allowlist（而非黑名單）→ 將來 User 新增欄位不會意外洩漏（防禦縱深）。
    """
    return {
        "id": user.id,
        "email": user.email,
        "role": user.role,
        "display_name": user.display_name,
        "avatar_url": user.avatar_url,
        "bio": user.bio,
        "status": user.status,
        "created_at": user.created_at,
        "last_active_at": user.last_active_at,
        "owned_agents": list(user.owned_agents),
    }


async def _fetch_agent_facts(
    identity: AgentIdentity, person: str | None = None
) -> dict[str, Any] | None:
    """經記憶閘道唯讀匯出該 agent 的事實；記憶系統不可用時回 None（優雅降級）。

    ``person``（帳號編號）：記著是別位主人說的不帶（ADR-0401）。
    """
    raw = await memory_tools(action="export_facts", identity=identity, person=person)
    # 閘道錯誤是結構化 JSON（error_class 開頭），也能被 json.loads 解開，必須先擋下
    if not isinstance(raw, str) or raw.startswith("Error") or is_tool_error(raw):
        logger.warning("GDPR export: facts unavailable for %s", identity.agent_id)
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("GDPR export: facts JSON parse failed for %s", identity.agent_id)
        return None


async def _fetch_agent_timeline(identity: AgentIdentity) -> list[dict[str, Any]] | None:
    """該 agent 的活動時間軸（只有時間與識別碼）；讀不到回 None（列進 skipped）。"""
    try:
        return await list_agent_events(identity)
    except Exception:
        logger.warning("GDPR export: activity timeline unavailable for %s", identity.agent_id)
        return None


async def _fetch_agent_prelude(identity: AgentIdentity) -> list[dict[str, Any]] | None:
    """該 agent 的前情段落（ADR-0305；含失效、已合併的）；讀不到回 None（列進 skipped）。"""
    try:
        return await list_agent_segments(identity)
    except Exception:
        logger.warning("GDPR export: soul prelude unavailable for %s", identity.agent_id)
        return None


async def _fetch_agent_home_records(identity: AgentIdentity) -> dict[str, Any] | None:
    """該 agent 的換家紀錄與回報位置（ADR-0306；只有對話編號與狀態）；讀不到回 None.

    形象來源（ADR-0351）不放這裡：列可能是共同擁有者、人類管理員設的，帶著他們的帳號與專案編號；
    每個人設的列另外整份匯出（``_fetch_avatar_sources``）。
    """
    try:
        records = await session_service.list_agent_home_records(identity)
    except Exception:
        logger.warning("GDPR export: home handover records unavailable for %s", identity.agent_id)
        return None
    records.pop("avatar_sources", None)
    return records


async def _fetch_conversations(user: User) -> list[dict[str, Any]] | None:
    """這位人類的對話（自有靈魂的，加上他擁有的裸模型對話）；資料庫讀不到回 None。"""
    try:
        sessions = await session_service.get_all_sessions()
    except SessionPersistenceError:
        return None
    owned = set(user.owned_agents)
    return [
        s for s in sessions
        if s.get("agent_id") in owned or s.get("owner_user_id") == user.id
    ]


async def _fetch_avatar_sources(user_id: str) -> list[dict[str, Any]] | None:
    """這位人類設過的全部形象來源（ADR-0351；含給不是自己擁有的靈魂設的）；讀不到回 None."""
    try:
        return await list_person_sources(user_id)
    except Exception:
        logger.warning("GDPR export: avatar sources unavailable for %s", user_id)
        return None


async def _fetch_project_folders(user_id: str) -> dict[str, list[str]] | None:
    """這位人類的專案用他電腦上的哪些資料夾（名稱，ADR-0378）；讀不到回 None."""
    try:
        return await names_of(user_id)
    except Exception:
        logger.warning("GDPR export: computer folders unavailable for %s", user_id)
        return None


async def _fetch_review_grants(user_id: str) -> list[dict[str, Any]] | None:
    """依這位人類說的話記下的授權（ADR-0357）；讀不到（含還原還沒收尾）回 None."""
    try:
        return await session_service.review_grants_said_by(user_id)
    except Exception:
        logger.warning("GDPR export: review grants unavailable for %s", user_id)
        return None


async def _fetch_setting_changes(user_id: str) -> list[dict[str, Any]] | None:
    """他電腦的設定什麼時候變了（ADR-0397）；讀不到（含還原還沒收尾）回 None."""
    try:
        async with guarded_db() as db:
            return await of_person(db, user_id)
    except Exception:
        logger.warning("GDPR export: setting changes unavailable for %s", user_id)
        return None


async def _fetch_schedules(user_id: str) -> dict[str, list[dict[str, Any]]] | None:
    """他排的排程和它們跑過哪幾次（ADR-0400）；讀不到（含還原還沒收尾）回 None."""
    try:
        async with guarded_db() as db:
            return await schedules_db.of_person(db, user_id)
    except Exception:
        logger.warning("GDPR export: schedules unavailable for %s", user_id)
        return None


_DRIVE_LABEL = "files"


@dataclass
class _Export:
    """收集到的匯出內容；個人硬碟寫 zip 時才走訪，manifest 最後才寫（含略過數）。"""

    text_entries: dict[str, str]
    file_entries: list[tuple[str, Path]]  # 頭像（不在代理人資料夾裡）
    drives: list[tuple[str, ZonePath]]  # (zip 裡的 agent 片段, 個人硬碟)
    manifest: dict[str, Any]
    state: dict[str, Any]  # 大小上限的累計與略過清單（manifest 的 skipped 是同一個 list）


async def _add_agent_board(
    identity: AgentIdentity, text_entries: dict[str, str], state: dict[str, Any]
) -> None:
    """該 agent 的全部任務清單（每段對話一張，ADR-0343；經 MissionManager，有鎖）；沒有不加."""
    seg = _safe_seg(identity.agent_id)
    try:
        boards = await MissionManager().list_boards(identity)
    except (OSError, ValueError, MissionBookUnreadableError):
        logger.warning("GDPR export: mission boards unavailable for %s", identity.agent_id)
        state["skipped"].append({"agent": seg, "reason": "mission_board_unavailable"})
        return
    if boards:
        text_entries[f"agents/{seg}/mission_boards.json"] = json.dumps(
            boards, ensure_ascii=False, indent=2
        )


def _skip_drive(seg: str, reason: str, state: dict[str, Any]) -> None:
    logger.warning("GDPR export: personal drive skipped (%s)", reason)
    state["skipped"].append({"agent": seg, "vault": _DRIVE_LABEL, "reason": reason})


def _drive_to_export(identity: AgentIdentity, state: dict[str, Any]) -> ZonePath | None:
    """自有 agent 的個人硬碟；不在回 None.

    根是連結（含上層是連結）照舊記 ``root_escapes_app_data``。
    """
    drive = resource_manager.agent_drive(identity)
    if drive is None:
        return None
    try:
        kind = resource_manager.zone_kind(drive)
    except LinkRefusedError:
        kind = "link"
    if kind == "link":
        _skip_drive(_safe_seg(identity.agent_id), "root_escapes_app_data", state)
        return None
    return drive if kind == "dir" else None


def _add_drive_files(
    zf: zipfile.ZipFile, seg: str, drive: ZonePath, state: dict[str, Any]
) -> None:
    """把個人硬碟的檔案一次一個寫進 zip（不跟隨連結；ADR-0293）。

    複審加固（防越權外洩 / DoS）：
    - **連結不打包**：走訪不進入、不開連結，略過數記入 ``state['skipped']``。
    - **單檔 + 累計大小上限**：依開好的檔案的 ``fstat``；超限者略過並記入（不靜默丟棄）。
    """
    report = WalkReport()
    try:
        with contextlib.closing(resource_manager.zone_walk_open(drive, report)) as walk:
            for parts, handle, info in walk:
                name, size = parts[-1], info.st_size
                if size > _MAX_FILE_BYTES:
                    state["skipped"].append(
                        {"file": name, "reason": "file_too_large", "bytes": size}
                    )
                    continue
                if state["total"] + size > _MAX_TOTAL_FILE_BYTES:
                    state["skipped"].append({"file": name, "reason": "total_budget_exceeded"})
                    continue
                state["total"] += size
                zip_open_file(zf, f"agents/{seg}/{_DRIVE_LABEL}/{'/'.join(parts)}", handle, info)
    except LinkRefusedError:  # 收集之後根被換成連結
        _skip_drive(seg, "root_escapes_app_data", state)
    for reason, count in (
        ("symlink_escape", report.links),
        ("bad_name", len(report.bad_names)),
        ("unreadable", len(report.errors)),
    ):
        if count:
            state["skipped"].append(
                {"agent": seg, "vault": _DRIVE_LABEL, "reason": reason, "count": count}
            )


def _readme(user: User, taipei_time: str) -> str:
    """匯出包內的人類可讀說明（GDPR 知情）。"""
    return (
        "Touka — 個人資料匯出 / Personal Data Export\n"
        "================================================\n\n"
        f"使用者 User: {user.email} ({user.id})\n"
        f"匯出時間 Exported: {taipei_time} (Asia/Taipei)\n\n"
        "本壓縮檔為您在 Touka 系統中的個人資料副本（GDPR 資料可攜權）。\n"
        "This archive is a copy of your personal data in Touka (GDPR data portability).\n\n"
        "內容 Contents:\n"
        "  - profile.json        你的帳號基本資料（已移除密碼與權杖）\n"
        "  - conversations.json  你名下 agent 的對話記錄\n"
        "  - projects.json       你擁有的專案設定\n"
        "  - avatar_sources.json  你給靈魂選的形象來源專案（含不是你擁有的靈魂）\n"
        "  - review_grants.json  審查員從你說過的話記下的授權\n"
        "  - setting_changes.json  你電腦的設定什麼時候變了（資料夾名稱、時間）\n"
        "  - schedules.json      你排的排程、什麼時候跑過（要靈魂做的事寫在排程頁，不在這裡）\n"
        "  - agents/<id>/facts.json   該 agent 的事實記憶\n"
        "  - agents/<id>/activity_timeline.json  該 agent 的活動時間軸（只有時間與識別碼）\n"
        "  - agents/<id>/soul_prelude.json  該 agent 的前情（對話的摘要與來源註記）\n"
        "  - agents/<id>/home_handover.json  該 agent 的換家紀錄（只有對話編號與狀態）\n"
        "  - agents/<id>/mission_boards.json  該 agent 的任務清單（每段對話一張，有清單才有）\n"
        "  - agents/<id>/files/...    該 agent 的個人硬碟檔案\n"
        "  - avatar.*            你的頭像（若有）\n"
        "  - manifest.json       本次匯出的清單與統計\n"
        "少了哪一個檔，原因寫在 manifest.json 的 skipped；是一時讀不到的話，請再匯出一次。\n\n"
        "未包含 Not included: 帳號密碼/權杖（機密）、向量嵌入（衍生資料）、全域系統設定。\n"
        "Agent 的人格設定（soul/system-prompt）屬系統配置，不在個資匯出範圍。\n"
    )


def _add_json(
    text_entries: dict[str, str],
    state: dict[str, Any],
    name: str,
    rows: list[Any] | dict[str, list[dict[str, Any]]] | None,
) -> None:
    """放進 ``<name>.json``；讀不到（None）就不放，記下原因：空的檔看起來會像 Touka 沒有存。"""
    if rows is None:
        state["skipped"].append({"reason": f"{name}_unavailable"})
    else:
        text_entries[f"{name}.json"] = json.dumps(rows, ensure_ascii=False, indent=2, default=str)


async def _collect(
    user: User,
    *,
    facts_fn: Callable[[AgentIdentity], Awaitable[dict[str, Any] | None]],
) -> _Export:
    """收集匯出內容（個人硬碟只記下要走訪哪些）。純讀取，不修改任何資料。"""
    owned = list(user.owned_agents)
    text_entries: dict[str, str] = {}
    file_entries: list[tuple[str, Path]] = []
    drives: list[tuple[str, ZonePath]] = []
    state: dict[str, Any] = {"total": 0, "skipped": []}  # 大小/逃逸略過追蹤（複審）

    # 1) profile（脫敏白名單）
    text_entries["profile.json"] = json.dumps(
        _sanitize_user(user), ensure_ascii=False, indent=2
    )

    # 2) 頭像檔（若有）
    avatar = find_avatar(user.id)
    if avatar is not None:
        path, _media = avatar
        file_entries.append((f"avatar{path.suffix.lower()}", path))

    # 3) 對話（本人自有 agent 的 UI sessions，∪ 本人「擁有」的裸模型對話）
    #    範圍化雙判準（ADR-0110 × ADR-0132）：agent_id∈owned_agents（自有 agent 對話），
    #    OR owner_user_id==user.id（與裸模型如 gemini-2.5-flash 直聊、agent_id 非 owned agent，
    #    ADR-0132 加的 session 人類歸屬）。owner_user_id 為 server-assigned INSERT-only
    #    （ui_sessions 不可由 client 設定），且嚴格比對本人 id，故 additive 不擴大越權面、
    #    杜絕他人對話外洩。與下方 projects 匯出（owner_user_id==user.id）同構。
    mine = await _fetch_conversations(user)
    _add_json(text_entries, state, "conversations", mine)

    # 4) 專案（僅本人擁有）
    projects = await session_service.get_all_projects()
    if projects is None:
        state["skipped"].append({"reason": "projects_unavailable"})
    my_projects = [p for p in projects or [] if p.get("owner_user_id") == user.id]
    folders = await _fetch_project_folders(user.id)
    if folders is None or any("on_computer" not in one for one in my_projects):
        state["skipped"].append({"reason": "project_folders_unavailable"})
    for project in my_projects:
        if folders and project["id"] in folders:
            project["computer_folders"] = folders[project["id"]]
    text_entries["projects.json"] = json.dumps(
        my_projects, ensure_ascii=False, indent=2, default=str
    )

    # 4b) 形象來源（ADR-0351）：這位人類設過的全部列
    avatar_sources = await _fetch_avatar_sources(user.id)
    _add_json(text_entries, state, "avatar_sources", avatar_sources)

    # 4c) 授權清單（ADR-0357）：原話是這位人類說的
    review_grants = await _fetch_review_grants(user.id)
    _add_json(text_entries, state, "review_grants", review_grants)

    # 4d) 設定變動（ADR-0397）：他自己的電腦
    setting_changes = await _fetch_setting_changes(user.id)
    _add_json(text_entries, state, "setting_changes", setting_changes)

    # 4e) 他排的排程（ADR-0400）
    schedules = await _fetch_schedules(user.id)
    _add_json(text_entries, state, "schedules", schedules)

    # 5) 每個自有 agent：事實記憶 + 個人硬碟檔案
    facts_count = events_count = prelude_count = home_count = 0
    for agent_id in owned:
        identity = AgentIdentity(agent_id=agent_id, is_human=False)
        facts = await facts_fn(identity)
        if facts is not None:
            text_entries[f"agents/{_safe_seg(agent_id)}/facts.json"] = json.dumps(
                facts, ensure_ascii=False, indent=2
            )
            if isinstance(facts, dict):
                facts_count += int(facts.get("count", 0) or 0)
        timeline = await _fetch_agent_timeline(identity)
        if timeline is None:
            state["skipped"].append(
                {"agent": _safe_seg(agent_id), "reason": "activity_timeline_unavailable"}
            )
        else:
            text_entries[f"agents/{_safe_seg(agent_id)}/activity_timeline.json"] = json.dumps(
                {"agent_id": agent_id, "count": len(timeline), "events": timeline},
                ensure_ascii=False,
                indent=2,
            )
            events_count += len(timeline)
        prelude = await _fetch_agent_prelude(identity)
        if prelude is None:
            state["skipped"].append(
                {"agent": _safe_seg(agent_id), "reason": "soul_prelude_unavailable"}
            )
        else:
            text_entries[f"agents/{_safe_seg(agent_id)}/soul_prelude.json"] = json.dumps(
                {"agent_id": agent_id, "count": len(prelude), "segments": prelude},
                ensure_ascii=False,
                indent=2,
            )
            prelude_count += len(prelude)
        home_records = await _fetch_agent_home_records(identity)
        if home_records is None:
            state["skipped"].append(
                {"agent": _safe_seg(agent_id), "reason": "home_handover_unavailable"}
            )
        else:
            text_entries[f"agents/{_safe_seg(agent_id)}/home_handover.json"] = json.dumps(
                {"agent_id": agent_id, **home_records}, ensure_ascii=False, indent=2, default=str
            )
            home_count += sum(len(rows) for rows in home_records.values())
        await _add_agent_board(identity, text_entries, state)
        drive = _drive_to_export(identity, state)
        if drive is not None:
            drives.append((_safe_seg(agent_id), drive))

    # 6) manifest + README
    epoch = get_current_epoch()
    taipei_time = format_epoch_to_taipei(epoch)[0]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "export_kind": "gdpr_self_service",
        "exported_at_epoch": epoch,
        "exported_at_taipei": taipei_time,
        "user_id": user.id,
        "email": user.email,
        "owned_agents": owned,
        "counts": {
            "conversations": len(mine or []),
            "projects": len(my_projects),
            "agents": len(owned),
            "facts": facts_count,
            "activity_events": events_count,
            "prelude_segments": prelude_count,
            "home_handover_records": home_count,
            "avatar_sources": len(avatar_sources or []),
            "review_grants": len(review_grants or []),
            "setting_changes": len(setting_changes or []),
            "schedules": len(schedules["orders"]) if schedules else 0,
        },
        "included": [
            "profile",
            "avatar",
            "conversations",
            "projects",
            "avatar_sources",
            "review_grants",
            "setting_changes",
            "schedules",
            "agent_facts",
            "agent_activity_timeline",
            "agent_soul_prelude",
            "agent_home_handover",
            "agent_mission_boards",
            "agent_personal_drive",
        ],
        "excluded": list(EXPORT_EXCLUDED),
        # 略過的個人硬碟檔案（連結／過大／超總量）——明確揭露，不靜默丟棄；寫 zip 時才補齊。
        "skipped": state["skipped"],
    }
    text_entries["README.txt"] = _readme(user, taipei_time)
    return _Export(text_entries, file_entries, drives, manifest, state)


def _write_plaintext_zip(out_path: Path, export: _Export) -> None:
    """把收集到的條目寫入「已知路徑」``out_path``（清理由呼叫端 finally 統一處理）。

    檔案條目由磁碟串流寫入（不整檔讀入記憶體）；個人硬碟一次開一個檔案寫入，manifest 最後寫。
    """
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, text in export.text_entries.items():
            zf.writestr(arcname, text)
        for arcname, src in export.file_entries:
            if Path(src).is_file():
                zf.write(src, arcname)
        for seg, drive in export.drives:
            _add_drive_files(zf, seg, drive, export.state)
        zf.writestr("manifest.json", json.dumps(export.manifest, ensure_ascii=False, indent=2))


async def create_encrypted_export(
    user: User,
    passphrase: str,
    *,
    facts_fn: Callable[[AgentIdentity], Awaitable[dict[str, Any] | None]] | None = None,
) -> Path:
    """收集 → 明文 ZIP → AES-256 加密，回傳加密檔路徑（呼叫端負責串流後刪除）。

    明文暫存路徑在任何 await 前就先建好——故即使收集/加密期間協程被取消（用戶端斷線/逾時），
    finally 仍能刪除、明文永不殘留磁碟（複審：取消時孤兒檔）。收集（含全表掃描）與加密同在
    信號量內，併發受限（複審：重活落在 semaphore 外）。
    """
    fn = facts_fn or partial(_fetch_agent_facts, person=user.id)
    fd, name = tempfile.mkstemp(prefix="touka_gdpr_", suffix=".zip")
    os.close(fd)  # 先關 fd；ZipFile 以路徑自行開啟，Windows 上失敗時才能 unlink。
    plain = Path(name)
    try:
        async with EXPORT_ENCRYPT_SEMAPHORE:
            export = await _collect(user, facts_fn=fn)
            await run_in_threadpool(_write_plaintext_zip, plain, export)
            return await run_in_threadpool(encrypt_backup_zip, plain, passphrase)
    finally:
        resource_manager.remove_file(plain)  # 明文暫存即刪（成功/失敗/取消皆然）
