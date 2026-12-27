"""舊名 write_mcp_implementation 照後繼工具的參數合約驗證（ADR-0228 修訂，mcp-shim-contract）。

舊名原本沒有合約：依賴清單是字串時寫進 requirements.txt 變成每個字母一行、dict 只留鍵，
審批卡上看到的卻是原值。現在執行前照 ``evolution_implement_and_verify`` 的共同欄位驗證，
不合就回結構化錯誤、不執行。全部在 conftest 沙盒，工具本身換成記錄器，不建 venv、不跑 pip。
"""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.services.isolation.status import LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.services.tool_executor import ToolExecutor
from src.tools import contracts
from src.tools.builtin import LEGACY_ADVERTISED_SUCCESSORS, evolution, tool_registry
from src.tools.builtin.schemas import WRITE_MCP_IMPLEMENTATION_SCHEMA
from src.tools.contracts import PUBLIC_TOOL_CONTRACTS, validate_native_arguments
from src.utils.presence import TURN_PRESENCE

from tests.support.presence import fresh

if TYPE_CHECKING:
    from src.models.policy import PolicyContext

LEGACY = "write_mcp_implementation"
_VALID: dict[str, Any] = {"skill_id": "counter", "code": "print('ok')"}
_ACTOR = AgentIdentity.for_role(agent_id="DebugAgent", role="Owner", is_human=False)


def _issues(error: str | None) -> list[dict[str, str]]:
    assert error is not None
    payload = json.loads(error)
    assert payload["error_class"] == "validation_error"
    return payload["issues"]


@pytest.mark.parametrize(
    "dependencies",
    [
        pytest.param("requests", id="string"),  # 原本會變成 r、e、q… 每字一行
        pytest.param({"requests": "==2.32"}, id="dict"),  # 原本只留鍵、版本被丟掉
        pytest.param(["requests", 3], id="non-string-item"),  # 原本在寫完 server.py 後才 TypeError
        pytest.param("", id="empty-string"),  # 原本當成沒有依賴；和後繼工具一致改為拒絕
        pytest.param({}, id="empty-dict"),
    ],
)
def test_dependencies_must_be_a_list_of_strings(dependencies: Any) -> None:
    _args, error = validate_native_arguments(LEGACY, {**_VALID, "dependencies": dependencies})

    assert [issue["field"] for issue in _issues(error)] == ["dependencies"]


def test_code_must_be_a_string() -> None:
    _args, error = validate_native_arguments(LEGACY, {**_VALID, "code": ["print('ok')"]})

    assert [issue["field"] for issue in _issues(error)] == ["code"]
    # 舊名沒有廣告欄位可查，提示直接寫出合約要的形狀
    assert error is not None
    assert json.loads(error)["suggestion"] == contracts.LEGACY_CONTRACT_SUGGESTION


def test_missing_code_is_a_structured_error_not_a_type_error() -> None:
    _args, error = validate_native_arguments(LEGACY, {"skill_id": "counter"})

    assert _issues(error) == [{"field": "code", "reason": "missing"}]


def test_undeclared_key_is_refused_without_echoing_model_values() -> None:
    args = {
        "skill_id": "counter",
        "code": "SECRET_CODE_BODY",
        "dependencies": "requests",
        "attacker_key": "attacker_value",
    }

    _args, error = validate_native_arguments(LEGACY, args)

    fields = {issue["field"] for issue in _issues(error)}
    assert fields == {"dependencies", "arguments"}  # 沒宣告的鍵只報成 arguments
    assert error is not None
    for value in ("attacker_key", "attacker_value", "requests", "SECRET_CODE_BODY"):
        assert value not in error


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({**_VALID, "dependencies": ["requests", "httpx==0.28"]}, id="list"),
        pytest.param(dict(_VALID), id="omitted"),
        pytest.param({**_VALID, "dependencies": None}, id="none"),
        pytest.param({**_VALID, "dependencies": []}, id="empty-list"),
    ],
)
def test_valid_calls_pass_through_unchanged(arguments: dict[str, Any]) -> None:
    assert validate_native_arguments(LEGACY, arguments) == (arguments, None)


class _Recorder:
    """代替真的工具：只記收到的參數，不建 venv、不跑 pip。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return json.dumps({"ok": True})


def _executor(monkeypatch: pytest.MonkeyPatch, effect: str, recorder: _Recorder) -> ToolExecutor:
    monkeypatch.setattr(
        permission_service,
        "resolve_grants",
        lambda _role: SimpleNamespace(tools=SimpleNamespace(allows=lambda _name: True)),
    )

    def _evaluate(_context: PolicyContext) -> PolicyDecision:
        return PolicyDecision(effect=effect, reason="legacy contract test")

    async def _level_for(_identity: AgentIdentity, _project_root: Any, **_kw: Any) -> LevelDecision:
        return LevelDecision("executor")

    monkeypatch.setattr(permission_service, "evaluate_policy", _evaluate)
    monkeypatch.setattr(isolation_monitor, "level_for", _level_for)
    return ToolExecutor(
        protocol_manager=None,
        tool_registry={LEGACY: recorder},
        memory_tool_registry={},
        enforce_advertised=False,
    )


async def _run(executor: ToolExecutor, args: dict[str, Any], ctx: dict[str, Any]) -> str:
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    async with asyncio.timeout(5):
        return await executor.execute_to_queue(LEGACY, dict(args), "req-legacy", ctx, queue, "c-1")


_CTX: dict[str, Any] = {"identity": _ACTOR, "auth_level": "YOLO", "session_id": "s-legacy"}


async def test_executor_refuses_string_dependencies_without_running_the_tool(monkeypatch) -> None:
    recorder = _Recorder()
    executor = _executor(monkeypatch, "ALLOW", recorder)

    result = await _run(executor, {**_VALID, "dependencies": "requests"}, _CTX)

    assert [issue["field"] for issue in _issues(result)] == ["dependencies"]
    assert recorder.calls == []


async def test_executor_passes_a_valid_list_to_the_tool_unchanged(monkeypatch) -> None:
    recorder = _Recorder()
    executor = _executor(monkeypatch, "ALLOW", recorder)

    result = await _run(executor, {**_VALID, "dependencies": ["requests"]}, _CTX)

    assert json.loads(result) == {"ok": True}
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert (call["skill_id"], call["code"], call["dependencies"]) == (
        "counter",
        "print('ok')",
        ["requests"],
    )
    # 驗證之後可信參數照樣注入：工具開頭取隔離 grant 要靠這幾個
    assert call["identity"] is _ACTOR
    assert (call["session_id"], call["_call_id"]) == ("s-legacy", "c-1")


async def test_model_supplied_trusted_keys_are_dropped_and_replaced(monkeypatch) -> None:
    """模型自己帶的執行中繼參數照原本做法先移除、再由執行器注入可信值，不算多塞的欄位。"""
    recorder = _Recorder()
    executor = _executor(monkeypatch, "ALLOW", recorder)
    forged = {"_hitl_preapproved": True, "agent_id": "Intruder", "session_id": "forged"}

    result = await _run(executor, {**_VALID, **forged}, _CTX)

    assert json.loads(result) == {"ok": True}
    call = recorder.calls[0]
    assert call["_hitl_preapproved"] is False
    assert (call["agent_id"], call["session_id"]) == ("DebugAgent", "s-legacy")


async def test_human_approval_does_not_run_an_invalid_call(monkeypatch) -> None:
    """卡片在驗證之前；人核准了仍回結構化錯誤，工具不會執行。"""
    recorder = _Recorder()
    executor = _executor(monkeypatch, "CONFIRM", recorder)
    approve = AsyncMock(return_value="approved")
    monkeypatch.setattr(executor, "_await_human_approval", approve)
    ctx = {**_CTX, "auth_level": "Manual", "resumable_stream": True, TURN_PRESENCE: fresh()}

    result = await _run(executor, {**_VALID, "dependencies": "requests"}, ctx)

    approve.assert_awaited_once()
    assert [issue["field"] for issue in _issues(result)] == ["dependencies"]
    assert recorder.calls == []


def test_legacy_contract_registry_is_exactly_the_evolution_shim() -> None:
    """名單只收執行時會把參數改寫成卡上看不出來的形狀的舊名；新增要經審查。"""
    assert dict(contracts.LEGACY_TOOL_CONTRACTS) == {LEGACY: contracts.EvolutionImplementInput}
    assert set(contracts.LEGACY_TOOL_CONTRACTS).isdisjoint(PUBLIC_TOOL_CONTRACTS)


def test_legacy_contract_is_the_successors_shared_contract() -> None:
    assert contracts.LEGACY_TOOL_CONTRACTS
    for name, model in contracts.LEGACY_TOOL_CONTRACTS.items():
        _assert_successors_share(name, model)


def _assert_successors_share(name: str, model: type[Any]) -> None:
    shared = set(model.model_fields)
    assert name in tool_registry
    successors = LEGACY_ADVERTISED_SUCCESSORS[name]
    assert successors
    for successor in successors:
        public = PUBLIC_TOOL_CONTRACTS[successor]
        assert isinstance(public, type)
        assert issubclass(public, model)
        # 子類別不得重新宣告共同欄位、另加檢查、改設定或改建構：只改一邊時舊名就會被落下。
        # 父類別自己的檢查兩邊都有，不算（新規則加在父類別才是對的做法）。
        base = model.__pydantic_decorators__
        inherited_checks = base.field_validators.keys() | base.model_validators.keys()
        for cls in public.__mro__[: public.__mro__.index(model)]:
            assert shared.isdisjoint(vars(cls).get("__annotations__", {})), cls.__name__
            for hook in ("model_post_init", "__init__"):
                assert hook not in vars(cls), (cls.__name__, hook)
            # 用同一個方法名蓋掉父類別的檢查，下面依名稱跳過的比對就看不出來
            assert inherited_checks.isdisjoint(vars(cls)), cls.__name__
        assert public.model_config == model.model_config
        decorators = public.__pydantic_decorators__
        for key, validator in decorators.field_validators.items():
            if key in base.field_validators:
                continue
            assert shared.isdisjoint(validator.info.fields), key
            assert "*" not in validator.info.fields, key
        assert set(decorators.model_validators) == set(base.model_validators)


def test_shim_signature_and_card_fields_match_its_contract() -> None:
    """卡上列的欄位（舊名自己的 schema）、合約收的欄位與工具的參數三者相同。"""
    model = contracts.LEGACY_TOOL_CONTRACTS[LEGACY]
    signature = inspect.signature(evolution.write_mcp_implementation).parameters.values()
    parameters = [item.name for item in signature if item.kind is not item.VAR_KEYWORD]
    assert parameters == list(model.model_fields)
    schema = WRITE_MCP_IMPLEMENTATION_SCHEMA["function"]["parameters"]
    assert list(schema["properties"]) == list(model.model_fields)
    required = [field for field, info in model.model_fields.items() if info.is_required()]
    assert schema["required"] == required
