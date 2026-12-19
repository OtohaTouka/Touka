"""管理員重設本人驗證（ADR-0352 PR 1b）：主機上的指令只寫請求檔，Proxy 啟動時套用.

全部在 conftest 沙盒：請求檔放在沙盒 users.json 旁的專用資料夾。
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import sys
from pathlib import Path

import pytest
from src import main as main_module
from src.core.security import AuthSecretManager
from src.models.step_up import StepUpResetRequest
from src.services import step_up_reset_service as reset
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.services.step_up_service import StepUpService
from src.utils import step_up_policy as policy
from src.utils.totp import totp_code

if sys.platform == "win32":
    import _winapi  # Windows 才有；建 junction 不需要權限

from tests.helpers.step_up_users import (
    NO_TICKET,
    PW,
    install_clock,
    isolated_users,
    login,
    user_of,
)

EMAIL = "owner@test.com"
_SCRIPTS = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts"


def _load(name: str):
    # 根目錄也有 scripts 套件，照檔案路徑載入 ToukaProxy 的腳本
    spec = importlib.util.spec_from_file_location(f"proxy_script_{name}", _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reset_command = _load("step_up_reset")
manage_backup = _load("manage_backup")


@pytest.fixture
def clock(monkeypatch):
    return install_clock(monkeypatch)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with isolated_users():
        monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
        step_module.clear_restore_running()
        folder = reset.reset_request_dir(AuthService())
        for leftover in folder.glob("*") if folder.is_dir() else []:
            leftover.unlink()
        yield
        for leftover in folder.glob("*") if folder.is_dir() else []:
            leftover.unlink()


@pytest.fixture
def auth() -> AuthService:
    return AuthService()


def _enrolled(auth, clock):
    """登記 TOTP、另外再登入一處；回 (使用者 id, 兩個 sid)."""
    svc = StepUpService(auth)
    auth.create_user(EMAIL, PW)
    user_id, sid = login(auth, EMAIL)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    code = totp_code(start.secret_base32, clock.now // policy.TOTP_PERIOD_SEC)
    svc.confirm_totp(user_id, sid, pending_token=start.pending_token, code=code)
    _, other = login(auth, EMAIL)
    return user_id, (sid, other)


def _requests(auth) -> list:
    folder = reset.reset_request_dir(auth)
    return sorted(folder.glob("*")) if folder.is_dir() else []


# ── 主機上的指令 ─────────────────────────────────────────────────────


def test_without_yes_nothing_is_written(auth, clock, capsys):
    _enrolled(auth, clock)
    before = auth.users_file_path.read_bytes()
    assert reset_command.main(["--user", EMAIL]) == 0
    assert _requests(auth) == []
    assert auth.users_file_path.read_bytes() == before
    out = capsys.readouterr().out
    assert "--yes" in out and "1 authenticator app" in out


def test_yes_writes_only_the_request_file(auth, clock, capsys):
    user_id, _ = _enrolled(auth, clock)
    before = auth.users_file_path.read_bytes()
    assert reset_command.main(["--user", EMAIL, "--yes", "--keep-sessions"]) == 0
    assert auth.users_file_path.read_bytes() == before
    (path,) = _requests(auth)
    request = StepUpResetRequest.model_validate_json(path.read_text(encoding="utf-8"))
    assert request.user_id == user_id and request.keep_sessions
    assert request.temp_password_hash is None
    assert len(request.request_id) == 64
    assert not list(path.parent.glob("*.tmp"))
    assert "restart" in capsys.readouterr().out


def test_temp_password_is_printed_once_and_only_its_hash_is_stored(auth, clock, capsys):
    _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes", "--temp-password"])
    out = capsys.readouterr().out
    temp = next(line.split(": ", 1)[1] for line in out.splitlines() if "Temporary password" in line)
    (path,) = _requests(auth)
    raw = path.read_text(encoding="utf-8")
    assert temp not in raw
    request = StepUpResetRequest.model_validate_json(raw)
    assert auth.verify_password(temp, request.temp_password_hash)


def test_temp_password_cannot_keep_sessions(auth, clock, capsys):
    # 暫時密碼是防密碼外洩，一律登出所有地方；兩個一起用是矛盾的
    _enrolled(auth, clock)
    assert reset_command.main(["--user", EMAIL, "--yes", "--temp-password", "--keep-sessions"]) == 2
    assert _requests(auth) == []
    assert "--keep-sessions" in capsys.readouterr().out


def test_an_unknown_account_writes_nothing(auth, clock):
    assert reset_command.main(["--user", "nobody@test.com", "--yes"]) == 1
    assert _requests(auth) == []


def test_the_backup_does_not_collect_the_request_folder(auth, clock, tmp_path):
    _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    resolver = manage_backup.PathResolver(
        str(tmp_path), env_path=tmp_path / ".env", data_root=tmp_path,
        config_dir=auth.users_file_path.parent,
    )
    names = [str(arc) for _, arc in manage_backup.BackupEngine(resolver).collect_items()]
    assert names and not any(policy.RESET_REQUEST_DIRNAME in name for name in names)


# ── Proxy 啟動時套用 ─────────────────────────────────────────────────


def test_applying_turns_it_off_and_logs_out_everywhere(auth, clock):
    user_id, _ = _enrolled(auth, clock)

    def _lock(user):
        user.step_up.locked_at, user.step_up.lock_sec = clock.now, 60
        user.refresh_sessions[0].step_up_failures = 4

    _mutate(auth, user_id, _lock)
    role_before = user_of(auth, user_id).role
    reset_command.main(["--user", EMAIL, "--yes"])
    assert reset.apply_step_up_reset_requests(auth) == 1
    user = user_of(auth, user_id)
    assert user.step_up.totp is None and user.step_up.recovery_code_hashes == []
    assert user.step_up.lock_sec == 0 and user.step_up.disabled_at == clock.now
    assert user.refresh_sessions == [] and user.tokens_revoked_at == clock.now
    assert user.role == role_before
    assert _requests(auth) == []


def test_keep_sessions_keeps_them_but_clears_their_state(auth, clock):
    user_id, sids = _enrolled(auth, clock)
    _mutate(auth, user_id, lambda u: setattr(u.refresh_sessions[0], "step_up_failures", 4))
    reset_command.main(["--user", EMAIL, "--yes", "--keep-sessions"])
    reset.apply_step_up_reset_requests(auth)
    user = user_of(auth, user_id)
    assert sorted(s.sid for s in user.refresh_sessions) == sorted(sids)
    assert all(s.verified_at is None and s.step_up_failures == 0 for s in user.refresh_sessions)


def test_temp_password_replaces_the_password_and_keeps_the_install_claimed(auth, clock, capsys):
    user_id, _ = _enrolled(auth, clock)
    assert auth.any_claimed_user()
    reset_command.main(["--user", EMAIL, "--yes", "--temp-password"])
    out = capsys.readouterr().out
    temp = next(line.split(": ", 1)[1] for line in out.splitlines() if "Temporary password" in line)
    reset.apply_step_up_reset_requests(auth)
    user = user_of(auth, user_id)
    assert auth.verify_password(temp, user.hashed_password)
    assert not auth.verify_password(PW, user.hashed_password)
    # 不設 is_temp_password：單人安裝設了就回到沒人認領，免登入的本機發卡重新打開（禁令 60）
    assert not user.is_temp_password and auth.any_claimed_user()
    assert user.password_changed_at == clock.now and user.refresh_sessions == []
    # PR 2a D13：記下暫時密碼的時間，狀態據此提示「請改密碼」
    assert user.step_up.temp_password_set_at == clock.now


def test_temp_password_logs_out_everywhere_even_if_the_request_keeps_sessions(auth, clock):
    user_id, _ = _enrolled(auth, clock)
    request = reset.new_reset_request(
        user_id, keep_sessions=True, temp_password_hash=auth.hash_password("Temp-Pass-123")
    )
    reset.write_reset_request(auth, request)
    assert reset.apply_step_up_reset_requests(auth) == 1
    assert user_of(auth, user_id).refresh_sessions == []


def test_a_method_change_before_the_restart_does_not_void_the_request(auth, clock):
    user_id, _ = _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    _mutate(auth, user_id, lambda u: setattr(u.step_up, "methods_epoch", 50))
    assert reset.apply_step_up_reset_requests(auth) == 1
    assert user_of(auth, user_id).step_up.totp is None


def test_a_request_is_applied_only_once_even_if_its_file_stays(auth, clock):
    user_id, (sid, _) = _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes", "--keep-sessions"])
    (path,) = _requests(auth)
    saved = path.read_bytes()
    reset.apply_step_up_reset_requests(auth)
    path.write_bytes(saved)  # 刪檔失敗、當掉：請求檔還在
    clock.tick(60)
    svc = StepUpService(auth)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    code = totp_code(start.secret_base32, clock.now // policy.TOTP_PERIOD_SEC)
    svc.confirm_totp(user_id, sid, pending_token=start.pending_token, code=code)
    assert reset.apply_step_up_reset_requests(auth) == 0
    assert user_of(auth, user_id).step_up.totp is not None
    assert _requests(auth) == []


def test_requests_older_than_a_day_are_dropped(auth, clock):
    user_id, _ = _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    clock.tick(policy.RESET_REQUEST_MAX_AGE_SEC + 1)
    assert reset.apply_step_up_reset_requests(auth) == 0
    assert user_of(auth, user_id).step_up.totp is not None
    assert _requests(auth) == []


def test_the_file_content_decides_the_account_not_its_name(auth, clock):
    user_id, _ = _enrolled(auth, clock)
    auth.create_user("other@test.com", PW)
    other = auth.get_user_by_email("other@test.com")
    reset_command.main(["--user", EMAIL, "--yes"])
    (path,) = _requests(auth)
    path.rename(path.parent / reset.reset_request_name(other.id))
    reset.apply_step_up_reset_requests(auth)
    assert user_of(auth, user_id).step_up.totp is None


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_links_are_not_followed(auth, clock, tmp_path):
    user_id, _ = _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    (path,) = _requests(auth)
    target = tmp_path / "elsewhere.json"
    path.rename(target)
    path.symlink_to(target)
    assert reset.apply_step_up_reset_requests(auth) == 0
    assert user_of(auth, user_id).step_up.totp is not None


@pytest.mark.parametrize(
    "content",
    ["not json", json.dumps({"request_id": "x"}), json.dumps({"extra": 1})],
)
def test_broken_requests_only_warn_and_are_removed(auth, clock, content):
    user_id, _ = _enrolled(auth, clock)
    folder = reset.reset_request_dir(auth)
    folder.mkdir(exist_ok=True)
    (folder / "broken.json").write_text(content, encoding="utf-8")
    assert reset.apply_step_up_reset_requests(auth) == 0
    assert _requests(auth) == []
    assert user_of(auth, user_id).step_up.totp is not None


def test_unknown_users_and_unreadable_users_json_only_warn(auth, clock, monkeypatch):
    _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    (path,) = _requests(auth)
    request = StepUpResetRequest.model_validate_json(path.read_text(encoding="utf-8"))
    path.write_text(request.model_copy(update={"user_id": "gone"}).model_dump_json(), "utf-8")
    assert reset.apply_step_up_reset_requests(auth) == 0
    reset_command.main(["--user", EMAIL, "--yes"])

    def _broken(_self):
        raise OSError

    monkeypatch.setattr(AuthService, "_read_users", _broken)
    assert reset.apply_step_up_reset_requests(auth) == 0


def _link_loop(folder: Path) -> list[Path]:
    """在資料夾裡做出互相指向的兩個連結；Windows 用 junction（不需要權限），其他用 symlink."""
    a, b = folder / "0loop_a", folder / "zloop_b"
    if sys.platform == "win32":
        a.mkdir()
        _winapi.CreateJunction(str(a), str(b))
        a.rmdir()
        _winapi.CreateJunction(str(b), str(a))
    else:
        a.symlink_to(b)
        b.symlink_to(a)
    return [a, b]


def test_a_real_link_loop_does_not_stop_the_startup(auth, clock):
    # 第 1 輪資安審查：連結迴圈讓 resolve() 丟 RuntimeError，Proxy 起不來（重啟循環）
    user_id, _ = _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])
    links = _link_loop(reset.reset_request_dir(auth))
    try:
        assert reset.apply_step_up_reset_requests(auth) == 1
        assert user_of(auth, user_id).step_up.totp is None
    finally:
        for link in links:
            if os.path.lexists(link):
                os.rmdir(link) if sys.platform == "win32" else link.unlink()


@pytest.mark.parametrize("broken", ["list_child_names", "remove_file_no_follow"])
def test_errors_that_are_not_os_errors_do_not_stop_the_startup(auth, clock, monkeypatch, broken):
    # 連結迴圈（RuntimeError）、代理人區的連結（TypeError）之類也只記警告，不讓 Proxy 起不來
    _enrolled(auth, clock)
    reset_command.main(["--user", EMAIL, "--yes"])

    def _boom(*_args, **_kwargs):
        raise RuntimeError

    monkeypatch.setattr(reset.resource_manager, broken, _boom)
    applied = reset.apply_step_up_reset_requests(auth)
    assert applied == (0 if broken == "list_child_names" else 1)


def test_only_the_proxy_lifespan_applies_requests():
    assert "_apply_step_up_resets()" in inspect.getsource(main_module._lifespan_runtime)
    assert "apply_step_up_reset_requests()" in inspect.getsource(main_module._apply_step_up_resets)


def test_the_lifespan_wrapper_swallows_anything(monkeypatch, caplog):
    def _boom():
        raise RuntimeError

    monkeypatch.setattr(main_module, "apply_step_up_reset_requests", _boom)
    main_module._apply_step_up_resets()
    assert "step-up reset" in caplog.text


def _mutate(auth, user_id, change):
    def _apply(users):
        for user in users:
            if user.id == user_id:
                change(user)

    auth._atomic_users_write(_apply)


# ── 照指紋選帳號、唯讀清單（還原缺口）──────────────────────────────────


def _fp(user_id: str) -> str:
    return manage_backup.account_fingerprint(user_id)


def test_the_fingerprint_selects_the_account(auth, clock, capsys):
    user_id, _ = _enrolled(auth, clock)
    assert reset_command.main([f"--user-sha={_fp(user_id)}", "--yes"]) == 0
    (path,) = _requests(auth)
    request = StepUpResetRequest.model_validate_json(path.read_text(encoding="utf-8"))
    assert request.user_id == user_id
    capsys.readouterr()


@pytest.mark.parametrize("value", ["ABCDEF0123456789", "abc", "g" * 16, "0" * 17])
def test_a_malformed_fingerprint_is_refused(auth, clock, value):
    _enrolled(auth, clock)
    assert reset_command.main([f"--user-sha={value}", "--yes"]) != 0
    assert _requests(auth) == []


def test_an_unknown_fingerprint_writes_nothing(auth, clock):
    _enrolled(auth, clock)
    assert reset_command.main(["--user-sha=" + "0" * 16, "--yes"]) == 1
    assert _requests(auth) == []


def test_two_accounts_with_the_same_id_are_refused(auth, clock, monkeypatch):
    user_id, _ = _enrolled(auth, clock)
    twin = user_of(auth, user_id).model_copy(update={"email": "twin@test.com"})
    real = AuthService.get_all_users
    monkeypatch.setattr(AuthService, "get_all_users", lambda self: [*real(self), twin])
    assert reset_command.main([f"--user-sha={_fp(user_id)}", "--yes"]) == 1
    assert _requests(auth) == []


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--user", EMAIL, "--user-sha=" + "0" * 16],
        ["--list", "--user", EMAIL],
        ["--list", "--yes"],
        ["--list", "--temp-password"],
        ["--list", "--keep-sessions"],
        ["--user", EMAIL, "--all"],
    ],
)
def test_option_combinations_that_are_refused(auth, clock, argv):
    _enrolled(auth, clock)
    with pytest.raises(SystemExit) as stop:
        reset_command.main(argv)
    assert stop.value.code == 2
    assert _requests(auth) == []


def test_the_list_is_read_only_and_matches_the_restore_report(auth, clock, capsys):
    user_id, _ = _enrolled(auth, clock)
    auth.create_user("plain@test.com", PW)
    plain = auth.get_user_by_email("plain@test.com")
    users_before = auth.users_file_path.read_bytes()
    assert reset_command.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert _fp(user_id) in out and _fp(plain.id) not in out
    assert all(line.startswith("# ") for line in out.splitlines())
    assert reset_command.main(["--list", "--all"]) == 0
    assert _fp(plain.id) in capsys.readouterr().out
    assert auth.users_file_path.read_bytes() == users_before
    assert _requests(auth) == []


def test_the_preview_escapes_the_account(auth, clock, capsys):
    user_id, _ = _enrolled(auth, clock)
    assert reset_command.main([f"--user-sha={_fp(user_id)}"]) == 0
    out = capsys.readouterr().out
    assert "(" not in out and ")" not in out
    assert manage_backup.safe_text(EMAIL) in out and _fp(user_id) in out


@pytest.mark.parametrize("value", ["u1", "id with space", "\ud800", "a&b|c", "é"])
def test_both_scripts_escape_and_fingerprint_alike(value):
    assert reset_command.safe_text(value) == manage_backup.safe_text(value)
    assert reset_command.account_fingerprint(value) == manage_backup.account_fingerprint(value)
