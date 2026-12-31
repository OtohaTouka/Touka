"""工具說明要先講清楚限制，靈魂不用撞到才知道；寫的數字和名稱要和真的一樣。"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from memory_server.services.lifecycle import MAX_DUPLICATE_SCAN_FACTS
from memory_server.tools import memory_tools_schema
from memory_server.utils.content_guard import MAX_CONTENT_LENGTH
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig, SafetyRules, ToolRiskConfig
from src.services.web_access import MAX_FETCHES, MAX_FETCHES_PER_SITE, MAX_LINKS_FOLLOWED
from src.services.web_page import MAX_BYTES
from src.tools.builtin.schemas import (
    DISPATCH_SUBAGENT_GROUP_SCHEMA,
    DISPATCH_SUBAGENT_SCHEMA,
    LOCAL_FILES_SCHEMA,
    LOCAL_TERMINAL_SCHEMA,
    SEND_MESSAGE_SCHEMA,
    SNS_CONTROL_SCHEMA,
    WEB_FETCH_SCHEMA,
)
from src.tools.file_verbs import FILE_VERB_SCHEMAS
from src.tools.mission_tools import MISSION_TOOLS_SCHEMA
from src.tools.terminal import EXECUTE_COMMAND_SCHEMA, GET_COMMAND_RESULT_SCHEMA
from src.utils import command_safety
from src.utils.command_output_buffer import MAX_SAVED_OUTPUT_BYTES
from src.utils.command_safety import effective_shell, shell_note
from src.utils.presence import PRESENCE_LAPSE_SECONDS
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "ToukaLocal" / "touka_local"
LOCAL = (LOCAL_FILES_SCHEMA, LOCAL_TERMINAL_SCHEMA)
(MEMORY,) = memory_tools_schema


def _text(schema: dict[str, Any]) -> str:
    return schema["function"]["description"]


def _verb(name: str) -> str:
    (one,) = [item for item in FILE_VERB_SCHEMAS if item["function"]["name"] == name]
    return _text(one)


def _field(schema: dict[str, Any], name: str) -> str:
    """一格參數的說明；幾個動作共用的，每個動作的都在裡面。"""
    return schema["function"]["parameters"]["properties"][name]["description"]


def _helper(name: str, constant: str) -> int:
    """小幫手那一邊的上限（不載入它的程式）。"""
    for node in ast.parse((HELPER / name).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == constant:
            return eval(compile(ast.Expression(node.value), name, "eval"), {"__builtins__": {}})  # noqa: S307
    raise AssertionError(constant)


# --- 使用者電腦上的兩個工具 ---------------------------------------------------


@pytest.mark.parametrize("schema", LOCAL)
def test_tools_on_the_pc_say_where_they_exist(schema: dict[str, Any]) -> None:
    """別排給心跳或子代理做。"""
    text = _text(schema)
    assert "只有使用者本人在場的一般對話能用" in text
    for place in ("排程", "群聊", "無痕", "子代理"):
        assert place in text


def test_local_terminal_says_what_the_isolation_hides() -> None:
    text = _text(LOCAL_TERMINAL_SCHEMA)
    assert "127.0.0.1" in text and "瀏覽器也打不開" in text
    assert "看不到的桌面" in text and "剪貼簿" in text


def test_local_terminal_names_the_real_limits() -> None:
    text = _text(LOCAL_TERMINAL_SCHEMA)
    assert f"同時最多 {_helper('runs.py', 'MAX_RUNNING')} 個程式" in text
    assert f"一小時最多開 {_helper('runs.py', 'MAX_PER_HOUR')} 次" in text
    assert f"最多 {_helper('cage_launch.py', 'MAX_PROCESSES')} 個" in text


def test_local_terminal_says_who_approves_in_each_mode() -> None:
    """以前只說「在小幫手視窗核准」，看起來像每次都要人按。"""
    text = _text(LOCAL_TERMINAL_SCHEMA)
    for mode in ("Manual 每次都要使用者按", "Auto 交審查員", "YOLO"):
        assert mode in text
    assert "聊天裡沒有核准卡" in text
    assert "表情符號" in text


def test_local_files_says_what_it_cannot_do() -> None:
    text = _text(LOCAL_FILES_SCHEMA)
    assert f"{_helper('operations.py', 'MAX_READ_BYTES') // 1024} KB 以內的文字檔" in text
    assert f"超過約 {MAX_TOOL_RESULT_CHARS:,} 字只看得到頭尾" in text
    assert f"一次超過 {_helper('floors.py', 'MAX_MODE_ITEMS')} 項" in text
    for said in ("像金鑰", "Git 專案", "不能改副檔名", "跨磁碟"):
        assert said in text


def test_local_propose_is_approved_the_way_the_mode_says() -> None:
    items = _field(LOCAL_FILES_SCHEMA, "items")
    assert "照 Touka 的模式核准" in items
    assert "小幫手視窗" not in items


# --- 子代理 -------------------------------------------------------------------


def test_dispatch_says_what_a_sub_agent_lacks() -> None:
    text = _text(DISPATCH_SUBAGENT_SCHEMA)
    for lacks in ("記憶", "任務清單", "技能", "MCP", "發訊息", "問使用者", "commit"):
        assert lacks in text
    assert "看不到你的個人空間" in text
    # 群組指回它，同一段不付兩次
    assert "子代理沒有哪些工具" in _text(DISPATCH_SUBAGENT_GROUP_SCHEMA)


def test_what_a_sub_agent_lacks_is_true() -> None:
    """改了子代理的工具清單，說明也要跟著改。"""
    roles = json.loads((ROOT / "ToukaProxy/config/permissions.json.example").read_text("utf-8"))
    role = roles["roles"]["Subagent"]
    lacks = {"memory_tools", "mission_tools", "activate_skill", "send_message", "ask_user"}
    lacks |= {"git_write", "local_files", "local_terminal"}
    assert not lacks & set(role["allowed_tools"])
    assert role["allowed_mcp_servers"] == []


def test_dispatch_says_commands_stop_when_the_person_leaves() -> None:
    text = _text(DISPATCH_SUBAGENT_SCHEMA)
    assert "使用者中途離開不影響時限" in text
    assert f"{PRESENCE_LAPSE_SECONDS // 3600} 小時沒操作後，子代理不能再跑新指令" in text


# --- 檔案、指令、網頁 -----------------------------------------------------------


def test_reading_and_finding_say_their_range() -> None:
    assert f"{MAX_TOOL_RESULT_CHARS:,} 字" in _verb("read")
    for verb in ("list", "find", "grep"):
        assert "node_modules" in _verb(verb), verb


def test_command_output_says_when_it_is_cut() -> None:
    limit = f"超過 {MAX_SAVED_OUTPUT_BYTES // 1024**2} MB"
    assert limit in _field(EXECUTE_COMMAND_SCHEMA, "save_output")
    assert "太長時略去中間" in _text(GET_COMMAND_RESULT_SCHEMA)


def test_linux_commands_say_where_they_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """專用空間的專案從專案開始、看不到個人硬碟；以前寫成一律在個人硬碟跑。"""
    monkeypatch.setattr(command_safety, "sys", SimpleNamespace(platform="linux"))
    note = shell_note(effective_shell())
    assert "touka-projects 的專案從專案資料夾開始，看不到個人硬碟" in note
    assert "沙盒" not in note  # 沒有隔離環境時也會出現，不能說成有


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
def test_sending_with_nobody_here_is_told_as_it_is(mode: str) -> None:
    """只有 YOLO 發得出去：在真的政策上跑一次，說明寫的和它一樣."""
    for schema in (SEND_MESSAGE_SCHEMA, SNS_CONTROL_SCHEMA):
        said = _text(schema)
        assert "只有 YOLO 能發；Auto（排程預設）和 Manual 都會被拒絕，報告直接寫在回覆裡。" in said
        assert "心跳報告" not in said
        decision = AuthPoliciesConfig(policies=SafetyRules(), tool_risk=ToolRiskConfig()).evaluate(
            PolicyContext(
                actor=AgentIdentity.for_role(agent_id="Soul", role="Owner"),
                resource=schema["function"]["name"],
                action="tool_call",
                environment={"auth_level": mode, "human_present": False, "isolation": "executor"},
            )
        )
        assert (decision.effect == "ALLOW") is (mode == "YOLO")


def test_web_fetch_names_the_real_limits() -> None:
    text = _text(WEB_FETCH_SCHEMA)
    assert f"最多讀 {MAX_FETCHES} 頁" in text
    assert f"同一個網站 {MAX_FETCHES_PER_SITE} 頁" in text
    assert f"{MAX_LINKS_FOLLOWED} 頁，子代理讀的合算" in text
    assert f"超過 {MAX_BYTES // 1024**2} MB" in text
    assert "排程提示" in text and "JavaScript" in text


# --- 任務清單、記憶 -------------------------------------------------------------


def test_mission_says_the_order_up_front() -> None:
    status = _field(MISSION_TOOLS_SCHEMA, "status")
    assert "TODO → DOING → DONE" in status and "送審前" in status
    assert "別的靈魂的清單打不開" in _field(MISSION_TOOLS_SCHEMA, "target_agent_id")
    task = _field(MISSION_TOOLS_SCHEMA, "task_id")
    assert task.count("從沒開始過") == 2  # 改寫和拿掉
    assert task.count("設了 verification_cmd 或 review_required 的不能") == 2


def test_the_same_words_are_sent_once_for_several_actions() -> None:
    """每一輪都付錢的字：幾個動作共用的說明不重複寫。"""
    owner = _field(MISSION_TOOLS_SCHEMA, "target_agent_id")
    assert owner.count("看板擁有者") == 1
    assert "initialize/update_status/" in owner


def test_memory_says_how_long_a_memory_may_be() -> None:
    limit = f"最多 {MAX_CONTENT_LENGTH:,} 字"
    assert _field(MEMORY, "content").count(limit) == 2  # 存新的和取代
    scan = f"只從最近 {MAX_DUPLICATE_SCAN_FACTS} 筆找起"
    assert scan in _field(MEMORY, "operation")


def test_memory_does_not_promise_every_conversation() -> None:
    assert "找不到不代表沒說過" in _text(MEMORY)
