"""聊天輸入框的思考強度（ADR-0363 PR 7）.

- 能選哪些看真正送出去的模型：靈魂看目前在用的、自訂模型看它的基礎模型；不收的一律空的。
- 只有自己的靈魂看得到（等級會透露它用哪種模型）。
- 只送給 Claude 原生介面；其他家的請求裡沒有這一欄。
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from src.adapters.openai_to_claude import convert_openai_to_anthropic
from src.adapters.schemas import OpenAIChatRequest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.routers.effort import get_effort_levels
from src.services import effort
from src.services.dispatchers import route_family
from src.services.models.model_rules import CLAUDE_EFFORT_LEVELS

HUMAN = AgentIdentity.for_role("userA", "Base", is_human=True, capabilities=[])
OWNER = HUMAN.model_copy(update={"owned_agents": ["soulA"]})
CLAUDE = "claude-opus-5-5"


def _levels(model: str, who: AgentIdentity = OWNER) -> list[str]:
    return get_effort_levels(who, model).levels


@pytest.mark.parametrize("model", ["claude-opus-5-5", "Claude-Sonnet-5-5", "claude-haiku-5-5"])
def test_models_that_take_it_list_every_level(model: str):
    assert _levels(model) == list(CLAUDE_EFFORT_LEVELS)


@pytest.mark.parametrize(
    "model", ["claude-opus-5", "gemini-4-pro", "gpt-6-sol", "ToukaGroup", "no-such-model", ""]
)
def test_other_models_list_nothing(model: str):
    assert _levels(model) == []


def test_a_claude_behind_another_connection_lists_nothing(monkeypatch: pytest.MonkeyPatch):
    """自己接的連線走 OpenAI 相容格式，欄位帶不過去."""
    monkeypatch.setattr(route_family, "route_family", lambda _name: "custom:conn-1")
    assert _levels(CLAUDE) == []


def _target(monkeypatch: pytest.MonkeyPatch, **found: Any) -> None:
    monkeypatch.setattr(effort.agent_service, "identify_model_target", lambda _name: found)


def test_a_soul_shows_the_levels_of_the_model_it_uses_now(monkeypatch: pytest.MonkeyPatch):
    _target(monkeypatch, agent_id="soulA", is_toukasoul=True)
    brain = {"now": "Claude-Opus-5-5"}
    monkeypatch.setattr(effort, "get_active_brain", lambda _soul: brain["now"])
    assert _levels("toukasoul-soulA") == list(CLAUDE_EFFORT_LEVELS)
    brain["now"] = "gemini-4-pro"
    assert _levels("toukasoul-soulA") == []
    brain["now"] = ""
    assert _levels("toukasoul-soulA") == []


def test_someone_elses_soul_shows_nothing(monkeypatch: pytest.MonkeyPatch):
    _target(monkeypatch, agent_id="soulA", is_toukasoul=True)
    monkeypatch.setattr(effort, "get_active_brain", lambda _soul: CLAUDE)
    assert _levels("toukasoul-soulA", HUMAN) == []


def test_a_custom_model_shows_the_levels_of_its_base_model(monkeypatch: pytest.MonkeyPatch):
    _target(monkeypatch, agent_id="writer", is_custom=True)
    data = {"writer": ("", {"base_model": CLAUDE})}
    monkeypatch.setattr(
        effort.custom_model_service, "get_model_data", lambda who: data[who.agent_id]
    )
    assert _levels("writer") == list(CLAUDE_EFFORT_LEVELS)


async def test_the_list_needs_a_login():
    gate = inspect.signature(get_effort_levels, eval_str=True).parameters["identity"].annotation
    with pytest.raises(ToukaException) as refused:
        await _called(gate.__metadata__[0].dependency)
    assert refused.value.code is ErrorCode.AUTH_PERMISSION_DENIED


async def _called(gate: Any) -> None:
    found = gate(None)
    if inspect.isawaitable(found):
        await found


def _request(**fields: Any) -> OpenAIChatRequest:
    return OpenAIChatRequest(model=CLAUDE, messages=[{"role": "user", "content": "hi"}], **fields)


def test_the_choice_becomes_the_native_field():
    sent = convert_openai_to_anthropic(_request(effort="high"))
    assert sent.output_config is not None
    assert sent.output_config.effort == "high"
    assert convert_openai_to_anthropic(_request()).output_config is None


def test_it_never_leaves_for_other_vendors():
    """其他家的轉接層把請求整包倒出來再挑：這一欄不在裡面."""
    assert "effort" not in _request(effort="high").model_dump()


def test_the_field_is_short():
    with pytest.raises(ValueError, match="effort"):
        _request(effort="x" * 17)
