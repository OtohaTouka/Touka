"""即時讀一個人的帳號：讀一次使用者檔，不留暫存；查得到和查不到分開（ADR-0353、ADR-0374）."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from src.services.auth_service import AuthService
from src.services.step_up_service import restore_running

if TYPE_CHECKING:
    from src.models.user import User


class UserSource(Protocol):
    """讀得到全部使用者的來源（``AuthService``；測試換成假的）。"""

    def get_all_users(self) -> list[User]:
        """全部使用者；讀不到時丟 ``ToukaException``、``OSError`` 或 ``ValueError``。"""
        ...


class AccountUnknownError(Exception):
    """現在不知道這個人的狀態（正在還原、使用者檔不見了）：不能當成他被刪了."""


def live_person(human_id: str | None, users: UserSource | None = None) -> User | None:
    """這個人現在的帳號；確定沒有這個人回 ``None``，不確定丟例外（讀檔出錯照樣丟出去）."""
    if restore_running():
        # 還原中使用者檔可能已經被蓋回，不讀
        raise AccountUnknownError
    everyone = (users or AuthService()).get_all_users()
    if not everyone:
        # 檔案不在時讀成空清單：是檔案不見了，不是這個人被刪了
        raise AccountUnknownError
    return next((user for user in everyone if user.id == human_id), None)
