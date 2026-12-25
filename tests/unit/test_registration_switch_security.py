"""自己註冊帳號的開關（ADR-0381）：沒選過照部署方式，讀不出來當作關，關著不算密碼、不寫檔、不記次數.

設定檔在沙盒，密碼運算換成便宜的假的。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.user import RegistrationSetting
from src.routers import auth as auth_router
from src.services import registration
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.utils import config_utils

from tests.helpers.step_up_users import isolated_users

PW = "Made-up-pass-1"
HOME = ("172.18.0.1", 40000)
CLOSED = (403, "AUTH_REGISTRATION_CLOSED")
NOTICE = {"code": "registration_unreadable", "level": "warning"}


@pytest.fixture(autouse=True)
def server(monkeypatch, tmp_path):
    app.dependency_overrides.clear()
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(AuthService, "hash_password", lambda _s, plain: f"h:{plain}")
    monkeypatch.setattr(auth_router, "get_current_epoch", lambda: 1_800_000_000)
    with isolated_users():
        yield tmp_path / registration.REGISTRATION_FILE
    app.dependency_overrides.clear()


def _register(name: str = "new", password: str = PW) -> tuple[int, str | None]:
    client = TestClient(app, client=HOME)
    body = {"email": f"{name}@example.com", "password": password}
    reply = client.post("/v1/auth/register", json=body)
    detail = reply.json().get("detail")
    return reply.status_code, detail["code"] if detail else None


def _shown() -> set[bool]:
    client = TestClient(app, client=HOME)
    return {client.get(path).json()["registration_open"] for path in ("/health", "/system_health")}


def _choose(value: object, *, role: str = "admin", is_human: bool = True) -> int:
    person = AgentIdentity.for_role("boss", role, is_human=is_human)
    app.dependency_overrides[get_verified_identity] = lambda: person
    return TestClient(app).put("/v1/admin/registration", json={"open": value}).status_code


@pytest.mark.parametrize(
    ("cloud", "stored", "is_open"),
    [
        (False, None, True),  # 在家、沒選過：和以前一樣
        (True, None, False),  # 雲端、沒選過（含更新上來的）
        (True, '{"open": true}', True),  # 選過就照選的
        (False, '{"open": false}', False),
        (False, "", False),  # 讀不出來、寫壞、打錯字：不會自己打開
        (False, "[]", False),
        (False, '{"open": "false"}', False),
        (False, '{"opne": true}', False),
        (False, "{}", False),  # 有檔卻沒有值：不是「沒選過」
        (False, '{"open": null}', False),
        (False, '{"open": 1}', False),
    ],
)
def test_who_may_register(server, monkeypatch, cloud, stored, is_open) -> None:
    monkeypatch.setattr(registration, "CLOUD_MODE", cloud)
    if stored is not None:
        server.write_text(stored, encoding="utf-8")
    assert _shown() == {is_open}
    assert _register() == ((200, None) if is_open else CLOSED)
    assert len(AuthService().get_all_users()) == is_open


def test_a_locked_file_is_closed(server, monkeypatch) -> None:
    server.mkdir()  # 讀得到位置、讀不出內容
    assert _register() == CLOSED


def test_closed_does_no_password_work_and_counts_nothing(monkeypatch) -> None:
    AuthService().create_user("taken@example.com", PW)
    assert _choose(value=False) == 200
    monkeypatch.setattr(AuthService, "hash_password", lambda *_a: pytest.fail("算了密碼"))
    # 信箱用過、密碼太短、試很多次：回答都一樣
    answers = {_register(name, pw) for name in ("taken", "new") for pw in (PW, "x")}
    assert answers | {_register() for _ in range(11)} == {CLOSED}
    monkeypatch.undo()


def test_closing_also_stops_the_ones_already_waiting(monkeypatch) -> None:
    async def _closed_while_queued(work, *args, **kwargs):
        registration.save_registration(RegistrationSetting(open=False))
        return work(*args, **kwargs)

    monkeypatch.setattr(auth_router, "run_password_work", _closed_while_queued)
    monkeypatch.setattr(AuthService, "hash_password", lambda *_a: pytest.fail("算了密碼"))
    assert _register() == CLOSED
    assert AuthService().get_all_users() == []


@pytest.mark.parametrize("stored", ["broken", "{}"])
def test_a_broken_file_says_so_until_it_is_saved_again(server, stored) -> None:
    client = TestClient(app, client=HOME)

    def _notices() -> set[bool]:
        bodies = [client.get(path).json() for path in ("/health", "/system_health")]
        return {NOTICE in body["system_notices"] for body in bodies}

    assert _notices() == {False}  # 沒有檔是正常的
    server.write_text(stored, encoding="utf-8")
    assert _notices() == {True}
    assert _choose(value=True) == 200
    assert _notices() == {False}


def test_an_administrator_changes_it_and_it_works_at_once(server) -> None:
    for wanted in (False, True):
        assert _choose(wanted) == 200
        assert _shown() == {wanted}
    server.write_text("broken", encoding="utf-8")
    assert _choose(value=True) == 200  # 壞掉的檔，選一次就好了
    assert _shown() == {True}


@pytest.mark.parametrize(
    ("role", "is_human"), [("normal", True), ("admin", False), ("Owner", False)]
)
def test_only_a_human_administrator_can_change_it(server, role, is_human) -> None:
    assert _choose(value=True, role=role, is_human=is_human) == 403
    assert not server.exists()


def test_a_bad_value_is_refused(server) -> None:
    assert _choose("yes") == 422
    assert not server.exists()


def test_the_first_administrator_and_admin_made_accounts_do_not_ask(monkeypatch) -> None:
    monkeypatch.setattr(registration, "CLOUD_MODE", True)
    AuthService().ensure_admin_user([])
    assert _choose(value=False) == 200
    body = {"email": "made@example.com", "password": PW}
    assert TestClient(app).post("/v1/admin/users", json=body).status_code == 200
    assert {u.email for u in AuthService().get_all_users()} == {
        "admin@touka.io", "made@example.com",
    }
