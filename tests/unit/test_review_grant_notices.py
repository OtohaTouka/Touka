"""審查員改了授權清單時聊天裡的提示（第二批 PR-B2a，ADR-0357）."""

from __future__ import annotations

import pytest
from src.services.review_grants import GrantChange
from src.utils.turn_notices import MAX_NOTICE_CHARS, review_grant_notice, stored_notice


def test_a_long_quote_is_cut_and_says_so() -> None:
    change = GrantChange("grant_created", "game", "g1", "長" * (MAX_NOTICE_CHARS + 1), "範圍")
    event = review_grant_notice(change)
    assert event is not None
    assert event["params"]["quote"] == "長" * MAX_NOTICE_CHARS
    assert event["params"]["quote_cut"] == 1
    assert "範圍" in event["text"]
    assert stored_notice(event) == {"kind": "review_grant_created", "params": event["params"]}


@pytest.mark.parametrize("code", ["grant_exists", "grant_rejected"])
def test_nothing_changed_means_no_notice(code: str) -> None:
    assert review_grant_notice(GrantChange(code)) is None  # type: ignore[arg-type]
