"""個人資料每一欄有長度上限（全系統健檢第 15 條）.

擋在寫進 users.json 之前；已經太長的舊資料照樣讀得進來。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.routers import auth as auth_router
from src.services.auth_service import AuthService
from src.services.user_service import UserService

from tests.helpers.step_up_users import isolated_users

LIMITS = {
    "display_name": auth_router.PROFILE_NAME_MAX_CHARS,
    "avatar_url": auth_router.PROFILE_URL_MAX_CHARS,
    "bio": auth_router.PROFILE_BIO_MAX_CHARS,
}


@pytest.fixture
def person(monkeypatch):
    app.dependency_overrides.clear()
    monkeypatch.setattr(AuthService, "hash_password", lambda _s, plain: f"h:{plain}")
    with isolated_users():
        user = AuthService().create_user("person@example.com", "Made-up-pass-1")
        app.dependency_overrides[auth_router.get_current_user] = lambda: user
        yield user
    app.dependency_overrides.clear()


@pytest.mark.parametrize("field", LIMITS)
def test_each_field_stops_at_its_limit(person, field) -> None:
    client, full = TestClient(app), "字" * LIMITS[field]
    assert client.patch("/v1/auth/me", json={field: full}).status_code == 200
    assert client.patch("/v1/auth/me", json={field: full + "字"}).status_code == 422
    assert getattr(AuthService().get_user_by_id(person.id), field) == full


def test_an_old_oversized_profile_can_still_be_read_and_shortened(person) -> None:
    UserService().update_user_profile(person.id, {"bio": "字" * (LIMITS["bio"] + 1)})
    assert AuthService().get_user_by_id(person.id) is not None
    client = TestClient(app)
    # 只送改過的那一欄（設定頁就是這樣送），舊的超長內容不會擋住
    assert client.patch("/v1/auth/me", json={"display_name": "新名字"}).status_code == 200
    assert client.patch("/v1/auth/me", json={"bio": "短"}).status_code == 200
