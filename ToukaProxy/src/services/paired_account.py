"""配對的人現在的帳號標記（ADR-0353）：讀一次使用者檔，不留暫存.

兩種用法分開，別處不能混用：

- ``paired_account_now`` 是閘門：程式開始前用，讀不到、正在還原、不能用都回 ``None``，就是不能跑。
- poll 送給小幫手的是訊號，另外有自己的模組（讀不到只算「不知道」）；那一個別處不能用。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from src.core.exceptions import ToukaException
from src.models.local_bridge import ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN
from src.services.auth_service import AuthService
from src.services.step_up_service import restore_running

if TYPE_CHECKING:
    from src.models.user import User

logger = logging.getLogger(__name__)


class UserSource(Protocol):
    """讀得到全部使用者的來源（``AuthService``；測試換成假的）。"""

    def get_all_users(self) -> list[User]:
        """全部使用者；讀不到時丟 ``ToukaException``、``OSError`` 或 ``ValueError``。"""
        ...


def current_account(human_id: str | None, users: UserSource | None = None) -> str:
    """這個人現在的標記、``blocked`` 或 ``unknown``；讀檔出錯照樣丟出去。"""
    if restore_running():
        # 還原中使用者檔可能已經被蓋回，不讀
        return ACCOUNT_UNKNOWN
    everyone = (users or AuthService()).get_all_users()
    if not everyone:
        # 檔案不在時讀成空清單：是檔案不見了，不是這個人被刪了
        return ACCOUNT_UNKNOWN
    person = next((u for u in everyone if u.id == human_id), None)
    if person is None or not person.is_active or person.role != "admin":
        # 配對的端點只給人類管理員，降級之後租約也要收；降級不會動標記，所以在這裡看
        return ACCOUNT_BLOCKED
    return person.account_mark()


def paired_account_now(human_id: str | None, users: UserSource | None = None) -> str | None:
    """要在這個人的電腦上跑程式了：他現在的標記。有任何不確定就是 ``None``，不能跑."""
    try:
        account = current_account(human_id, users)
    except Exception as exc:
        if not isinstance(exc, ToukaException):
            # ToukaException 是讀使用者檔的地方丟的，那裡已經寫過日誌
            logger.exception("Reading the paired account failed; no local command starts")
        return None
    return None if account in (ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN) else account
