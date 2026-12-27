"""剪一段對話樹：剪掉的主線、剪掉的分支、留下的樹，三份合起來就是整棵（ADR-0264 修訂）.

這裡漏一則，那一則就永遠不見、也沒有任何錯誤，所以除了手工的樹，另外用固定種子跑隨機的樹。
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.utils.history_manager import TreeMessageManager
from src.utils.tree_cut import cut_tree, trunk_places

if TYPE_CHECKING:
    from src.utils.tree_cut import TreeCut

_FIXTURE = Path(__file__).parents[1] / "fixtures" / "sliding_window_trim.json"


def _add(tree: dict[str, Any], key: str, parent: str | None) -> None:
    """畫面接上的一則：兩邊都記下對方."""
    nodes = tree["messages"]
    role = "user" if len(nodes) % 2 == 0 else "assistant"
    nodes[key] = {
        "id": key, "role": role, "content": f"text {key}", "parentId": parent, "childrenIds": []
    }
    if parent in nodes:
        nodes[parent]["childrenIds"].append(key)


def _tangled() -> dict[str, Any]:
    """主線 t0～t7，加上每一種掛在別處的：分支、第二個起點、孤兒、心跳接的、互相指的."""
    tree: dict[str, Any] = {"messages": {}, "currentId": None}
    for index in range(8):
        _add(tree, f"t{index}", f"t{index - 1}" if index else None)
    for key, parent in (
        ("early", "t1"), ("early-below", "early"),  # 剪掉段的分支
        ("late", "t5"), ("late-below", "late"),  # 留下段的分支
        ("root2", None), ("root2-below", "root2"),  # 第二個起點與它底下的
        ("orphan", "gone"), ("orphan-below", "orphan"),  # 上一則已經不在
    ):
        _add(tree, key, parent)
    # 心跳用 append_node 接上：上一則沒有記下它，它自己也沒有 childrenIds
    for parent in ("t2", "t6"):
        before = set(tree["messages"])
        TreeMessageManager.append_node(tree, "assistant", f"beat {parent}", parent_id=parent)
        (added,) = set(tree["messages"]) - before
        node = tree["messages"].pop(added)
        tree["messages"][f"beat-{parent}"] = {**node, "id": f"beat-{parent}"}
    for key, other in (("loop1", "loop2"), ("loop2", "loop1")):  # 互相指來指去
        tree["messages"][key] = {"id": key, "role": "user", "parentId": other,
                                 "childrenIds": [other]}
    tree["currentId"] = "t7"
    return tree


def _ids(nodes: list[dict[str, Any]]) -> list[str]:
    return [node["id"] for node in nodes]


def _check(tree: dict[str, Any], start: int, cut: TreeCut) -> None:
    """一則都不能少、不能重複；留下的是一棵連結正確、只有一個起點的樹."""
    nodes, kept = tree["messages"], cut.kept["messages"]
    trunk, _ = trunk_places(tree)
    assert sorted([*_ids(cut.trunk), *_ids(cut.branches), *kept]) == sorted(nodes)
    assert _ids(cut.trunk) == trunk[:start]
    assert all(node == nodes[node["id"]] for node in (*cut.trunk, *cut.branches))
    assert cut.kept["currentId"] == tree["currentId"]
    assert tree["currentId"] in kept
    assert trunk_places(cut.kept)[0] == trunk[start:]
    assert [key for key, node in kept.items() if node["parentId"] is None] == [trunk[start]]
    for key, node in kept.items():
        links = {"parentId", "childrenIds"}
        assert {k: v for k, v in node.items() if k not in links} == {
            k: v for k, v in nodes[key].items() if k not in links
        }
        if key != trunk[start]:
            assert node["parentId"] == nodes[key]["parentId"]
            assert kept[node["parentId"]]["childrenIds"].count(key) == 1
        assert all(kept[child]["parentId"] == key for child in node["childrenIds"])
        listed = [c for c in nodes[key].get("childrenIds") or [] if c in node["childrenIds"]]
        assert node["childrenIds"][: len(set(listed))] == list(dict.fromkeys(listed))


def test_every_message_ends_up_in_exactly_one_part() -> None:
    tree = _tangled()
    before = copy.deepcopy(tree)

    cut = cut_tree(tree, 4)

    _check(tree, 4, cut)
    assert _ids(cut.trunk) == ["t0", "t1", "t2", "t3"]
    assert sorted(_ids(cut.branches)) == sorted([
        "early", "early-below", "root2", "root2-below", "orphan", "orphan-below", "beat-t2",
        "loop1", "loop2",
    ])
    assert set(cut.kept["messages"]) == {
        "t4", "t5", "t6", "t7", "late", "late-below", "beat-t6"
    }
    assert tree == before  # 傳進來的樹還要拿去歸檔與寫摘要


def test_the_order_of_versions_stays_and_a_forgotten_child_comes_last() -> None:
    """箭頭的先後照原本；上一則漏記的補在最後面，不會搶走原本的第一個."""
    tree = _tangled()
    tree["messages"]["t5"]["childrenIds"] = ["late", "t6"]

    kept = cut_tree(tree, 4).kept["messages"]

    assert kept["t5"]["childrenIds"] == ["late", "t6"]
    assert kept["t6"]["childrenIds"] == ["t7", "beat-t6"]
    assert kept["beat-t6"]["childrenIds"] == []


def test_what_is_below_a_current_message_in_the_middle_stays() -> None:
    """目前位置停在中間：底下還沒走的整個跟著留下，不會兩邊都不在."""
    tree = _tangled()
    tree["currentId"] = "t5"

    cut = cut_tree(tree, 4)

    _check(tree, 4, cut)
    assert trunk_places(tree)[0] == ["t0", "t1", "t2", "t3", "t4", "t5"]
    assert {"t6", "t7", "beat-t6", "late"} <= set(cut.kept["messages"])
    assert cut.kept["currentId"] == "t5"


def test_the_other_versions_of_the_first_kept_message_move_out() -> None:
    """留下的第一則沒有上一則了：它的別的版本掛在剪掉的那則底下，算分支."""
    tree = _tangled()
    _add(tree, "t4-other", "t3")

    cut = cut_tree(tree, 4)

    _check(tree, 4, cut)
    assert "t4-other" in _ids(cut.branches)


def test_without_branches_only_the_line_in_use_is_kept() -> None:
    tree = _tangled()

    cut = cut_tree(tree, 4, keep_branches=False)

    _check(tree, 4, cut)
    assert list(cut.kept["messages"]) == ["t4", "t5", "t6", "t7"]
    assert {"late", "late-below", "beat-t6"} <= set(_ids(cut.branches))


def test_places_say_where_each_message_hangs() -> None:
    trunk, places = trunk_places(_tangled())
    assert trunk == [f"t{index}" for index in range(8)]
    assert {key: places[key] for key in ("t0", "t7", "early-below", "late-below", "beat-t6")} == {
        "t0": 0, "t7": 7, "early-below": 1, "late-below": 5, "beat-t6": 6
    }
    lost = ("root2", "root2-below", "orphan", "orphan-below", "loop1", "loop2")
    assert {places[key] for key in lost} == {-1}


def test_the_shared_fixture_is_what_the_cut_makes() -> None:
    """畫面判斷「是不是剪裁造成的」用這份範例（ADR-0302）：它必須就是剪裁真的產生的樣子."""
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    cut = cut_tree(fixture["before"], fixture["kept_from"])
    assert cut.kept == fixture["after"]
    assert _ids(cut.branches) == fixture["branches"]


def _random_tree(rng: random.Random) -> dict[str, Any]:
    """什麼都可能有的樹：第二個起點、孤兒、繞圈、漏記或多記的 childrenIds、停在中間."""
    keys = [f"k{index}" for index in range(rng.randint(1, 14))]
    nodes: dict[str, dict[str, Any]] = {}
    for index, key in enumerate(keys):
        roll = rng.random()
        if index == 0 or roll < 0.08:
            parent = None
        elif roll < 0.12:
            parent = "gone"
        else:
            parent = rng.choice(keys if roll < 0.17 else keys[:index])
        nodes[key] = {"id": key, "role": "user", "content": key, "parentId": parent}
        if rng.random() < 0.7:
            nodes[key]["childrenIds"] = []
    for key, node in nodes.items():
        above = nodes.get(node["parentId"])
        if above is not None and "childrenIds" in above and rng.random() < 0.8:
            above["childrenIds"].append(key)
        if rng.random() < 0.05:
            node.setdefault("childrenIds", []).append(rng.choice([*keys, "ghost"]))
    return {"messages": nodes, "currentId": rng.choice(keys)}


@pytest.mark.parametrize("keep_branches", [True, False])
def test_random_trees_lose_nothing(keep_branches: bool) -> None:
    rng = random.Random(20261226)  # noqa: S311
    tangled = 0
    for _ in range(600):
        tree = _random_tree(rng)
        before = copy.deepcopy(tree)
        trunk, places = trunk_places(tree)
        tangled += -1 in places.values()
        for start in range(len(trunk)):
            _check(tree, start, cut_tree(tree, start, keep_branches=keep_branches))
        assert tree == before
    assert tangled > 100  # 真的測到掛不到主線的
