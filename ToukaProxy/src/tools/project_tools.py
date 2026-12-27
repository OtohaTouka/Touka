"""專案工具 (Project Tools) 模組.

負責管理與操作專案源代碼 (Codebase)。
本模組透過 ResourceManager 獲取路徑沙盒，並將底層物理操作下沉至 ToukaMemory 的核心檔案操作引擎.
所有寫入動作皆會自動記錄審計事件 (Project Events).
"""

import logging
from typing import Any

from src.services.isolation.policy import project_error
from src.services.project_place import REQUESTED_PROJECT
from src.services.project_root_gate import check_project_root, root_refusal
from src.utils.async_db import add_project_event

logger = logging.getLogger(__name__)

# --- [依賴管理：SSOT Core Ops] ---
try:
    from memory_server.tools.core_file_ops import (
        core_delete,
        core_find,
        core_grep,
        core_insert,
        core_list,
        core_read,
        core_str_replace,
        core_undo,
        core_write,
    )
except ImportError:
    # 避免單行賦值過長
    core_delete = core_find = core_grep = core_insert = None
    core_list = core_read = core_str_replace = core_undo = core_write = None

# 改動類動作 → 專案審計事件的（種類, 說明的開頭）；不在這裡的動作只讀
_CHANGE_EVENTS = {
    "write": ("write", "Wrote to"),
    "append": ("append", "Appended to"),
    "str_replace": ("replace", "Replaced content in"),
    "insert": ("write", "Wrote to"),
    "undo": ("write", "Wrote to"),
    "delete": ("delete", "Deleted"),
}
FIND_OPTIONS = ("path", "limit", "offset")
GREP_OPTIONS = ("regex", "case_sensitive", "glob", "context", *FIND_OPTIONS)


def given(kwargs: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    """有給的選填參數（範圍與型別由引擎檢查）；沒給的用引擎的預設."""
    return {name: kwargs[name] for name in names if kwargs.get(name) is not None}


async def _run_change(
    action: str, path: str | None, root: str, agent: bool, kwargs: dict[str, Any]
) -> str:
    """改動類動作（``_CHANGE_EVENTS`` 的鍵）."""
    common = {"root_is_real": agent, "journal": kwargs.get("journal")}
    if action in {"write", "append"}:
        mode = "a" if action == "append" else "w"
        common |= given(kwargs, ("create_only",))
        return await core_write(path, root, content=kwargs.get("content"), mode=mode, **common)
    if action == "str_replace":
        common |= given(kwargs, ("replace_all",))
        old_str, new_str = kwargs.get("old_str"), kwargs.get("new_str")
        return await core_str_replace(path, root, old_str=old_str, new_str=new_str, **common)
    if action == "insert":
        line, text = kwargs.get("line"), kwargs.get("text")
        return await core_insert(path, root, line=line, text=text, **common)
    if action == "undo":
        return await core_undo(path, root, **common)
    return await core_delete(path, root, **common)


async def project_tools(action: str, path: str | None = None, **kwargs: Any) -> Any:
    """專案源碼管理工具入口.

    受專案路徑沙盒保護，僅能在指定的 project_id 根目錄下執行檔案操作.

    Args:
        action (str): 執行動作 (read, write, append, str_replace, insert, undo, list, find, grep,
            delete).
        path (str | None): 相對於專案根目錄的路徑.
        **kwargs (Any): 動作所需參數 (如 content, old_str, new_str, query, pattern 等).
                       必須包含 'project_id' 以定位沙盒.

    Returns:
        Any: 操作結果文字、檔案內容或錯誤訊息.
    """
    if core_read is None:
        return "Error: Memory core engine is not properly integrated."

    project_id = kwargs.get("project_id")
    identity = kwargs.get("identity")

    # 這一輪請求的專案和綁的不同時兩個都要問：請求的在電腦上，也不能動 Touka 裡那個（ADR-0378）。
    # 同一個就由下面的閘門問：多查一次，同一則回覆裡先讀再刪的順序就更容易顛倒（ADR-0363）
    ctx = kwargs.get("_ctx") or {}
    asked = ctx.get(REQUESTED_PROJECT)
    if not project_id or (asked and asked != project_id):
        found = None if project_id else (None, None)
        refused = await project_error(ctx, kwargs.get("session_id"), found=found)
        if refused or not project_id:
            return refused or "Error: No project selected."

    # 獲取專案路徑沙盒 (SSOT - Resource Sovereignty)：共用專案根閘門（連結、受保護的位置）。
    # A-fix: 傳入呼叫者身分，使 _resolve_project_path 對非 admin/Debugger 套用工作區
    # 包含性檢查 (越界專案根目錄即拒絕)。
    verdict = await check_project_root(project_id, identity)
    if verdict.reason or verdict.root is None:
        refusal = await root_refusal(project_id, verdict)
        if refusal is not None:
            return refusal.as_tool_error()
        unread = await project_error(ctx, kwargs.get("session_id"), found=(project_id, None))
        return unread or f"Error: Project root for '{project_id}' not found."
    root_bound, agent = verdict.root, verdict.agent
    # 代理人的根上面查過就是真實路徑：core ops 再解析時變成別的地方，就是查過之後才換成連結，
    # 拒絕（root_is_real，ADR-0292 決定 12）
    try:
        # --- [分發邏輯：Core Ops Mapping] ---
        if action in _CHANGE_EVENTS:
            res = await _run_change(action, path, root_bound, agent, kwargs)
            if res.startswith("Success") and identity:
                kind, done = _CHANGE_EVENTS[action]
                await add_project_event(project_id, identity, kind, f"{done} {path}")
            return res
        if action == "read":
            return await core_read(path, root_bound, root_is_real=agent, **kwargs)
        if action == "list":
            return await core_list(
                path or ".", root_bound, max_depth=kwargs.get("max_depth", 2), root_is_real=agent
            )
        if action == "find":
            options = given({**kwargs, "path": path}, FIND_OPTIONS)
            pattern = kwargs.get("pattern", "*")
            return await core_find(pattern, root_bound, root_is_real=agent, **options)
        if action == "grep":
            options = given({**kwargs, "path": path}, GREP_OPTIONS)
            query = kwargs.get("query", "")
            return await core_grep(query, root_bound, root_is_real=agent, **options)
    except Exception as e:
        logger.exception("🔥 Error in project_tools execution")
        return f"Error: executing {action}: {str(e)}"
    return f"Error: Unknown action '{action}' for project_tools."


# --- Schema Definition ---

# 檔案動詞家族的條件必填（oneOf、action 判別式）——project_tools 與 vault_tools 動詞
# 同義同名（Tier 2 詞彙對齊），共用同一張表（SSOT）。Gemini 出場端會剝除 oneOf
# （其 OpenAPI 子集不支援）；Claude 出場只剝根層組合子（tool_schema）；OpenAI 相容原樣收到。
FILE_ACTION_CONDITIONALS = [
    {"properties": {"action": {"const": "read"}}, "required": ["path"]},
    {"properties": {"action": {"const": "write"}}, "required": ["path", "content"]},
    {"properties": {"action": {"const": "append"}}, "required": ["path", "content"]},
    {
        "properties": {"action": {"const": "str_replace"}},
        "required": ["path", "old_str", "new_str"],
    },
    {"properties": {"action": {"const": "list"}}, "required": []},
    {"properties": {"action": {"const": "find"}}, "required": ["pattern"]},
    {"properties": {"action": {"const": "grep"}}, "required": ["query"]},
    {"properties": {"action": {"const": "delete"}}, "required": ["path"]},
]

FILE_ACTION_PARAM_HINT = (
    "動作。必要參數：read/delete 需 path；write/append 需 path+content；"
    "str_replace 需 path+old_str+new_str；grep 需 query；find 需 pattern；"
    "list 免必填（path 可選）"
)

PROJECT_TOOLS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "project_tools",
        "description": (
            "專案工具：讀取、搜尋與精密修改「當前專案」的源代碼，操作受專案路徑"
            "沙盒保護。何時使用：處理使用者選定專案內的檔案。何時不要用：個人筆記"
            "或非專案檔案請用 vault_tools；網路資訊請用 research。project_id 與身分"
            "由系統依當前會話自動注入，你不需要（也無法）提供。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": FILE_ACTION_PARAM_HINT,
                    "enum": [
                        "read",
                        "write",
                        "append",
                        "str_replace",
                        "list",
                        "find",
                        "grep",
                        "delete",
                    ],
                },
                "path": {"type": "string", "description": "相對於專案根目錄的路徑"},
                "content": {"type": "string", "description": "write 或 append 的內容"},
                "old_str": {
                    "type": "string",
                    "description": "str_replace 的舊字串（需精確且唯一匹配）",
                },
                "new_str": {"type": "string", "description": "str_replace 的新字串"},
                "query": {"type": "string", "description": "grep 的搜尋關鍵字"},
                "pattern": {"type": "string", "description": "find 的檔名匹配模式"},
                "max_depth": {"type": "integer", "default": 2, "description": "list 的深度"},
            },
            "required": ["action"],
            "oneOf": FILE_ACTION_CONDITIONALS,
        },
    },
}
