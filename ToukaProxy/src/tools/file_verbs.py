"""統一檔案動詞工具（Tier 3，提案 §6/§7）.

檔案家族統一為 9 顆裸動詞：read / list / find / grep / write / edit / insert /
undo / delete——**參數形狀由動詞決定、權限由 scope 決定**；每次調用自包含、
嚴禁狀態機式範圍切換。裸動詞在模型的 RL 訓練分布內（pi coding agent 的啟示），
取代 action-enum god-tools（project_tools / vault_tools / text_editor /
update_my_soul 檔案類動作）。

scope 語義：
  - ``project``：當前專案（project_id 由系統依會話自動注入）→ 委派 project_tools 引擎
    （路徑沙盒＋專案審計事件不變）。
  - ``personal`` / ``legacy`` / ``soul``：個人檔案庫 → 委派 vault_tools 橋（身分錨定＋
    soul 唯讀硬化不變）。
  - **soul 讀統一、寫獨立**：read-family 開放 scope=soul；write-family 的 scope enum
    根本沒有 soul（非法狀態不可表示），寫入請走專屬 ``edit_soul``。

零邏輯重複：本模組是既有引擎的薄轉接層（提案 §9 雙軌——舊工具保留為可執行 shim、
不再廣告；新動詞不複製任何沙盒／審計邏輯）。改檔的讀、比對、寫、記帳都在引擎裡一次做完
（ADR-0363）；這裡只給它這段對話的帳本，再把結果換成結構化的樣子。
"""

from __future__ import annotations

import logging
from copy import deepcopy
from types import MappingProxyType
from typing import Any

from memory_server.tools.file_journal import FileJournal, JournalStore
from memory_server.tools.file_op_args import FileOpError
from src.services import tool_errors
from src.services.document_text import ReadSink
from src.services.isolation.policy import project_refusal
from src.services.project_place import PROJECT_ON_COMPUTER
from src.tools.project_tools import FIND_OPTIONS, GREP_OPTIONS, given, project_tools
from src.tools.vault_tools import incognito_scope_error, subagent_scope_error, vault_tools
from src.utils.auth_mode import INCOGNITO_HIDDEN_VAULTS, incognito_hides_vault
from src.utils.presence import SUBAGENT_UNWRITABLE_VAULTS, subagent_cannot_write
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS

logger = logging.getLogger(__name__)

READ_SCOPES = ("project", "personal", "legacy", "soul")
WRITE_SCOPES = ("project", "personal", "legacy")

# 委派時一律剝除、避免與轉接參數撞名（模型若多給這些鍵不會炸 TypeError）。
_RESERVED_KEYS = frozenset({
    "scope", "action", "vault", "path", "content", "old_str", "new_str",
    "query", "pattern", "max_depth", "offset", "limit", "mode",
    "view_range", "line", "text", "depth",
    "replace_all", "create_only", "regex", "case_sensitive", "glob", "context", "journal", "images",
})

# 專案的資料夾在使用者電腦上時，寫進個人空間的結果多帶這一句（ADR-0378）
KEPT_IN_TOUKA = "This file is in Touka, not on the user's computer. Tell the user where it is."

# 全部對話的帳本（看過哪一版、最近一次改動怎麼復原）：行程內、重啟即清、不落任何 .bak 檔。
_JOURNALS = JournalStore()


def reset_undo_for_test() -> None:
    """測試隔離：清空帳本。"""
    _JOURNALS.clear()


def _journal(kwargs: dict[str, Any]) -> FileJournal:
    """這段對話、這個代理人的帳本；子代理沒有對話編號，用它自己的臨時身分分開。"""
    identity = kwargs.get("identity")
    agent = kwargs.get("agent_id") or getattr(identity, "agent_id", "") or ""
    return FileJournal(_JOURNALS, (kwargs.get("session_id") or "", str(agent)))


def _clean(kwargs: dict[str, Any]) -> dict[str, Any]:
    """剝除保留鍵，留下注入脈絡（identity/project_id/agent_id/...）供引擎使用。"""
    return {k: v for k, v in kwargs.items() if k not in _RESERVED_KEYS}


async def _dispatch(
    scope: str, action: str, params: dict[str, Any], kwargs: dict[str, Any]
) -> Any:
    """Scope → 引擎路由：project → project_tools；其餘 → vault_tools（身分錨定）。

    引擎帶類別的錯誤換成結構化錯誤（禁令 59），其他原樣傳遞。
    """
    if scope == "project":
        result = await project_tools(action=action, **params, **kwargs)
    else:
        result = await vault_tools(vault=scope, action=action, **params, **kwargs)
    if isinstance(result, FileOpError):
        message = result.removeprefix("Error: ")
        return tool_errors.build_tool_error(result.kind, message, suggestion=result.hint)
    return result


def _scope_error(
    scope: str, verb: str, *, write: bool, context: dict[str, Any] | None = None
) -> str | None:
    """Scope 驗證：非法值→validation_error；不准碰的範圍→permission_denied。

    不准的：寫入碰 soul、無痕碰 legacy、子代理寫 personal／legacy（第 147 項）。
    ``context`` 是執行器注入的 kwargs（看裡面的 ``_ctx`` 判斷無痕；子代理另看 ``identity``）。
    """
    context = context or {}
    if incognito_hides_vault(scope, context.get("_ctx")):
        return incognito_scope_error(scope)
    if write and subagent_cannot_write(
        scope, ctx=context.get("_ctx"), identity=context.get("identity")
    ):
        return subagent_scope_error(scope)
    if write and scope == "soul":
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            f"scope 'soul' is read-only for the unified file verbs; "
            f"'{verb}' cannot modify it.",
            suggestion=(
                "Use edit_soul for soul/config writes; "
                "read(scope=soul) / list(scope=soul) to view."
            ),
            denied_scope="soul",
        )
    allowed = WRITE_SCOPES if write else READ_SCOPES
    if scope not in allowed:
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"Unknown scope '{scope}' for '{verb}'.",
            suggestion=f"Use one of: {', '.join(allowed)}.",
            param="scope",
        )
    return None


def _applied_hunk(content: str, line_1based: int, radius: int = 3) -> str:
    """回傳變更行周邊的帶行號預覽（P2a-2：讓模型免重讀即可驗證變更）。

    以 ``>`` 標記變更行；行號夾在 [1, 行數]；空內容回空字串。
    """
    lines = content.splitlines()
    total = len(lines)
    if total == 0:
        return ""
    center = max(1, min(int(line_1based), total))
    lo = max(1, center - radius)
    hi = min(total, center + radius)
    width = len(str(hi))
    return "\n".join(
        f"{'>' if i == center else ' '}{i:>{width}}| {lines[i - 1]}"
        for i in range(lo, hi + 1)
    )


# --------------------------------------------------------------------------- #
# 讀取家族（scope 含 soul）
# --------------------------------------------------------------------------- #


async def verb_read(
    scope: str,
    path: str,
    view_range: list[int] | None = None,
    pages: str | None = None,
    **kwargs: Any,
) -> Any:
    """讀取檔案內容；view_range=[start,end]（1-based 含端）映射引擎 offset/limit。

    圖交給模型看；PDF 抽成文字、notebook 一格一格列（ADR-0363），``pages`` 選哪幾頁或哪幾格。
    """
    err = _scope_error(scope, "read", write=False, context=kwargs)
    if err:
        return err
    lines = view_range if isinstance(view_range, (list, tuple)) and len(view_range) == 2 else None
    sink = ReadSink(kwargs.get("_tool_images"), pages, raw=lines is not None)
    params: dict[str, Any] = {"path": path, "journal": _journal(kwargs), "images": sink}
    if lines:
        start, end = int(lines[0]), int(lines[1])
        params["offset"] = max(0, start - 1)
        params["limit"] = max(0, end - start + 1)
    return await sink.finish(await _dispatch(scope, "read", params, _clean(kwargs)))


async def verb_list(
    scope: str,
    path: str | None = None,
    depth: int | None = None,
    **kwargs: Any,
) -> Any:
    """以樹狀列出目錄內容；depth 映射引擎 max_depth（預設 2）。"""
    err = _scope_error(scope, "list", write=False, context=kwargs)
    if err:
        return err
    params: dict[str, Any] = {}
    if path is not None:
        params["path"] = path
    if depth is not None:
        params["max_depth"] = int(depth)
    return await _dispatch(scope, "list", params, _clean(kwargs))


async def verb_find(scope: str, pattern: str, **kwargs: Any) -> Any:
    """按檔名模式搜尋檔案。"""
    err = _scope_error(scope, "find", write=False, context=kwargs)
    if err:
        return err
    params = {"pattern": pattern, **given(kwargs, FIND_OPTIONS)}
    return await _dispatch(scope, "find", params, _clean(kwargs))


async def verb_grep(scope: str, query: str, **kwargs: Any) -> Any:
    """在檔案內容中搜尋文字或規則式。"""
    err = _scope_error(scope, "grep", write=False, context=kwargs)
    if err:
        return err
    params = {"query": query, **given(kwargs, GREP_OPTIONS)}
    return await _dispatch(scope, "grep", params, _clean(kwargs))


# --------------------------------------------------------------------------- #
# 寫入家族（scope 無 soul——寫靈魂請走 edit_soul）
# --------------------------------------------------------------------------- #


async def verb_write(
    scope: str,
    path: str,
    content: str,
    mode: str = "overwrite",
    **kwargs: Any,
) -> Any:
    """寫入檔案：overwrite 覆寫／append 追加／create_only 僅新建（已存在即拒）。"""
    err = _scope_error(scope, "write", write=True, context=kwargs)
    if err:
        return err
    if mode not in ("overwrite", "append", "create_only"):
        return tool_errors.build_tool_error(
            tool_errors.VALIDATION_ERROR,
            f"Unknown write mode '{mode}'.",
            suggestion="Use one of: overwrite, append, create_only.",
            param="mode",
        )
    params: dict[str, Any] = {"path": path, "content": content, "journal": _journal(kwargs)}
    if mode == "create_only":
        params["create_only"] = True
    action = "append" if mode == "append" else "write"
    result = await _dispatch(scope, action, params, _clean(kwargs))
    if not str(result).startswith("Success"):
        return result
    return " ".join([str(result), *(await _where_kept(scope, kwargs)).values()])


async def _where_kept(scope: str, kwargs: dict[str, Any]) -> dict[str, str]:
    """寫成功的結果要不要多說檔案在 Touka 裡."""
    if scope == "project":
        return {}
    place = await project_refusal(kwargs.get("_ctx") or {}, kwargs.get("session_id"))
    return {"note": KEPT_IN_TOUKA} if place == PROJECT_ON_COMPUTER else {}


def _preview(journal: FileJournal) -> str | None:
    """改動那幾行的樣子；引擎沒有記下改動時沒有預覽。"""
    if journal.change is None:
        return None
    return _applied_hunk(journal.change.after.removeprefix("\ufeff"), journal.change.line)


async def verb_edit(
    scope: str,
    path: str,
    old_str: str,
    new_str: str,
    replace_all: Any = False,
    **kwargs: Any,
) -> Any:
    """精確字串替換（old_str 需唯一匹配，或 replace_all）；成功後可用 undo 回復最近一次。"""
    err = _scope_error(scope, "edit", write=True, context=kwargs)
    if err:
        return err
    journal = _journal(kwargs)
    params = {
        "path": path, "old_str": old_str, "new_str": new_str,
        "replace_all": replace_all, "journal": journal,
    }
    result = await _dispatch(scope, "str_replace", params, _clean(kwargs))
    if not str(result).startswith("Success"):
        return result  # 失敗（含結構化錯誤）原樣傳遞
    # P2a-2：成功→結構化成功＋變更後片段（省重讀；含 ❌/Error: 內容也不被誤判）。
    places = journal.change.places if journal.change else 1
    where = f" ({places} places)" if places > 1 else ""
    kept = await _where_kept(scope, kwargs)
    return tool_errors.build_tool_success(
        f"Edited {path}{where}", preview=_preview(journal), **kept
    )


async def verb_insert(
    scope: str, path: str, line: int, text: str, **kwargs: Any
) -> Any:
    """在指定行插入文字（line=插入後文字所在的 1-based 行號；超界則附加於檔尾）。"""
    err = _scope_error(scope, "insert", write=True, context=kwargs)
    if err:
        return err
    journal = _journal(kwargs)
    params = {"path": path, "line": line, "text": text, "journal": journal}
    result = await _dispatch(scope, "insert", params, _clean(kwargs))
    if not str(result).startswith("Success"):
        return result
    # P2a-2：結構化成功＋含插入行的變更後片段。
    message = str(result).removeprefix("Success: ")
    kept = await _where_kept(scope, kwargs)
    return tool_errors.build_tool_success(message, preview=_preview(journal), **kept)


async def verb_undo(scope: str, path: str, **kwargs: Any) -> Any:
    """回復這段對話對同一個檔最近一次 edit/insert（行程內、深度 1、重啟即清）。"""
    err = _scope_error(scope, "undo", write=True, context=kwargs)
    if err:
        return err
    params = {"path": path, "journal": _journal(kwargs)}
    return await _dispatch(scope, "undo", params, _clean(kwargs))


async def verb_delete(scope: str, path: str, **kwargs: Any) -> Any:
    """刪除檔案。"""
    err = _scope_error(scope, "delete", write=True, context=kwargs)
    if err:
        return err
    params = {"path": path, "journal": _journal(kwargs)}
    return await _dispatch(scope, "delete", params, _clean(kwargs))


# --------------------------------------------------------------------------- #
# Schemas（固定形狀、top-level required——不需要 oneOf）
# --------------------------------------------------------------------------- #

_SCOPE_LABELS = {
    "project": "project=當前專案（需已選專案，project_id 與身分由系統自動注入）",
    "personal": "personal=個人空間",
    "legacy": "legacy=遺產紀錄",
    "soul": "soul=靈魂設定（唯讀鏡像）",
}


def _scope_description(scopes: list[str], *, write: bool) -> str:
    text = "操作範圍：" + "；".join(_SCOPE_LABELS[scope] for scope in scopes)
    return text + "。（soul 不可由檔案動詞寫入——請用 edit_soul）" if write else text


def _verb_schema(
    name: str,
    description: str,
    extra_props: dict[str, Any],
    required: list[str],
    *,
    write: bool,
) -> dict[str, Any]:
    scopes = list(WRITE_SCOPES if write else READ_SCOPES)
    scope_prop = {
        "type": "string",
        "enum": scopes,
        "description": _scope_description(scopes, write=write),
    }
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {"scope": scope_prop, **extra_props},
                "required": required,
            },
        },
    }


_PAGE_PROPS = {
    "limit": {"type": "integer", "description": "最多幾筆（1～200，預設 50）"},
    "offset": {"type": "integer", "description": "略過前幾筆，接著看下一頁用"},
}

FILE_VERB_SCHEMAS: list[dict[str, Any]] = [
    _verb_schema(
        "read",
        "讀取檔案內容；PNG、JPEG、WebP 圖片會直接給你看，PDF 給文字，"
        "Jupyter notebook 一格一格列（要改它時給 view_range 讀原文）。"
        f"文字檔一次最多給你 {MAX_TOOL_RESULT_CHARS:,} 字，再長會略去中間，用 view_range 分段讀；"
        "PDF、notebook 用 pages 接著看。"
        "網路資訊請用 research；語意記憶請用 memory_tools。",
        {
            "path": {"type": "string", "description": "相對於該範圍根目錄的路徑"},
            "view_range": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "選填 [start,end]（1-based 含端）只讀某行段；PDF 用 pages",
            },
            "pages": {
                "type": "string",
                "description": "選填，只用在 PDF（第幾頁，一次最多 20 頁）與 notebook（第幾格），"
                "例如 3 或 5-12",
            },
        },
        ["scope", "path"],
        write=False,
    ),
    _verb_schema(
        "list",
        "以樹狀列出目錄內容；不列 .git、node_modules、__pycache__ 這類。",
        {
            "path": {"type": "string", "description": "起點目錄（省略＝根目錄）"},
            "depth": {"type": "integer", "description": "樹深度（預設 2）"},
        },
        ["scope"],
        write=False,
    ),
    _verb_schema(
        "find",
        "按檔名模式搜尋檔案，列出路徑與大小。不找 .git、node_modules、__pycache__ 裡面。",
        {
            "pattern": {"type": "string", "description": "檔名匹配模式（如 *.py、src/**/*.ts）"},
            "path": {"type": "string", "description": "只找這個資料夾（省略＝整個範圍）"},
            **_PAGE_PROPS,
        },
        ["scope", "pattern"],
        write=False,
    ),
    _verb_schema(
        "grep",
        "在檔案內容中搜尋，逐行比對。略過 .git、node_modules 與建置產物。",
        {
            "query": {
                "type": "string",
                "description": "要找的文字；regex=true 時是正規表示式",
            },
            "regex": {"type": "boolean", "description": "query 是正規表示式（預設 false）"},
            "case_sensitive": {"type": "boolean", "description": "分大小寫（預設 false）"},
            "path": {
                "type": "string",
                "description": "只找這個資料夾或檔案（省略＝整個範圍）",
            },
            "glob": {"type": "string", "description": "只找檔名符合的（如 *.py、src/**/*.ts）"},
            "context": {"type": "integer", "description": "前後各多列幾行（0～5，預設 0）"},
            **_PAGE_PROPS,
        },
        ["scope", "query"],
        write=False,
    ),
    _verb_schema(
        "write",
        "寫入檔案。mode：overwrite=覆寫、append=追加、create_only=僅新建（已存在即拒絕）。"
        "你讀過之後被別人改過的檔案不能覆寫，要先重讀。",
        {
            "path": {"type": "string", "description": "相對於該範圍根目錄的路徑"},
            "content": {"type": "string", "description": "要寫入的完整內容"},
            "mode": {
                "type": "string",
                "enum": ["overwrite", "append", "create_only"],
                "default": "overwrite",
                "description": "寫入模式（預設 overwrite）",
            },
        },
        ["scope", "path", "content"],
        write=True,
    ),
    _verb_schema(
        "edit",
        "精確字串替換：old_str 必須在檔中精確且唯一匹配；要每一處都換就設 replace_all。"
        "可用 undo 回復最近一次。",
        {
            "path": {"type": "string", "description": "相對於該範圍根目錄的路徑"},
            "old_str": {"type": "string", "description": "要替換的舊字串（精確且唯一）"},
            "new_str": {"type": "string", "description": "替換後的新字串"},
            "replace_all": {"type": "boolean", "description": "每一處都替換（預設 false）"},
        },
        ["scope", "path", "old_str", "new_str"],
        write=True,
    ),
    _verb_schema(
        "insert",
        "在指定行插入文字（line=插入後所在的 1-based 行號；超界則附加檔尾）。可用 undo 回復。",
        {
            "path": {"type": "string", "description": "相對於該範圍根目錄的路徑"},
            "line": {"type": "integer", "description": "插入行號（1-based）"},
            "text": {"type": "string", "description": "要插入的文字"},
        },
        ["scope", "path", "line", "text"],
        write=True,
    ),
    _verb_schema(
        "undo",
        "回復這段對話對同一個檔最近一次 edit/insert（只能回一步；之後檔案又變過就不能回復）。",
        {"path": {"type": "string", "description": "要回復的檔案路徑"}},
        ["scope", "path"],
        write=True,
    ),
    _verb_schema(
        "delete",
        "刪除檔案。",
        {"path": {"type": "string", "description": "要刪除的檔案路徑"}},
        ["scope", "path"],
        write=True,
    ),
]



def _hide_scopes(schema: dict[str, Any], hidden: frozenset[str]) -> dict[str, Any]:
    """複製一份、拿掉指定範圍（enum 與說明都拿掉）；共用的 schema 物件不動。"""
    projected = deepcopy(schema)
    scope = projected["function"]["parameters"]["properties"]["scope"]
    write = tuple(scope["enum"]) == WRITE_SCOPES
    scope["enum"] = [item for item in scope["enum"] if item not in hidden]
    scope["description"] = _scope_description(scope["enum"], write=write)
    return projected


def _projected(*, incognito: bool, subagent: bool) -> MappingProxyType[str, dict[str, Any]]:
    """這種情況要換版的檔案動詞（從原始 schema 一次投影，拿掉的範圍先合起來）。"""
    projected: dict[str, dict[str, Any]] = {}
    for schema in FILE_VERB_SCHEMAS:
        enum = schema["function"]["parameters"]["properties"]["scope"]["enum"]
        hidden = (INCOGNITO_HIDDEN_VAULTS if incognito else frozenset()) | (
            SUBAGENT_UNWRITABLE_VAULTS if subagent and tuple(enum) == WRITE_SCOPES else frozenset()
        )
        if hidden & set(enum):
            projected[schema["function"]["name"]] = _hide_scopes(schema, hidden)
    return MappingProxyType(projected)


# 無痕：沒有 legacy（hist-bak b，禁令 20）；子代理：寫入動詞只剩 project（第 147 項）。
# 載入時算好四種，ToolLayer 每次只查表，共用的 schema 物件不動。
_FILE_VERB_VARIANTS = MappingProxyType(
    {
        (incognito, subagent): _projected(incognito=incognito, subagent=subagent)
        for incognito in (False, True)
        for subagent in (False, True)
    }
)


def file_verb_schema(
    name: str, schema: dict[str, Any], *, incognito: object, subagent: object
) -> dict[str, Any]:
    """這一輪列給模型的版本：檔案動詞依無痕、子代理拿掉範圍；其他工具原樣回傳。

    旗標照真值算，傳的不是 bool 也不會查不到表、讓整個工具清單壞掉。子代理旗標請傳
    ``presence.is_subagent_run`` 的結果（執行時那一關用它，只認 ``True``），兩邊才一致。
    """
    return _FILE_VERB_VARIANTS[(bool(incognito), bool(subagent))].get(name, schema)

# 註冊：builtin/__init__.py 以「字面鍵」逐一掛進 tool_registry——Guard #32
# （permissions↔registry 防漂移）以 AST 靜態抽取 dict 字面鍵，勿改用 **spread。
