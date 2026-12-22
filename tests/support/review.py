"""審查員測試共用的假模型、審查請求與互審接縫（ADR-0360 決定 8）。

審查員的介面變了，大多只改這裡（測試自己指定的欄位改名時，那些檔仍要改）：2026-12-10 換一個
參數，各檔自己組的請求就讓 53 個測試一起壞。
需要特別行為（卡住、思考時按停止）的檔繼承 ``FakeCompleter``，覆寫 ``reply``。
"""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.services.auto_reviewer import BreakerCell, ReviewRequest
from src.services.completion import CompletionResult, complete_once

if TYPE_CHECKING:
    from src.services.auto_reviewer import AutoReviewer, CommandReviewer

REVIEW_ALLOW = '{"verdict": "allow", "reason": "the user asked for it"}'
HANG = object()  # 當成答案放進 FakeCompleter：一直不回，測逾時
_MODEL_CALL = inspect.signature(complete_once)


def answered(text: str, **fields: Any) -> CompletionResult:
    """模型正常答完的結果；``fields`` 換掉其他欄位（例如 ``error``、``usage``）。"""
    defaults = {"usage": {}, "cost_usd": 0.0, "stop_reason": "end", "error": None}
    return CompletionResult(text=text, **{**defaults, **fields})


class FakeCompleter:
    """假裝成審查員的模型：參數要和 ``complete_once`` 一樣；依序回答，最後一個重複。

    答案可以是文字、``CompletionResult``、例外或 ``HANG``。參數不合就 ``pytest.fail``：
    審查員把模型的任何 ``Exception`` 當成「審查失敗、轉人」，丟 ``TypeError`` 會被吞掉，
    測試照樣是綠的。等核准卡的測試會先說「應該跳出審批卡」，原因在下面擷取的記錄裡。
    """

    def __init__(self, *answers: Any) -> None:
        self.answers = answers or (REVIEW_ALLOW,)
        self.requests: list[dict[str, Any]] = []

    @property
    def sent(self) -> list[tuple[str, str]]:
        """每次送出的系統提示與使用者內容。"""
        return [(request["system"], request["user"]) for request in self.requests]

    async def __call__(self, *args: Any, **kwargs: Any) -> CompletionResult:
        try:
            call = _MODEL_CALL.bind(*args, **kwargs)
        except TypeError as exc:
            pytest.fail(f"審查員呼叫模型的參數和 complete_once 不合：{exc}")
        call.apply_defaults()
        if not isinstance(call.arguments["identity"], AgentIdentity):
            pytest.fail("審查員呼叫模型的參數和 complete_once 不合：沒有身分")
        self.requests.append(call.arguments)
        return await self.reply(call.arguments)

    async def reply(self, request: dict[str, Any]) -> CompletionResult:
        """這一次回什麼；``request`` 是這次呼叫的全部參數。"""
        del request
        result = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if result is HANG:
            await asyncio.sleep(30)
        if isinstance(result, BaseException):
            raise result
        return answered(result) if isinstance(result, str) else result


class CountingCompleter(FakeCompleter):
    """``calls`` 是問了幾次。"""

    @property
    def calls(self) -> int:
        return len(self.requests)


class RecordingCompleter(FakeCompleter):
    """``calls`` 是每次呼叫的全部參數。"""

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self.requests


def review_request(command: str = "pytest -q", **fields: Any) -> ReviewRequest:
    """有人在場時審一條終端指令；``fields`` 換掉或補上任何欄位。"""
    defaults: dict[str, Any] = {
        "tool_name": "execute_command",
        "arguments": {"command": command},
        "is_command": True,
        "shell_kind": "bash",
        "human_present": True,
        "user_intent": None,
        "session_id": "s1",
        "breaker": BreakerCell(),
    }
    return ReviewRequest(**{**defaults, **fields})


def make_command_reviewer(
    reviewer: AutoReviewer, identity: AgentIdentity, ctx: dict[str, Any], **fields: Any
) -> CommandReviewer:
    """互審驗證指令用的審查接縫；``session_id`` 沒給就用 ``ctx`` 裡的。"""
    defaults = {
        "user_intent": None,
        "human_present": True,
        "session_id": ctx.get("session_id"),
        "still_attended": lambda: True,  # 有人在場而且沒降級（ADR-0366）
    }
    return reviewer.command_reviewer(identity, ctx=ctx, **{**defaults, **fields})
