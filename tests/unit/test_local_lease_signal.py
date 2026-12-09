"""本人驗證不 OK 就要小幫手結束租約的寬鬆查詢（ADR-0353 決定 8）.

讀不到、正在還原、沒登記、找不到人都回 False（要結束，往收緊的方向）。
這個查詢只准 poll 用來發結束訊號：任何閘門與帳號之間的規則都不能用它（ADR-0352：閘門讀不到要擋）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.services import local_lease_signal as module
from src.services.local_lease_signal import local_exec_step_up_ok

REPO = Path(__file__).resolve().parents[2]
NAME = "local_exec_step_up_ok"
DEFINED_IN = "ToukaProxy/src/services/local_lease_signal.py"
USED_IN = "ToukaProxy/src/routers/local_bridge.py"
_SKIPPED = {"node_modules", "__pycache__", "tests"}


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


def _user(user_id: str, *, enrolled: bool) -> Any:
    return SimpleNamespace(id=user_id, step_up=SimpleNamespace(totp=object() if enrolled else None))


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


def _python_files() -> list[str]:
    """產品與腳本的 .py（不含測試、虛擬環境、node_modules）。"""
    found: list[str] = []
    for top in sorted(REPO.iterdir()):
        if not top.is_dir() or top.name.startswith(".") or top.name == "tests":
            continue
        for path in top.rglob("*.py"):
            parts = path.relative_to(REPO).parts
            if any(p.startswith(".") or p in _SKIPPED for p in parts):
                continue
            found.append("/".join(parts))
    return found


def test_only_the_poll_route_uses_it() -> None:
    """寬鬆查詢只准 poll 用：定義它的模組與路由的 ``poll`` 以外都不能提到。"""
    mentioned = [p for p in _python_files() if NAME in (REPO / p).read_text(encoding="utf-8")]
    assert sorted(mentioned) == sorted([DEFINED_IN, USED_IN])

    tree = ast.parse((REPO / USED_IN).read_text(encoding="utf-8"))
    inside_poll: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "poll":
            inside_poll |= {id(child) for child in ast.walk(node)}
    uses = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == NAME]
    assert uses, "poll 要用寬鬆查詢發結束訊號"
    assert all(id(n) in inside_poll for n in uses)
