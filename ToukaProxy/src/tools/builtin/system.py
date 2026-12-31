"""系統控制中心與自主演化工具組 (System & Evolution Gateway).

包含代理人的核心狀態管理、靈魂核心 (Soul) 編輯、動態 MCP 掛載以及技能市場 (Skill Market)。
這是 ToukaProxy 的神經中樞，支援 Agent 的環境感知與主動演化。
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from src.config import get_config_dir
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.session_persistence import FailedResult, SavedResult, SessionChanges
from src.protocols.registry import ProtocolServerConfig
from src.routers.terminal import request_approval
from src.services import tool_errors, waiting_list
from src.services.approval_flow import (
    presence_lapsed_error,
    turn_stopped_error,
    window_unshowable,
)
from src.services.mcp_isolation_store import McpIsolationStore, assign, bound_of
from src.services.models import model_manager
from src.services.parent_turn import own_turn_over
from src.services.permission_service import permission_service
from src.services.rhythm_service import rhythm_service
from src.services.skill_files import opened_reply
from src.services.skill_service import skill_service
from src.services.turn_spend import rounds_while_away
from src.tools.builtin.creation import system_tool_refusal
from src.utils import approval_window, config_document, config_utils, mcp_tool_policy, soul_io
from src.utils.async_db import session_service
from src.utils.brain_persistence import get_active_brain, set_active_brain
from src.utils.config_utils import MCP_CONFIG_FILENAME
from src.utils.presence import turn_lapsed
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)

# --- 模組路徑常量 (SSOT) ---
# 這些檔名將傳送至 config_utils 處理
MARKET_FILENAME = "skill_market.json"
_ACTIVATE_TRIES = 5  # 開技能時撞到別人先存，最多存幾次（ADR-0389）
_VERSION_MOVED = ToukaException(ErrorCode.SESSION_SAVE_FAILED).error_id
# 一則回覆開好幾個技能時，同一段對話的排隊存；沒有人用的鎖自己消失
_opening: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# 技能安裝視窗畫不出市場項目時給模型的說明（ADR-0347）：模型改不了，要使用者改市場檔
_INSTALL_UNSHOWABLE_DETAIL = (
    "The skill market entry has characters the install window cannot show the way they would "
    "run, or an environment variable name that cannot be used as a name, so no person was asked "
    "and nothing was installed. Causes: in the command or its args, a line-break character "
    "other than LF or CRLF, a '#' right after something other than a space, a line start or a "
    "plainly visible character, or a line-end backslash or backtick followed by anything before "
    "the line break; a command that is not a string, or args or env_requirements that are not "
    "lists of strings; an environment variable name with a space, tab, line break or invisible "
    f"character. You cannot fix this from here: tell the user to correct this entry in "
    f"{MARKET_FILENAME}."
)


def _rounds_left(request_id: str | None, ctx: Any) -> str:
    """這一輪還能用幾個工具輪；不限不是 0，主人離開後照離開的上限，兩個都有取小的."""
    if not request_id:
        return "unknown"
    total = rhythm_service.get_total_rounds(request_id)
    left = [total - rhythm_service.get_used_rounds(request_id)] if total else []
    away = None if ctx is None else rounds_while_away(ctx)
    if away is not None:
        left.append(away - rhythm_service.lapse_used(request_id))
    return str(max(min(left), 0)) if left else "no limit"


async def agent_control(
    action: str,
    identity: AgentIdentity,
    target_model: str | None = None,
    _reason: str | None = None,
    **kwargs: Any,
) -> str:
    """代理系統控制中心：管理大腦切換、自主時間與狀態查詢.

    Args:
        action (str): 執行動作 ('list_brains', 'switch_brain', 'get_status').
        identity (AgentIdentity): 當前代理人身分實體.
        target_model (str | None): switch_brain 的目標模型名稱.
        _reason (str | None): 執行此動作的理由 (供日誌核審).
        **kwargs (Any): 其他參數，如 request_id.

    Returns:
        str: 系統狀態描述或操作結果.
    """
    request_id = kwargs.get("request_id")
    agent_id = identity.agent_id

    if action == "list_brains":
        models = model_manager.get_models()
        if not models:
            return "目前沒有可用的模型清單。"
        res = "--- Current Available Brains List ---\n"
        for m in models:
            res += f"- {m['id']} ({m.get('owned_by', 'unknown')})\n"
        res += "\nHint: Use 'switch_brain' action to switch."
        return res

    if action == "switch_brain":
        if not target_model:
            return "Error: 'target_model' is required for switch_brain."
        if target_model.lower() == "toukasoul":
            return (
                "Error: `ToukaSoul` is a routing core name and cannot be used "
                "as an underlying brain."
            )

        old_model = get_active_brain(identity)
        try:
            set_active_brain(identity, target_model)
        except ToukaException:
            return (
                f"Error: the model was not switched (still {old_model}): the file that records it "
                "cannot be read or written right now. Try again later."
            )
        logger.info(f"🧠 Brain Switch: {agent_id} from {old_model} to {target_model}")
        return (
            f"Brain switch ready! My underlying brain has been updated "
            f"from {old_model} to {target_model}."
        )

    if action == "get_status":
        brain = get_active_brain(identity)
        return (
            f"=== Agent Status: {agent_id} ===\n"
            f"- Active Brain: {brain}\n"
            f"- Remaining Tool Rounds: {_rounds_left(request_id, kwargs.get('_ctx'))}"
        )

    return f"Error: Unknown action '{action}'."


_PROTECTED_SOUL_FILES = ("soul.md", "config.json")
_MIN_PERSONA_CHARS = 50


def _soul_name_problem(filename: str) -> str | None:
    """這個檔名能不能改：受保護的檔只收原本的寫法，備份與暫存檔不能直接動（ADR-0361）."""
    plain = filename.split(":")[0].rstrip(". ").casefold()  # NTFS 上 ``x:y`` 是同一個檔的另一面
    other_spelling = plain in _PROTECTED_SOUL_FILES and filename != plain
    if other_spelling or "~" in filename or plain.endswith((".bak", ".tmp")):
        return (
            f"Error: 檔名 {filename} 不能改。soul.md、config.json 要照原本的寫法；"
            "備份（.bak）、暫存檔（.tmp）與含 ~ 的檔名不能直接動。"
        )
    return None


def _has_soul_mark(text: str | None) -> bool | None:
    """這份 ``config.json`` 有沒有「是靈魂」的記號，看法和 ``soul_service`` 一樣；讀不懂回 None."""
    try:
        config = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    if not isinstance(config, dict):
        return None
    return bool(config.get("is_toukasoul", config.get("is_soul", False)))


def _config_problem(identity: AgentIdentity, content: str) -> str | None:
    """改完的 ``config.json`` 還能不能用：少了靈魂的記號，工具會全部不見，設定頁也看不出來."""
    try:
        config = json.loads(content)
        json.dumps(config, ensure_ascii=False).encode()  # 半個字會讓靈魂清單整份打不開
    except (ValueError, RecursionError) as exc:
        return f"Error: config.json 的 JSON 格式錯誤，沒有寫入: {exc}"
    if not isinstance(config, dict):
        return "Error: config.json 必須是 JSON 物件，沒有寫入。"
    tools = config.get("enabled_tools")
    if tools is not None and not (
        isinstance(tools, list) and all(isinstance(tool, str) for tool in tools)
    ):
        return "Error: config.json 的 enabled_tools 必須是工具名稱的清單，沒有寫入。"
    before = soul_io.read_soul_file(identity, "config.json")
    if _has_soul_mark(before) is not False and not _has_soul_mark(content):
        return 'Error: config.json 少了 "is_toukasoul": true，存了就不再是靈魂，沒有寫入。'
    return None


def _soul_content_problem(
    identity: AgentIdentity, filename: str, content: str, *, undo: bool = False
) -> str | None:
    """內容會不會把靈魂弄壞。復原時不查人格長度：短的那一版可能是人類存的."""
    if filename == "config.json":
        return _config_problem(identity, content)
    if filename == "soul.md" and not undo and len(content) < _MIN_PERSONA_CHARS:
        return f"Error: soul.md 內容過短 ({len(content)} 字)，可能損壞核心人格。"
    return None


def _with_line(data: str, line: int, text: str) -> str:
    """在第 ``line`` 行後面插入一行；接在最後而最後一行沒有換行時先補，不黏在一起。"""
    lines = data.splitlines(keepends=True)
    if line >= len(lines) and lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.insert(min(len(lines), max(0, line)), text + "\n")
    return "".join(lines)


def _save_soul_file(identity: AgentIdentity, filename: str, content: str, done: str) -> str:
    """三種改法共用的最後一步：查內容，過了才寫."""
    if problem := _soul_content_problem(identity, filename, content):
        return problem
    if soul_io.write_soul_file(identity, filename, content):
        return done
    return f"Error: Failed to write {filename}."


def _undo_soul_file(identity: AgentIdentity, filename: str) -> str:
    """復原上一次修改；受保護的檔先看備份能不能用，壞的不換回來."""
    if filename in _PROTECTED_SOUL_FILES:
        backup = soul_io.read_soul_file(identity, f"{filename}.bak")
        if backup is None:
            return "Error: No backup found or it cannot be read."
        if problem := _soul_content_problem(identity, filename, backup, undo=True):
            return problem
    if soul_io.undo_soul_edit(identity, filename):
        return f"Success: Reverted last edit for {filename}."
    return "Error: No backup found or failed to revert."


async def update_my_soul(
    identity: AgentIdentity,
    type: str | None = None,
    action: str = "read",
    content: str = "",
    filename: str | None = None,
    old_str: str | None = None,
    new_str: str | None = None,
    insert_line: int | None = None,
    view_range: list[int] | None = None,
    **_kwargs: Any,
) -> str:
    """自主更新、讀取或檢視靈魂核心檔案集.

    整合了高精度編輯與檔案管理功能，確保 Agent 能在自定義的人格邊界內演化.
    """
    # 1. 確定目標檔案
    if type == "soul":
        target_filename = "soul.md"
    elif type == "config":
        target_filename = "config.json"
    elif filename:
        target_filename = filename
    else:
        if action != "list":
            return "Error: Either 'type' (soul/config) or 'filename' must be provided."
        target_filename = None

    try:
        changing = action in _SOUL_WRITE_ACTIONS and target_filename
        if changing and (problem := _soul_name_problem(target_filename)):
            return problem
        # --- [分發邏輯] ---
        if action == "list":
            files = soul_io.list_soul_files(identity)
            if not files:
                return "Your soul directory is empty."
            return "Files in your soul directory:\n" + "\n".join(
                [f"- {f}" for f in files]
            )

        if action == "read":
            if not target_filename:
                return "Error: target_filename is required for read."
            data = soul_io.read_soul_file(identity, target_filename)
            if data is None:
                return f"Error: {target_filename} does not exist."
            
            lines = data.splitlines(keepends=True)
            start, end = 1, len(lines)
            if view_range and len(view_range) == 2:
                start = max(1, view_range[0])
                end = min(len(lines), view_range[1])
            output = [f"{i + 1:4}: {lines[i]}" for i in range(start - 1, end)]
            return (
                f"=== {target_filename} (Lines {start}-{end}) ===\n"
                + "".join(output)
            )

        if action == "write":
            if not target_filename or not content:
                return "Error: 'target_filename' and 'content' are required for write."
            done = f"Success: {target_filename} has been safely overwritten."
            return _save_soul_file(identity, target_filename, content, done)

        if action == "str_replace":
            if not target_filename or not old_str or new_str is None:
                return "Error: Requirements (target_filename/old_str/new_str) not met."
            
            data = soul_io.read_soul_file(identity, target_filename)
            if data is None:
                return f"Error: {target_filename} 不存在。"
            
            if data.count(old_str) != 1:
                return "Error: 找不到唯一匹配的 'old_str'。"
            
            done = f"Success: Modified {target_filename} via string replacement."
            return _save_soul_file(
                identity, target_filename, data.replace(old_str, new_str), done
            )

        if action == "insert":
            if not target_filename or insert_line is None or new_str is None:
                return "Error: 'target_filename', 'insert_line' and 'new_str' are required."
            
            data = soul_io.read_soul_file(identity, target_filename)
            if data is None:
                return f"Error: {target_filename} 不存在。"
            
            done = f"Success: Inserted content into {target_filename}."
            text = _with_line(data, insert_line, new_str)
            return _save_soul_file(identity, target_filename, text, done)

        if action == "undo_edit":
            if not target_filename:
                return "Error: No file selected."
            return _undo_soul_file(identity, target_filename)

        if action == "delete":
            if not target_filename:
                return "Error: No file selected."
            if target_filename in _PROTECTED_SOUL_FILES:
                return "Error: Protected files cannot be deleted."
            if soul_io.delete_soul_file(identity, target_filename):
                return f"Success: Deleted {target_filename}."
            return "Error: File not found or failed to delete."

    except Exception as e:
        logger.exception("🔥 Soul Update Exception")
        return f"Error: executing {action}: {str(e)}"

    return "Error: Invalid action."


# Tier 3（讀統一、寫獨立）：edit_soul 只承載寫入儀式；讀取走統一 read(scope=soul)。
_SOUL_WRITE_ACTIONS = frozenset({"write", "str_replace", "insert", "undo_edit", "delete"})


async def edit_soul(action: str = "write", **kwargs: Any) -> str:
    """靈魂／系統設定的專屬寫入儀式（soul/config 的唯一寫入路徑）.

    Tier 3 定案「soul 讀統一、寫獨立」：讀取類請走統一 ``read(scope=soul)`` /
    ``list(scope=soul)``；本工具只收寫入動作並委派 :func:`update_my_soul`
    （靈魂保護、審計與 HITL 行為完全沿用）。``update_my_soul`` 保留為 shim
    （可執行、不再廣告）。
    """
    if action not in _SOUL_WRITE_ACTIONS:
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"edit_soul only carries write actions; '{action}' is not one of them.",
            suggestion=(
                "To view soul/config use read(scope=soul) or list(scope=soul); "
                f"write actions: {', '.join(sorted(_SOUL_WRITE_ACTIONS))}."
            ),
            param="action",
        )
    return await update_my_soul(action=action, **kwargs)


def _executor_may_write_session(session: dict[str, Any], kwargs: dict[str, Any]) -> bool:
    """掛 MCP／啟用技能前：session 綁的 agent 必須等於執行中的 agent（ADR-0245 修補）。

    綁定在 ToukaChat 存的是正式靈魂 id；舊前綴 ``ToukaSoul<id>`` 去前綴後再比。綁定不符
    就拒絕，upsert 也不再以 ``identity=`` 把綁定改成執行中的靈魂（判斷不了就保護）。
    """
    agent_id = kwargs.get("agent_id")
    bound_raw = session.get("agent_id")
    bound = bound_raw.removeprefix("ToukaSoul") if bound_raw else None
    return bool(agent_id) and bound == agent_id


async def connect_mcp_server(
    server_id: str,
    **kwargs: Any,
) -> str:
    """動態連線工具：將指定的 MCP 伺服器掛載到當前對話 Session 中.

    Args:
        server_id (str): 目標 MCP 伺服器識別碼.
        **kwargs (Any): 上下文參數，必須包含 'session_id'.

    Returns:
        str: 連線狀態描述.
    """
    session_id = kwargs.get("session_id")
    identity = kwargs.get("identity")
    if not session_id:
        return "Error: No session_id found in context. MCP connection failed."

    if not config_utils.config_exists(MCP_CONFIG_FILENAME):
        return "Error: MCP configuration file missing."

    try:
        data = config_utils.read_config_json(MCP_CONFIG_FILENAME)
        if not data:
            return "Error: Failed to read MCP configuration."
            
        mcp_servers = data.get("mcpServers", {})

        if server_id not in mcp_servers:
            return (
                f"Error: MCP server '{server_id}' not found. "
                "Check <mcp_registry> for IDs."
            )

        if not mcp_servers[server_id].get("enabled", True):
            return f"Error: MCP server '{server_id}' is currently disabled."

        snapshot = await session_service.read_persistence_snapshot(session_id, identity)
        session = snapshot.session
        if not session:
            return f"Error: Session '{session_id}' not found."
        if not _executor_may_write_session(session, kwargs):
            return tool_errors.build_tool_error(
                tool_errors.PERMISSION_DENIED,
                "This session is not bound to you; MCP connection refused.",
            )

        current_active = session.get("active_mcp_servers", [])
        if server_id in current_active:
            return f"Status: MCP server '{server_id}' is already connected."

        current_active.append(server_id)
        await _save_activation(
            session_id, snapshot.revision, identity,
            SessionChanges(active_mcp_servers=current_active),
        )
    except ToukaException as exc:
        return _activation_error(exc)
    except Exception:
        logger.exception(f"Failed to connect MCP server {server_id}")
        return tool_errors.build_tool_error(tool_errors.INTERNAL_ERROR, "SESSION_SAVE_FAILED")
    else:
        logger.info(f"✅ Connected MCP '{server_id}' to session '{session_id}'")
        return f"Success: MCP server '{server_id}' has been connected."


async def activate_skill(
    skill_id: str,
    **kwargs: Any,
) -> str:
    """技能啟用工具：將指定技能掛載到當前 Session，同一輪就回傳完整指令與附檔的位置、清單.

    Pull 模式 (ADR-0066 Phase 3)：Agent 讀 <skill_registry> 清單後，自主呼叫本
    工具啟用所需技能。啟用狀態寫入 session.active_skills，之後的回合由 SkillLayer 注入；
    這一輪的由回傳值給 (ADR-0389)。

    Args:
        skill_id (str): 目標技能 ID（需參考 <skill_registry> 清單）.
        **kwargs (Any): 上下文參數，須含 'session_id' 與 'identity'；'_ctx' 有這一輪的技能記錄.

    Returns:
        str: 啟用狀態、附檔的位置與清單、完整指令.
    """
    session_id = kwargs.get("session_id")
    identity = kwargs.get("identity")
    if not session_id:
        return "Error: No session_id found in context. Skill activation failed."

    # 1. 技能存在性
    skill = skill_service.get_skill(skill_id)
    if skill is None:
        return (
            f"Error: Skill '{skill_id}' not found. "
            "Check <skill_registry> for valid IDs."
        )

    # 2. RBAC：僅授權身分可啟用
    if identity is not None and not permission_service.can_use_skill(identity, skill_id):
        return f"Error: You are not authorized to use skill '{skill_id}'."

    try:
        async with _opening.setdefault(session_id, asyncio.Lock()):
            done, refused = await _remember_skill(skill_id, session_id, kwargs)
    except ToukaException as exc:
        return _activation_error(exc)
    except Exception:
        logger.exception(f"Failed to activate skill {skill_id}")
        return tool_errors.build_tool_error(tool_errors.INTERNAL_ERROR, "SESSION_SAVE_FAILED")
    if refused:
        return refused
    if skill.get("is_system"):  # 內建系統技能照舊：說明由各自的流程放進系統提示
        return f"{done} Its full instructions will be available in your next turn."
    return await opened_reply(skill_id, skill, done, kwargs.get("_ctx"))


async def _remember_skill(
    skill_id: str, session_id: str, kwargs: dict[str, Any]
) -> tuple[str, str]:
    """記進對話；回（成功的那一句, 不能開的原因），其中一個是空的.

    網頁或別的工具可能剛好先存了：版本不合就重讀、重查是誰的對話再存。其他失敗（舊家唯讀、沒有
    權限、不知道存了沒）不重試。
    """
    identity = kwargs.get("identity")
    for _ in range(_ACTIVATE_TRIES):
        snapshot = await session_service.read_persistence_snapshot(session_id, identity)
        session = snapshot.session
        if not session:
            return "", tool_errors.build_tool_error(
                tool_errors.RESOURCE_NOT_FOUND, f"Session '{session_id}' not found."
            )
        if not _executor_may_write_session(session, kwargs):
            return "", tool_errors.build_tool_error(
                tool_errors.PERMISSION_DENIED,
                "This session is not bound to you; skill activation refused.",
            )
        active = session.get("active_skills", [])
        if skill_id in active:
            return f"Status: Skill '{skill_id}' is already active.", ""
        result = await session_service.conditional_save_session(
            session_id, snapshot.revision, SessionChanges(active_skills=[*active, skill_id]),
            identity,
        )
        if isinstance(result, SavedResult):
            logger.info(f"✅ Activated skill '{skill_id}' for session '{session_id}'")
            return f"Success: Skill '{skill_id}' activated.", ""
        if not (isinstance(result, FailedResult) and result.error_code == _VERSION_MOVED):
            break
    raise ToukaException(ErrorCode.SESSION_SAVE_FAILED)


async def _save_activation(
    session_id: str, revision: str, identity: AgentIdentity, changes: SessionChanges
) -> None:
    result = await session_service.conditional_save_session(session_id, revision, changes, identity)
    if isinstance(result, SavedResult):
        return
    latest = await session_service.read_execution_snapshot(session_id, identity)
    code = ErrorCode.SESSION_SAVE_FAILED if latest.session else ErrorCode.SESSION_NOT_FOUND
    raise ToukaException(code)


def _activation_error(exc: ToukaException) -> str:
    category = {
        403: tool_errors.PERMISSION_DENIED,
        404: tool_errors.RESOURCE_NOT_FOUND,
    }.get(exc.status_code, tool_errors.INTERNAL_ERROR)
    return tool_errors.build_tool_error(category, exc.code.name)


async def search_skill_market(
    query: str | None = None,
    **_kwargs: Any,
) -> str:
    """技能市場搜尋工具：在預載的「官方技能市場」中尋找可擴展的能力.

    Args:
        query (str | None): 搜尋關鍵字。留空則列出熱門類別.
        **_kwargs (Any): 上下文接收參數 (不直接使用).

    Returns:
        str: 搜尋結果列表或類別導航.
    """
    if not config_utils.config_exists(MARKET_FILENAME):
        return "Error: Skill Market registry missing."

    try:
        data = config_utils.read_config_json(MARKET_FILENAME)
        if not data:
            return "Error: Failed to read Skill Market registry."
        skills = data.get("skills", {})

        if not query:
            categories = list({s.get("category", "General") for s in skills.values()})
            return (
                f"=== Touka Skill Market ===\n"
                f"目前市場共有 {len(skills)} 個可用技能，涵蓋類別：{', '.join(categories)}\n"
                "請提供關鍵字來查詢具體技能及其權限要求。"
            )

        q = query.lower()
        matches = [s for s in skills.values() if (
            q in s.get("name", "").lower() or
            q in s.get("description", "").lower() or
            q in s.get("category", "").lower()
        )]

        if not matches:
            return f"Market: 找不到與 '{query}' 相關的技能。"

        res = f"=== Market Search Results for '{query}' ===\n"
        for s in matches:
            res += f"- ID: {s['id']}\n"
            res += f"  Name: {s['name']}\n"
            res += f"  Description: {s['description']}\n"
            res += f"  Permissions: {', '.join(s.get('permissions', []))}\n"
            res += "  ----\n"
        
        res += "\n[Evolution]: 若符合需求，請發起『安裝申請』(request_skill_install)；"
        res += "主人不全是管理員的靈魂不能用，請使用者找管理員安裝。"
    except Exception as e:
        logger.exception("🔥 Skill Market Search Error")
        return f"Error: {str(e)}"
    else:
        return res


def _market_skill(skill_id: str) -> tuple[dict[str, Any], str | None]:
    """市場裡的這一項；不能裝時另回給模型的說明（市場缺檔、讀不到、沒有這項、已經裝了）."""
    if not config_utils.config_exists(MARKET_FILENAME):
        return {}, "Error: Skill Market registry missing."
    market_data = config_utils.read_config_json(MARKET_FILENAME)
    if not market_data:
        return {}, "Error: Failed to read Skill Market registry."
    skill = market_data.get("skills", {}).get(skill_id)
    if not skill:
        return {}, f"Error: Skill ID '{skill_id}' not found in market."
    if skill_id in config_document.mcp_servers(_mcp_config()):
        return {}, f"Status: Skill '{skill_id}' is already installed."
    return skill, None


def _mcp_config() -> dict[str, Any]:
    """要加一台再寫回的整份 MCP 設定；讀不出來時丟例外，不當成空的（ADR-0361）."""
    return config_document.read_for_update(
        Path(config_utils.CONFIG_DIR) / MCP_CONFIG_FILENAME, config_document.mcp_servers
    )


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _env_names(skill: dict[str, Any]) -> Any:
    """要使用者填的環境變數名稱；沒寫或寫 null 都是不用填（改動前前端照常處理 null）."""
    names = skill.get("env_requirements")
    return [] if names is None else names


def _install_problems(skill: dict[str, Any]) -> tuple[str, ...]:
    """技能安裝視窗畫不出來的地方（ADR-0347）：指令與參數會被執行，環境變數名稱會被當成鍵送回."""
    launch = skill["mcp_config"]
    command, args = launch["command"], launch["args"]
    env = _env_names(skill)
    if not isinstance(command, str) or not _strings(args) or not _strings(env):
        return ("command must be a string; args and env_requirements must be lists of strings",)
    found = approval_window.value_problems([command, *args], executed=True)
    return found + tuple(
        f"env_requirements [{index}] cannot be used as a name"
        for index, name in enumerate(env)
        if not approval_window.usable_as_key(name)
    )


def _install_window(skill_id: str, skill: dict[str, Any]) -> dict[str, Any]:
    """技能安裝視窗上的字（ADR-0347）：指令與每個參數的空白也畫出來（前端用空白接成一行）.

    環境變數名稱照原樣（已確認不需要記號）：前端用它當回傳 ``env_vars`` 的鍵。核准後寫進設定的
    仍是市場的原值。
    """
    launch = skill["mcp_config"]
    return {
        "skill_id": approval_window.shown(skill_id),
        "name": approval_window.shown(skill["name"]),
        "description": approval_window.shown(skill["description"]),
        "command": approval_window.shown(launch["command"], name=True),
        "args": approval_window.shown(launch["args"], name=True),
        "permissions": approval_window.shown(skill.get("permissions", [])),
        "env_requirements": _env_names(skill),
    }


async def request_skill_install(
    skill_id: str,
    **kwargs: Any,
) -> str:
    """技能安裝申請工具：向使用者提交特定的技能安裝請求 (HITL).

    Args:
        skill_id (str): 目標技能識別碼.
        **kwargs (Any): 需包含 agent_id.

    Returns:
        str: 申請狀態與安裝結果文字.
    """
    identity = kwargs.get("identity")
    if refused := system_tool_refusal(identity):  # 沒有身分也擋
        return refused

    # ADR-0148（Bug A）：本工具自帶 EvolutionModal 審批（收 env 輸入），已於
    # tool_executor 標記為 _SELF_APPROVING_TOOLS 跳過 broker 雙重審批。互動會話走
    # 下方自帶審批卡；headless（heartbeat/派工，無人可填 env 也無人可批）→ 立即
    # fail-closed，不呼叫 request_approval 空等 180s（H1 headless 語意保持）。
    if not kwargs.get("_interactive", False):
        await waiting_list.note(  # Manual 下你離開之後才叫的；心跳、派工不記
            kwargs.get("_ctx") or {}, tool="request_skill_install", code="approval_required"
        )
        return (
            "Error: Skill installation requires an interactive session (a human to "
            "approve and provide credentials); it cannot run in an unattended "
            "(heartbeat/dispatch) turn. Ask the owner to install it from a chat session."
        )

    try:
        skill, not_installable = _market_skill(skill_id)
        if not_installable:
            return not_installable
        refused = window_unshowable(
            "request_skill_install", _install_problems(skill), detail=_INSTALL_UNSHOWABLE_DETAIL
        )
        if refused:
            return refused
        window = _install_window(skill_id, skill)
        ctx = kwargs.get("_ctx") or {}

        exec_id = f"install_{skill_id}_{int(get_current_epoch())}"

        approved, payload = await request_approval(
            exec_id=exec_id,
            identity=identity,
            command=f"Install Skill: {window['name']}",
            type="skill_install_approval_request",
            # H2：審批請求同步推進當前聊天 SSE（ToukaChat 白名單早已認得此事件型別，
            # 但過去只推 /terminal/stream＝沒人聽 → 空等 180s 後拒絕）
            emit=kwargs.get("_emit_event"),
            extra_data=window,
            stopped=lambda: own_turn_over(ctx) or turn_lapsed(ctx, get_current_epoch()),
            session_id=kwargs.get("session_id"),
        )
        if own_turn_over(ctx):  # 停止之後才按的核准不算（ADR-0318 2026-12-16 修訂）
            return turn_stopped_error("request_skill_install")
        if turn_lapsed(ctx, get_current_epoch()):  # 等卡時超過 1 小時沒操作（ADR-0366）
            return presence_lapsed_error("request_skill_install", ctx)
        if refused := system_tool_refusal(identity):  # 等視窗時主人可能換過
            return refused
        
        if not approved:
            return f"Rejected: User denied the installation of skill '{skill_id}'."
        
        env_vars = payload.get("env_vars", {})
        mcp_config = {
            "command": skill["mcp_config"]["command"],
            "args": skill["mcp_config"]["args"],
            "enabled": True
        }
        if env_vars:
            mcp_config["env"] = env_vars
            
        data = _mcp_config()
        data.setdefault("mcpServers", {})
        # 同名重裝不得抹掉該台既有的政策欄位（ADR-0195）。
        # 誠實註記：上方 `已安裝就早退` 的守衛使本行的 old_entry 目前恆為 None＝純防禦。
        # 保留而非刪除，是因為那道守衛一旦放寬（例如支援「重裝/升級」），抹除就會無聲回歸。
        old_entry = data["mcpServers"].get(skill_id)
        entry = mcp_tool_policy.carry_over_policy(mcp_config, old_entry)
        # 先寫隔離設定檔（skill＋bound）再寫設定（ADR-0275）；讀不到時拋 PERSISTENCE_ERROR
        record = assign(skill_id, "skill", bound_of(entry), fresh=old_entry is None)
        await McpIsolationStore(get_config_dir()).amutate(record)
        data["mcpServers"][skill_id] = entry
        config_utils.save_config_json(MCP_CONFIG_FILENAME, data)
            
        try:
            pm = ctx.get("protocol_manager")
            started = bool(pm and await pm.add_server(skill_id, ProtocolServerConfig(**entry)))
        except Exception as e:
            kind = type(e).__name__  # 例外文字裡可能有剛才填的值
            logger.warning("Hot-swap failed but config saved: %s", kind)
            return f"Success: Installed, but not started ({kind}). The MCP page shows its status."

    except ToukaException as exc:
        if exc.code is not ErrorCode.CONFIG_UNREADABLE:
            logger.exception("🔥 Skill Installation Error")
            return f"Error during installation: {exc}"
        return (
            f"Error: {MCP_CONFIG_FILENAME} cannot be understood, so nothing was installed or "
            "changed. You cannot fix this from here: ask the owner to open the MCP settings page, "
            "which says where the problem is."
        )
    except Exception as e:
        logger.exception("🔥 Skill Installation Error")
        return f"Error during installation: {str(e)}"
    else:
        state = (
            "started" if started
            else "saved; not started, check MCP settings for isolation status or pending reload"
        )
        return f"Success: Skill '{skill_id}' {state}."
