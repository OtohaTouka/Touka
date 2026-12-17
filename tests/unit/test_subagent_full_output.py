"""子代理的完整結果靈魂拿得到（開發者通道回報 #3 第三點；ADR-0359）.

結果欄照舊只放最後 4000 字；超過時多一欄 ``full_output``，用唯讀工具 ``read_subagent_output``
一段段讀全文。全在 sandbox，模型是假的。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import BUILTIN_TOOL_RISK, AuthPoliciesConfig, with_builtin_tool_risk
from src.services import subagent_outputs as so
from src.services import tool_errors
from src.services.dispatch_callback_store import _reset_callback_store, get_callback_store
from src.services.permission_service import PermissionService
from src.services.resource_manager import resource_manager
from src.services.subagent_results import read_result
from src.tools import subagent_tools as st
from src.tools.builtin import builtin_tools_schema, tool_registry
from src.tools.builtin import subagent_output as tool_module
from src.tools.contracts import PUBLIC_TOOL_CONTRACTS
from src.tools.mission_tools import mission_tools
from src.utils.soul_tool_selection import TOOL_COMPANIONS
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS

if TYPE_CHECKING:
    from collections.abc import Iterator

TOOL = "read_subagent_output"
REPORT = '\n```json\n{"status": "done", "claims": ["x"]}\n```'
LONG = "開頭記號" + "".join(f'第 {n} 行：「引號」與 "雙引號"\n' for n in range(2500)) + "結尾記號"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    _reset_callback_store()
    resource_manager.remove_dir(so._outputs_dir(), missing_ok=True)
    so.reset_for_test()
    yield
    _reset_callback_store()
    resource_manager.remove_dir(so._outputs_dir(), missing_ok=True)
    so.reset_for_test()


def _soul(agent_id: str = "DebugAgent") -> AgentIdentity:
    return AgentIdentity.for_role(agent_id=agent_id, role="Debugger")


def _reply(monkeypatch: pytest.MonkeyPatch, outcome: str | Exception) -> None:
    async def _run(**_kw: Any) -> str:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(st, "_run_subagent", _run)


async def _waited(ctx: dict[str, Any]) -> dict[str, Any]:
    answer = await st._dispatch_and_wait(
        goal="g", identity=_soul(), request_id="r", base_ctx=ctx, model=None, task_id="t",
        read_only=False,
    )  # fmt: skip
    return json.loads(answer)["result"]


async def _grouped(ctx: dict[str, Any]) -> dict[str, Any]:
    (result,) = await st.run_subagent_group(
        subtasks=[{"goal": "g", "task_id": "t"}],
        parent_identity=_soul(), parent_request_id="r", base_ctx=ctx, model=None,
    )  # fmt: skip
    return result


async def _background(ctx: dict[str, Any], name: str = "tok") -> dict[str, Any]:
    get_callback_store().register(name, in_process=True)
    await st._run_and_deliver(
        token=name, goal="g", parent_identity=_soul(), parent_request_id="r", base_ctx=ctx,
        model=None, task_id="t",
    )  # fmt: skip
    return await get_callback_store().wait_for_result(name, timeout=5)


PATHS = {"等它做完": _waited, "群組": _grouped, "背景": _background}


async def _read(output_id: Any, identity: AgentIdentity | None = None, **kw: Any) -> dict[str, Any]:
    answer = await tool_registry[TOOL](output_id=output_id, identity=identity or _soul(), **kw)
    return json.loads(answer)


async def _read_all(output_id: str) -> str:
    text, offset = "", 0
    while offset is not None:
        part = await _read(output_id, offset=offset)
        assert part["ok"] is True
        assert part["offset"] == offset
        text, offset = text + part["preview"], part["next_offset"]
    return text


# --- 派工結果 ---------------------------------------------------------------- #


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("incognito", [False, True])
async def test_a_long_result_can_be_read_in_full(
    monkeypatch: pytest.MonkeyPatch, path: str, incognito: bool
) -> None:
    _reply(monkeypatch, LONG + REPORT)
    result = await PATHS[path]({"incognito": incognito})

    assert result["status"] == "DONE"
    assert result["result_summary"] == st.OMITTED_HEAD_NOTE + LONG[-4000:].lstrip()
    full = result["full_output"]
    assert full["total_chars"] == len(LONG)
    assert TOOL in full["note"]
    assert await _read_all(full["output_id"]) == LONG
    assert resource_manager.exists(so._outputs_dir()) is not incognito


@pytest.mark.parametrize("path", PATHS)
async def test_a_short_result_is_exactly_what_it_was(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    text = "字" * 4000
    _reply(monkeypatch, text + REPORT)
    result = await PATHS[path]({})
    assert result == st._result_from_text(text + REPORT, "t")
    assert "full_output" not in result
    assert not resource_manager.exists(so._outputs_dir())


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "error",
    [
        st.SubagentTimeoutError(LONG),
        st.SubagentModelError("rate_limit", LONG),
        st.SubagentCutOffError(LONG),
        st.SubagentCancelledError(LONG),
    ],
    ids=["逾時", "模型錯誤", "輸出被切斷", "被停"],
)
async def test_unfinished_work_can_be_read_in_full_too(
    monkeypatch: pytest.MonkeyPatch, path: str, error: Exception
) -> None:
    _reply(monkeypatch, error)
    result = await PATHS[path]({})
    full = result.pop("full_output")
    assert result == st._result_from_error(error, "t")
    assert await _read_all(full["output_id"]) == LONG


async def test_other_failures_have_no_text_to_keep(monkeypatch: pytest.MonkeyPatch) -> None:
    _reply(monkeypatch, RuntimeError("x" * 5000))
    assert "full_output" not in await _waited({})


async def test_the_awaited_result_tells_the_soul_how_to_read_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """等結果的工具把結果改寫成文字：讀取編號要在裡面，重啟後（只剩耐久結果）也是。"""
    _reply(monkeypatch, LONG + REPORT)
    result = await _background({}, "tok-a")
    output_id = result["full_output"]["output_id"]
    durable = read_result(_soul(), "tok-a")
    assert durable is not None
    assert durable["full_output"]["output_id"] == output_id

    _reset_callback_store()
    shown = str(
        await mission_tools(
            action="await_dispatch_result", callback_token="tok-a", timeout=1, identity=_soul()
        )
    )
    assert output_id in shown
    assert TOOL in shown
    assert str(len(LONG)) in shown
    assert "開頭記號" not in shown


@pytest.mark.parametrize("path", PATHS)
async def test_a_failed_save_still_hands_back_the_result(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    def _boom(*_args: Any, **_kw: Any) -> None:
        raise OSError

    _reply(monkeypatch, LONG + REPORT)
    monkeypatch.setattr(so, "_write", _boom)
    result = await PATHS[path]({})
    assert result["status"] == "DONE"
    assert result["result_summary"].endswith("結尾記號")
    assert "full_output" not in result


async def test_shutting_down_while_saving_still_hands_back_the_finished_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子代理已經做完、正在存全文時 Touka 停止：交回做完的結果，不說成沒做完。"""

    async def _stuck(*_args: Any, **_kw: Any) -> str:
        raise asyncio.CancelledError

    _reply(monkeypatch, LONG + REPORT)
    monkeypatch.setattr(st, "save_output", _stuck)
    with pytest.raises(asyncio.CancelledError):
        await _background({}, "tok-b")
    result = await get_callback_store().wait_for_result("tok-b", timeout=1)
    assert result["status"] == "DONE"
    assert result["result_summary"].endswith("結尾記號")


# --- 讀取工具 ---------------------------------------------------------------- #


async def test_one_read_never_gets_cut_by_the_tool_result_limit() -> None:
    """一次的回覆（含跳脫字元）一定小於給模型的總上限，不會再被從中間切掉。"""
    for text in ("\x01" * 60_000, '"\\\n' * 30_000, "字" * 60_000):
        output_id = await so.save_output(_soul(), text, incognito=True)
        answer = await tool_registry[TOOL](output_id=output_id, identity=_soul())
        assert len(answer) < MAX_TOOL_RESULT_CHARS
        assert await _read_all(output_id) == text


async def test_the_parts_say_where_they_are() -> None:
    text = "字" * (tool_module.READ_CHARS + 5)
    output_id = await so.save_output(_soul(), text, incognito=True)
    first = await _read(output_id)
    assert (first["offset"], first["next_offset"]) == (0, tool_module.READ_CHARS)
    assert first["total_chars"] == len(text)
    last = await _read(output_id, offset=first["next_offset"])
    assert (last["preview"], last["next_offset"]) == ("字" * 5, None)


async def test_errors_say_what_to_do() -> None:
    output_id = await so.save_output(_soul(), "短", incognito=True)
    missing = await _read("nope")
    assert missing["error_class"] == tool_errors.RESOURCE_NOT_FOUND
    assert "7 days" in missing["suggestion"]
    assert await _read(output_id, _soul("OtherAgent")) == missing  # 別人的和不存在的說法一樣
    for offset in (1, 99):
        beyond = await _read(output_id, offset=offset)
        assert beyond["error_class"] == tool_errors.VALIDATION_ERROR


@pytest.mark.parametrize(
    "args", [{}, {"output_id": ""}, {"output_id": "x" * 65}, {"output_id": "x", "offset": -1}]
)
def test_the_contract_rejects_bad_arguments(args: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        PUBLIC_TOOL_CONTRACTS[TOOL].model_validate(args)


# --- 登記 -------------------------------------------------------------------- #


def test_it_is_read_only_even_when_the_settings_file_does_not_list_it() -> None:
    path = REPO / "ToukaProxy" / "config" / "auth_policies.json.example"
    example = json.loads(path.read_text(encoding="utf-8"))
    assert example["tool_risk"]["tools"].pop(TOOL) == BUILTIN_TOOL_RISK[TOOL] == "read_only"
    old = with_builtin_tool_risk(AuthPoliciesConfig.model_validate(example))
    assert old.tool_risk.tools[TOOL] == "read_only"


def test_souls_get_it_with_dispatching_and_sub_agents_never_do() -> None:
    assert TOOL in {schema["function"]["name"] for schema in builtin_tools_schema}
    for dispatching in ("dispatch_subagent", "dispatch_subagent_group"):
        assert TOOL_COMPANIONS[dispatching] == (TOOL,)
    permissions = PermissionService()
    assert permissions.get_allowed_tools(_soul()).allows(TOOL) is True
    sub = AgentIdentity.for_role("__subagent_x__", "Subagent")
    assert permissions.get_allowed_tools(sub).allows(TOOL) is False


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
def test_no_mode_asks_anyone_about_it(mode: str) -> None:
    path = REPO / "ToukaProxy" / "config" / "auth_policies.json.example"
    policies = AuthPoliciesConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    context = PolicyContext(
        actor=_soul(), resource=TOOL, action="tool_call", environment={"auth_level": mode}
    )
    assert policies.evaluate(context).effect == "ALLOW"
