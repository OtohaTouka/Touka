"""存檔只送有變的：把網頁送來的差異接到存檔的對話樹上（ADR-0387）；純函式（禁令 18）.

沒提到的一則都不動，所以別處寫進來的、網頁沒看過的欄位都留著。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from src.models.history import MessageNode
from src.models.session_persistence import SessionContentError

if TYPE_CHECKING:
    from src.models.session_persistence import MessagePatch


def _loose(nodes: dict[str, dict[str, Any]]) -> set[tuple[str, str]]:
    """（哪一則, 它指到、但不在的那一則）."""
    return {
        (key, target)
        for key, node in nodes.items()
        for target in (node.get("parentId"), *(node.get("childrenIds") or ()))
        if target and target not in nodes
    }


def apply_patch(tree: dict[str, Any], patch: MessagePatch) -> dict[str, Any]:
    """回新的樹，不改傳入的；接完會多出接到沒有的那一則就拒絕（原本就壞的不算它的）."""
    before, removed = tree["messages"], set(patch.removed)
    nodes = {key: node for key, node in before.items() if key not in removed}
    for key, links in patch.links.items():
        if key not in nodes:
            raise SessionContentError
        nodes[key] = {**nodes[key], **links.model_dump()}
    for key, node in patch.put.items():
        if MessageNode.model_validate(node).id != key:
            raise SessionContentError
    json.dumps(patch.put, allow_nan=False)
    nodes.update(patch.put)
    current = patch.currentId
    if (current is not None and current not in nodes) or not _loose(nodes) <= _loose(before):
        raise SessionContentError
    return {**tree, "messages": nodes, "currentId": current}
