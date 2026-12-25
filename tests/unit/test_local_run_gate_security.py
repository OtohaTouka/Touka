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
from src.services import live_account as account_module
from src.services.paired_account import paired_account_now
from src.utils.local_bridge_gate import (
    AVAILABILITY_HIDDEN,
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NO_LEASE,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_OLD_HELPER,
    AVAILABILITY_SHARED_SOUL,
    LOCAL_TURN_KEY,
    Asker,
    LocalTurn,
    local_run_availability,
)
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG

from tests.support.local_turn import OWN_TALK, SESSION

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
        **OWN_TALK,
    } | (ctx or {})
    given: dict[str, Any] = {
        "request_model": "Soul",
        "human_id": PERSON,
        "helper_version": "0.17.0",
        "lease": LEASE,
        "has_other_owner": lambda *_who: False,
        "folders": lambda *_who: AVAILABILITY_OFFERED,
    } | facts
    return local_run_availability(whole, **given)


def _no_folder(*_who: Any) -> str:
    return AVAILABILITY_NO_FOLDER


def _not_chosen(*_who: Any) -> str:
    return AVAILABILITY_NOT_CHOSEN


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
    # 這時連「靈魂還有別的擁有者」也不說
    assert _asked(ctx, has_other_owner=lambda *_who: True) == AVAILABILITY_HIDDEN


@pytest.mark.parametrize(
    "facts",
    [
        {"human_id": None},
        {"human_id": "someone"},
        {"helper_version": None},
        {"helper_version": None, "has_other_owner": lambda *_who: True},
        {"helper_version": "0.16.9", "own_turn": False},
        {"own_turn": False},
        {"own_turn": False, "has_other_owner": lambda *_who: True},
        {"human_id": "someone", "has_other_owner": lambda *_who: True},
        {"request_model": "ToukaGroup"},
    ],
    ids=lambda facts: "-".join(facts),
)
def test_one_thing_around_it_is_off(facts: dict[str, Any]) -> None:
    assert _asked(**facts) == AVAILABILITY_HIDDEN


def test_a_shared_soul_is_said_before_anything_else() -> None:
    """去更新小幫手、開租約、開放資料夾都沒有用，不能先叫人做那些."""
    asked: list[tuple[Any, str]] = []

    def shared(soul: Any, person: str) -> bool:
        asked.append((soul, person))
        return True

    for facts in ({}, {"helper_version": "0.16.9"}, {"lease": None}, {"folders": _not_chosen}):
        assert _asked(has_other_owner=shared, **facts) == AVAILABILITY_SHARED_SOUL
    assert asked == [(SOUL, PERSON)] * 4


def test_what_the_person_can_fix_is_said() -> None:
    for version in ("0.16.9", "new"):
        assert _asked(helper_version=version, lease=None) == AVAILABILITY_OLD_HELPER
        assert _asked(helper_version=version, folders=_not_chosen) == AVAILABILITY_OLD_HELPER
    assert _asked(lease=None, folders=_no_folder) == AVAILABILITY_NO_LEASE
    assert _asked(folders=_no_folder) == AVAILABILITY_NO_FOLDER


def test_a_soul_nobody_picked_is_not_told_to_open_a_lease() -> None:
    """開了租約它還是用不到."""
    asked: list[Asker] = []

    def folders(asker: Asker) -> str:
        asked.append(asker)
        return AVAILABILITY_NOT_CHOSEN

    assert _asked(lease=None, folders=folders) == AVAILABILITY_NOT_CHOSEN
    assert _asked(folders=folders) == AVAILABILITY_NOT_CHOSEN
    assert asked == [Asker(PERSON, "Soul", SESSION)] * 2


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
