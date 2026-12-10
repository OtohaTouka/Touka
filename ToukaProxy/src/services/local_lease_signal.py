"""本人驗證不 OK 時要小幫手結束租約（ADR-0353 決定 8）.

寬鬆查詢：只用來發「結束租約」的訊號。讀不到、正在還原、沒有能用的方式（沒登記、只有待確認的、
恢復進行中）、找不到人、停權，以及查的時候出任何錯，都回 False，也就是「要結束」，方向是收緊
（出錯變成 500 的話，結束訊號就漏送了）。
任何閘門與帳號之間的規則都不准用它（ADR-0352：閘門讀不到要擋，不能當成「沒登記」）；
``tests/unit/test_local_lease_signal.py`` 釘住它只被
``routers/local_bridge.py`` 的 ``poll`` 呼叫。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from src.core.exceptions import ToukaException
from src.services.auth_service import AuthService
from src.services.step_up_service import has_usable_method, restore_running

if TYPE_CHECKING:
    from src.models.user import User

logger = logging.getLogger(__name__)


class UserSource(Protocol):
    """讀得到全部使用者的來源（``AuthService``；測試換成假的）。"""

    def get_all_users(self) -> list[User]:
        """全部使用者；讀不到時丟 ``ToukaException``、``OSError`` 或 ``ValueError``。"""
        ...


def local_exec_step_up_ok(human_id: str, users: UserSource | None = None) -> bool:
    """配對的人沒停權、現在有能用的本人驗證方式、讀得到、沒有正在還原。只供結束租約的訊號用。"""
    try:
        return _usable(human_id, users)
    except (ToukaException, OSError, ValueError):
        logger.warning("Step-up state unreadable; asking the local helper to end its lease")
        return False
    except Exception:
        # 紀錄缺欄位、還原或升級到一半這類沒預料到的錯：一樣要小幫手結束租約，不往外丟
        logger.exception("Step-up check failed; asking the local helper to end its lease")
        return False


def _usable(human_id: str, users: UserSource | None) -> bool:
    if restore_running():
        # 還原中使用者檔可能已經被蓋回，不讀
        return False
    everyone = (users or AuthService()).get_all_users()
    person = next((u for u in everyone if u.id == human_id), None)
    if person is None or not person.is_active:
        # 停權的人做不了本人驗證（嚴格的路徑會拒絕），方式還在也一樣
        return False
    # 只有待確認的方式（還原後）、恢復進行中、沒登記，都沒有能用的方式
    return has_usable_method(person)
