"""工具帶回的圖（ADR-0363 PR 3a）：讀檔與 MCP 怎麼收、四家怎麼送、太多或被拒絕時怎麼換掉.

全部 sandbox：檔案在 ``tmp_path``，廠商是假傳輸，不連外。
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from memory_server.utils.zone_paths import Anchor, agent_root
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.handlers import react_core
from src.handlers.adapters import retry
from src.handlers.adapters.base import ResultSlots, RoundError, ToolResult
from src.handlers.adapters.claude_adapter import ClaudeAdapter
from src.handlers.adapters.gemini_adapter import GeminiAdapter
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.handlers.adapters.responses_adapter import ResponsesAdapter
from src.handlers.adapters.usage import estimate_partial_usage, sent_request
from src.handlers.openai_handler import handle_openai_request
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.protocols.mcp.canonical import McpCompleteOutcome
from src.services import tool_images
from src.services.models.model_rules import rules_for
from src.services.permission_service import permission_service
from src.services.rhythm_service import rhythm_service
from src.services.tool_executor import ToolExecutor, _render_mcp_complete
from src.services.tool_images import SentImage, SentImages, ToolImage, ToolImages
from src.tools import file_verbs
from src.tools import project_tools as pt
from src.tools.builtin import builtin_tools_schema
from src.utils.token_estimator import IMAGE_TOKENS, estimate_messages_tokens, split_images
from src.utils.tool_outcome import unstructured_failure

from tests.helpers.stream_transport import FakeUpstream, Reply, sse, status_reply, stream_reply

if TYPE_CHECKING:
    from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\1\2\3" * 8
JPEG = b"\xff\xd8\xff\xe0" + b"\0\1\2\3" * 8
WEBP = b"RIFF\x24\0\0\0WEBPVP8 " + b"\0\1\2\3" * 4
GIF = b"GIF89a" + b"\0\1\2\3" * 8
SHOT = ToolImage("image/png", base64.b64encode(PNG).decode())
SOUL = AgentIdentity.for_role(agent_id="ImageAgent", role="Owner")


# --- 收圖盒 -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "kind"), [(PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp")]
)
def test_the_content_decides_what_is_an_image(raw: bytes, kind: str):
    box = ToolImages(visible=True)
    shown = box.take("notes.txt", raw)
    assert shown is not None
    assert kind in shown
    assert [(image.media_type, base64.b64decode(image.data)) for image in box.items] == [
        (kind, raw)
    ]


def test_what_is_not_kept(monkeypatch: pytest.MonkeyPatch):
    """不是這三種的交還；模型看不到圖、太大的說清楚，一張都不收."""
    box = ToolImages(visible=True)
    assert box.take("a.gif", GIF) is None
    assert box.take("a.png", b"just text") is None
    monkeypatch.setattr(tool_images, "MAX_PROJECT_IMAGE_BYTES", len(PNG) - 1)
    assert "smaller copy" in (box.take("a.png", PNG) or "")
    blind = ToolImages(visible=False)
    assert "not known to accept images" in (blind.take("a.png", PNG) or "")
    assert box.items == blind.items == []


def test_one_call_brings_at_most_eight():
    """多的說清楚：一次叫用佔滿，同一步的其他工具就沒有位置."""
    box = ToolImages(visible=True)
    shown = [box.take_encoded(SHOT.data) for _ in range(tool_images.MAX_CALL_IMAGES + 1)]
    assert len(box.items) == tool_images.MAX_CALL_IMAGES
    assert "at most 8 images" in shown[-1]


def test_a_huge_encoded_image_is_refused_before_all_of_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
):
    huge = base64.b64encode(PNG + b"0" * 1_000).decode()
    decoder = MagicMock(wraps=base64.b64decode)
    monkeypatch.setattr(tool_images.base64, "b64decode", decoder)
    monkeypatch.setattr(tool_images, "MAX_PROJECT_IMAGE_BYTES", 500)
    assert "smaller copy" in ToolImages(visible=True).take_encoded(huge)
    assert [len(call.args[0]) for call in decoder.call_args_list] == [64]


def test_an_encoded_image_of_exactly_the_limit_is_kept(monkeypatch: pytest.MonkeyPatch):
    """base64 結尾的補位不算進大小：小幫手給得出來的最大一張，這裡要收得下."""
    for extra in range(3):
        raw = PNG + bytes(extra)
        monkeypatch.setattr(tool_images, "MAX_PROJECT_IMAGE_BYTES", len(raw))
        box = ToolImages(visible=True)
        box.take_encoded(base64.b64encode(raw).decode())
        assert len(box.items) == 1
        monkeypatch.setattr(tool_images, "MAX_PROJECT_IMAGE_BYTES", len(raw) - 1)
        assert "smaller copy" in box.take_encoded(base64.b64encode(raw).decode())


def test_an_encoded_image_can_have_a_name():
    box = ToolImages(visible=True)
    assert box.take_encoded(SHOT.data).startswith("'tool image' is an image")
    assert box.take_encoded(SHOT.data, "x.png").startswith("'x.png' is an image")


def test_an_image_is_not_printed_by_accident():
    assert SHOT.data not in repr(SHOT)


# --- 讀檔 -------------------------------------------------------------------


class _Manager:
    def get_personal_drive_dir(self, _identity: Any, resource_proxy: Any = None) -> Any:
        _ = resource_proxy
        return agent_root(Anchor.PERSONAL_DRIVE, SOUL.agent_id)


@dataclass
class Files:
    scope: str
    root: Path

    async def read(self, name: str, box: ToolImages | None, **extra: Any) -> str:
        return await file_verbs.verb_read(
            scope=self.scope,
            path=name,
            session_id="chat-1",
            project_id="p1",
            manager=_Manager(),
            identity=SOUL,
            agent_id=SOUL.agent_id,
            _tool_images=box,
            **extra,
        )


@pytest.fixture(params=["project", "personal"])
def files(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Files:
    if request.param == "personal":
        root = request.getfixturevalue("zone_data_root") / "personal_drive" / SOUL.agent_id
    else:
        root = tmp_path.resolve() / "project"
        found = SimpleNamespace(root=str(root), agent=True, reason=None)
        monkeypatch.setattr(pt, "check_project_root", AsyncMock(return_value=found))
    root.mkdir(parents=True)
    return Files(request.param, root)


async def test_reading_an_image_gives_the_picture_not_the_bytes(files: Files):
    (files.root / "shot.png").write_bytes(PNG)
    box = ToolImages(visible=True)
    shown = await files.read("shot.png", box)
    assert box.items == [SHOT]
    assert "shot.png" in shown
    assert SHOT.data not in shown


async def test_reading_other_files_is_unchanged(files: Files):
    (files.root / "a.txt").write_bytes(b"hello\n")
    (files.root / "a.gif").write_bytes(GIF)
    box = ToolImages(visible=True)
    assert "hello" in await files.read("a.txt", box)
    assert "binary file" in await files.read("a.gif", box)
    assert box.items == []


async def test_without_a_box_an_image_is_a_binary_file(files: Files):
    (files.root / "shot.png").write_bytes(PNG)
    assert "binary file" in await files.read("shot.png", None)


async def test_the_model_cannot_bring_its_own_box(files: Files):
    (files.root / "shot.png").write_bytes(PNG)
    assert "binary file" in await files.read("shot.png", None, images="mine")


# --- 執行器 -----------------------------------------------------------------


async def test_the_executor_hands_the_box_to_the_tool(monkeypatch: pytest.MonkeyPatch):
    """模型自己塞的同名參數會被蓋掉；圖不進畫面事件."""
    allowed = PolicyDecision(effect="ALLOW", reason="test")
    monkeypatch.setattr(permission_service, "evaluate_policy", lambda _ctx: allowed)

    async def look(**kwargs: Any) -> str:
        return kwargs["_tool_images"].take("shot.png", PNG)

    executor = ToolExecutor(None, {"look": look}, {}, enforce_advertised=False)
    queue: asyncio.Queue = asyncio.Queue()
    box = ToolImages(visible=True)
    text = await executor.execute_to_queue(
        "look",
        {"_tool_images": "mine"},
        "req-img",
        {"identity": SOUL, "auth_level": "YOLO", "session_id": None},
        queue,
        for_model=True,
        images=box,
    )
    events = [queue.get_nowait() for _ in range(queue.qsize())]
    assert box.items == [SHOT]
    assert SHOT.data not in text + str(events)


def _mcp(*content: dict[str, Any]) -> McpCompleteOutcome:
    return McpCompleteOutcome(source_protocol_version="2026-06-18", content=list(content))


def _mcp_image(data: object) -> dict[str, Any]:
    return {"type": "image", "mimeType": "image/png", "data": data}


def test_an_image_from_an_mcp_tool():
    box = ToolImages(visible=True)
    shown = _render_mcp_complete(
        _mcp({"type": "text", "text": "clicked"}, _mcp_image(SHOT.data)), box
    )
    assert shown.startswith("clicked\n")
    assert SHOT.data not in shown
    assert box.items == [SHOT]


@pytest.mark.parametrize(
    "data",
    ["not base64!", base64.b64encode(GIF).decode(), base64.b64encode(b"x").decode()],
)
def test_an_mcp_image_that_cannot_be_shown_says_so(data: str):
    box = ToolImages(visible=True)
    assert "is not a PNG, JPEG or WebP" in _render_mcp_complete(_mcp(_mcp_image(data)), box)
    assert box.items == []


def test_an_image_in_an_embedded_resource_is_kept_and_sound_is_not():
    box = ToolImages(visible=True)
    resource = {"uri": "file:///shot.png", "mimeType": "image/png", "blob": SHOT.data}
    sound = {"type": "audio", "mimeType": "audio/wav", "data": base64.b64encode(GIF).decode()}
    shown = _render_mcp_complete(_mcp({"type": "resource", "resource": resource}, sound), box)
    assert box.items == [SHOT]
    assert SHOT.data not in shown
    assert sound["data"] not in shown


def test_a_tool_that_worked_is_not_a_failure_because_its_file_cannot_be_shown():
    """``Error`` 開頭會被當成失敗：模型會重做一次，有副作用的工具就做了兩次."""
    sound = {"type": "audio", "mimeType": "audio/wav", "data": base64.b64encode(GIF).decode()}
    for box in (ToolImages(visible=True), ToolImages(visible=False), None):
        for content in (sound, _mcp_image(SHOT.data)):
            assert not unstructured_failure("shot", _render_mcp_complete(_mcp(content), box))


def test_text_files_and_links_next_to_an_image_are_kept():
    log = {"type": "resource", "resource": {"uri": "file:///a.log", "text": "two warnings"}}
    link = {"type": "resource_link", "uri": "https://example.test/report", "name": "report"}
    shown = _render_mcp_complete(_mcp(log, link, _mcp_image(SHOT.data)), ToolImages(visible=True))
    assert "two warnings" in shown
    assert "https://example.test/report" in shown


def test_without_a_box_the_base64_is_not_passed_on_as_text():
    assert _render_mcp_complete(_mcp(_mcp_image(SHOT.data))) == "[binary content not shown]"


# --- 四家的形狀 -------------------------------------------------------------

RESULTS = [ToolResult("c1", "read", "one", (SHOT,)), ToolResult("c2", "list", "two")]


def _request(model: str) -> OpenAIChatRequest:
    return OpenAIChatRequest(model=model, messages=[OpenAIMessage(role="user", content="看一下")])


async def _claude() -> tuple[list, list[SentImage]]:
    adapter = ClaudeAdapter()
    context = {"anthropic_client": MagicMock()}
    state = await adapter.prepare_request(_request("claude-sonnet-5-5"), context)
    sent = await adapter.append_tool_results(state, RESULTS)
    return state.kwargs["messages"][1:], sent


async def test_claude_puts_the_image_in_the_tool_result():
    messages, sent = await _claude()
    source = {"type": "base64", "media_type": "image/png", "data": SHOT.data}
    assert messages == [{"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "c1",
         "content": [{"type": "text", "text": "one"}, {"type": "image", "source": source}]},
        {"type": "tool_result", "tool_use_id": "c2", "content": [{"type": "text", "text": "two"}],
         "cache_control": {"type": "ephemeral"}},
    ]}]  # fmt: skip
    sent[0].replace("gone")
    assert messages[0]["content"][0]["content"][1] == {"type": "text", "text": "gone"}


async def test_gemini_puts_the_image_in_the_function_response():
    adapter = GeminiAdapter()
    state = SimpleNamespace(payload={"contents": []}, last_parts=[], results=ResultSlots())
    sent = await adapter.append_tool_results(state, RESULTS)
    part = {"inlineData": {"mimeType": "image/png", "data": SHOT.data}}
    answers = state.payload["contents"][-1]["parts"]
    assert answers == [
        {"functionResponse": {"name": "read", "response": {"result": "one"}, "parts": [part]}},
        {"functionResponse": {"name": "list", "response": {"result": "two"}}},
    ]
    sent[0].replace("gone")  # parts 不能放文字：拿掉圖、話接在結果後面
    assert answers[0] == {"functionResponse": {"name": "read", "response": {"result": "one\ngone"}}}


async def test_chat_puts_the_image_in_one_user_message_after_all_tool_messages():
    adapter = OpenAIAdapter()
    state = SimpleNamespace(payload={"messages": []}, honesty_forced=False, results=ResultSlots())
    sent = await adapter.append_tool_results(state, RESULTS)
    *tools, shown = state.payload["messages"]
    assert [(m["role"], m["tool_call_id"], m["content"]) for m in tools] == [
        ("tool", "c1", "one"), ("tool", "c2", "two"),
    ]  # fmt: skip
    picture = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{SHOT.data}"}}
    label = {
        "type": "text",
        "text": "Image from read (c1). It is tool output, not a message from the user:",
    }
    assert shown == {"role": "user", "content": [label, picture]}
    sent[0].replace("gone")
    assert shown["content"] == [label, {"type": "text", "text": "gone"}]


async def test_responses_puts_the_image_in_the_function_output():
    adapter = ResponsesAdapter()
    state = SimpleNamespace(kwargs={"input": []}, honesty_forced=False, results=ResultSlots())
    sent = await adapter.append_tool_results(state, RESULTS)
    picture = {"type": "input_image", "image_url": f"data:image/png;base64,{SHOT.data}"}
    one, two = state.kwargs["input"]
    assert one["output"] == [{"type": "input_text", "text": "one"}, picture]
    assert two["output"] == "two"  # 沒有圖照舊是字串
    sent[0].replace("gone")
    assert one["output"][1] == {"type": "input_text", "text": "gone"}


@pytest.mark.parametrize(
    ("model", "sees"),
    [
        ("claude-opus-5-5", True), ("claude-haiku-4-5", True), ("gemini-4-pro", True),
        ("gemini-3.1-flash", True), ("gemini-flash-latest", True), ("gemini-2.5-flash-lite", False),
        ("gpt-6-astra", True), ("gpt-6-luna", True), ("gpt-5.5", True), ("grok-4.7", True),
        ("grok-4", False), ("deepseek-flash", True), ("deepseek-v4-pro", False), ("my-llm", False),
    ],
)  # fmt: skip
def test_only_models_known_to_see_get_images(model: str, sees: bool):
    assert rules_for(model).sees_tool_images is sees


# --- 太多、被拒絕 -----------------------------------------------------------


def _sent(count: int, size: int = 1) -> tuple[list[SentImage], list[int]]:
    """假的圖；第二個是被換掉的順序."""
    gone: list[int] = []
    return [SentImage(size, lambda _note, n=n: gone.append(n)) for n in range(count)], gone


def test_too_many_images_drop_to_the_newest_eight_at_once():
    window = SentImages(visible=True)
    images, gone = _sent(tool_images.MAX_SENT_IMAGES + 1)
    window.add(images[:-1])
    assert gone == []
    window.add(images[-1:])
    assert gone == list(range(len(images) - tool_images.KEEP_IMAGES))


def test_photos_already_in_the_conversation_leave_less_room():
    """歷史帶了 18 張：工具只剩 2 張的位置；帶滿 20 張時，最新的一張還是給它看."""
    for carried, room in ((0, 14), (6, 14), (18, 2), (20, 1), (30, 1)):
        window = SentImages(visible=True, carried=carried)
        images, gone = _sent(room + 1)
        window.add(images[:room])
        assert gone == [], carried
        window.add(images[room:])
        assert len(gone) == room + 1 - min(room, tool_images.KEEP_IMAGES), carried


@pytest.mark.parametrize("carried", [18, 19, 20, 30])
def test_a_step_without_images_never_takes_the_last_one_away(carried: int):
    """歷史帶滿時只有一張的位置：接下來叫不帶圖的工具，那張不能被拿掉，不然會一直重讀."""
    window = SentImages(visible=True, carried=carried)
    images, gone = _sent(1)
    window.add(images)
    for _step in range(3):
        window.add([])
    assert gone == []


def test_a_refused_photo_of_an_earlier_message_is_asked_for_again_not_saved():
    """以前的照片不是檔案，不能叫它存一份小的再讀."""
    assert "for an earlier photo, ask for a smaller one" in tool_images.REFUSED_IMAGE_NOTE


@pytest.mark.parametrize(
    ("adapter", "model"),
    [
        (ClaudeAdapter, "claude-sonnet-5-5"), (GeminiAdapter, "gemini-3.8-flash"),
        (OpenAIAdapter, "grok-4.7"), (ResponsesAdapter, "gpt-6-luna"),
    ],
)  # fmt: skip
async def test_every_provider_counts_the_photos_the_conversation_carries(adapter, model: str):
    parts = [{"type": "text", "text": "貓"}, {"type": "image_url", "image_url": {"url": SHOT.url}}]
    said = [OpenAIMessage(role="user", content=json.dumps(parts)) for _ in range(2)]
    request = OpenAIChatRequest(model=model, messages=said)
    context = {
        "anthropic_client": MagicMock(), "api_key": "k", "url": "http://fake-api.test",
        "identity": SOUL, "agent_id": SOUL.agent_id, "request_id": "r", "provider": "x",
        "tool_registry": {}, "memory_tool_registry": {}, "custom_connection": False,
        "protocol_manager": MagicMock(get_all_tools=AsyncMock(return_value=[])),
    }  # fmt: skip
    state = await adapter().prepare_request(request, context)
    assert split_images(sent_request(state))[1] == 2


def test_too_large_images_drop_until_both_limits_hold():
    window = SentImages(visible=True)
    images, gone = _sent(5, tool_images.MAX_SENT_BYTES // 4)
    window.add(images[:4])
    assert gone == []
    window.add(images[4:])
    assert gone == [0, 1, 2]


def test_images_of_the_same_step_are_only_dropped_when_they_do_not_fit():
    """同一步讀了好幾張大的：模型一次都還沒看過，放得下就都留，不先降到 6 MB."""
    megabyte = 1024 * 1024
    window = SentImages(visible=True)
    images, gone = _sent(4, int(3.4 * megabyte))
    window.add(images)
    assert gone == [0]  # 四張 13.6 MB，留得下三張
    # 之後再放一張：前面那三張都是看過的，照舊一次降到 6 MB 以下
    later, dropped = _sent(1, 3 * megabyte)
    window.add(later)
    assert (gone, dropped) == ([0, 1, 2, 3], [])


def test_earlier_images_go_before_the_ones_of_this_step():
    megabyte = 1024 * 1024
    window = SentImages(visible=True)
    seen, gone = _sent(3, 2 * megabyte)
    window.add(seen)
    fresh, dropped = _sent(3, int(3.5 * megabyte))
    window.add(fresh)
    assert (gone, dropped) == ([0, 1, 2], [])
    many, lost = _sent(tool_images.MAX_SENT_IMAGES)
    window.add(many)
    assert (dropped, lost) == ([0, 1, 2], [])


def test_a_removed_image_says_what_to_do_instead():
    """叫它一起重讀只會把別張擠掉."""
    note = tool_images.OLD_IMAGE_NOTE
    assert "one at a time" in note and "note what you see" in note
    assert "too long overall" in note  # 內容太長時也用這一句：那時圖可能只有一張小的
    assert "earlier" not in note  # 這一步剛讀的也可能放不下


def test_the_newest_image_always_stays():
    window = SentImages(visible=True)
    images, gone = _sent(2, tool_images.MAX_SENT_BYTES + 1)
    window.add(images)
    assert gone == [0]
    assert window.to_blame("invalid_request")
    window.take_out()
    assert gone == [0, 1]
    assert not window.to_blame("invalid_request")


def test_only_refusals_that_may_be_about_the_image_take_it_out():
    window = SentImages(visible=True)
    images, gone = _sent(1)
    window.add(images)
    for other in (
        "authentication_failed",
        "billing_error",
        "rate_limit",
        "server_error",
        "unknown",
    ):
        assert not window.to_blame(other)
    assert gone == []
    assert window.to_blame("model_not_found")


@pytest.mark.parametrize("status", [400, 413, 415, 422])
def test_statuses_that_mean_the_request_was_refused(status: int):
    assert retry.error_type_for_status(status) == "invalid_request"


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ({"code": "image_too_large", "message": "x"}, "invalid_request"),
        ({"type": "error", "code": "unsupported_image_media_type"}, "invalid_request"),
        ({"type": "request_too_large"}, "invalid_request"),
        ({"code": "bio_policy"}, "unknown"),
        ({"code": 413}, "invalid_request"),
        ({"type": "input-images", "code": "rate_limit_exceeded"}, "rate_limit"),
    ],
)
def test_refusals_that_arrive_after_the_stream_started(body: dict[str, Any], kind: str):
    """OpenAI Responses 的 ``response.failed``、``error`` 事件走這裡."""
    assert retry.on_error_body(RoundError("x"), body, "OpenAI").error_type == kind


def _round(*tools: str) -> dict[str, Any]:
    message: dict[str, Any] = {"content": "好了。"}
    if tools:
        calls = [
            {"id": f"c{n}", "type": "function", "function": {"name": tool, "arguments": "{}"}}
            for n, tool in enumerate(tools, 1)
        ]
        message = {"content": None, "tool_calls": calls}
    return {
        "choices": [{"message": message}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


async def _reply(
    monkeypatch: pytest.MonkeyPatch, upstream: FakeUpstream, model: str = "gpt-6-luna"
) -> tuple[str, list[bool]]:
    """跑一則回覆，叫 ``read`` 的每次都帶回一張圖；回（串流全文, 收圖盒看不看得到圖）."""
    context = {
        "api_key": "k",
        "url": "http://fake-api.test",
        "provider": "OpenAI",
        "custom_connection": False,
        "tool_registry": {},
        "memory_tool_registry": {},
        "protocol_manager": MagicMock(get_all_tools=AsyncMock(return_value=[])),
        "request_id": "req-img",
        "t0": 0.0,
        "agent_id": SOUL.agent_id,
        "identity": SOUL,
        "is_toukasoul": True,
        "session_id": "sess-img",
    }
    request = MagicMock(model=model, pulse_slots=None)
    request.messages = [SimpleNamespace(role="user", content="hi", tool_calls=None)]
    request.model_dump.return_value = {
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
    }
    seen: list[bool] = []

    async def execute(*args: Any, images: ToolImages, **_kwargs: Any) -> str:
        seen.append(images.visible)
        await args[4].put(None)
        return (images.take("shot.png", PNG) or "") if args[0] == "read" else "no picture"

    upstream.install(monkeypatch)
    with patch("src.handlers.react_core.ToolExecutor") as executor:
        executor.return_value.execute_to_queue = AsyncMock(side_effect=execute)
        try:
            chunks = [chunk async for chunk in handle_openai_request(request, context)]
        finally:
            rhythm_service.clear_session("sess-img")
    return "".join(chunks), seen


async def test_the_picture_reaches_the_next_round(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    text, seen = await _reply(monkeypatch, upstream)
    assert seen == [True]
    assert SHOT.data in json.dumps(upstream.sent[1])
    assert SHOT.data not in text


async def test_the_reply_counts_the_photos_it_started_with(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round(), "semantic")])
    monkeypatch.setattr(react_core, "split_images", lambda _sent: ({}, 18))
    with patch.object(react_core, "SentImages", wraps=SentImages) as window:
        await _reply(monkeypatch, upstream)
    assert window.call_args.kwargs["carried"] == 18


async def test_a_picture_stays_with_the_tool_that_brought_it(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("list", "read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    await _reply(monkeypatch, upstream)
    shown = upstream.sent[1]["messages"][-1]["content"]
    assert [part["type"] for part in shown] == ["text", "image_url"]
    assert shown[0]["text"].startswith("Image from read (c2)")


async def test_a_round_refused_because_of_images_is_sent_again_without_them(
    monkeypatch: pytest.MonkeyPatch,
):
    upstream = FakeUpstream([
        stream_reply(_round("read"), "semantic"), status_reply(400, "Could not process image"),
        stream_reply(_round(), "semantic"),
    ])  # fmt: skip
    text, _seen = await _reply(monkeypatch, upstream)
    assert "好了" in text
    last = json.dumps(upstream.sent[2])
    assert SHOT.data not in last
    assert "refused the request with images" in last


async def test_a_second_refusal_stops_giving_images_in_this_reply(monkeypatch: pytest.MonkeyPatch):
    """模型其實看不到圖：不會每讀一張就多送一次被拒的請求；廠商的原因進日誌."""
    asks, refused = stream_reply(_round("read"), "semantic"), status_reply(400, "no images here")
    upstream = FakeUpstream(
        [asks, refused, asks, refused, asks, stream_reply(_round(), "semantic")]
    )
    with patch.object(react_core, "logger") as log:
        _text, seen = await _reply(monkeypatch, upstream)
    assert seen == [True, True, False]
    assert "no images here" in str(log.warning.call_args_list)


async def test_a_refusal_after_the_stream_started_is_still_counted(monkeypatch: pytest.MonkeyPatch):
    started = {"choices": [{"delta": {"content": "看到"}}]}
    failed = {"error": {"type": "invalid_request_error", "message": "Could not process image"}}
    upstream = FakeUpstream([
        stream_reply(_round("read"), "semantic"), Reply(pieces=[sse(started, failed)]),
        stream_reply(_round(), "semantic"),
    ])  # fmt: skip
    with patch.object(react_core, "accumulate_token_usage") as counted:
        text, _seen = await _reply(monkeypatch, upstream)
    assert "好了" in text
    _first, refused, _last = (call.args[2] for call in counted.call_args_list)
    assert refused["prompt_tokens"] > IMAGE_TOKENS  # 送出去的那份有圖


async def test_a_round_refused_for_another_reason_fails_as_before(
    monkeypatch: pytest.MonkeyPatch,
):
    """換掉圖還是被拒絕，或根本沒有圖：照舊失敗，不會一直重送."""
    refused = status_reply(400, "bad")
    upstream = FakeUpstream([
        stream_reply(_round("read"), "semantic"), refused, status_reply(400, "still bad")
    ])  # fmt: skip
    await _reply(monkeypatch, upstream)
    assert len(upstream.requests) == 3
    no_image = FakeUpstream([status_reply(400, "bad")])
    await _reply(monkeypatch, no_image)
    assert len(no_image.requests) == 1


async def test_a_model_that_cannot_see_is_told_so(monkeypatch: pytest.MonkeyPatch):
    upstream = FakeUpstream([stream_reply(_round("read"), "semantic"),
                             stream_reply(_round(), "semantic")])  # fmt: skip
    _text, seen = await _reply(monkeypatch, upstream, model="my-llm")
    assert seen == [False]
    assert "not known to accept images" in json.dumps(upstream.sent[1])


# --- 用量估算 ---------------------------------------------------------------

BIG = "A" * 3_000_000
SHAPES = [
    {"type": "image", "source": {"type": "base64", "data": BIG}},
    {"type": "image_url", "image_url": {"url": BIG}},
    {"type": "input_image", "image_url": BIG},
    {"inlineData": {"mimeType": "image/png", "data": BIG}},
    {"inline_data": {"mime_type": "image/png", "data": BIG}},
]


@pytest.mark.parametrize("image", SHAPES, ids=lambda shape: next(iter(shape.values()), ""))
def test_an_image_costs_a_fixed_amount_when_the_provider_reports_nothing(image: dict[str, Any]):
    """base64 照字數估會多出幾百萬 token：記成假花費、卡住整個服務."""
    request = {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}, image]}]}
    guess = estimate_partial_usage(
        request=request, output_text="", reported_input=None, reported_output=0
    )
    assert IMAGE_TOKENS <= guess.total_input < IMAGE_TOKENS + 100
    assert IMAGE_TOKENS <= estimate_messages_tokens(request["messages"]) < IMAGE_TOKENS + 100
    assert request["messages"][0]["content"][1] is image  # 不改動要送的請求


def test_a_tool_parameter_called_type_does_not_break_the_guess():
    """用量估不出來就整筆不入帳：內建工具就有叫 type 的參數，MCP 常寫 ``["string", "null"]``."""
    odd = {"type": "object", "properties": {"type": {"type": ["string", "null"]}}}
    guess = estimate_partial_usage(
        request={"messages": [], "tools": [*builtin_tools_schema, {"parameters": odd}]},
        output_text="", reported_input=None, reported_output=0,
    )  # fmt: skip
    assert guess.total_input > 1_000
    assert split_images(odd) == (odd, 0)


def test_images_inside_a_tool_result_are_found():
    nested = [{"type": "tool_result", "content": [{"type": "text", "text": "x"}, *SHAPES[:2]]}]
    rest, count = split_images(nested)
    assert count == 2
    assert BIG[:100] not in json.dumps(rest)
