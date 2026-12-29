"""系統寫進對話的 user 訊息標記（雙端）：心跳寫入、後端判斷、前端導覽列都用同一個名字。

心跳的「請繼續」nudge 以 role="user"、name=SYSTEM_SPEAKER 寫進對話；後端 user_intent 用它判斷
「不是人話」，前端 ToukaChat/src/lib/chat/messageNavigation.ts 用它把 nudge 排除在訊息導覽列外。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from src.utils import interrupted_turn, user_intent

_ROOT = Path(__file__).resolve().parents[2]
_FRONTEND = _ROOT / "ToukaChat" / "src" / "lib" / "chat" / "messageNavigation.ts"
_HEARTBEAT = _ROOT / "ToukaProxy" / "src" / "routers" / "heartbeat.py"


def test_frontend_constant_matches_backend() -> None:
    source = _FRONTEND.read_text(encoding="utf-8")
    match = re.search(r'export const SYSTEM_SPEAKER = "([^"]*)";', source)
    assert match is not None
    assert match.group(1) == user_intent.SYSTEM_SPEAKER


def test_frontend_prompt_prefix_matches_backend() -> None:
    """心跳的初始提示沒有名字，畫面靠開頭這幾個字認（ADR-0388）."""
    source = (_ROOT / "ToukaChat" / "src" / "lib" / "system_graft.ts").read_text(encoding="utf-8")
    match = re.search(r"const HEARTBEAT_PROMPT_PREFIX = '([^']*)';", source)
    assert match is not None
    assert match.group(1) == user_intent.HEARTBEAT_INIT_PREFIX


def _user_append_calls(tree: ast.AST) -> list[ast.Call]:
    calls = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append_node"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "user"
        ):
            calls.append(node)
    return calls


def test_heartbeat_writes_nudges_with_the_shared_name() -> None:
    """「請繼續」掛共用的名字；只有再寫一次的排程提示不掛（ADR-0388）.

    排程的提示第一次就由 ``/awaken`` 寫成沒有名字，畫面與審查員靠它開頭那幾個字認。人改了更早的
    訊息之後再寫的那一次要和第一次一樣，所以兩種寫法共用同一個條件，名字與內容一起換。
    """
    calls = _user_append_calls(ast.parse(_HEARTBEAT.read_text(encoding="utf-8")))
    assert len(calls) == 1  # 脈衝補給；自主行動階段完成那種已拿掉（ADR-0323）
    (name,) = [ast.unparse(kw.value) for kw in calls[0].keywords if kw.arg == "name"]
    assert name == "None if unseen else user_intent.SYSTEM_SPEAKER"
    written = calls[0].args[2]
    assert isinstance(written, ast.Name)
    (content,) = [
        node.value
        for node in ast.walk(ast.parse(_HEARTBEAT.read_text(encoding="utf-8")))
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == written.id
    ]
    assert isinstance(content, ast.IfExp)
    assert ast.unparse(content.test) == "unseen"
    assert ast.unparse(content.body) == "_init_content(init_prompt, None)"
    assert "user_intent.PULSE_NUDGE_PREFIX" in ast.unparse(content.orelse)


_CONTINUE_FRONTEND = _ROOT / "ToukaChat" / "src" / "lib" / "chat" / "interruptedTurn.ts"


def test_frontend_continue_origin_matches_backend() -> None:
    """「繼續」提示那則的來源標記（ADR-0367）：前端靠它畫成一行小字、不給編輯."""
    source = _CONTINUE_FRONTEND.read_text(encoding="utf-8")
    match = re.search(r'export const CONTINUE_ORIGIN = "([^"]*)";', source)
    assert match is not None
    assert match.group(1) == interrupted_turn.CONTINUE_ORIGIN
