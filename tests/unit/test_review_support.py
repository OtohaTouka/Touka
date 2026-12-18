"""``tests/support/review.py``: the shared reviewer doubles must not be looser than the product.

A double that accepts anything hides a wrong call, and the reviewer turns every exception of
its model into "the review failed, ask a person", so a plain ``TypeError`` would be hidden too.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

import pytest
from src.models.identity import AgentIdentity
from src.services.auto_reviewer import AutoReviewer, BreakerCell
from src.services.completion import complete_once

from tests.support.review import (
    REVIEW_ALLOW,
    CountingCompleter,
    FakeCompleter,
    RecordingCompleter,
    answered,
    make_command_reviewer,
    review_request,
)

if TYPE_CHECKING:
    from src.models.policy import PolicyContext

SOUL = AgentIdentity.for_role(agent_id="ReviewSupport", role="Owner", is_human=False)
CALL = (SOUL, "review", "claude-haiku-5-5", "system text", "user text", 300, 7.0)
CONFIG = {"model": "claude-haiku-5-5", "max_tokens": 300, "timeout_s": 7.0}


def _reviewer(completer: FakeCompleter) -> AutoReviewer:
    return AutoReviewer(completer, config_loader=lambda: CONFIG)


async def test_every_argument_is_recorded_under_the_products_names() -> None:
    completer = RecordingCompleter("one")
    await completer(*CALL)
    names = list(inspect.signature(complete_once).parameters)
    assert completer.calls == [dict(zip(names, (*CALL, None), strict=True))]
    assert completer.sent == [("system text", "user text")]


@pytest.mark.parametrize(
    ("arguments", "keywords"),
    [
        (CALL[:-1], {}),
        ((*CALL, None, 1), {}),
        (CALL, {"extra": 1}),
        ((None, *CALL[1:]), {}),  # 沒有身分：花費會記不到任何人身上
    ],
)
async def test_a_wrong_call_fails_the_test(arguments: tuple, keywords: dict) -> None:
    completer = CountingCompleter()
    with pytest.raises(pytest.fail.Exception, match="complete_once"):
        await completer(*arguments, **keywords)
    assert completer.calls == 0


async def test_the_reviewer_cannot_swallow_a_wrong_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The product catches ``Exception``; the failure must still reach pytest."""
    completer = FakeCompleter()

    class _DropsTheTimeout:
        async def __call__(self, *arguments: object, **keywords: object) -> object:
            return await completer(*arguments[:-1], **keywords)

    reviewer = AutoReviewer(_DropsTheTimeout(), config_loader=lambda: CONFIG)
    monkeypatch.setattr("src.services.auto_reviewer.audit_service.log_decision", lambda *_a: None)
    with pytest.raises(pytest.fail.Exception, match="complete_once"):
        await reviewer.review(SOUL, review_request())


async def test_answers_come_in_order_and_the_last_one_repeats() -> None:
    completer = FakeCompleter("one", answered("two", cost_usd=0.5), OSError("down"))
    assert (await completer(*CALL)).text == "one"
    assert (await completer(*CALL)).cost_usd == 0.5
    for _ in range(2):
        with pytest.raises(OSError, match="down"):
            await completer(*CALL)


async def test_the_default_answer_lets_the_action_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.services.auto_reviewer.audit_service.log_decision", lambda *_a: None)
    completer = FakeCompleter()
    outcome = await _reviewer(completer).review(SOUL, review_request("git status"))
    assert (outcome.verdict, len(completer.sent)) == ("allow", 1)
    assert "git status" in completer.sent[0][1]
    assert completer.answers == (REVIEW_ALLOW,)


def test_a_request_takes_any_field_and_never_shares_its_cell() -> None:
    cell = BreakerCell()
    request = review_request("ls", human_present=False, breaker=cell, isolation="full")
    assert (request.arguments, request.human_present) == ({"command": "ls"}, False)
    assert request.breaker is cell and request.isolation == "full"
    assert review_request().breaker is not review_request().breaker
    assert review_request(breaker=None).breaker is None
    with pytest.raises(TypeError):
        review_request(conversation_key="gone since ADR-0354")


@pytest.mark.parametrize(("given", "session"), [({}, "s-ctx"), ({"session_id": "s-own"}, "s-own")])
async def test_the_command_reviewer_uses_the_turns_session_unless_told(
    monkeypatch: pytest.MonkeyPatch, given: dict, session: str
) -> None:
    seen: list[PolicyContext] = []
    monkeypatch.setattr(
        "src.services.auto_reviewer.audit_service.log_decision",
        lambda context, _decision: seen.append(context),
    )
    completer = FakeCompleter()
    review = make_command_reviewer(_reviewer(completer), SOUL, {"session_id": "s-ctx"}, **given)
    assert (await review("pytest -q")).verdict == "allow"
    assert "pytest -q" in completer.sent[0][1]
    assert [context.environment["session_id"] for context in seen] == [session]
