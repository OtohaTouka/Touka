"""記憶系統工具 Schema 定義 (SSOT).

本模組落實 MEMORY_SSOT_MANDATE.md，定義記憶與檔案庫工具的對外介面合約。
"""

from memory_server.tools.contracts import MEMORY_ACTION_CONTRACTS, action_parameters

VAULT_TOOLS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "vault_tools",
        "description": (
            "萬能檔案庫：提供個人私有硬碟 (personal)、歷史遺產 (legacy) "
            "與靈魂配置 (soul) 的操作。legacy shim 不向模型揭露；"
            "整合橋接中的 soul 僅唯讀，寫入請用 edit_soul。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "vault": {
                    "type": "string",
                    "enum": ["personal", "legacy", "soul"],
                    "description": "要存取的檔案庫類型",
                },
                "action": {
                    "type": "string",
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
                    "description": "執行動作",
                },
                "path": {"type": "string", "description": "目標相對路徑 (例如 config.json)"},
                "content": {"type": "string", "description": "write/append: 欲寫入或附加的內容"},
                "old_str": {"type": "string", "description": "str_replace: 舊字串（需唯一）"},
                "new_str": {"type": "string", "description": "str_replace: 替換後的新字串"},
                "query": {"type": "string", "description": "grep: 搜尋關鍵字"},
                "pattern": {"type": "string", "description": "find: 檔名匹配模式"},
                "max_depth": {"type": "integer", "default": 2, "description": "目錄遞迴深度"},
                "offset": {"type": "integer", "default": 0, "description": "read: 起始行數"},
                "limit": {"type": "integer", "default": 500, "description": "read: 讀取上限"},
            },
            "required": ["vault", "action"],
        },
    },
}

# 列給靈魂的動作；沒列的 manage_dups、diagnostics、reindex 照樣收得下
_TOLD = {
    name: MEMORY_ACTION_CONTRACTS[name]
    for name in ("save", "query", "update", "forget", "random", "conversations")
}
MEMORY_TOOLS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "memory_tools",
        "description": (
            "你的筆記。順口提到、以後用得上的也用 save 記；要改或補充用 update，原來的字都留著；"
            "query 找，改過的整條一起回來。以前對話的原文、附件，和你用過的工具與結果，用"
            " conversations 查和讀（有些對話不在裡面，找不到不代表沒說過）。"
        ),
        "parameters": action_parameters(_TOLD),
    },
}

MEMORY_TOOLS_SCHEMA_LIST = [MEMORY_TOOLS_SCHEMA]
# 「放在眼前」的開關開著時換成這一份：多了標題、會不會過去、tidy
MEMORY_TOOLS_SCHEMA_IN_VIEW = {
    "type": "function",
    "function": {
        **MEMORY_TOOLS_SCHEMA["function"],
        "parameters": action_parameters(_TOLD, in_view=True),
    },
}
