"""登入、註冊、續期的次數限制（ADR-0380；完整審查第 0、2、8／299、16 項）.

密碼運算換成便宜的假的，時鐘固定，不靠等待。
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import Counter

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.routers import auth as auth_router
from src.services.auth_service import AuthService

from tests.helpers.step_up_users import isolated_users

PW = "Made-up-pass-1"
HOME = ("172.18.0.1", 40000)


@pytest.fixture(autouse=True)
def people(monkeypatch):
    app.dependency_overrides.clear()
    monkeypatch.setattr(AuthService, "hash_password", lambda _s, plain: f"h:{plain}")
    monkeypatch.setattr(AuthService, "verify_password", lambda _s, plain, h: h == f"h:{plain}")
    monkeypatch.setattr(auth_router, "get_current_epoch", lambda: 1_800_000_000)
    with isolated_users():
        for name in ("a", "b"):
            AuthService().create_user(f"{name}@example.com", PW)
        yield


def _login(client: TestClient, email: str, password: str = "wrong", **headers: str):  # noqa: S107
    body = {"email": email, "password": password}
    return client.post("/v1/auth/login", json=body, headers=headers)


def test_someone_elses_login_does_not_clear_the_count() -> None:
    client = TestClient(app, client=HOME)
    for _ in range(9):
        assert _login(client, "a@example.com").status_code == 401
    assert _login(client, "b@example.com", PW).status_code == 200
    codes = [_login(client, "a@example.com").status_code for _ in range(2)]
    assert codes == [401, 429]
    reply = _login(client, "a@example.com", PW)  # 滿了，密碼對也要等
    assert (reply.status_code, reply.json()["detail"]["code"]) == (429, "AUTH_RATE_LIMITED")


def test_getting_it_right_clears_your_own_count() -> None:
    client = TestClient(app, client=HOME)
    for _ in range(3):
        assert [_login(client, "a@example.com").status_code for _ in range(9)] == [401] * 9
        assert _login(client, "a@example.com", PW).status_code == 200


def test_one_source_has_a_total_and_success_counts() -> None:
    client = TestClient(app, client=HOME)
    assert {_login(client, "a@example.com", PW).status_code for _ in range(50)} == {200}
    assert _login(client, "a@example.com", PW).status_code == 429
    assert _login(TestClient(app, client=("8.8.8.8", 1)), "a@example.com", PW).status_code == 200


def test_the_same_mailbox_written_differently_is_one_count() -> None:
    client = TestClient(app, client=HOME)
    codes = [
        _login(client, spelling).status_code
        for spelling in ("a@example.com", " a@EXAMPLE.com ", "a@Example.Com") * 4
    ]
    assert codes == [401] * 10 + [429] * 2


async def test_many_at_once_get_no_extra_tries(monkeypatch) -> None:
    """驗證卡在執行緒裡時，第 11 個就要被擋：次數在驗之前就記了."""
    release = threading.Event()
    tried: list[str] = []

    def verify(_self, plain: str, _hashed: str) -> bool:
        tried.append(plain)
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # 在執行緒裡：等到大家都送出了才放
            release.wait(30)
        return False

    monkeypatch.setattr(AuthService, "verify_password", verify)
    transport = httpx.ASGITransport(app=app, client=HOME)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        body = {"email": "a@example.com", "password": "x"}
        tasks = [asyncio.create_task(client.post("/v1/auth/login", json=body)) for _ in range(20)]
        try:
            with contextlib.suppress(TimeoutError):  # 沒有十個先被擋下：由最後那行的數字說
                async with asyncio.timeout(20):
                    while sum(t.done() for t in tasks) < 10:
                        await asyncio.sleep(0)
        finally:
            release.set()
        codes = Counter([(await t).status_code for t in tasks])
    assert (codes, len(tried)) == ({401: 10, 429: 10}, 10)


def test_an_unknown_mailbox_costs_the_same_work(monkeypatch) -> None:
    seen: list[str] = []

    def verify(_self, _plain: str, hashed: str) -> bool:
        seen.append(hashed)
        return True  # 就算剛好相同，也不能變成登入成功

    monkeypatch.setattr(AuthService, "verify_password", verify)
    with pytest.raises(ToukaException):
        AuthService().authenticate_user("nobody@example.com", "x")
    monkeypatch.undo()
    real = AuthService().hash_password("any")
    assert [h.split("$")[:3] for h in seen] == [real.split("$")[:3]]


def _visitor(address: str) -> dict[str, str]:
    return {"X-Real-IP": address, "X-Forwarded-For": f"9.9.9.9, {address}"}


def test_behind_the_bundled_proxy_people_do_not_share_one_count(monkeypatch) -> None:
    monkeypatch.setattr(auth_router, "CLOUD_MODE", True, raising=False)
    client = TestClient(app, client=HOME)
    for _ in range(11):
        last = _login(client, "a@example.com", **_visitor("8.8.8.8"))
    assert last.status_code == 429
    assert _login(client, "a@example.com", PW, **_visitor("1.1.1.1")).status_code == 200


def test_a_proxy_may_write_its_address_on_its_own_line(monkeypatch) -> None:
    monkeypatch.setattr(auth_router, "CLOUD_MODE", True, raising=False)
    client = TestClient(app, client=HOME)
    for address in ("8.8.8.8", "1.1.1.1"):
        lines = [("X-Real-IP", address), ("X-Forwarded-For", "9.9.9.9"),
                 ("X-Forwarded-For", address)]
        body = {"email": "a@example.com", "password": "wrong"}
        codes = [
            client.post("/v1/auth/login", json=body, headers=lines).status_code for _ in range(11)
        ]
        assert codes == [401] * 10 + [429]


def test_a_direct_visitor_cannot_name_another_address(monkeypatch) -> None:
    monkeypatch.setattr(auth_router, "CLOUD_MODE", True, raising=False)
    client = TestClient(app, client=("8.8.4.4", 1))
    codes = [
        _login(client, "a@example.com", **_visitor(f"1.1.1.{i}")).status_code for i in range(11)
    ]
    assert codes[-1] == 429


def test_register_still_stops_at_ten() -> None:
    client = TestClient(app, client=HOME)
    codes = [
        client.post("/v1/auth/register", json={"email": f"n{i}@example.com", "password": PW})
        for i in range(11)
    ]
    assert [r.status_code for r in codes] == [200] * 10 + [429]
    elsewhere = TestClient(app, client=("8.8.8.8", 1))  # 別人用完次數，不影響你註冊
    body = {"email": "n99@example.com", "password": PW}
    assert elsewhere.post("/v1/auth/register", json=body).status_code == 200


def _signed_in(email: str) -> TestClient:
    client = TestClient(app, client=HOME)
    card = _login(client, email, PW).cookies["refresh_token"]
    client.cookies.clear()  # 沙盒網址不是 https，Secure cookie 要自己放回去
    client.cookies.set("refresh_token", card)
    return client


def _reload(client: TestClient) -> int:
    reply = client.post("/v1/auth/refresh")
    if reply.status_code == 200:
        client.cookies.clear()
        client.cookies.set("refresh_token", reply.cookies["refresh_token"])
    return reply.status_code


def test_reloading_often_and_other_people_do_not_sign_you_out() -> None:
    mine, theirs = _signed_in("a@example.com"), _signed_in("b@example.com")
    stranger = TestClient(app, client=HOME)
    assert {stranger.post("/v1/auth/refresh").status_code for _ in range(200)} == {401}
    assert [_reload(mine) for _ in range(101)] == [200] * 100 + [429]
    assert _reload(theirs) == 200


@pytest.mark.parametrize(("old_card", "last"), [(True, 429), (False, 401)])
def test_a_card_without_a_place(old_card, last) -> None:
    """升級前沒有處編號的卡照帳號計次；壞掉的卡本來就換不到，不計次."""
    claims = {"sub": "someone", "type": "refresh"}
    card = jwt.encode(claims, AuthSecretManager.get_secret(), algorithm="HS256")
    client = TestClient(app, client=HOME)
    client.cookies.set("refresh_token", card if old_card else "broken")
    codes = [client.post("/v1/auth/refresh").status_code for _ in range(101)]
    assert codes == [401] * 100 + [last]


@pytest.mark.parametrize(("path", "status"), [("refresh", 401), ("logout", 200),
                                              ("logout/all", 200)])
def test_a_revoked_card_does_not_rewrite_the_users_file(path, status, monkeypatch) -> None:
    client = _signed_in("a@example.com")
    auth = AuthService()
    auth.logout_with_refresh_token(client.cookies["refresh_token"], everywhere=True)
    writes: list[object] = []
    real = AuthService._write_users
    monkeypatch.setattr(
        AuthService, "_write_users", lambda self, users: writes.append(users) or real(self, users)
    )
    assert client.post(f"/v1/auth/{path}").status_code == status
    assert writes == []
