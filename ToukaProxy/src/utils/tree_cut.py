"""剪一段對話樹：剪掉的主線、剪掉的分支、留下的樹（ADR-0264 修訂）.

三份合起來一定剛好是整棵樹：分支是「其餘全部」，不是另外找出來的，所以第二個起點、上一則已經不在的、
繞圈的都會進舊對話庫，不會有哪一則兩邊都不在。用樹的鍵分割；不改傳進來的樹。
"""

from __future__ import annotations

from typing import Any, NamedTuple


class TreeCut(NamedTuple):
    """剪成的三份；``kept`` 是存得回去的樹."""

    trunk: list[dict[str, Any]]
    branches: list[dict[str, Any]]
    kept: dict[str, Any]


def trunk_places(tree: dict[str, Any]) -> tuple[list[str], dict[str, int]]:
    """主線（``currentId`` 往上）的鍵，與每一則掛在主線第幾則底下；掛不到主線的是 -1.

    只看 ``parentId``：心跳接上的那則，它的上一則不一定在 ``childrenIds`` 記著它。
    """
    nodes = tree["messages"]
    trunk: list[str] = []
    seen: set[str] = set()
    at = tree.get("currentId")
    while at and at in nodes and at not in seen:
        seen.add(at)
        trunk.append(at)
        at = nodes[at].get("parentId")
    trunk.reverse()
    places = {key: index for index, key in enumerate(trunk)}
    for key in nodes:
        path: dict[str, None] = {}
        at = key
        while at in nodes and at not in places and at not in path:
            path[at] = None
            at = nodes[at].get("parentId")
        places.update(dict.fromkeys(path, places.get(at, -1)))
    return trunk, places


def cut_tree(tree: dict[str, Any], start: int, *, keep_branches: bool = True) -> TreeCut:
    """留下主線第 ``start`` 則以後與掛在它們底下的；``keep_branches=False`` 只留主線."""
    nodes = tree["messages"]
    trunk, places = trunk_places(tree)
    moved, on_trunk = set(trunk[:start]), set(trunk)
    kept: dict[str, dict[str, Any]] = {
        key: {**node, "childrenIds": []}
        for key, node in nodes.items()
        if places[key] >= start and (keep_branches or key in on_trunk)
    }
    kept[trunk[start]]["parentId"] = None
    for key, node in kept.items():
        if key != trunk[start]:  # 留下的每一則，上一則一定也留著
            kept[node["parentId"]]["childrenIds"].append(key)
    for key, node in kept.items():  # 版本的先後照原本；上一則漏記的排最後
        listed = dict.fromkeys(nodes[key].get("childrenIds") or [])
        order = {child: index for index, child in enumerate(listed)}
        node["childrenIds"].sort(key=lambda child: order.get(child, len(order)))
    return TreeCut(
        trunk=[nodes[key] for key in trunk[:start]],
        branches=[node for key, node in nodes.items() if key not in kept and key not in moved],
        kept={"messages": kept, "currentId": tree["currentId"]},
    )
