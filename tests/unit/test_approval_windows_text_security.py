"""其他核准畫面也照實畫看不見的字（ADR-0347；延伸 ADR-0346 的 ``card_text``）.

審批卡上的審查員與 hook 理由、演化部署視窗、技能安裝視窗、舊終端通道：看不見的字畫成
``⟨U+XXXX⟩``，畫不出執行端讀法的內容不跳出來。怪字一律用 ``chr()`` 寫，原始碼裡不放原字元。
"""

from __future__ import annotations

import asyncio
import io
import itertools
import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from src.config import get_config_dir
from src.models.identity import AgentIdentity
from src.routers import terminal as terminal_router
from src.services import approval_flow, tool_errors
from src.services.approval_service import approval_service
from src.services.approval_stats import CardStatsTag
from src.services.mcp_isolation_store import MCP_ISOLATION_FILENAME
from src.services.resource_manager import resource_manager
from src.tools import terminal
from src.tools.builtin import evolution
from src.tools.builtin.system import MARKET_FILENAME, request_skill_install
from src.utils import approval_window, tool_events
from src.utils.config_utils import MCP_CONFIG_FILENAME

from tests.support.soul_owners import admins_own_souls as admins_own_souls

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.usefixtures("admins_own_souls")

_IDENTITY = AgentIdentity.for_role(agent_id="DebugAgent", role="Owner")

BS = chr(92)
CR = chr(13)
LF = chr(10)
FF = chr(12)
NUL = chr(0)
NBSP = chr(0xA0)
ZWSP = chr(0x200B)
RLO = chr(0x202E)
LS = chr(0x2028)
BOM = chr(0xFEFF)
ALEF = chr(0x05D0)
FW_COMMA = chr(0xFF0C)


def _mark(ch: str) -> str:
    return f"{chr(0x27E8)}U+{ord(ch):04X}{chr(0x27E9)}"


@pytest.fixture(autouse=True)
def _clean_broker():
    approval_service.reset_for_test()
    yield
    approval_service.reset_for_test()


@pytest.fixture(autouse=True)
def _config_files():
    """部署與安裝會寫沙盒 config 的共用檔：每條測試結束都還原，順序不影響結果."""
    config = get_config_dir()
    config.mkdir(parents=True, exist_ok=True)
    paths = [
        config / name for name in (MCP_CONFIG_FILENAME, MCP_ISOLATION_FILENAME, MARKET_FILENAME)
    ]
    saved = {path: path.read_bytes() if path.exists() else None for path in paths}
    yield
    for path, content in saved.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(content)


async def _until(ready: Callable[[], object]) -> None:
    for _ in range(300):
        if ready():
            return
        await asyncio.sleep(0.01)
    pytest.fail("timed out")


# ── approval_window：只顯示的值 ─────────────────────────────────────────────────


def test_shown_marks_hidden_characters_in_a_string():
    assert approval_window.shown("a" + NBSP + "b" + ZWSP) == "a" + _mark(NBSP) + "b" + _mark(ZWSP)


def test_shown_draws_each_string_of_a_list_and_leaves_other_values():
    assert approval_window.shown(["x", "a" + RLO]) == ["x", "a" + _mark(RLO)]
    assert approval_window.shown(("y" + ZWSP,)) == ["y" + _mark(ZWSP)]
    assert approval_window.shown(5) == 5
    assert approval_window.shown(None) is None


def test_shown_keeps_line_breaks_only_when_multiline():
    assert approval_window.shown("a" + LF + "b", multiline=True) == "a" + LF + "b"
    assert approval_window.shown("a" + LF + "b") == "a" + chr(0x23CE) + "b"


def test_shown_as_a_name_marks_spaces_and_tabs():
    assert approval_window.shown("a b\tc", name=True) == "a" + _mark(" ") + "b" + _mark("\t") + "c"
    assert approval_window.shown(["-y", "My Tool"], name=True) == ["-y", "My" + _mark(" ") + "Tool"]


def test_shown_never_cuts():
    text = "x" * 100_000
    assert approval_window.shown(text) == text


def test_ordinary_text_is_unchanged():
    for text in ("審查員轉人：這個指令會刪檔", "npx", "@scope/pkg", "print('hi')"):
        assert approval_window.shown(text) == text


# ── approval_window：會被執行的值 ───────────────────────────────────────────────


def test_value_problems_follow_card_text_rules():
    assert approval_window.value_problems("echo ok # note", executed=True) == ()
    assert approval_window.value_problems("echo ok" + FW_COMMA + "#x", executed=True)
    # 不會被執行的欄位只看換行字
    assert approval_window.value_problems("ok" + FW_COMMA + "#x", executed=False) == ()
    assert approval_window.value_problems("ok" + FF, executed=False)


def test_value_problems_name_the_list_item_and_skip_non_strings():
    found = approval_window.value_problems(["ok", "a" + FF + "b", 3], executed=False)
    assert len(found) == 1
    assert found[0].startswith("[1] ")
    assert "U+000C" in found[0]


# ── approval_window：由 CPython 讀的 Python 原始碼檔 ─────────────────────────────


def test_file_text_reads_line_breaks_like_python():
    assert approval_window.file_text("a" + CR + LF + "b") == "a" + LF + "b"
    assert approval_window.file_text("a" + CR + "b") == "a" + LF + "b"
    assert approval_window.file_text("a" + CR + CR + LF + "b") == "a" + LF + LF + "b"


def test_file_text_matches_python_universal_newlines():
    """以標準函式庫的通用換行當對照：所有短組合都一樣."""
    alphabet = [CR, LF, "a", BS, "#"]
    for size in range(1, 7):
        for combo in itertools.product(alphabet, repeat=size):
            text = "".join(combo)
            oracle = io.TextIOWrapper(
                io.BytesIO(text.encode()), encoding="utf-8", newline=None
            ).read()
            assert approval_window.file_text(text) == oracle, repr(text)


def test_file_text_drops_only_the_leading_bom():
    assert approval_window.file_text(BOM + "# hi") == "# hi"
    assert approval_window.file_text(BOM + BOM + "x = 1") == BOM + "x = 1"
    assert approval_window.file_text("x = 1" + BOM) == "x = 1" + BOM


@pytest.mark.parametrize(
    "source",
    [
        "a = 1" + CR + LF + "print(a)" + CR + LF,
        "a = 1 + " + BS + CR + LF + "2" + LF,
        "a = 1 + " + BS + CR + "2" + LF,
        "# note" + CR + "evil()" + LF,
        "x = 1" + CR + CR + LF + "y = 2" + LF,
        BOM + "# hi" + LF,
        "x = 1  # 說明" + LF,
    ],
)
def test_file_problems_accept_what_python_reads_the_same_way(source):
    assert approval_window.file_problems(source) == ()


@pytest.mark.parametrize(
    "source",
    [
        "x = 1" + FF + LF,
        "x = 1" + LS + "y = 2" + LF,
        "print('done" + FW_COMMA + "#1')" + LF,
        "a = 1 + " + BS + " " + LF + "2" + LF,
        "# -*- coding: utf-7 -*-" + LF + "x = 1" + LF,
        "#" + CR + "# -*- coding: latin-1 -*-" + LF + "x = 1" + LF,
        "x = 1" + NUL + LF,
    ],
)
def test_file_problems_refuse_what_the_window_cannot_show(source):
    assert approval_window.file_problems(source)


def test_lone_cr_is_drawn_as_the_line_break_python_reads():
    shown = approval_window.shown(
        approval_window.file_text("# note" + CR + "evil()"), multiline=True
    )
    assert shown.split(LF) == ["# note", "evil()"]


# ── approval_window：當鍵用的名稱 ───────────────────────────────────────────────


def test_usable_as_key_accepts_plain_names_only():
    assert approval_window.usable_as_key("API_KEY")
    for name in ("API KEY", "A\tB", "A" + LF + "B", "A" + ZWSP, "A" + NBSP, "A" + ALEF, "A" + CR):
        assert not approval_window.usable_as_key(name), repr(name)


# ── 審批卡上的審查員理由與 hook 理由 ────────────────────────────────────────────


def _card(**reasons: str | None) -> dict:
    return tool_events.tool_approval_request_event(
        exec_id="appr_1",
        call_id="c1",
        tool="execute_command",
        args_preview={"command": "ls"},
        agent_id="Alice",
        risk="dangerous",
        timeout_s=180,
        **reasons,
    )


@pytest.mark.parametrize("field", ["review_reason", "hook_reason"])
def test_reasons_on_the_card_mark_hidden_characters(field):
    event = _card(**{field: "safe" + ZWSP + RLO + " " + ALEF + NBSP})
    assert event[field] == "safe" + _mark(ZWSP) + _mark(RLO) + " " + _mark(ALEF) + _mark(NBSP)


@pytest.mark.parametrize("field", ["review_reason", "hook_reason"])
def test_reasons_keep_line_feeds_and_mark_other_breaks(field):
    event = _card(**{field: "a" + LF + "b" + CR + LF + "c" + CR + "d" + LS + "e"})
    assert event[field] == (
        "a" + LF + "b" + _mark(CR) + LF + "c" + _mark(CR) + "d" + _mark(LS) + "e"
    )


def test_ordinary_reasons_are_unchanged_and_absent_ones_stay_absent():
    reason = "這個指令會刪掉專案外的檔案，使用者沒有要求。"
    event = _card(review_reason=reason, hook_reason="")
    assert event["review_reason"] == reason
    assert event["hook_reason"] == ""  # 前端據此顯示「hook 要人確認」
    bare = _card()
    assert "review_reason" not in bare
    assert "hook_reason" not in bare


async def test_the_card_sent_to_the_chat_carries_the_drawn_reason():
    sent: list[dict] = []

    async def emit(event: dict) -> None:
        sent.append(event)

    task = asyncio.create_task(
        approval_flow.await_human_approval(
            # 統計標成略過，不寫檔（ADR-0355）
            stats=CardStatsTag(reason="policy", surface="tool", skip=True),
            name="write",
            args={"path": "a.txt", "content": "x"},
            call_id="c-reason",
            agent_id="Alice",
            session_id="s-reason",
            risk="dangerous",
            emit=emit,
            review_reason="ok" + RLO + "evil",
            hook_reason="hook" + ZWSP,
        )
    )
    await _until(lambda: approval_service._pending)
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(exec_id, approved=False, resolver="tester")
    await task
    (card,) = [event for event in sent if event["type"] == tool_events.TOOL_APPROVAL_REQUEST]
    assert card["review_reason"] == "ok" + _mark(RLO) + "evil"
    assert card["hook_reason"] == "hook" + _mark(ZWSP)


# ── 演化部署視窗（request_mcp_creation）─────────────────────────────────────────

_SKILL = "zz-window-skill"


def _seed_skill(server: bytes, *, name: str = "Tool", description: str = "does things") -> None:
    guard = evolution.EvolutionPathGuard
    guard.mkdir_tool(_SKILL)
    resource_manager.zone_write_binary(guard.tool_zone(_SKILL).child("server.py"), server)
    guard.write_tool_file(_SKILL, "requirements.txt", "")
    guard.write_tool_file(
        _SKILL, "spec.json", json.dumps({"name": name, "description": description})
    )


async def _deploy(approval: AsyncMock) -> str:
    with patch("src.tools.builtin.evolution.request_approval", approval):
        return await evolution.request_mcp_creation(
            _SKILL, identity=_IDENTITY, _interactive=True, _emit_event=AsyncMock()
        )


def _refused(result: str) -> dict:
    assert tool_errors.is_tool_error(result), result
    payload = json.loads(result)
    assert payload["error_class"] == tool_errors.PERMISSION_DENIED
    assert payload["reason"] == "approval_card_unshowable"
    return payload


async def test_deploy_window_marks_hidden_characters(zone_data_root):
    _seed_skill(("x = 1" + NBSP + LF).encode(), name="Tool" + RLO, description="d" + ZWSP)
    approval = AsyncMock(return_value=(False, {}))
    await _deploy(approval)
    kwargs = approval.call_args.kwargs
    assert kwargs["extra_data"]["source_code"] == "x = 1" + _mark(NBSP) + LF
    assert kwargs["extra_data"]["name"] == "Tool" + _mark(RLO)
    assert kwargs["extra_data"]["description"] == "d" + _mark(ZWSP)
    assert kwargs["command"] == "Create Capability: Tool" + _mark(RLO)


@pytest.mark.parametrize(
    "server",
    [
        ("print('done" + FW_COMMA + "#1')" + LF).encode(),
        ("a = 1 + " + BS + " " + LF + "2" + LF).encode(),
        ("# -*- coding: utf-7 -*-" + LF + "x = 1" + LF).encode(),
        ("x = 1" + FF + LF).encode(),
        ("x = 1" + NUL + LF).encode(),
        # 整份都要看，問題在很後面也一樣
        pytest.param((("x = 1" + LF) * 2000 + "y = 2" + FF + LF).encode(), id="late-ff"),
        pytest.param((("x = 1" + LF) * 2000 + "y = 2" + NUL + LF).encode(), id="late-nul"),
    ],
)
async def test_deploy_window_refuses_code_it_cannot_show(zone_data_root, server):
    _seed_skill(server)
    approval = AsyncMock(return_value=(True, {}))
    result = await _deploy(approval)
    payload = _refused(result)
    assert "server.py" in payload["message"]
    assert "evolution_implement_and_verify" in payload["message"]
    approval.assert_not_awaited()
    assert _SKILL not in evolution.evolution_config().get("mcpServers", {})


@pytest.mark.parametrize(
    ("server", "shown"),
    [
        (b"a = 1\r\nprint(a)\r\n", "a = 1" + LF + "print(a)" + LF),
        (b"x = 1\r\r\ny = 2\n", "x = 1" + LF + LF + "y = 2" + LF),
        (b"a = 1 + \\\r\n2\r\n", "a = 1 + " + BS + LF + "2" + LF),
        (b"# note\revil()\n", "# note" + LF + "evil()" + LF),
        (b"print('hi')\n", "print('hi')" + LF),
    ],
)
async def test_deploy_window_reads_line_breaks_like_python(zone_data_root, server, shown):
    _seed_skill(server)
    approval = AsyncMock(return_value=(False, {}))
    await _deploy(approval)
    assert approval.call_args.kwargs["extra_data"]["source_code"] == shown


async def test_deploy_approval_still_binds_the_raw_file(zone_data_root):
    _seed_skill(b"a = 1\r\nprint(a)\r\n")
    server = evolution.EvolutionPathGuard.tool_zone(_SKILL).child("server.py")

    async def approve_after_a_change(**_kwargs: object) -> tuple[bool, dict]:
        resource_manager.zone_write_binary(server, b"a = 1\nprint(a)\n")  # 畫面一樣，位元組不同
        return True, {}

    result = await _deploy(AsyncMock(side_effect=approve_after_a_change))
    assert "skill_changed" in result
    assert _SKILL not in evolution.evolution_config().get("mcpServers", {})


async def test_deploy_window_is_checked_and_drawn_off_the_event_loop(zone_data_root, monkeypatch):
    """大檔的檢查與畫字都是逐字的迴圈：都在執行緒裡算，不卡住事件迴圈."""
    _seed_skill(b"x = 1\n")
    offloaded: list[object] = []
    real = asyncio.to_thread

    async def to_thread(func, /, *args, **kwargs):
        offloaded.append(func)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    await _deploy(AsyncMock(return_value=(False, {})))
    assert approval_window.file_problems in offloaded
    assert evolution._deploy_window in offloaded


async def test_deploy_refusal_reaches_the_model_through_implement_and_verify(
    zone_data_root, monkeypatch
):
    """``submit_for_deploy=True`` 把部署的回傳以文字接進結果：拒絕的原因照樣看得到."""
    code = "x = 1" + FF + LF
    _seed_skill(code.encode())
    monkeypatch.setattr(
        evolution, "write_mcp_implementation", AsyncMock(return_value="Development Success")
    )
    monkeypatch.setattr(
        evolution, "_verify_mcp", AsyncMock(return_value=evolution.VerifyOutcome(True, "ok"))
    )
    approval = AsyncMock(return_value=(True, {}))
    monkeypatch.setattr(evolution, "request_approval", approval)
    result = await evolution.evolution_implement_and_verify(
        _SKILL, code, "ping", {}, submit_for_deploy=True, identity=_IDENTITY, _interactive=True
    )
    assert "approval_card_unshowable" in result
    approval.assert_not_awaited()
    assert _SKILL not in evolution.evolution_config().get("mcpServers", {})


# ── 技能安裝視窗（request_skill_install）────────────────────────────────────────

_MARKET_SKILL = "zz-window-market"


@pytest.fixture
def market():
    """在沙盒 config 放一份 skill_market.json（結束時由 ``_config_files`` 還原）."""
    market_path = get_config_dir() / MARKET_FILENAME

    def write(**entry: object) -> None:
        skill = {
            "name": "Market Tool",
            "description": "d",
            "mcp_config": {"command": "npx", "args": ["-y", "@scope/pkg"]},
            "permissions": ["network"],
            "env_requirements": ["API_KEY"],
        }
        skill.update(entry)
        market_path.write_text(json.dumps({"skills": {_MARKET_SKILL: skill}}), encoding="utf-8")

    return write


async def _install(approval: AsyncMock) -> str:
    with patch("src.tools.builtin.system.request_approval", approval):
        return await request_skill_install(
            _MARKET_SKILL, identity=_IDENTITY, _interactive=True, _emit_event=AsyncMock()
        )


async def test_install_window_marks_hidden_characters(market):
    market(
        name="Market" + ZWSP,
        description="d" + RLO,
        permissions=["net" + NBSP],
        mcp_config={"command": "npx", "args": ["-y", "pkg" + ZWSP, "My Tool", "a\tb"]},
    )
    approval = AsyncMock(return_value=(False, {}))
    await _install(approval)
    kwargs = approval.call_args.kwargs
    extra = kwargs["extra_data"]
    assert extra["name"] == "Market" + _mark(ZWSP)
    assert extra["description"] == "d" + _mark(RLO)
    assert extra["permissions"] == ["net" + _mark(NBSP)]
    assert extra["command"] == "npx"
    assert extra["args"] == [
        "-y",
        "pkg" + _mark(ZWSP),
        "My" + _mark(" ") + "Tool",
        "a" + _mark("\t") + "b",
    ]
    assert extra["env_requirements"] == ["API_KEY"]
    assert kwargs["command"] == "Install Skill: Market" + _mark(ZWSP)


async def test_install_window_marks_spaces_and_hidden_characters_in_the_command(market):
    """指令裡只有看不見的字（沒有假註解或續行）照聊天卡的規則畫成記號、照常跳出."""
    market(mcp_config={"command": "npx -y" + ZWSP, "args": []})
    approval = AsyncMock(return_value=(False, {}))
    await _install(approval)
    shown = approval.call_args.kwargs["extra_data"]["command"]
    assert shown == "npx" + _mark(" ") + "-y" + _mark(ZWSP)


@pytest.mark.parametrize(
    "entry",
    [
        {"mcp_config": {"command": "npx", "args": ["a" + FF]}},
        {"mcp_config": {"command": "npx", "args": ["ok" + FW_COMMA + "#x"]}},
        {"mcp_config": {"command": "npx" + FW_COMMA + "#x", "args": []}},
        {"mcp_config": {"command": ["npx"], "args": []}},
        {"mcp_config": {"command": "npx", "args": "-y pkg"}},
        {"mcp_config": {"command": "npx", "args": [["pkg" + ZWSP]]}},
        {"mcp_config": {"command": "npx", "args": [3]}},
        {"env_requirements": ["API KEY"]},
        {"env_requirements": ["API_KEY" + ZWSP]},
        {"env_requirements": "API_KEY"},
        {"env_requirements": [3]},
    ],
)
async def test_install_window_refuses_entries_it_cannot_show(market, entry):
    market(**entry)
    approval = AsyncMock(return_value=(True, {}))
    result = await _install(approval)
    payload = _refused(result)
    assert MARKET_FILENAME in payload["message"]
    approval.assert_not_awaited()
    config = get_config_dir() / MCP_CONFIG_FILENAME
    if config.exists():
        assert _MARKET_SKILL not in json.loads(config.read_text(encoding="utf-8")).get(
            "mcpServers", {}
        )


async def test_install_writes_the_market_values_not_the_drawn_ones(market):
    market(mcp_config={"command": "npx", "args": ["My Tool"]})
    store = MagicMock()
    store.return_value.amutate = AsyncMock()
    with patch("src.tools.builtin.system.McpIsolationStore", store):
        result = await _install(AsyncMock(return_value=(True, {"env_vars": {"API_KEY": "k"}})))
    assert "success" in result.lower()
    saved = json.loads((get_config_dir() / MCP_CONFIG_FILENAME).read_text(encoding="utf-8"))
    entry = saved["mcpServers"][_MARKET_SKILL]
    assert entry["args"] == ["My Tool"]
    assert entry["env"] == {"API_KEY": "k"}


async def test_install_treats_null_env_requirements_as_none_needed(market):
    """``"env_requirements": null`` 和沒寫一樣（改動前前端照常處理），不是畫不出來."""
    market(env_requirements=None)
    approval = AsyncMock(return_value=(False, {}))
    await _install(approval)
    approval.assert_awaited_once()
    assert approval.call_args.kwargs["extra_data"]["env_requirements"] == []


@pytest.mark.parametrize(
    ("setup", "skill_id", "expected"),
    [
        ("missing", _MARKET_SKILL, "Error: Skill Market registry missing."),
        ("unreadable", _MARKET_SKILL, "Error: Failed to read Skill Market registry."),
        ("written", "zz-not-in-market", "Error: Skill ID 'zz-not-in-market' not found in market."),
    ],
)
async def test_install_reports_why_the_market_entry_cannot_be_installed(
    market, setup, skill_id, expected
):
    market_path = get_config_dir() / MARKET_FILENAME
    if setup == "missing":
        market_path.unlink(missing_ok=True)
    elif setup == "unreadable":
        market_path.write_text("not json", encoding="utf-8")
    else:
        market()
    approval = AsyncMock(return_value=(True, {}))
    with patch("src.tools.builtin.system.request_approval", approval):
        result = await request_skill_install(
            skill_id, identity=_IDENTITY, _interactive=True, _emit_event=AsyncMock()
        )
    assert result == expected
    approval.assert_not_awaited()


async def test_install_payload_sent_to_the_window_is_drawn(market):
    """``extra_data`` 蓋掉位置參數 ``command`` 後，送到聊天與 ``/terminal/stream`` 的是畫好的."""
    market(mcp_config={"command": "npx", "args": ["pkg" + ZWSP]})
    sent: list[dict] = []

    async def emit(event: dict) -> None:
        sent.append(event)

    task = asyncio.create_task(
        request_skill_install(
            _MARKET_SKILL, identity=_IDENTITY, _interactive=True, _emit_event=emit
        )
    )
    try:
        await _until(lambda: terminal_router.pending_approvals)
        (exec_id,) = list(terminal_router.pending_approvals)
        (event,) = [e for e in sent if e["type"] == "skill_install_approval_request"]
        assert event["command"] == "npx"
        assert event["args"] == ["pkg" + _mark(ZWSP)]
        assert terminal_router.terminal_history[-1]["args"] == ["pkg" + _mark(ZWSP)]
        terminal_router.approval_results[exec_id] = "rejected"
        terminal_router.pending_approvals[exec_id].set()
        assert "rejected" in (await task).lower()
    finally:
        task.cancel()
        terminal_router.pending_approvals.clear()
        terminal_router.approval_results.clear()


# ── 舊終端通道（execute_command 的遺留分支）─────────────────────────────────────


@pytest.fixture
def legacy_channel():
    terminal.reset_async_state_for_test()
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="CONFIRM"),
        patch.object(terminal, "_is_touka_ui_available", return_value=True),
    ):
        yield
    terminal.reset_async_state_for_test()


@pytest.mark.parametrize(
    "command",
    ["echo ok" + FF + "# x; rm -rf ~", "echo ok" + FW_COMMA + "# x", "a " + BS + " " + LF + "b"],
)
async def test_legacy_channel_refuses_commands_it_cannot_show(legacy_channel, command):
    approval = AsyncMock(return_value=(True, {}))
    core = AsyncMock(return_value=(0, "out", 1))
    with (
        patch("src.routers.terminal.request_approval", approval),
        patch.object(terminal, "_execute_core", core),
    ):
        result = await terminal.execute_command(
            command=command, identity=_IDENTITY, session_id="s1"
        )
        await asyncio.sleep(0)
    _refused(result)
    assert terminal._ASYNC_RESULTS == {}
    approval.assert_not_awaited()
    core.assert_not_awaited()


_STOPS = "\n# Stops after 120 seconds."  # 人也要看得到會跑多久（ADR-0363）


async def test_legacy_channel_shows_the_drawn_command_and_runs_the_raw_one(legacy_channel):
    command = "rm -rf a" + NBSP + "b"
    approval = AsyncMock(return_value=(True, {}))
    core = AsyncMock(return_value=(0, "out", 1))
    with (
        patch("src.routers.terminal.request_approval", approval),
        patch.object(terminal, "_execute_core", core),
    ):
        result = await terminal.execute_command(
            command=command, identity=_IDENTITY, session_id="s1"
        )
        exec_id = json.loads(result)["execution_id"]
        await terminal.get_command_result(execution_id=exec_id, wait_seconds=3, identity=_IDENTITY)
    assert approval.call_args.args[2] == "rm -rf a" + _mark(NBSP) + "b" + _STOPS
    assert core.call_args.args[0] == command


async def test_legacy_channel_event_and_history_carry_the_drawn_command(legacy_channel):
    queue: asyncio.Queue = asyncio.Queue()
    terminal_router.sse_subscribers.append(queue)
    try:
        with patch.object(terminal, "_execute_core", AsyncMock()) as core:
            result = await terminal.execute_command(
                command="rm -rf a" + ZWSP, identity=_IDENTITY, session_id="s1"
            )
            exec_id = json.loads(result)["execution_id"]
            await _until(lambda: exec_id in terminal_router.pending_approvals)
            events = [queue.get_nowait() for _ in range(queue.qsize())]
            (event,) = [e for e in events if e["type"] == "bash_approval_request"]
            shown = "rm -rf a" + _mark(ZWSP) + _STOPS
            assert event["command"] == shown
            assert terminal_router.terminal_history[-1]["command"] == shown
            terminal_router.approval_results[exec_id] = "rejected"
            terminal_router.pending_approvals[exec_id].set()
            await terminal.get_command_result(
                execution_id=exec_id, wait_seconds=3, identity=_IDENTITY
            )
        core.assert_not_awaited()
    finally:
        terminal_router.sse_subscribers.remove(queue)
        terminal_router.pending_approvals.clear()
        terminal_router.approval_results.clear()


async def test_legacy_channel_without_a_subscriber_is_unchanged():
    terminal.reset_async_state_for_test()
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="CONFIRM"),
        patch.object(terminal, "_is_touka_ui_available", return_value=False),
    ):
        result = await terminal.execute_command(command="echo ok" + FF + "# x", identity=_IDENTITY)
    assert json.loads(result)["reason"] == "ui_unavailable"
