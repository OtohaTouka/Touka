"""存檔只送有變的（ADR-0387）：接回去要等於整棵送來的；對不上就拒絕，不會悄悄少東西."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from src.models.session_persistence import MessagePatch, SessionContentError
from src.utils.message_patch import apply_patch

_GOLDEN = json.loads(
    (
        Path(__file__).resolve().parents[2] / "ToukaChat/src/lib/__tests__/messagePatch.golden.json"
    ).read_text(encoding="utf-8")
)


def node(key, parent=None, children=(), role="user", **more):
    return {"id": key, "parentId": parent, "childrenIds": list(children), "role": role,
            "content": key, **more}


def tree(*nodes, current):
    return {"messages": {one["id"]: one for one in nodes}, "currentId": current}


@pytest.mark.parametrize("case", _GOLDEN["cases"], ids=lambda c: c["name"])
def test_applying_it_gives_the_whole_tree(case):
    before = copy.deepcopy(case["base"])
    assert apply_patch(before, MessagePatch(**case["patch"])) == case["next"]
    assert before == case["base"]


def test_what_the_page_did_not_mention_stays():
    """網頁沒看過的欄位、樹上別的欄位都留著."""
    stored = tree(node("u", children=["a"], kept={"x": None}), node("a", "u"), current="a")
    stored["extension"] = {"present": None}
    out = apply_patch(stored, MessagePatch(put={"b": node("b", "a")}, currentId="b",
                                           links={"a": {"parentId": "u", "childrenIds": ["b"]}}))
    assert out["extension"] == {"present": None}
    assert out["messages"]["u"] is stored["messages"]["u"]
    assert out["messages"]["a"] == node("a", "u", ["b"])


BASE = tree(node("u", children=["a"]), node("a", "u"), current="a")


@pytest.mark.parametrize(
    "patch",
    [
        {"currentId": "gone"},
        {"currentId": "a", "put": {"b": node("b", "gone")}},
        {"currentId": "a", "put": {"b": node("c", "a")}},
        {"currentId": "a", "put": {"b": {**node("b", "a"), "role": "boss"}}},
        {"currentId": "a", "put": {"b": node("b", "a", score=float("nan"))}},
        {"currentId": "a", "links": {"gone": {"parentId": None, "childrenIds": []}}},
        {"currentId": "u", "removed": ["a"]},  # 上一則還指著它
        {"currentId": "a", "removed": ["u"]},
    ],
)
def test_a_patch_that_does_not_fit_is_refused(patch):
    with pytest.raises(ValueError):  # noqa: PT011 — SessionContentError 或 pydantic 的都是
        apply_patch(BASE, MessagePatch(**patch))


def test_damage_that_was_there_before_does_not_stop_saving():
    """舊資料本來就有指到不在的那則：不能從此每次都存不進去."""
    broken = tree(node("u", "lost", ["a", "lost2"]), node("a", "u"), current="a")
    patch = MessagePatch(put={"b": node("b", "a")}, currentId="b",
                         links={"a": {"parentId": "u", "childrenIds": ["b"]}})
    assert set(apply_patch(broken, patch)["messages"]) == {"u", "a", "b"}
    with pytest.raises(SessionContentError):
        apply_patch(broken, MessagePatch(put={"b": node("b", "lost")}, currentId="b"))
