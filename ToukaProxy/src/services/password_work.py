"""密碼運算離開事件迴圈，與「再打一次密碼」共用的次數限制（ADR-0380）。

bcrypt 一次約 0.2 秒，在事件迴圈上算，這段時間所有人的對話都會停住。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import Depends, Request  # noqa: TC002

from src.core.exceptions import ErrorCode, ToukaException
from src.services.auth_service import require_unchanged
from src.services.identity_router import auth_scheme
from src.services.identity_service import decode_bearer
from src.utils.rate_limiter import RateLimiter, take
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.user import User
    from src.services.auth_service import AuthService

SIGN_IN_WORKERS = 2
PASSWORD_RETRY_WORKERS = 1
# 和 AUTH_RATE_LIMIT_MAX 分開：那個值部署的人能調，端到端沙盒也放得很寬
PASSWORD_RETRY_MAX = 10
PASSWORD_PLACE_FACTOR = 5  # 打對也算、不清的總量是上面的幾倍
PASSWORD_RETRY_WINDOW_SEC = 15 * 60

# 登入與註冊、重打密碼分開排：有帳號的人一直打錯，別人登入也不用排在他後面
sign_in_pool = ThreadPoolExecutor(SIGN_IN_WORKERS, thread_name_prefix="password-sign-in")
retry_pool = ThreadPoolExecutor(PASSWORD_RETRY_WORKERS, thread_name_prefix="password-retry")
password_attempts = RateLimiter(PASSWORD_RETRY_MAX, PASSWORD_RETRY_WINDOW_SEC)
# 登入被偷時兩邊是同一處：只有上面那格的話，本人每打對一次就替對方歸零
password_place_total = RateLimiter(
    PASSWORD_RETRY_MAX * PASSWORD_PLACE_FACTOR, PASSWORD_RETRY_WINDOW_SEC
)


async def run_password_work[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """在登入與註冊的執行緒跑含 bcrypt 的工作；次數要先記好再呼叫（計數器不能跨執行緒）."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(sign_in_pool, partial(work, *args, **kwargs))


async def run_password_retry[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """同上，在重打密碼的執行緒跑."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(retry_pool, partial(work, *args, **kwargs))


async def sign_in_card(request: Request) -> dict[str, Any]:
    """這個請求帶的登入卡內容（驗過簽章；沒有就是空的）。認身分仍靠端點自己的依賴."""
    bearer = await auth_scheme(request)
    return (decode_bearer(bearer.credentials) if bearer else None) or {}


SignInCard = Annotated[dict[str, Any] | None, Depends(sign_in_card)]


def count_password_attempt(card: dict[str, Any] | None, user_id: str) -> str:
    """記一次「再打一次密碼」，滿了回 429；回計次的鍵，打對了用 ``password_attempts.reset`` 清掉.

    照登入的那一處（``sid``）算，不鎖整個帳號：偷到登入的人用完次數，本人重新登入就能繼續。
    """
    sid = (card or {}).get("sid")
    place = f"sid:{sid}" if isinstance(sid, str) and sid else f"user:{user_id}"
    if not take(get_current_epoch(), (password_attempts, place), (password_place_total, place)):
        raise ToukaException(ErrorCode.AUTH_RATE_LIMITED)
    return place


async def confirm_password(
    card: dict[str, Any] | None,
    user: User,
    password: str,
    *,
    auth_service: AuthService,
    admin: bool = False,
) -> User:
    """重打密碼：先記次數、再驗；驗完重讀一次使用者，回最新的那一份.

    驗的時候別的請求照跑：帳號可能剛被刪、停權、登出、換了密碼或降了級，這時不能照舊做下去。
    ``admin``：要管理員才能做的動作。
    """
    place = count_password_attempt(card, user.id)
    if not await run_password_retry(auth_service.verify_password, password, user.hashed_password):
        raise ToukaException(ErrorCode.AUTH_REAUTH_FAILED)
    password_attempts.reset(place)
    latest = require_unchanged(card, user, auth_service.get_user_by_id(user.id))
    if admin and latest.role != "admin":
        raise ToukaException(ErrorCode.AUTH_ADMIN_REQUIRED)
    return latest
