"""誰能在使用者電腦上跑程式的兩個純判斷（ADR-0353 PR 6a）：閘門的每一個條件、嚴格查帳號.

走真的執行器的在 ``test_local_execution_security.py``，列工具的在
``test_local_run_offer_security.py``；這裡一次只改一個條件。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.services import paired_account as account_module
from src.services.paired_account import paired_account_now
from src.utils.local_bridge_gate import (
    AVAILABILITY_HIDDEN,
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NO_LEASE,
    AVAILABILITY_OFFERED,
    AVAILABILITY_OLD_HELPER,
    LOCAL_TURN_KEY,
    LocalTurn,
    local_run_availability,
)
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG

PERSON = "owner-1"
MARK = "a" * 64
LEASE = "L" * 22
SOUL = AgentIdentity.for_role("Soul", "Owner")
HUMAN = AgentIdentity.for_role(PERSON, "admin", is_human=True)


def _asked(ctx: dict[str, Any] | None = None, **facts: Any) -> str:
    whole = {
        "identity": SOUL,
        "agent_id": "Soul",
        "is_toukasoul": True,
        "resumable_stream": True,
        "human_principal_id": PERSON,
        "ui_requester": HUMAN,
        "ui_authorized": True,
        LOCAL_TURN_KEY: LocalTurn(PERSON, MARK, LEASE),
    } | (ctx or {})
    given: dict[str, Any] = {
        "request_model": "Soul",
        "human_id": PERSON,
        "helper_version": "0.17.0",
        "lease": LEASE,
        "has_folder": True,
        "has_other_owner": lambda *_who: False,
    } | facts
    return local_run_availability(whole, **given)


def test_everything_in_place() -> None:
    assert _asked() == AVAILABILITY_OFFERED


@pytest.mark.parametrize(
    "ctx",
    [
        {LOCAL_TURN_KEY: None},
        {LOCAL_TURN_KEY: (PERSON, MARK, LEASE)},  # 不是這裡寫的那一種
        {LOCAL_TURN_KEY: LocalTurn("someone", MARK, LEASE)},
        {"ui_authorized": None},
        {"ui_authorized": "yes"},
        {"ui_requester": None},
        {"ui_requester": AgentIdentity.for_role(PERSON, "admin", is_human=False)},
        {"ui_requester": AgentIdentity.for_role("someone", "admin", is_human=True)},
        {"identity": HUMAN},
        {"agent_id": "Other"},
        {"is_toukasoul": False},
        {"resumable_stream": False},
        {"human_principal_id": None},
        {"incognito": True},
        {GROUP_MEMBER_FLAG: True},
    ],
    ids=repr,
)
def test_one_thing_about_the_turn_is_off(ctx: dict[str, Any]) -> None:
    assert _asked(ctx) == AVAILABILITY_HIDDEN


@pytest.mark.parametrize(
    "facts",
    [
        {"human_id": None},
        {"human_id": "someone"},
        {"helper_version": None},
        {"helper_version": "0.16.9", "own_turn": False},
        {"helper_version": "0.16.9", "has_other_owner": lambda *_who: True},
        {"has_other_owner": lambda *_who: True},
        {"own_turn": False},
        {"request_model": "ToukaGroup"},
    ],
    ids=lambda facts: "-".join(facts),
)
def test_one_thing_around_it_is_off(facts: dict[str, Any]) -> None:
    assert _asked(**facts) == AVAILABILITY_HIDDEN


def test_what_the_person_can_fix_is_said() -> None:
    for version in ("0.16.9", "new"):
        assert _asked(helper_version=version, lease=None) == AVAILABILITY_OLD_HELPER
    assert _asked(lease=None, has_folder=False) == AVAILABILITY_NO_LEASE
    assert _asked(has_folder=False) == AVAILABILITY_NO_FOLDER


# --- 嚴格查帳號：有任何不確定就是不能跑 ---


@dataclass
class _Person:
    id: str = PERSON
    is_active: bool = True
    role: str = "admin"

    def account_mark(self) -> str:
        return MARK


class _Users:
    def __init__(self, *people: _Person, error: Exception | None = None) -> None:
        self.people, self.error = list(people), error

    def get_all_users(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.people


@pytest.fixture(autouse=True)
def _not_restoring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_module, "restore_running", lambda: False)


def test_his_mark_now() -> None:
    assert paired_account_now(PERSON, _Users(_Person("other"), _Person())) == MARK


@pytest.mark.parametrize(
    "users",
    [
        _Users(),
        _Users(_Person("other")),
        _Users(_Person(is_active=False)),
        _Users(_Person(role="normal")),
        _Users(_Person(), error=OSError("disk")),
        _Users(_Person(), error=ValueError("not json")),
        _Users(_Person(), error=ToukaException(ErrorCode.PERSISTENCE_ERROR)),
        _Users(_Person(), error=KeyError("something new")),
    ],
    ids=["no file", "gone", "stopped", "demoted", "disk", "broken", "known error", "unknown error"],
)
def test_anything_unsure_is_nobody(users: _Users) -> None:
    assert paired_account_now(PERSON, users) is None


def test_nobody_while_a_backup_is_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_module, "restore_running", lambda: True)
    assert paired_account_now(PERSON, _Users(_Person())) is None


def test_nobody_is_not_somebody() -> None:
    assert paired_account_now(None, _Users(_Person())) is None
