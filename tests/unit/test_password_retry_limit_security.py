"""「再打一次密碼」：九個動作共用一個上限、密碼不在事件迴圈上算、驗的時候變了就停（ADR-0380）."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import httpx
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.main import app
from src.routers import admin as admin_router
from src.routers import auth as auth_router
from src.routers import souls as souls_router
from src.routers import system as system_router
from src.services import password_work
from src.services.agent_reset import orchestrator
from src.services.auth_service import AuthService
from src.services.user_service import UserService
from src.utils import step_up_policy

from tests.helpers.step_up_users import isolated_users

PW = "Made-up-pass-1"
NEW = "Made-up-pass-2"
ACTIONS = {
    "change-password": ("POST", "/v1/auth/change-password",
                        {"current_password": PW, "new_password": NEW}),
    "clear": ("POST", "/v1/auth/clear-my-data", {"current_password": PW}),
    "export": ("POST", "/v1/auth/export-my-data",
               {"current_password": PW, "passphrase": "p" * 12}),
    "reset": ("POST", "/v1/admin/agents/Jin/reset",
              {"confirm": True, "confirm_agent_id": "Jin", "current_password": PW}),
    "edit-soul": ("POST", "/v1/souls/ProbeSoul", {"persona": "p", "admin_password": PW}),
    "delete-soul": ("DELETE", "/v1/souls/ProbeSoul", {"admin_password": PW}),
    "restore": ("POST", "/v1/system/restore/run", {"filename": "a.zip", "current_password": PW}),
    "import": ("POST", "/v1/system/settings/import", {"snapshot": {}, "current_password": PW}),
    "download": ("POST", "/v1/system/backups/a.zip/download",
                 {"passphrase": "p" * 16, "current_password": PW}),
}
ADMIN_ONLY = {"reset", "edit-soul", "delete-soul", "restore", "import", "download"}


@pytest.fixture
def reached(monkeypatch):
    """密碼過了之後的第一步換成「記下名字、停住」：測試不碰任何真的資料."""
    names: list[str] = []

    def stop(name: str):
        def _stop(*_a, **_k):
            names.append(name)
            raise ToukaException(ErrorCode.SYSTEM_ERROR)
        return _stop

    def astop(name: str):
        async def _stop(*_a, **_k):
            stop(name)()
        return _stop

    monkeypatch.setattr(auth_router, "clear_owned_projects", astop("clear"))
    monkeypatch.setattr(auth_router, "create_encrypted_export", astop("export"))
    monkeypatch.setattr(orchestrator.last_result, "start", stop("reset"))
    monkeypatch.setattr(orchestrator, "assert_agent_resettable", lambda c, _a: c)
    monkeypatch.setattr(souls_router, "_config_before_save", stop("edit-soul"))
    monkeypatch.setattr(souls_router.destructive_ops, "stop_heartbeats", stop("delete-soul"))
    monkeypatch.setattr(system_router.system_backup, "backup_script", stop("restore"))
    monkeypatch.setattr(system_router.system_backup, "is_listed_snapshot", stop("download"))
    monkeypatch.setattr(system_router, "run_backup_job", astop("import"))
    return names


@pytest.fixture(autouse=True)
def boss(monkeypatch):
    app.dependency_overrides.clear()
    monkeypatch.setattr(AuthService, "hash_password", lambda _s, plain: f"h:{plain}")
    monkeypatch.setattr(AuthService, "verify_password", lambda _s, plain, h: h == f"h:{plain}")
    with isolated_users():
        auth = AuthService()
        user = auth.create_user("boss@example.com", PW, role="admin")
        auth.create_user("second@example.com", PW, role="admin")
        yield user
    system_router._last_restore = system_router.RestoreStatus(state="idle")


def _place() -> dict[str, str]:
    tokens = AuthService().authenticate_user("boss@example.com", PW)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _do(action: str, head: dict[str, str], *, wrong: bool = False) -> httpx.Response:
    method, path, body = ACTIONS[action]
    if wrong:
        body = {k: "wrong" if k in ("current_password", "admin_password") else v
                for k, v in body.items()}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.request(method, path, json=body, headers=head)


def _code(reply: httpx.Response) -> str:
    detail = reply.json().get("detail")
    return detail.get("code", "") if isinstance(detail, dict) else ""


@pytest.mark.parametrize("action", ACTIONS)
async def test_the_eleventh_try_is_refused_without_checking(action, reached, monkeypatch) -> None:
    here, elsewhere = _place(), _place()
    others = [name for name in ACTIONS if name != action]
    for i in range(10):  # 前十次用別的動作打錯：同一個上限
        reply = await _do(others[i % len(others)], here, wrong=True)
        assert (reply.status_code, _code(reply)) == (403, "AUTH_REAUTH_FAILED")
    real = AuthService.verify_password
    checked: list[str] = []
    monkeypatch.setattr(
        AuthService, "verify_password", lambda s, p, h: checked.append(p) or real(s, p, h)
    )
    reply = await _do(action, here)
    assert (reply.status_code, _code(reply), checked) == (429, "AUTH_RATE_LIMITED", [])
    assert reached == []
    await _do(action, elsewhere)  # 另一處登入不受影響
    assert checked == [PW]


@pytest.mark.parametrize("action", ACTIONS)
async def test_getting_it_right_clears_the_count(action, reached) -> None:
    here = _place()
    for _ in range(9):
        await _do("clear", here, wrong=True)
    assert (await _do(action, here)).status_code != 429
    if action == "change-password":  # 改密碼後這張卡作廢，重新登入
        return
    assert [(await _do("clear", here, wrong=True)).status_code for _ in range(9)] == [403] * 9


async def test_the_owner_being_right_does_not_hand_out_more_guesses(reached) -> None:
    """登入被偷時兩邊是同一處：本人一直打對，對方也只能錯 45 次（和登入的來源總量一樣）."""
    here, elsewhere = _place(), _place()
    codes: list[int] = []
    for _ in range(7):
        codes += [(await _do("clear", here, wrong=True)).status_code for _ in range(9)]
        await _do("clear", here)
    assert (codes.count(403), codes.count(429), len(reached)) == (45, 18, 5)
    await _do("clear", elsewhere)  # 本人重新登入就能繼續
    assert len(reached) == 6


@pytest.mark.parametrize("action", [*ACTIONS, "login", "register"])
async def test_password_work_is_off_the_event_loop(action, reached, monkeypatch) -> None:
    """也不佔用大家共用的執行緒：登入與註冊、重打密碼各有自己的."""
    here = _place()
    threads: set[str] = set()

    def note() -> None:
        threads.add(threading.current_thread().name.rpartition("_")[0])

    monkeypatch.setattr(
        AuthService, "hash_password", lambda _s, plain: note() or f"h:{plain}"
    )
    monkeypatch.setattr(
        AuthService, "verify_password", lambda _s, plain, h: note() or h == f"h:{plain}"
    )
    if action in ACTIONS:
        await _do(action, here)
    else:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            body = {"email": f"{action}@example.com", "password": PW}
            await client.post(f"/v1/auth/{action}", json=body)
    assert threads == {"password-retry" if action in ACTIONS else "password-sign-in"}


def test_only_a_few_passwords_are_worked_out_at_once() -> None:
    """密碼故意算得慢：一次太多個，會把電腦佔滿，對話跟著變慢."""
    pools = (password_work.sign_in_pool, password_work.retry_pool)
    assert [pool._max_workers for pool in pools] == [2, 1]


@pytest.mark.parametrize("action", ["clear", "change-password"])
async def test_wrong_retries_do_not_hold_up_someone_elses_login(action, monkeypatch) -> None:
    """重打密碼另外排隊：有帳號的人一直打錯，別人登入不用排在他後面."""
    here = _place()
    release = threading.Event()

    def verify(_self, plain: str, hashed: str) -> bool:
        if plain == "wrong":
            release.wait(30)
        return hashed == f"h:{plain}"

    monkeypatch.setattr(AuthService, "verify_password", verify)
    flood = [asyncio.create_task(_do(action, here, wrong=True)) for _ in range(5)]
    transport = httpx.ASGITransport(app=app, client=("8.8.8.8", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            while sum(map(len, password_work.password_attempts._attempts.values())) < 5:
                await asyncio.sleep(0)  # 記次數和排進隊伍是同一步
            body = {"email": "second@example.com", "password": PW}
            login = asyncio.create_task(client.post("/v1/auth/login", json=body))
            done, _ = await asyncio.wait([login], timeout=10)
        finally:
            release.set()
        assert (await login).status_code == 200
        assert done == {login}
    assert {(await reply).status_code for reply in flood} == {403}


def _changes(user_id: str) -> dict[str, object]:
    """每種只改一個欄位（管理頁停權或改密碼時會連登入一起撤銷，那樣分不出是哪一條擋的）."""

    def write(field: str, value: object):
        return lambda: AuthService()._atomic_users_write(
            lambda all_: [setattr(u, field, value) for u in all_ if u.id == user_id]
        )

    return {
        "suspended": write("status", "suspended"),
        "password": write("hashed_password", "h:By-admin-9"),
        "deleted": lambda: UserService().delete_user(user_id),
        "signed-out": write("refresh_sessions", []),
        "demoted": write("role", "normal"),
        "renamed": write("display_name", "After"),
    }


def _change_while_checking(monkeypatch, change) -> None:
    real = AuthService.verify_password
    pending = [change]

    def verify(self, plain, hashed):
        ok = real(self, plain, hashed)
        if pending:
            pending.pop()()
        return ok

    monkeypatch.setattr(AuthService, "verify_password", verify)


@pytest.mark.parametrize("change", ["suspended", "password", "deleted", "signed-out"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_a_change_during_the_check_stops_the_action(
    action, change, boss, reached, monkeypatch
) -> None:
    here = _place()
    _change_while_checking(monkeypatch, _changes(boss.id)[change])
    reply = await _do(action, here)
    assert (reply.status_code, _code(reply), reached) == (401, "AUTH_INVALID_TOKEN", [])
    now = AuthService().get_user_by_id(boss.id)
    assert now is None or now.hashed_password != f"h:{NEW}"


async def test_the_export_is_of_the_account_as_it_is_after_the_check(boss, monkeypatch) -> None:
    here = _place()
    _change_while_checking(monkeypatch, _changes(boss.id)["renamed"])
    exported: list[str | None] = []

    async def export(user, _passphrase):
        exported.append(user.display_name)
        raise ToukaException(ErrorCode.SYSTEM_ERROR)

    monkeypatch.setattr(auth_router, "create_encrypted_export", export)
    await _do("export", here)
    assert exported == ["After"]


@pytest.mark.parametrize("action", sorted(ADMIN_ONLY))
async def test_losing_the_role_during_the_check_stops_it(
    action, boss, reached, monkeypatch
) -> None:
    here = _place()
    _change_while_checking(monkeypatch, _changes(boss.id)["demoted"])
    reply = await _do(action, here)
    assert (reply.status_code, reached) == (403, [])


@pytest.mark.parametrize("action", ["reset", "delete-soul"])
async def test_a_restore_that_starts_during_the_check_wins(action, reached, monkeypatch) -> None:
    here = _place()
    _change_while_checking(monkeypatch, lambda: system_router._record_restore("running"))
    reply = await _do(action, here)
    assert (reply.status_code, _code(reply), reached) == (409, "SYSTEM_RESTORE_IN_PROGRESS", [])


@pytest.fixture
def scrub_reasons(monkeypatch):
    """重置改成連備份一起清；回被擋下時寫進稽核的原因."""
    monkeypatch.setitem(ACTIONS, "reset", (
        "POST", "/v1/admin/agents/Jin/reset",
        {"confirm": True, "confirm_agent_id": "Jin", "current_password": PW,
         "scrub_backups": True, "scrub_acknowledged": True}))
    reasons: list[str] = []
    monkeypatch.setattr(admin_router, "scrub_rejected", lambda _a, _t, why: reasons.append(why))
    return reasons


async def test_a_scrub_refused_by_the_limit_says_why(scrub_reasons, caplog) -> None:
    here = _place()
    with caplog.at_level(logging.WARNING):
        for _ in range(11):
            await _do("reset", here, wrong=True)
    assert scrub_reasons == ["bad_password"] * 10 + ["rate_limited"]


async def test_a_scrub_stopped_by_a_sign_out_says_why(boss, scrub_reasons, monkeypatch) -> None:
    here = _place()
    _change_while_checking(monkeypatch, _changes(boss.id)["signed-out"])
    await _do("reset", here)
    assert scrub_reasons == ["access_changed"]


@pytest.mark.parametrize(("busy", "code"), [
    ("reset_in_progress", "AGENT_RESET_IN_PROGRESS"),
    ("memory_scrub_in_progress", "MEMORY_SCRUB_IN_PROGRESS"),
])
async def test_a_reset_that_starts_during_the_check_stops_the_restore(
    busy, code, reached, monkeypatch
) -> None:
    """反過來也要擋：查「重置中」在驗完密碼之後."""
    here = _place()
    _change_while_checking(monkeypatch, lambda: setattr(system_router, busy, lambda: True))
    monkeypatch.setattr(system_router, busy, lambda: False)
    reply = await _do("restore", here)
    assert (reply.status_code, _code(reply), reached) == (409, code, [])


@pytest.mark.parametrize(("action", "router", "first_check"), [
    ("restore", system_router, "memory_scrub_in_progress"),
    ("reset", admin_router, "restore_in_progress"),
    ("delete-soul", souls_router, "restore_in_progress"),
])
async def test_nobody_gets_in_between_the_check_and_the_mark(
    action, router, first_check, reached, monkeypatch
) -> None:
    """查完「對方沒在跑」到標上「我在跑」之間不能有 await，不然兩個會同時跑."""

    def check() -> bool:
        reached.clear()
        asyncio.get_running_loop().call_soon(reached.append, "someone else")
        return False

    def mark(_state: str) -> None:
        reached.append("restore")
        raise ToukaException(ErrorCode.SYSTEM_ERROR)

    async def stop_commands() -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(router, first_check, check)
    if action == "restore":  # 標記在找備份檔之後：檔案的檢查都當作通過
        backup = system_router.system_backup
        monkeypatch.setattr(backup, "backup_script", lambda: Path("script"))
        monkeypatch.setattr(backup, "is_listed_snapshot", lambda _name, folder: folder / "a.zip")
        monkeypatch.setattr(system_router, "validate_no_symlink_escape", lambda *_a: True)
        monkeypatch.setattr(system_router, "_oauth_restore_destination_populated", lambda: False)
        monkeypatch.setattr(system_router, "_record_restore", mark)
        monkeypatch.setattr(system_router, "_stop_commands_for_restore", stop_commands)
    await _do(action, _place())
    assert reached[0] == action


@pytest.mark.parametrize(("path", "body", "answer"), [
    ("totp/begin", {}, (409, "AUTH_STEP_UP_UNAVAILABLE")),
    ("webauthn/register/begin", {}, (409, "AUTH_STEP_UP_UNAVAILABLE")),
    ("recovery", {"code": "ABCD-EFGH"}, (403, "AUTH_STEP_UP_FAILED")),
    ("recovery/webauthn", {"code": "ABCD-EFGH"}, (403, "AUTH_STEP_UP_FAILED")),
    ("reconfirm/begin", {"method": "totp"}, (403, "AUTH_STEP_UP_REQUIRED")),
])
async def test_closed_step_up_does_no_password_work(path, body, answer, monkeypatch) -> None:
    """本人驗證還沒開放：結果已經注定，就不在事件迴圈上算密碼；回答和以前一樣."""
    monkeypatch.setattr(step_up_policy, "STEP_UP_ENROLLMENT_OPEN", False)
    monkeypatch.setattr(AuthSecretManager, "is_persistent", lambda: True)  # 正式環境的樣子
    here = _place()
    checked: list[str] = []
    monkeypatch.setattr(
        AuthService, "verify_password", lambda _s, plain, _h: checked.append(plain) or True
    )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        reply = await client.post(
            f"/v1/auth/step-up/{path}", json={"current_password": PW, **body}, headers=here
        )
    assert ((reply.status_code, _code(reply)), checked) == (answer, [])
