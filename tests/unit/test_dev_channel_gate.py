"""開發者通道誰能用（ADR-0335）：開關、擁有者、代打、在場的人、正式靈魂、無痕群聊 SNS、子代理.

身分用真實形狀：靈魂是 ``agent_role="Owner"``；管理員代打是 ``human_role="admin", is_human=False``；
別的管理員在前景和靈魂對話時，ctx 身分是純靈魂身分，只有 ``human_principal_id`` 分得出是誰。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from src.models.dev_channel import DevChannelState
from src.models.identity import AgentIdentity
from src.services.authorization_gateway import is_active_admin, owned_only_by_active_admin
from src.utils.dev_channel_gate import channel_soul
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG, GROUP_MODEL
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID

OWNER = "owner-1"
SOUL = AgentIdentity.for_role("Hana", "Owner")
ON = DevChannelState(enabled=True, enabled_by=OWNER, enabled_at=1.0)


def _ctx(**overrides: Any) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "identity": SOUL,
        "agent_id": "Hana",
        "is_toukasoul": True,
        "human_principal_id": OWNER,
        "session_id": "s1",
    }
    ctx.update(overrides)
    return ctx


def _check(
    ctx: dict[str, Any],
    *,
    state: DevChannelState = ON,
    model: str | None = "Hana",
    incognito: bool = False,
    souls: frozenset[str] = frozenset({"Hana"}),
    owners: dict[str, set[str]] | None = None,
) -> AgentIdentity | None:
    owned = owners if owners is not None else {"Hana": {OWNER}}
    return channel_soul(
        ctx,
        request_model=model,
        request_incognito=incognito,
        state=state,
        is_soul=lambda agent_id: agent_id in souls,
        owner_ok=lambda identity, human: owned.get(identity.agent_id) == {human},
    )


def test_eligible_soul_conversation() -> None:
    assert _check(_ctx()) == SOUL


def test_heartbeat_without_anyone_present_is_allowed() -> None:
    assert _check(_ctx(human_principal_id=None, heartbeat_run=True)) == SOUL


@pytest.mark.parametrize(
    "state",
    [
        DevChannelState(),
        DevChannelState(enabled=True, enabled_by=None),
        DevChannelState(enabled=False, enabled_by=OWNER),
    ],
)
def test_switch_off(state: DevChannelState) -> None:
    assert _check(_ctx(), state=state) is None


def test_switch_without_an_enabler_is_off_even_when_nobody_is_present() -> None:
    """沒記下開啟者就是關：心跳沒有在場的人可比，也不靠擁有者檢查剛好擋住。"""
    state = DevChannelState(enabled=True, enabled_by="")
    ctx = _ctx(human_principal_id=None, heartbeat_run=True)
    assert _check(ctx, state=state, owners={"Hana": {""}}) is None


def test_other_owners_soul() -> None:
    assert _check(_ctx(), owners={"Hana": {"someone-else"}}) is None


def test_co_owned_soul() -> None:
    assert _check(_ctx(), owners={"Hana": {OWNER, "someone-else"}}) is None


def test_admin_acting_as_the_soul() -> None:
    acting = AgentIdentity(agent_id="Hana", human_role="admin", is_human=False)
    assert _check(_ctx(identity=acting)) is None


def test_another_admin_present_in_the_foreground() -> None:
    assert _check(_ctx(human_principal_id="other-admin")) is None


def test_custom_model_or_unknown_agent() -> None:
    assert _check(_ctx(), souls=frozenset()) is None


@pytest.mark.parametrize("system_id", ["DebugAgent", "DispatchAgent"])
def test_system_identities(system_id: str) -> None:
    ident = AgentIdentity.for_role(system_id, "Debugger")
    souls = frozenset({system_id})
    owners = {system_id: {OWNER}}
    assert _check(_ctx(identity=ident, agent_id=system_id), souls=souls, owners=owners) is None


@pytest.mark.parametrize("subagent", [False, True])
@pytest.mark.parametrize(
    "human",
    [
        AgentIdentity.for_role(OWNER, "admin", is_human=True),
        AgentIdentity(agent_id=OWNER, is_human=True),  # 沒帶角色也一樣
    ],
)
def test_human_identity(human: AgentIdentity, subagent: bool) -> None:
    """人類身分不是靈魂：旗標、靈魂名單、擁有者都對得上也不給（子代理的父身分是人類也一樣）。"""
    if subagent:
        ctx = _ctx(subagent_run=True, **{PARENT_IDENTITY: human})
    else:
        ctx = _ctx(identity=human, agent_id=OWNER)
    assert _check(ctx, souls=frozenset({OWNER}), owners={OWNER: {OWNER}}) is None


def test_not_a_soul_conversation() -> None:
    assert _check(_ctx(is_toukasoul=False)) is None


def test_identity_must_be_the_conversation_agent() -> None:
    assert _check(_ctx(agent_id="Mei")) is None


@pytest.mark.parametrize(
    ("overrides", "model", "incognito"),
    [
        ({"incognito": True}, "Hana", False),
        ({}, "Hana", True),
        ({}, GROUP_MODEL, False),
        ({GROUP_MEMBER_FLAG: True}, "Hana", False),
        ({"sns_source": True}, "Hana", False),
    ],
)
def test_incognito_group_and_sns(overrides: dict[str, Any], model: str, incognito: bool) -> None:
    assert _check(_ctx(**overrides), model=model, incognito=incognito) is None


def _subagent_ctx(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "identity": AgentIdentity.for_role("Subagent", "Subagent"),
        "agent_id": "Subagent",
        "is_toukasoul": False,
        "subagent_run": True,
        "session_id": None,
        PARENT_IDENTITY: SOUL,
        PARENT_SESSION_ID: "s1",
    }
    fields.update(overrides)
    return _ctx(**fields)


def test_subagent_reports_as_its_soul() -> None:
    assert _check(_subagent_ctx()) == SOUL


def test_read_only_subagent_is_not_offered() -> None:
    assert _check(_subagent_ctx(subagent_read_only=True)) is None


def test_subagent_of_another_owners_soul() -> None:
    assert _check(_subagent_ctx(), owners={"Hana": {"someone-else"}}) is None


def test_subagent_without_a_parent_soul() -> None:
    assert _check(_subagent_ctx(**{PARENT_IDENTITY: None})) is None


def test_client_header_is_never_an_identity() -> None:
    ctx = _ctx(identity=None, headers={"X-Agent-ID": "Hana"})
    assert _check(ctx) is None


# --- 擁有者判斷（users.json 的 owned_agents）---


def _user(user_id: str, *, role: str = "admin", status: str = "active", owned: list[str]) -> Any:
    return SimpleNamespace(
        id=user_id, role=role, status=status, is_active=status == "active", owned_agents=owned
    )


@pytest.mark.parametrize(
    ("users", "expected"),
    [
        ([_user(OWNER, owned=["Hana"])], True),
        ([_user(OWNER, owned=["Hana"]), _user("u2", role="normal", owned=["Mei"])], True),
        ([_user(OWNER, owned=["Hana"]), _user("u2", role="normal", owned=["Hana"])], False),
        ([_user(OWNER, owned=["Mei"])], False),
        ([_user(OWNER, role="normal", owned=["Hana"])], False),
        ([_user(OWNER, status="suspended", owned=["Hana"])], False),
        ([], False),
    ],
)
def test_owned_only_by_active_admin(monkeypatch, users: list[Any], expected: bool) -> None:
    monkeypatch.setattr(
        "src.services.authorization_gateway.AuthService",
        lambda: SimpleNamespace(get_all_users=lambda: users),
    )
    assert owned_only_by_active_admin(SOUL, OWNER) is expected


@pytest.mark.parametrize(
    ("users", "expected"),
    [
        ([_user(OWNER, owned=[])], True),
        ([_user(OWNER, role="normal", owned=[])], False),
        ([_user(OWNER, status="suspended", owned=[])], False),
        ([_user("someone-else", owned=[])], False),
        ([], False),
    ],
)
def test_is_active_admin(monkeypatch, users: list[Any], expected: bool) -> None:
    """開發者閘用它判斷開啟者是不是還在職的管理員。"""
    monkeypatch.setattr(
        "src.services.authorization_gateway.AuthService",
        lambda: SimpleNamespace(get_all_users=lambda: users),
    )
    assert is_active_admin(OWNER) is expected
