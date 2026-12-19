"""送給小幫手的帳號標記（ADR-0353 PR 3c-2）.

小幫手開租約時記下標記，之後每次 poll 比一次：不同、或帳號不能用就結束，暫時不知道就暫停。
讀不到、正在還原、沒預料到的錯都只算「不知道」：一次讀取失敗不能就把 7 天的租約收掉，也不能變成
500（小幫手會整個斷線）。

這是訊號不是閘門：閘門讀不到要擋（ADR-0352），派工時要另外嚴格查。
``tests/unit/test_local_lease_signal.py`` 釘住它只被 ``routers/local_bridge.py`` 的 ``poll`` 呼叫。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

from src.core.exceptions import ToukaException
from src.models.local_bridge import ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN
from src.services.auth_service import AuthService
from src.services.step_up_service import restore_running
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from src.models.user import User

logger = logging.getLogger(__name__)

# 讀不到之後隔這麼久再讀：使用者檔壞掉時每次讀都會寫整段錯誤，poll 幾秒就一次
UNREADABLE_PAUSE_SECONDS: Final = 30


class UserSource(Protocol):
    """讀得到全部使用者的來源（``AuthService``；測試換成假的）。"""

    def get_all_users(self) -> list[User]:
        """全部使用者；讀不到時丟 ``ToukaException``、``OSError`` 或 ``ValueError``。"""
        ...


@dataclass
class _LastFailure:
    """上次讀不到的時間（單調時鐘，毫秒）；讀得到就清掉。"""

    at_ms: int | None = None


_last_failure = _LastFailure()


def read_paired_account(human_id: str | None, users: UserSource | None = None) -> str:
    """配對的人現在的標記、``blocked`` 或 ``unknown``。"""
    if _failed_recently():
        return ACCOUNT_UNKNOWN
    try:
        account = _current(human_id, users)
    except Exception as exc:
        if not isinstance(exc, ToukaException):
            # ToukaException 是讀使用者檔的地方丟的，那裡已經寫過日誌
            logger.exception("Reading the paired account failed; the local helper pauses its lease")
        _last_failure.at_ms = get_monotonic_ms()
        return ACCOUNT_UNKNOWN
    _last_failure.at_ms = None
    return account


def _failed_recently() -> bool:
    failed = _last_failure.at_ms
    return failed is not None and get_monotonic_ms() - failed < UNREADABLE_PAUSE_SECONDS * 1000


def _current(human_id: str | None, users: UserSource | None) -> str:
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
