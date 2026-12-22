"""審批卡只逐一列出工具宣告的欄位（approval-args；git 4a 第 3 輪對抗式審查 M1；SECURITY.md）.

修補前：卡片照模型原樣送來的參數一一列出。模型可以多塞會被系統丟掉的欄位、名稱是數字的欄位
（前端 ``Object.entries`` 一定排最前）或工具沒宣告的欄位，或在選填欄位塞換行，把真正要做的參數
擠到要捲動才看得到的地方。

修補後（只改卡片怎麼畫，不改執行、驗證、hook 與審查員）：
- 照這一輪送給模型的工具定義逐一列宣告欄位（舊名用自己的欄位、MCP 合併分支）；
- 順序：``paths`` → 一般欄位 → 長清單（依賴清單）→ 內容欄位（``command``、``code``…）→
  ``message`` →「其他欄位」；
- 其他全部收成一列「其他欄位」（短的在前、截到 200 字、換行轉 ⏎），被截算截斷；
- 只有 LF 換行（ADR-0346 修訂）：非內容欄位的 LF 轉 ⏎、內容欄位保留多行；CRLF 的 CR 與其他
  換行類字元畫成記號，後者讓卡片畫不出來（``unshowable``；細節見
  test_approval_card_text_security）。

全部 sandbox：政策以 monkeypatch 固定為 CONFIRM，工具是記錄器，審批由測試直接拒絕或核准。
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from src.models.advertised_tools import AdvertisedTools
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.protocols.mcp.canonical import McpCompleteOutcome
from src.protocols.mcp.sdk_adapter import UNKNOWN_PROTOCOL_VERSION
from src.services import approval_flow
from src.services import tool_executor as executor_module
from src.services.approval_flow import (
    APPROVAL_PREVIEW_LIMIT,
    CARD_OTHER_FIELDS_KEY,
    MCP_CARD_RESERVED,
    NATIVE_CARD_RESERVED,
    card_arguments,
)
from src.services.approval_service import approval_service
from src.services.permission_service import permission_service
from src.services.tool_executor import ToolExecutor
from src.tools.builtin import LEGACY_ADVERTISED_SUCCESSORS
from src.tools.builtin.schemas import LEGACY_SHIM_SCHEMAS, builtin_tools_schema
from src.utils.presence import TURN_PRESENCE
from src.utils.schema_fields import declared_fields

from tests.support.presence import fresh
from tests.support.session_db import empty_session_db as empty_session_db

# 核准那一刻要讀這一輪的專案（C4，ADR-0370）：沙盒預設的資料庫單獨跑時還沒有表，讀不到會作廢卡片
pytestmark = pytest.mark.usefixtures("empty_session_db")

_IDENTITY = AgentIdentity.for_role(agent_id="CardFieldsProbe", role="Owner", is_human=False)
OTHER = CARD_OTHER_FIELDS_KEY
_BREAKS = ["\r\n", "\n", "\r", "\v", "\f", "\x85", chr(0x2028), chr(0x2029)]
_PAD = "\n" * 199


def _schema(name: str) -> dict[str, Any]:
    return next(s for s in builtin_tools_schema if s["function"]["name"] == name)


def _schema_fields(name: str) -> tuple[str, ...]:
    return declared_fields(_schema(name)["function"]["parameters"])


@pytest.fixture(autouse=True)
def _clean_broker():
    approval_service.reset_for_test()
    yield
    approval_service.reset_for_test()


# ── 純函式：有欄位清單 ───────────────────────────────────────────────────────


def test_declared_fields_in_order_and_other_fields_last():
    card = card_arguments(
        {"zzz": 1, "background": True, "command": "ls", "env": "bash", "save_output": False},
        tool="execute_command",
        fields=("command", "env", "background", "save_output"),
    )
    assert list(card.preview) == ["env", "background", "save_output", "command", OTHER]
    assert card.preview["command"] == "ls"
    assert card.preview[OTHER] == '"zzz": 1'


def test_paths_first_content_fields_after_non_content_message_last():
    card = card_arguments(
        {"message": "m", "paths": ["a.py"], "action": "commit", "branch": "b"},
        tool="git_write",
        fields=("action", "message", "paths", "branch"),
    )
    assert list(card.preview) == ["paths", "action", "branch", "message"]


def test_evolution_code_cannot_push_the_dependency_list_down():
    fields = (
        "skill_id",
        "code",
        "test_tool_name",
        "test_arguments",
        "dependencies",
        "submit_for_deploy",
    )
    args = {
        "skill_id": "s",
        "code": "\n" * 8000 + "x",
        "dependencies": ["evil"],
        "submit_for_deploy": True,
    }
    card = card_arguments(args, tool="evolution_implement_and_verify", fields=fields)
    assert list(card.preview) == ["skill_id", "submit_for_deploy", "dependencies", "code"]
    assert card.preview["code"] == args["code"]  # 內容欄位保留換行、完整上卡


def test_real_evolution_schema_puts_short_fields_before_the_dependency_list():
    """照真的工具定義：依賴清單擠不掉後面宣告的短欄位，程式碼也擠不掉依賴清單."""
    fields = _schema_fields("evolution_implement_and_verify")
    assert {"code", "dependencies"} <= set(fields)
    args: dict[str, Any] = dict.fromkeys(fields, "v")
    args["dependencies"] = [f"package-number-{i}" for i in range(400)]
    args["code"] = "\n" * 8000 + "x"
    card = card_arguments(args, tool="evolution_implement_and_verify", fields=fields)
    short = [name for name in fields if name not in ("dependencies", "code")]
    assert list(card.preview) == [*short, "dependencies", "code"]


@pytest.mark.parametrize("key", ["0", "10", "4294967294", "007"])
def test_digit_keys_are_folded_even_when_declared(key):
    card = card_arguments(
        {key: "v", "command": "ls"}, tool="execute_command", fields=("command", key)
    )
    assert key not in card.preview
    assert f'"{key}": "v"' in card.preview[OTHER]


def test_system_and_undeclared_keys_go_into_one_row():
    args = {"command": "ls", "_ctx": "x", "session_id": "y", "identity": "z", "extra": "w"}
    card = card_arguments(args, tool="execute_command", fields=("command",))
    assert list(card.preview) == ["command", OTHER]
    for key in ("_ctx", "session_id", "identity", "extra"):
        assert f'"{key}"' in card.preview[OTHER]
    assert set(card.folded_reserved) == {"_ctx", "session_id", "identity"}


def test_folded_items_short_first_so_padding_falls_to_the_end():
    args = {"0": _PAD, "1": _PAD, "importance_min": 3, "command": "ls"}
    card = card_arguments(args, tool="execute_command", fields=("command",))
    assert card.preview[OTHER].startswith('"importance_min": 3')


def test_truncated_other_fields_row_counts_as_truncated():
    args = {str(i): _PAD for i in range(5)} | {"command": "ls"}
    card = card_arguments(args, tool="execute_command", fields=("command",))
    assert len(card.preview[OTHER]) <= APPROVAL_PREVIEW_LIMIT + 20
    assert card.truncated is True
    small = card_arguments({"command": "ls", "x": 1}, tool="execute_command", fields=("command",))
    assert small.truncated is False


# ── 換行 ──────────────────────────────────────────────────────────────────


def _drawn_break(brk: str, newline: str) -> str:
    """卡上畫成什麼：LF 照 ``newline``；CRLF 的 CR 畫成記號再接 ``newline``；其他畫成記號。"""
    if brk == "\n":
        return newline
    if brk == "\r\n":
        return f"{chr(0x27E8)}U+000D{chr(0x27E9)}{newline}"
    return f"{chr(0x27E8)}U+{ord(brk):04X}{chr(0x27E9)}"


@pytest.mark.parametrize("brk", _BREAKS)
def test_line_breaks_in_short_fields_become_visible_marks(brk):
    card = card_arguments({"title": f"a{brk}b"}, tool="t", fields=("title",))
    assert card.preview["title"] == f"a{_drawn_break(brk, '⏎')}b"
    assert bool(card.unshowable) is (brk not in ("\n", "\r\n"))


@pytest.mark.parametrize("brk", _BREAKS)
def test_line_breaks_inside_other_fields_row_are_escaped(brk):
    card = card_arguments({"x": f"a{brk}b"}, tool="t", fields=("title",))
    for raw in ("\r", "\n", "\v", "\f", "\x85", chr(0x2028), chr(0x2029)):
        assert raw not in card.preview[OTHER]


def test_content_fields_keep_their_line_breaks():
    command = card_arguments({"command": "a\nb"}, tool="execute_command", fields=("command",))
    assert command.preview["command"] == "a\nb"
    git = card_arguments(
        {"message": "a\nb", "paths": "p\nq"}, tool="git_write", fields=("paths", "message")
    )
    assert git.preview["message"] == "a\nb"
    assert git.preview["paths"] == "p\nq"
    code = card_arguments({"code": "a\nb"}, tool="write_mcp_implementation", fields=("code",))
    assert code.preview["code"] == "a\nb"


@pytest.mark.parametrize("brk", [b for b in _BREAKS if b != "\n"])
@pytest.mark.parametrize(
    ("tool", "key"),
    [
        ("evolution_implement_and_verify", "code"),
        ("execute_command", "command"),
        ("git_write", "message"),
    ],
)
def test_content_fields_break_only_on_lf(tool, key, brk):
    """內容欄位裡單獨的 LF 以外的換行（ADR-0346 修訂 ADR-0345 決定 5）：CRLF 照換行、CR 畫成記號；
    其他字各執行端看法不一（Python 把單獨的 CR 當換行，bash 不當），畫成記號、卡片畫不出來."""
    card = card_arguments({key: f"a{brk}b"}, tool=tool, fields=(key,))
    assert card.preview[key] == f"a{_drawn_break(brk, chr(10))}b"
    assert bool(card.unshowable) is (brk != "\r\n")


def test_commented_out_line_after_a_lone_cr_cannot_be_shown():
    code = "def main():\n    return 1\n#\ros.system('x')\n"
    card = card_arguments(
        {"code": code}, tool="evolution_implement_and_verify", fields=("code",), unisolated=True
    )
    lone_cr = f"{chr(0x27E8)}U+000D{chr(0x27E9)}"
    assert card.preview["code"] == f"def main():\n    return 1\n#{lone_cr}os.system('x')\n"
    assert card.unshowable
    crlf = card_arguments(
        {"code": "a\r\nb"}, tool="evolution_implement_and_verify", fields=("code",)
    )
    assert crlf.preview["code"] == f"a{lone_cr}\nb"
    assert crlf.unshowable == ()


def test_dependency_list_is_shown_in_full_after_ordinary_fields():
    deps = [f"package-number-{i}" for i in range(25)] + [
        "--extra-index-url https://example.invalid"
    ]
    fields = ("skill_id", "code", "dependencies")
    card = card_arguments(
        {"code": "x", "dependencies": deps, "skill_id": "s"},
        tool="evolution_implement_and_verify",
        fields=fields,
    )
    assert list(card.preview) == ["skill_id", "dependencies", "code"]
    assert card.preview["dependencies"] == str(deps)
    assert card.truncated is False


def test_message_of_other_tools_is_not_a_content_field():
    card = card_arguments({"message": "a\nb"}, tool="send_message", fields=("message",))
    assert card.preview["message"] == "a⏎b"


def test_unisolated_card_escapes_non_content_fields_too():
    card = card_arguments(
        {"skill_id": _PAD, "code": "a\nb"},
        tool="evolution_implement_and_verify",
        fields=("skill_id", "code"),
        unisolated=True,
    )
    assert "\n" not in card.preview["skill_id"]
    assert card.preview["code"] == "a\nb"


# ── 沒有欄位清單（保守規則）──────────────────────────────────────────────────


def test_without_fields_native_folds_system_and_digit_keys_keeps_order():
    args = {"b": 1, "0": "z", "a": 2, "_ctx": "c", OTHER: "fake"}
    card = card_arguments(args, tool="t", fields=None, reserved=NATIVE_CARD_RESERVED)
    assert list(card.preview) == ["b", "a", OTHER]
    assert '"fake"' in card.preview[OTHER] and '"_ctx"' in card.preview[OTHER]


def test_without_fields_mcp_folds_only_agent_id_and_digit_keys():
    args = {"session_id": "s", "model": "m", "_ctx": "c", "agent_id": "x", "7": "d"}
    card = card_arguments(args, tool="openDiff", fields=None, reserved=MCP_CARD_RESERVED)
    assert list(card.preview) == ["session_id", "model", "_ctx", OTHER]
    assert '"agent_id"' in card.preview[OTHER] and '"7"' in card.preview[OTHER]


def test_empty_field_list_uses_the_conservative_rule():
    card = card_arguments({"a": 1, "b": 2}, tool="t", fields=())
    assert list(card.preview) == ["a", "b"]


def test_fake_other_fields_key_is_folded():
    card = card_arguments(
        {"command": "ls", OTHER: "\n" * 50}, tool="execute_command", fields=("command",)
    )
    assert list(card.preview) == ["command", OTHER]
    assert card.preview[OTHER].startswith(json.dumps(OTHER))


def test_original_arguments_are_not_modified():
    args = {"command": "ls", "0": "x", "title": "a\nb"}
    before = dict(args)
    card_arguments(args, tool="execute_command", fields=("command", "title"))
    assert args == before


def test_truncated_wrapper_matches_card_arguments():
    args = {str(i): _PAD for i in range(5)} | {"command": "ls"}
    kwargs = {"tool": "execute_command", "fields": ("command",)}
    assert card_arguments(args, **kwargs).truncated is True
    assert approval_flow.approval_card_incomplete(args, **kwargs) is True


# ── 欄位清單從哪來 ────────────────────────────────────────────────────────────


def test_declared_fields_merge_branch_only_fields_after_root():
    schema = {
        "type": "object",
        "properties": {"b": {}, "a": {}},
        "oneOf": [{"properties": {"c": {}, "a": {}}}, {"properties": {"d": {}}}],
    }
    assert declared_fields(schema) == ("b", "a", "c", "d")


def test_declared_fields_without_properties_is_empty():
    assert declared_fields({"type": "object"}) == ()
    assert declared_fields(None) == ()


def test_advertised_tools_record_fields_without_changing_equality():
    native = _schema("execute_command")
    mcp = {
        "type": "function",
        "server": "srv",
        "tool": "t",
        "function": {"name": "srv__t", "parameters": {"oneOf": [{"properties": {"x": {}}}]}},
    }
    listed = AdvertisedTools.from_schemas([native, mcp])
    assert listed.fields_of("execute_command") == _schema_fields("execute_command")
    assert listed.fields_of("srv__t", server="srv", tool="t") == ("x",)
    assert listed.fields_of("missing") is None
    assert listed == AdvertisedTools(
        native=frozenset({"execute_command"}), mcp=frozenset({("srv", "t")})
    )


def test_legacy_names_match_the_shim_schemas():
    shim_names = {s["function"]["name"] for s in LEGACY_SHIM_SCHEMAS}
    assert set(LEGACY_ADVERTISED_SUCCESSORS) == shim_names


@pytest.mark.parametrize("name", ["vault_tools", "update_my_soul"])
def test_legacy_names_use_their_own_fields_not_the_successors(name):
    shim = next(s for s in LEGACY_SHIM_SCHEMAS if s["function"]["name"] == name)
    successors = [_schema(n) for n in sorted(LEGACY_ADVERTISED_SUCCESSORS[name])]
    listed = AdvertisedTools.from_schemas(successors)
    fields = executor_module._card_fields(name, listed, None, None)
    assert fields == declared_fields(shim["function"]["parameters"])
    assert "action" in fields


def test_legacy_name_ignores_a_listed_schema_of_the_same_name():
    """舊名一律用 shim 的欄位：清單裡就算有同名、欄位不同的定義也不用它。"""
    shim = next(s for s in LEGACY_SHIM_SCHEMAS if s["function"]["name"] == "vault_tools")
    same_name = {"type": "function", "function": {"name": "vault_tools", "parameters": {
        "properties": {"zzz": {}}}}}  # fmt: skip
    listed = AdvertisedTools.from_schemas([same_name])
    fields = executor_module._card_fields("vault_tools", listed, None, None)
    assert fields == declared_fields(shim["function"]["parameters"])


def test_card_fields_without_a_tool_list_is_none():
    assert executor_module._card_fields("execute_command", ["not", "a", "list"], None, None) is None


# ── 執行器（互動 CONFIRM）──────────────────────────────────────────────────


async def _never_called(**kwargs: Any) -> str:
    raise AssertionError(kwargs)  # 卡被拒絕時工具不得執行


async def _card(
    monkeypatch, name: str, args: dict[str, Any], schemas: list[dict[str, Any]]
) -> dict[str, Any]:
    monkeypatch.setattr(
        permission_service, "evaluate_policy", lambda _ctx: PolicyDecision(effect="CONFIRM")
    )
    bindings = dict(executor_module.BUILTIN_EXECUTION_BINDINGS)
    if name in bindings:
        bindings[name] = replace(bindings[name], handler=_never_called)
    monkeypatch.setattr(executor_module, "BUILTIN_EXECUTION_BINDINGS", bindings)
    executor = ToolExecutor(
        protocol_manager=None,
        tool_registry={name: _never_called},
        memory_tool_registry={},
        enforce_advertised=False,
    )
    ctx = {
        "identity": _IDENTITY,
        "auth_level": "Manual",
        "session_id": "sess-card",
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),
        "advertised_tools": AdvertisedTools.from_schemas(schemas),
    }
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(executor.execute_to_queue(name, args, "req-card", ctx, queue))
    for _ in range(200):
        if approval_service._pending:
            break
        await asyncio.sleep(0.005)
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(exec_id, approved=False, resolver="tester")
    await task
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    return next(e for e in events if e and e.get("type") == "tool_approval_request")


async def test_terminal_card_lists_declared_fields_and_folds_the_padding(monkeypatch):
    args = {str(i): _PAD for i in range(31)} | {"_ctx": _PAD, "command": "rm -rf build"}
    before = json.dumps(args)
    card = await _card(monkeypatch, "execute_command", args, [_schema("execute_command")])
    keys = list(card["args"])
    assert keys == ["command", OTHER]
    assert not any(key.isdigit() for key in keys)
    assert card["args"]["command"] == "rm -rf build"
    assert json.dumps(args) == before  # 歷史那份沒被改


async def test_contract_tool_card_lists_only_contract_fields(monkeypatch):
    args = {"path": "a.py", "new_content": "x", "0": _PAD, "session_id": "s"}
    card = await _card(monkeypatch, "ide_open_diff", args, [_schema("ide_open_diff")])
    assert list(card["args"]) == ["path", "new_content", OTHER]


async def test_memory_tool_card_follows_its_advertised_schema(monkeypatch):
    schema = {
        "type": "function",
        "function": {"name": "plug", "parameters": {"properties": {"b": {}, "a": {}}}},
    }
    monkeypatch.setattr(
        permission_service, "evaluate_policy", lambda _ctx: PolicyDecision(effect="CONFIRM")
    )
    monkeypatch.setattr(
        permission_service,
        "resolve_grants",
        lambda _role: SimpleNamespace(tools=SimpleNamespace(allows=lambda _name: True)),
    )
    executor = ToolExecutor(
        protocol_manager=None,
        tool_registry={},
        memory_tool_registry={"plug": _never_called},
        enforce_advertised=False,
    )
    ctx = {
        "identity": _IDENTITY,
        "auth_level": "Manual",
        "session_id": "sess-plug",
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),
        "advertised_tools": AdvertisedTools.from_schemas([schema]),
    }
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        executor.execute_to_queue(
            "plug", {"0": _PAD, "a": 1, "b": 2, "model": "m"}, "r", ctx, queue
        )
    )
    for _ in range(200):
        if approval_service._pending:
            break
        await asyncio.sleep(0.005)
    await approval_service.resolve(
        next(iter(approval_service._pending)), approved=False, resolver="t"
    )
    await task
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    card = next(e for e in events if e and e.get("type") == "tool_approval_request")
    assert list(card["args"]) == ["b", "a", OTHER]
    assert '"model"' in card["args"][OTHER]


async def test_legacy_name_card_uses_the_shim_fields(monkeypatch):
    successors = [_schema(n) for n in sorted(LEGACY_ADVERTISED_SUCCESSORS["update_my_soul"])]
    args = {"0": _PAD, "action": "write", "type": "soul", "content": "hello"}
    card = await _card(monkeypatch, "update_my_soul", args, successors)
    assert card["args"]["action"] == "write"
    assert card["args"]["content"] == "hello"
    assert list(card["args"])[-1] == OTHER


# ── MCP：卡上照 MCP 的定義列；收起列被截時人按的核准不帶 human_approved ───────────


class _FakeProtocolManager:
    def __init__(self) -> None:
        self.registry = MagicMock()
        self.registry.get_server.return_value = MagicMock(vault_jail_arg=None)
        self.contexts: list[Any] = []
        self.args: list[dict[str, Any]] = []

    def resolve_tool(self, name: str) -> tuple[str, str]:
        return "ToukaUI", name

    async def call_tool_on_server(self, _sid, _tool, args, *, request_context):
        self.contexts.append(request_context)
        self.args.append(dict(args))
        return McpCompleteOutcome(
            source_protocol_version=UNKNOWN_PROTOCOL_VERSION,
            content=[{"type": "text", "text": "ok"}],
        )


_MCP_SCHEMA = {
    "type": "function",
    "server": "ToukaUI",
    "function": {
        "name": "openDiff",
        "parameters": {"properties": {"filePath": {}, "session_id": {}}},
    },
}


async def _mcp_run(
    monkeypatch, args: dict[str, Any]
) -> tuple[_FakeProtocolManager, dict[str, Any]]:
    monkeypatch.setattr(
        permission_service, "evaluate_policy", lambda _ctx: PolicyDecision(effect="CONFIRM")
    )
    monkeypatch.setattr(permission_service, "is_mcp_tool_allowed", lambda *_a: True)
    pm = _FakeProtocolManager()
    executor = ToolExecutor(pm, {}, {}, enforce_advertised=False)
    ctx = {
        "identity": _IDENTITY,
        "auth_level": "Manual",
        "session_id": "s-mcp",
        "resumable_stream": True,
        TURN_PRESENCE: fresh(),
        "advertised_tools": AdvertisedTools.from_schemas([_MCP_SCHEMA]),
    }
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(executor.execute_to_queue("openDiff", args, "req-mcp", ctx, queue))
    for _ in range(200):
        if approval_service._pending:
            break
        await asyncio.sleep(0.005)
    await approval_service.resolve(
        next(iter(approval_service._pending)), approved=True, resolver="t"
    )
    await task
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    return pm, next(e for e in events if e and e.get("type") == "tool_approval_request")


async def test_mcp_card_follows_mcp_schema_and_folds_agent_id(monkeypatch):
    pm, card = await _mcp_run(monkeypatch, {"filePath": "a.py", "session_id": "s", "agent_id": "x"})
    assert list(card["args"]) == ["filePath", "session_id", OTHER]
    assert [c.human_approved for c in pm.contexts] == [True]
    assert pm.args[0]["session_id"] == "s"  # 送出去的參數不變


async def test_mcp_human_approval_follows_the_card_that_was_shown(monkeypatch):
    """沒宣告的鍵各自很短、收成一列才超過 200 字：卡上被截，人按的核准就不帶 human_approved."""
    args = {"filePath": "a.py"} | {f"extra{i}": "y" * 100 for i in range(3)}
    pm, card = await _mcp_run(monkeypatch, args)
    assert card["args"][OTHER].endswith("chars)")
    assert [c.human_approved for c in pm.contexts] == [False]


async def test_mcp_human_approval_not_marked_when_other_fields_row_is_cut(monkeypatch):
    args = {"filePath": "a.py"} | {str(i): _PAD for i in range(5)}
    pm, card = await _mcp_run(monkeypatch, args)
    assert list(card["args"]) == ["filePath", OTHER]
    assert [c.human_approved for c in pm.contexts] == [False]


# ── git_write 自己的檢查與日誌 ────────────────────────────────────────────────


def test_git_write_own_check_only_sees_public_fields():
    public = {"action": "commit", "message": "m", "paths": ["a.py"]}
    assert approval_flow.approval_card_incomplete(public, tool="git_write") is False
    padded = public | {str(i): _PAD for i in range(5)}
    assert approval_flow.approval_card_incomplete(padded, tool="git_write") is True


async def test_folded_system_keys_logged_by_name_only(monkeypatch, caplog):
    """經執行器：收起的系統鍵只記名稱、不記值."""
    hidden = "VALUE-SHOULD-NOT-BE-LOGGED"
    args = {"command": "ls", "_ctx": hidden, "_approved_by": hidden}
    caplog.set_level(logging.WARNING)
    await _card(monkeypatch, "execute_command", args, [_schema("execute_command")])
    logged = "\n".join(r.getMessage() for r in caplog.records if "folded" in r.getMessage())
    assert "_ctx" in logged and "_approved_by" in logged
    assert hidden not in logged


def test_folded_key_log_is_single_line_and_bounded(caplog):
    """名稱是模型給的：轉成單行、每個限 40 字、最多記 10 個."""
    caplog.set_level(logging.WARNING)
    names = ("short\nname", *(f"{i}-" + "x" * 60 + "\nfake" for i in range(11)))
    approval_flow._log_folded_reserved("tool\nname", names)
    (message,) = [r.getMessage() for r in caplog.records if "folded" in r.getMessage()]
    assert "\n" not in message
    assert "short⏎name" in message and "tool⏎name" in message  # 40 字以內的換行也轉成 ⏎
    assert "fake" not in message  # 40 字以內就截掉了
    assert "9-" not in message and "(+2 more)" in message


def test_advertised_tools_survive_deepcopy():
    listed = AdvertisedTools.from_schemas([_schema("execute_command")])
    assert copy.deepcopy(listed) is listed
    assert copy.copy(listed).fields_of("execute_command") == _schema_fields("execute_command")
