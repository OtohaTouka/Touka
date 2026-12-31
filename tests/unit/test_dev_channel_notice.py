"""開發者通道的公告提醒（ADR-0335）：有沒看的公告才附一行、只有則數、只在這一次請求.

全部離線：替身 store、凍結時鐘、無痕的 continuity（不讀 session）。
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from src.adapters.openai_to_claude import convert_openai_to_anthropic
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import dev_channel as layer_module
from src.middleware.layers.dev_channel import DevChannelLayer
from src.middleware.layers.environment_notice import EnvironmentChangesLayer
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.services import continuity_service as cs
from src.services.prompt_blocks import (
    CONTINUITY,
    DEV_CHANNEL_NOTICE,
    HOOK_OUTPUT,
    REQUEST_TAIL_TAGS,
    wrap_block,
)
from src.services.proxy_service import pipeline

SOUL = AgentIdentity.for_role("Hana", "Owner")
TOOL = {"type": "function", "function": {"name": "dev_channel", "parameters": {}}}
OPEN = f"<{DEV_CHANNEL_NOTICE}>"


@pytest.fixture
def unread(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"Hana": 2}
    store = MagicMock()
    store.unread_count.side_effect = lambda identity: counts.get(identity.agent_id, 0)
    monkeypatch.setattr(layer_module, "get_dev_channel_store", lambda: store)
    return counts


def _request(last: Any = "hi", *, tools: list[dict[str, Any]] | None = None) -> OpenAIChatRequest:
    request = OpenAIChatRequest(
        model="claude-sonnet-4-5",
        messages=[
            OpenAIMessage(role="system", content="<persona>\nP\n</persona>"),
            OpenAIMessage(role="user", content=last),
        ],
    )
    request.tools = [TOOL] if tools is None else tools
    return request


def _ctx(**overrides: Any) -> PipelineContext:
    ctx = PipelineContext(identity=SOUL)
    ctx["agent_id"] = "Hana"
    ctx["advertised_tools"] = AdvertisedTools(native=frozenset({"dev_channel"}))
    for key, value in overrides.items():
        ctx[key] = value
    return ctx


def _last_text(request: OpenAIChatRequest) -> str:
    content = request.messages[-1].content
    return content if isinstance(content, str) else json.dumps(content)


@pytest.mark.asyncio
async def test_one_line_with_only_the_count(unread: dict[str, int]) -> None:
    request = _request()
    await DevChannelLayer().process(request, _ctx())
    text = _last_text(request)
    assert text.startswith("hi\n\n" + OPEN)
    assert "2 unread announcements" in text
    assert text.count(OPEN) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_kwargs", "ctx_kwargs", "counts"),
    [
        ({}, {}, {"Hana": 0}),
        # 請求自己帶了同名工具（_request 預設），但伺服器這一輪沒列：不附
        ({}, {"advertised_tools": AdvertisedTools()}, None),
        ({}, {"advertised_tools": None}, None),
        ({}, {"subagent_run": True}, None),
        ({"last": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}, {}, None),
    ],
)
async def test_no_notice(
    unread: dict[str, int],
    request_kwargs: dict[str, Any],
    ctx_kwargs: dict[str, Any],
    counts: dict[str, int] | None,
) -> None:
    if counts is not None:
        unread.clear()
        unread.update(counts)
    request = _request(**request_kwargs)
    before = _last_text(request)
    await DevChannelLayer().process(request, _ctx(**ctx_kwargs))
    assert _last_text(request) == before


@pytest.mark.asyncio
async def test_a_broken_store_never_breaks_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> None:
        raise OSError("disk")

    monkeypatch.setattr(layer_module, "get_dev_channel_store", _boom)
    request = _request()
    await DevChannelLayer().process(request, _ctx())
    assert _last_text(request) == "hi"


def test_only_the_changed_settings_come_after_it() -> None:
    """最後一層是「設定改過了」（ADR-0397）：固定說明寫的是「最尾端」."""
    assert [type(one) for one in pipeline.layers[-2:]] == [DevChannelLayer, EnvironmentChangesLayer]


def test_it_is_a_request_tail_block() -> None:
    assert DEV_CHANNEL_NOTICE in REQUEST_TAIL_TAGS


@pytest.mark.asyncio
async def test_cache_breakpoint_stays_before_all_tail_blocks(
    unread: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """continuity、hook 輸出、提醒都接在尾端時，斷點仍打在使用者原文。"""
    monkeypatch.setattr(cs, "get_current_epoch", lambda: 1_760_500_000.0)
    request = _request("look\n\n" + wrap_block(HOOK_OUTPUT, "note"))
    await cs.inject_continuity(request, PipelineContext(incognito=True), SOUL)
    await DevChannelLayer().process(request, _ctx())
    blocks = list(convert_openai_to_anthropic(request).messages[-1].content)
    assert blocks[0] == {"type": "text", "text": "look", "cache_control": {"type": "ephemeral"}}
    tail = "".join(b["text"] for b in blocks[1:])
    assert not any("cache_control" in b for b in blocks[1:])
    assert f"<{HOOK_OUTPUT}>" in tail
    assert f"<{CONTINUITY}>" in tail
    assert tail.endswith(f"</{DEV_CHANNEL_NOTICE}>")
