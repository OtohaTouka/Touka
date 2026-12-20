"""送給小幫手的帳號標記（ADR-0353 PR 3c-2）.

小幫手開租約時記下標記，之後不同就結束、不知道就暫停。哪些動作會讓它改變，用真的 ``AuthService``
做一遍；讀不到、正在還原只是「不知道」，不能因為一次讀取失敗就收掉 7 天的租約。
這是訊號不是閘門，只准 poll 用：閘門讀不到要擋，派工時要另外嚴格查。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_bridge import ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN
from src.services import local_lease_signal as module
from src.services import paired_account as account_module
from src.services.auth_service import AuthService
from src.services.local_lease_signal import UNREADABLE_PAUSE_SECONDS, read_paired_account
from src.services.user_service import UserService

from tests.helpers.step_up_users import T0
from tests.lint.test_tests_readme_listing import git_ls_files

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.user import User

REPO = Path(__file__).resolve().parents[2]
NAME = "read_paired_account"
DEFINED_IN = "ToukaProxy/src/services/local_lease_signal.py"
USED_IN = "ToukaProxy/src/routers/local_bridge.py"
MODULE = "local_lease_signal"
# 有 Python 程式的資料夾（tests 另外有自己的規則；violations 是 lint 的反例）
_SOURCE_ROOTS = (
    "ToukaDispatch",
    "ToukaHeartbeat",
    "ToukaIDE",
    "ToukaLocal",
    "ToukaMemory",
    "ToukaProxy",
    "scripts",
    "violations",
)
_PRUNED = {"node_modules", "__pycache__"}

EMAIL = "owner@test.io"
PASSWORD = "Password123!"  # noqa: S105
MARK = re.compile(r"[0-9a-f]{64}")


class _Users:
    def __init__(self, users: list[Any] | None = None, error: Exception | None = None) -> None:
        self._users = users or []
        self.error = error
        self.reads = 0

    def get_all_users(self) -> list[Any]:
        self.reads += 1
        if self.error is not None:
            raise self.error
        return self._users


class _Clock:
    def __init__(self) -> None:
        self.now = float(T0)

    def __call__(self) -> int:
        return int(self.now)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Any:
    """業務時鐘：改密碼、登入、撤銷都看它。"""
    made = _Clock()
    with (
        patch("src.services.auth_service.get_current_epoch", made),
        patch("src.services.user_service.get_current_epoch", made),
    ):
        yield made


@pytest.fixture
def mono(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """讀不到之後隔多久再讀，看的是單調時鐘。"""
    made = _Clock()
    monkeypatch.setattr(module, "get_monotonic_ms", lambda: int(made.now * 1000))
    return made


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_module, "restore_running", lambda: False)
    monkeypatch.setattr(module, "_last_failure", module._LastFailure())


@pytest.fixture
def auth(tmp_path: Path, clock: _Clock) -> AuthService:
    """兩個管理員：其中一個是配對的人，才降級得了、停權得了。"""
    made = AuthService(users_file_path=str(tmp_path / "users.json"))
    made.create_user(EMAIL, PASSWORD, role="admin")
    made.create_user("second@test.io", PASSWORD, role="admin")
    return made


def _owner(auth: AuthService) -> User:
    user = auth.get_user_by_email(EMAIL)
    assert user is not None
    return user


def _login(auth: AuthService) -> str:
    return auth.authenticate_user(EMAIL, PASSWORD)["refresh_token"]


# --- 哪些動作會讓標記改變 ---


def test_the_mark_is_a_stable_fingerprint(auth: AuthService) -> None:
    human = _owner(auth).id
    mark = read_paired_account(human, auth)
    assert MARK.fullmatch(mark)
    assert read_paired_account(human, auth) == mark
    other = next(u.id for u in auth.get_all_users() if u.id != human)
    assert read_paired_account(other, auth) != mark


def _change_own_password(auth: AuthService) -> None:
    UserService(auth).change_own_password(_owner(auth).id, PASSWORD, "Another123!")


def _admin_changes_password(auth: AuthService) -> None:
    UserService(auth).admin_update_user(_owner(auth).id, {"password": "Another123!"})


def _log_out_everywhere(auth: AuthService) -> None:
    assert auth.logout_with_refresh_token(_login(auth), everywhere=True)


def _suspend_and_back(auth: AuthService) -> None:
    for status in ("suspended", "active"):
        UserService(auth).admin_update_user(_owner(auth).id, {"status": status})


def _restored(auth: AuthService) -> None:
    def _mutate(users: list[User]) -> None:
        for user in users:
            user.restore_id = "0" * 32

    auth._atomic_users_write(_mutate)


@pytest.mark.parametrize(
    "act",
    [
        _change_own_password,
        _admin_changes_password,
        _log_out_everywhere,
        _suspend_and_back,
        _restored,
    ],
)
def test_the_mark_changes(
    auth: AuthService, clock: _Clock, act: Callable[[AuthService], None]
) -> None:
    human = _owner(auth).id
    before = read_paired_account(human, auth)
    clock.now += 60
    act(auth)
    after = read_paired_account(human, auth)
    assert MARK.fullmatch(after)
    assert after != before


def test_reusing_a_stolen_card_changes_the_mark(auth: AuthService, clock: _Clock) -> None:
    human = _owner(auth).id
    first = _login(auth)
    clock.now += 60
    second = auth.refresh_access_token(first)["refresh_token"]
    clock.now += 600
    auth.refresh_access_token(second)
    before = read_paired_account(human, auth)
    with pytest.raises(ToukaException):
        auth.refresh_access_token(first)
    assert read_paired_account(human, auth) != before


def _log_out_here(auth: AuthService) -> None:
    assert auth.logout_with_refresh_token(_login(auth), everywhere=False)


def _edit_profile(auth: AuthService) -> None:
    UserService(auth).admin_update_user(_owner(auth).id, {"bio": "hello"})


@pytest.mark.parametrize("act", [_login, _log_out_here, _edit_profile])
def test_everyday_actions_keep_the_mark(
    auth: AuthService, clock: _Clock, act: Callable[[AuthService], object]
) -> None:
    """登入、只登出一處（ADR-0336）、改個人資料：租約照舊。"""
    human = _owner(auth).id
    before = read_paired_account(human, auth)
    clock.now += 60
    act(auth)
    assert read_paired_account(human, auth) == before


# --- 帳號不能用 ---


@pytest.mark.parametrize("change", [{"status": "suspended"}, {"role": "normal"}])
def test_a_suspended_or_demoted_account_is_blocked(auth: AuthService, change: dict) -> None:
    """降級不會動水位，所以另外看：配對的端點要管理員（継初）。"""
    human = _owner(auth).id
    UserService(auth).admin_update_user(human, change)
    assert read_paired_account(human, auth) == ACCOUNT_BLOCKED


def test_a_missing_person_is_blocked(auth: AuthService) -> None:
    assert read_paired_account("someone-else", auth) == ACCOUNT_BLOCKED
    assert read_paired_account(None, auth) == ACCOUNT_BLOCKED


# --- 暫時不知道 ---


def test_a_restore_in_progress_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    users = _Users()
    monkeypatch.setattr(account_module, "restore_running", lambda: True)
    assert read_paired_account("owner", users) == ACCOUNT_UNKNOWN
    # 正在還原時不讀使用者檔：檔案可能已經被蓋回
    assert users.reads == 0


@pytest.mark.parametrize(
    "error",
    [
        ToukaException(ErrorCode.PERSISTENCE_ERROR),
        OSError("locked"),
        ValueError("bad json"),
        TypeError("bad record"),
        KeyError("id"),
    ],
)
def test_an_unreadable_user_file_is_unknown(error: Exception) -> None:
    """查不了也不能變成 500：那樣小幫手就斷線了。"""
    assert read_paired_account("owner", _Users(error=error)) == ACCOUNT_UNKNOWN


def test_no_users_at_all_is_unknown(tmp_path: Path) -> None:
    """使用者檔不在時讀成空清單：是檔案不見了，不是這個人被刪了（DEV-A）。"""
    nobody = AuthService(users_file_path=str(tmp_path / "missing.json"))
    assert read_paired_account("owner", nobody) == ACCOUNT_UNKNOWN


def test_an_unexpected_error_while_checking_restore_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken() -> bool:
        raise LookupError

    monkeypatch.setattr(account_module, "restore_running", _broken)
    assert read_paired_account("owner", _Users()) == ACCOUNT_UNKNOWN


def test_a_broken_file_is_not_read_on_every_poll(auth: AuthService, mono: _Clock) -> None:
    """讀不懂時每次讀都會寫整段錯誤：隔一陣子再讀，不洗版；讀到了就不再隔（DEV-A）。"""
    human = _owner(auth).id
    broken = _Users(error=OSError("locked"))
    for _ in range(3):
        assert read_paired_account(human, broken) == ACCOUNT_UNKNOWN
    assert broken.reads == 1
    mono.now += UNREADABLE_PAUSE_SECONDS - 1
    assert read_paired_account(human, auth) == ACCOUNT_UNKNOWN
    mono.now += 1
    assert MARK.fullmatch(read_paired_account(human, auth))
    assert MARK.fullmatch(read_paired_account(human, auth))


def _python_files() -> list[str]:
    """產品與腳本的 .py：只走程式所在的資料夾，不走 ``data``、測試、虛擬環境與 node_modules。"""
    found: list[str] = []
    for root in _SOURCE_ROOTS:
        for folder, dirs, files in (REPO / root).walk():
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _PRUNED]
            found += [
                "/".join((folder / f).relative_to(REPO).parts) for f in files if f.endswith(".py")
            ]
    return found


def _tracked_python_tops() -> set[str]:
    """git 追蹤的 .py 在哪些最上層資料夾（根目錄的檔記成 ``"."``）。

    只看追蹤的檔：在主資料夾跑時不會走進備份、專案這類使用者資料夾。
    """
    names = git_ls_files("*.py")
    return {name.split("/", 1)[0] if "/" in name else "." for name in names}


def test_the_search_covers_every_python_folder() -> None:
    """有 .py 的上層資料夾都要在搜尋範圍（或是 tests）；新增時加進 ``_SOURCE_ROOTS``。"""
    assert all((REPO / root).is_dir() for root in _SOURCE_ROOTS)
    tops = _tracked_python_tops()
    assert "." not in tops, "根目錄的 .py 不在搜尋範圍裡"
    assert tops <= set(_SOURCE_ROOTS) | {"tests"}


def test_only_the_poll_route_uses_it() -> None:
    """這個查詢是訊號不是閘門，只准 poll 用：定義它的模組與路由的 ``poll`` 以外都不能提到。"""
    files = _python_files()
    assert DEFINED_IN in files
    sources = {p: (REPO / p).read_text(encoding="utf-8") for p in files}
    assert sorted(p for p, s in sources.items() if NAME in s) == sorted([DEFINED_IN, USED_IN])
    # 模組名稱也一樣：別處匯入整個模組再取函式，函式名稱可以不出現在那個檔
    assert {p for p, s in sources.items() if MODULE in s} <= {DEFINED_IN, USED_IN}

    tree = ast.parse((REPO / USED_IN).read_text(encoding="utf-8"))
    imports = [
        alias
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in (NAME, MODULE)
    ]
    # 只准原名匯入函式本身：換了名字或匯入整個模組，下面只找原名的檢查就看不到
    assert [(a.name, a.asname) for a in imports] == [(NAME, None)]
    inside_poll: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "poll":
            inside_poll |= {id(child) for child in ast.walk(node)}
    uses = [
        n
        for n in ast.walk(tree)
        if (isinstance(n, ast.Name) and n.id == NAME)
        or (isinstance(n, ast.Attribute) and n.attr == NAME)
    ]
    assert uses, "poll 要把帳號標記送給小幫手"
    assert all(id(n) in inside_poll for n in uses)
