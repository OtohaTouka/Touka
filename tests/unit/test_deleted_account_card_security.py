"""帳號被刪，手上的登入卡就馬上失效（ADR-0380；第 297 項）。模型用替身，不連網."""

from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient
from src.core.security import AuthSecretManager
from src.main import app
from src.models.identity import AgentIdentity
from src.services import proxy_service
from src.services.auth_service import AuthService
from src.services.identity_service import BearerKind, classify_bearer, identity_service
from src.services.user_service import UserService

from tests.helpers.step_up_users import isolated_users
from tests.support.session_db import empty_session_db as empty_session_db

PW = "Made-up-pass-1"
CHAT = {"model": "claude-probe", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
CALLS = [
    ("POST", "/v1/messages", CHAT),
    ("POST", "/v1/chat/completions", CHAT),
    ("GET", "/v1/ui/sessions", None),
]


@pytest.fixture
def turns(monkeypatch, empty_session_db):
    app.dependency_overrides.clear()
    del empty_session_db
    seen: list[object] = []

    async def fake(_model, _request, identity, *_a, **_k):
        seen.append(identity)
        return {"ok": True}

    monkeypatch.setattr(proxy_service, "dispatch_request", fake)
    with isolated_users():
        AuthService().create_user("keeper@example.com", PW, role="admin")
        yield seen


def _member() -> tuple[str, str]:
    user = AuthService().create_user("member@example.com", PW)
    return user.id, AuthService().authenticate_user("member@example.com", PW)["access_token"]


def _all(card: str) -> list[int]:
    head = {"Authorization": f"Bearer {card}"}
    with TestClient(app, raise_server_exceptions=False) as client:  # 聊天端點要 app 真的啟動過
        return [client.request(m, p, json=body, headers=head).status_code for m, p, body in CALLS]


def test_a_deleted_accounts_card_starts_nothing(turns) -> None:
    user_id, card = _member()
    assert _all(card) == [200, 200, 200]
    assert len(turns) == 2
    UserService().delete_user(user_id)
    assert _all(card) == [401, 401, 401]
    assert len(turns) == 2


def test_the_same_mailbox_made_again_does_not_revive_the_old_card(turns) -> None:
    user_id, card = _member()
    UserService().delete_user(user_id)
    _, new_card = _member()
    assert _all(card) == [401, 401, 401]
    assert _all(new_card) == [200, 200, 200]


def test_agent_cards_stay_valid(turns) -> None:
    del turns
    card = identity_service.issue_token(AgentIdentity(agent_id="ProbeSoul"))
    payload = jwt.decode(card, AuthSecretManager.get_secret(), algorithms=["HS256"])
    assert "type" not in payload
    assert classify_bearer(payload, AuthService().get_all_users()).kind is BearerKind.AGENT
    assert identity_service.verify_token(card).agent_id == "ProbeSoul"
