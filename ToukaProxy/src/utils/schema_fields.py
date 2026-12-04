"""工具參數 schema 宣告了哪些欄位（純函式，approval-args）.

供應商轉換（``adapters/tool_schema``）與審批卡共用「根層 oneOf／anyOf／allOf 各分支的
properties」這一段：有些 MCP 只把欄位寫在分支裡。永不拋例外。
"""

from __future__ import annotations

from typing import Any, Final

# 根層的組合子：Anthropic 的 input_schema 不收、欄位可能只寫在這些分支裡
ROOT_COMBINATORS: Final = ("oneOf", "anyOf", "allOf")


def branch_property_variants(schema: dict[str, Any]) -> dict[str, list[Any]]:
    """根層各分支 properties 的欄位定義：依出現順序收集，同名相同的只留一份。"""
    variants: dict[str, list[Any]] = {}
    for key in ROOT_COMBINATORS:
        branches = schema.get(key)
        for branch in branches if isinstance(branches, list) else []:
            props = branch.get("properties") if isinstance(branch, dict) else None
            for name, prop in (props if isinstance(props, dict) else {}).items():
                seen = variants.setdefault(name, [])
                if prop not in seen:
                    seen.append(prop)
    return variants


def declared_fields(parameters: object) -> tuple[str, ...]:
    """參數 schema 宣告的欄位名稱：根層 properties 照順序在前，只出現在分支的補在後面。

    不是 dict、或根層與分支都沒有 properties → 空 tuple（呼叫端當成「拿不到清單」）。
    """
    if not isinstance(parameters, dict):
        return ()
    root = parameters.get("properties")
    names = [name for name in root if isinstance(name, str)] if isinstance(root, dict) else []
    for name in branch_property_variants(parameters):
        if isinstance(name, str) and name not in names:
            names.append(name)
    return tuple(names)
