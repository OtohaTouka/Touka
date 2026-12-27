"""自己註冊帳號的開關（ADR-0381）：沒選過照部署方式，讀不出來當作關，關著不算密碼、不寫檔、不記次數.

設定檔在沙盒，密碼運算換成便宜的假的。
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.user import RegistrationSetting
from src.routers import auth as auth_router
from src.services import registration
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.utils import atomic_file, config_utils

from tests.helpers.step_up_users import enroll_totp, isolated_users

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


def _put(body: dict, *, role: str = "admin", is_human: bool = True, who: str = "boss"):
    person = AgentIdentity.for_role(who, role, is_human=is_human)
    app.dependency_overrides[get_verified_identity] = lambda: person
    return TestClient(app).put("/v1/admin/registration", json=body)


def _choose(value: object, **who) -> int:
    return _put({"open": value}, **who).status_code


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


def _replace_during_the_next_read(server, monkeypatch, *, seen_first: bool) -> list[float]:
    """有人又按了開關：下一次來讀時剛好在換檔，停一下再看才換好（ADR-0361 決定 19）.

    ``seen_first``：先看到檔案、讀的時候才不見；不然是第一眼就看不到。回傳停過哪幾次。
    """
    aside, pauses = server.with_name("being-replaced"), []
    real = config_utils.resource_manager.exists

    def _look(path):
        if path != server or pauses or aside.exists():
            return real(path)
        seen = real(path)
        server.replace(aside)
        return seen if seen_first else real(path)

    def _pause(seconds: float) -> None:
        pauses.append(seconds)
        if aside.exists():
            aside.replace(server)

    monkeypatch.setattr(config_utils.resource_manager, "exists", _look)
    monkeypatch.setattr(atomic_file, "_pause", _pause)
    return pauses


@pytest.mark.parametrize("seen_first", [False, True])
@pytest.mark.parametrize(("cloud", "chosen"), [(False, False), (True, True)])
def test_a_file_being_replaced_is_not_the_same_as_never_chosen(
    server, monkeypatch, cloud, chosen, seen_first
) -> None:
    """選的和預設相反：換檔的那一下讀成「沒選過」就會錯，讀成「讀不懂」（``None``）也不對."""
    monkeypatch.setattr(registration, "CLOUD_MODE", cloud)
    assert _choose(chosen) == 200
    pauses = _replace_during_the_next_read(server, monkeypatch, seen_first=seen_first)
    assert registration.registration_open() is chosen
    assert len(pauses) == 1  # 真的碰上了


def test_registering_while_the_file_is_being_replaced_is_still_refused(server, monkeypatch) -> None:
    assert _choose(value=False) == 200
    pauses = _replace_during_the_next_read(server, monkeypatch, seen_first=False)
    assert _register() == CLOSED
    assert len(pauses) == 1
    assert AuthService().get_all_users() == []


@pytest.mark.parametrize("by_the_switch", [True, False])
def test_the_first_choice_is_seen_at_once(server, monkeypatch, by_the_switch) -> None:
    """平常沒有這個檔，「不在」會記下來；設定頁或還原備份放好之後，馬上讀得到."""
    assert _shown() == {True}
    if by_the_switch:
        assert _choose(value=False) == 200
    else:
        server.write_text('{"open": false}', encoding="utf-8")
        assert _shown() == {False}
    # 接著又換一次檔，也不照先前記的「不在」回答
    _replace_during_the_next_read(server, monkeypatch, seen_first=False)
    assert _register() == CLOSED
    assert _shown() == {False}


def test_no_file_is_waited_for_only_once(monkeypatch) -> None:
    """健康檢查一直在問，平常又沒有這個檔：只有第一次多等一下."""
    pauses: list[float] = []
    monkeypatch.setattr(atomic_file, "_pause", pauses.append)
    for _ in range(20):
        assert _shown() == {True}
    assert pauses == list(atomic_file.LOOK_AGAIN_SECONDS)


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


def test_an_administrator_changes_it_and_it_works_at_once(server, caplog) -> None:
    for wanted in (False, True):
        with caplog.at_level(logging.WARNING):
            assert _choose(wanted) == 200
        assert f"AUDIT: admin boss set self-registration open={wanted}" in caplog.text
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


def test_it_follows_the_same_step_up_rule_as_adding_an_account(server) -> None:
    """有管理員打開了本人驗證：沒打開的管理員改不了（ADR-0352 帳號之間的規則）."""
    keyed, plain = (
        AuthService().create_user(f"{name}@example.com", PW, role="admin")
        for name in ("keyed", "plain")
    )
    enroll_totp(keyed.id)
    assert _choose(value=False, who=plain.id) == 403
    assert not server.exists()
    assert _choose(value=False, who=keyed.id) == 200


def test_a_choice_that_cannot_be_saved_says_so_and_changes_nothing(monkeypatch) -> None:
    def _full(*_args: object) -> None:
        raise OSError

    assert _choose(value=False) == 200
    monkeypatch.setattr(config_utils.resource_manager, "write_json", _full)
    reply = _put({"open": True})
    assert (reply.status_code, reply.json()["detail"]["code"]) == (500, "CONFIG_SAVE_FAILED")
    assert _shown() == {False}


@pytest.mark.parametrize("body", [{"open": "yes"}, {}, {"open": True, "cloud": False}])
def test_only_the_one_value_is_accepted(server, body) -> None:
    assert _put(body).status_code == 422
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
