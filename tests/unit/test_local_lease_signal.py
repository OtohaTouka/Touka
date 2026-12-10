"""本人驗證不 OK 就要小幫手結束租約的寬鬆查詢（ADR-0353 決定 8）.

讀不到、正在還原、沒有能用的方式（沒登記、只有待確認的、恢復進行中）、找不到人、停權都回 False
（要結束，往收緊的方向）。
這個查詢只准 poll 用來發結束訊號：任何閘門與帳號之間的規則都不能用它（ADR-0352：閘門讀不到要擋）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.step_up import (
    PendingTotp,
    PendingWebAuthn,
    StepUpState,
    TotpCredential,
    WebAuthnCredential,
)
from src.services import local_lease_signal as module
from src.services.local_lease_signal import local_exec_step_up_ok
from src.utils.step_up_policy import RECOVERY_PENDING_TTL_SEC

from tests.helpers.step_up_users import T0, install_clock
from tests.lint.test_tests_readme_listing import git_ls_files

REPO = Path(__file__).resolve().parents[2]
NAME = "local_exec_step_up_ok"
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


class _Users:
    def __init__(self, users: list[Any] | None = None, error: Exception | None = None) -> None:
        self._users = users or []
        self._error = error
        self.reads = 0

    def get_all_users(self) -> list[Any]:
        self.reads += 1
        if self._error is not None:
            raise self._error
        return self._users


def _totp(*, needs_reconfirm: bool = False) -> TotpCredential:
    return TotpCredential.model_construct(
        secret_sealed="sealed", created_at=T0, needs_reconfirm=needs_reconfirm
    )


def _key(*, needs_reconfirm: bool = False) -> WebAuthnCredential:
    return WebAuthnCredential.model_construct(
        credential_id="cred",
        public_key="key",
        sign_count=0,
        created_at=T0,
        name="phone",
        needs_reconfirm=needs_reconfirm,
    )


def _recovering(issued_at: int) -> PendingTotp:
    return _pending_totp("recovery", issued_at)


def _pending_totp(purpose: str, issued_at: int = T0) -> PendingTotp:
    return PendingTotp.model_construct(
        secret_sealed="sealed", sid="s", purpose=purpose, issued_at=issued_at, token_hash="0"
    )


def _pending_key(purpose: str, issued_at: int = T0) -> PendingWebAuthn:
    return PendingWebAuthn.model_construct(
        challenge="c",
        challenge_issued_at=issued_at,
        sid="s",
        purpose=purpose,
        issued_at=issued_at,
        token_hash="0",
    )


def _user(user_id: str, *, enrolled: bool = False, active: bool = True, **step_up: Any) -> Any:
    if enrolled:
        step_up.setdefault("totp", _totp())
    state = StepUpState.model_construct(**step_up)
    return SimpleNamespace(id=user_id, is_active=active, step_up=state)


@pytest.fixture(autouse=True)
def _not_restoring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "restore_running", lambda: False)


def test_an_enrolled_person_is_ok() -> None:
    users = _Users([_user("other", enrolled=False), _user("owner", enrolled=True)])
    assert local_exec_step_up_ok("owner", users) is True


def test_a_person_without_step_up_is_not_ok() -> None:
    assert local_exec_step_up_ok("owner", _Users([_user("owner", enrolled=False)])) is False


def test_someone_else_being_enrolled_does_not_count() -> None:
    assert local_exec_step_up_ok("owner", _Users([_user("other", enrolled=True)])) is False


def test_only_methods_waiting_for_reconfirm_are_not_ok() -> None:
    """還原帶回來、還沒重新確認的方式不能拿來驗證：只有這些就要結束租約。"""
    keys = [_key(needs_reconfirm=True)]
    waiting = _user("owner", totp=_totp(needs_reconfirm=True), webauthn=keys)
    assert local_exec_step_up_ok("owner", _Users([waiting])) is False


def test_one_usable_method_is_enough() -> None:
    """TOTP 能用、另一把通行密鑰還在等重新確認：有一個能用就算 OK。"""
    person = _user("owner", totp=_totp(), webauthn=[_key(needs_reconfirm=True)])
    assert local_exec_step_up_ok("owner", _Users([person])) is True
    only_key = _user("owner", webauthn=[_key()])
    assert local_exec_step_up_ok("owner", _Users([only_key])) is True


def test_recovery_in_progress_is_not_ok_until_it_runs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """恢復進行中，TOTP 與通行密鑰都不算能用；恢復到期後照原本的方式回到 OK。"""
    clock = install_clock(monkeypatch)
    person = _user("owner", totp=_totp(), webauthn=[_key()], pending_totp=_recovering(T0))
    assert local_exec_step_up_ok("owner", _Users([person])) is False
    clock.tick(RECOVERY_PENDING_TTL_SEC)
    assert local_exec_step_up_ok("owner", _Users([person])) is False
    clock.tick(1)
    assert local_exec_step_up_ok("owner", _Users([person])) is True


def test_a_passkey_recovery_also_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """用通行密鑰走恢復時，舊的 TOTP 也不算能用（恢復可以從兩種方式開始）。"""
    clock = install_clock(monkeypatch)
    person = _user("owner", totp=_totp(), pending_webauthn=_pending_key("recovery"))
    assert local_exec_step_up_ok("owner", _Users([person])) is False
    # 恢復到期後回到 OK：上面的 False 是恢復中造成的，不是查的時候出錯
    clock.tick(RECOVERY_PENDING_TTL_SEC + 1)
    assert local_exec_step_up_ok("owner", _Users([person])) is True


@pytest.mark.parametrize("purpose", ["enable", "add", "replace"])
@pytest.mark.parametrize("kind", ["pending_totp", "pending_webauthn"])
def test_adding_a_method_does_not_end_the_lease(
    monkeypatch: pytest.MonkeyPatch, kind: str, purpose: str
) -> None:
    """登記中的方式不是恢復：原本能用的方式照樣能用，不結束租約。"""
    install_clock(monkeypatch)
    pending = _pending_totp(purpose) if kind == "pending_totp" else _pending_key(purpose)
    person = _user("owner", webauthn=[_key()], **{kind: pending})
    assert local_exec_step_up_ok("owner", _Users([person])) is True


def test_a_suspended_person_is_not_ok() -> None:
    """停權的人做不了本人驗證（嚴格的路徑會拒絕），方式還在也要結束租約。"""
    suspended = _user("owner", enrolled=True, active=False)
    assert local_exec_step_up_ok("owner", _Users([suspended])) is False


def test_a_restore_in_progress_is_not_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    users = _Users([_user("owner", enrolled=True)])
    monkeypatch.setattr(module, "restore_running", lambda: True)
    assert local_exec_step_up_ok("owner", users) is False
    # 正在還原時不讀使用者檔：檔案可能已經被蓋回
    assert users.reads == 0


@pytest.mark.parametrize(
    "error",
    [
        ToukaException(ErrorCode.LOCAL_HELPER_BAD_REQUEST),
        OSError("locked"),
        ValueError("bad json"),
    ],
)
def test_an_unreadable_user_file_is_not_ok(error: Exception) -> None:
    assert local_exec_step_up_ok("owner", _Users(error=error)) is False


@pytest.mark.parametrize("error", [TypeError("bad record"), KeyError("id"), AttributeError("x")])
def test_an_unexpected_error_is_not_ok(error: Exception) -> None:
    """查不了就要小幫手結束租約：沒預料到的錯誤也一樣，不能變成 500、漏送結束訊號。"""
    assert local_exec_step_up_ok("owner", _Users(error=error)) is False


def test_an_unexpected_error_while_checking_restore_is_not_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _broken() -> bool:
        raise LookupError

    monkeypatch.setattr(module, "restore_running", _broken)
    assert local_exec_step_up_ok("owner", _Users([_user("owner", enrolled=True)])) is False


def test_an_odd_user_record_is_not_ok() -> None:
    """紀錄缺欄位（還原或升級到一半）：判斷時丟的錯也算不 OK。"""
    odd = SimpleNamespace(id="owner")
    assert local_exec_step_up_ok("owner", _Users([odd])) is False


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
    """寬鬆查詢只准 poll 用：定義它的模組與路由的 ``poll`` 以外都不能提到。"""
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
    assert uses, "poll 要用寬鬆查詢發結束訊號"
    assert all(id(n) in inside_poll for n in uses)
