"""本人驗證測試共用的沙盒 users.json 隔離與小工具（不是測試）.

沙盒的 users.json 整個測試行程共用。本人驗證的測試會寫入「已登記」的使用者；沒還原的話，之後
別的測試檔看到「有人打開了本人驗證」，換認證金鑰、寫 ``.env``、還原都會被帳號之間的規則擋住
（ADR-0352）。進來時記下原本的內容並清空，離開時原樣放回。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import jwt
from src.core.security import AuthSecretManager
from src.services import auth_service as auth_module
from src.services import step_up_core
from src.services.auth_service import AuthService
from src.services.step_up_core import FreshVerification

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest
    from src.models.user import RefreshSession, User

PW = "StepUpPass123!"
T0 = 1_800_000_000
NO_TICKET = FreshVerification(consumed=False)


@contextmanager
def isolated_users() -> Iterator[None]:
    """清空沙盒 users.json 給一個測試用，結束後放回原本的內容（原本沒有就刪掉）."""
    path = AuthService().users_file_path
    before = path.read_bytes() if path.exists() else None
    AuthService()._atomic_users_write(lambda users: users.clear())
    try:
        yield
    finally:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)


class Clock:
    """假時鐘：``tick`` 往前走."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return float(self.now)

    def tick(self, seconds: int) -> None:
        self.now += seconds


def install_clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """認證與本人驗證都改用假時鐘."""
    clock = Clock()
    monkeypatch.setattr(auth_module, "get_current_epoch", clock)
    monkeypatch.setattr(step_up_core, "get_current_epoch", clock)
    return clock


def sid_of(tokens: dict[str, str]) -> str:
    """登入回應裡 access token 的 sid."""
    payload = jwt.decode(
        tokens["access_token"], AuthSecretManager.get_secret(), algorithms=["HS256"],
        options={"verify_iat": False, "verify_exp": False},  # 測試用假時鐘
    )
    return payload["sid"]


def login(auth: AuthService, email: str) -> tuple[str, str]:
    """登入一次，回 (使用者 id, sid)."""
    tokens = auth.authenticate_user(email, PW)
    return auth.get_user_by_email(email).id, sid_of(tokens)


def user_of(auth: AuthService, user_id: str) -> User:
    """重新讀出的使用者."""
    return auth.get_user_by_id(user_id)


def session_of(auth: AuthService, user_id: str, sid: str) -> RefreshSession:
    """重新讀出的那一處."""
    return next(s for s in user_of(auth, user_id).refresh_sessions if s.sid == sid)


def ticket_for(auth: AuthService, user_id: str) -> FreshVerification:
    """模擬剛用掉一張現在方式版本的票."""
    return FreshVerification(consumed=True, epoch=user_of(auth, user_id).step_up.methods_epoch)


def err(exc_info: pytest.ExceptionInfo) -> str:
    """ToukaException 的錯誤碼名稱."""
    return exc_info.value.code.value
