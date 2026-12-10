"""管理員重設本人驗證（ADR-0352 PR 1b）：主機上的指令寫請求檔，Proxy 啟動時在自己的行程套用.

users.json 的鎖只在 Proxy 行程裡，另一個行程直接寫會互相蓋掉，所以指令
（``scripts/step_up_reset.py``）不寫 users.json。請求檔放在 users.json 所在資料夾的專用子資料夾
（備份不收），一個帳號一個檔；讀檔一律經模型驗證、不跟隨連結、不拿檔名當身分。同一份請求只套用
一次（``last_reset_request_id``），超過 24 小時丟掉。任何錯誤只記警告，不中斷啟動。

暫時密碼只換密碼雜湊、一律登出所有地方並記下改密碼的時間，不設 ``is_temp_password``：那個旗標
同時決定系統有沒有人認領（ADR-0144），單人安裝設了就會重新打開免登入的本機發卡（禁令 60）。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import TYPE_CHECKING

from src.models.step_up import StepUpResetRequest
from src.services import step_up_core as core
from src.services.auth_service import AuthService, revoke_all_sessions
from src.services.resource_manager import resource_manager
from src.services.step_up_core import Outcome
from src.utils import step_up_policy as policy

if TYPE_CHECKING:
    from pathlib import Path

    from src.models.user import User
    from src.services.step_up_core import Result

logger = logging.getLogger(__name__)


def reset_request_dir(auth: AuthService) -> Path:
    """請求檔的資料夾（users.json 旁的專用子資料夾）."""
    return auth.users_file_path.parent / policy.RESET_REQUEST_DIRNAME


def reset_request_name(user_id: str) -> str:
    """一個帳號一個檔；檔名只是避免重複，不是身分."""
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:32] + ".json"


def new_reset_request(
    user_id: str, *, keep_sessions: bool, temp_password_hash: str | None
) -> StepUpResetRequest:
    """新的請求（隨機 ``request_id``，現在建立）；暫時密碼只放雜湊."""
    return StepUpResetRequest(
        request_id=secrets.token_hex(32),
        user_id=user_id,
        keep_sessions=keep_sessions,
        temp_password_hash=temp_password_hash,
        created_at=core.current_time(),
    )


def write_reset_request(auth: AuthService, request: StepUpResetRequest) -> Path:
    """原子寫入請求檔（暫存檔加換上，0600；路上有連結就拒絕）."""
    folder = reset_request_dir(auth)
    resource_manager.make_dir(folder)
    path = folder / reset_request_name(request.user_id)
    resource_manager.write_file_text_no_follow(path, request.model_dump_json())
    return path


def _apply(auth: AuthService, request: StepUpResetRequest) -> bool:
    at = core.current_time()
    if not policy.within_ttl(request.created_at, at, policy.RESET_REQUEST_MAX_AGE_SEC):
        logger.warning(
            "AUDIT: dropped an expired step-up reset request for user %s", request.user_id
        )
        return False

    def _mutate(users: list[User], result: Result) -> None:
        user = next((u for u in users if u.id == request.user_id), None)
        if user is None or user.step_up.last_reset_request_id == request.request_id:
            return
        core.turn_off(user, at)
        user.step_up.last_reset_request_id = request.request_id
        for session in user.refresh_sessions:
            core.reset_session_failures(session)
            session.recovery_attempts, session.recovery_window_start = 0, None
        if request.temp_password_hash:
            user.hashed_password = request.temp_password_hash
            user.password_changed_at = at
            user.step_up.temp_password_set_at = at  # PR 2a D13：提示請改密碼
        if request.temp_password_hash or not request.keep_sessions:
            revoke_all_sessions(user, at)
        result.outcome = Outcome.OK

    applied = core.write(auth, _mutate).outcome is Outcome.OK
    if applied:
        logger.warning(
            "AUDIT: applied a step-up reset for user %s "
            "(kept sessions: %s, temporary password: %s)",
            request.user_id, request.keep_sessions, request.temp_password_hash is not None,
        )
    else:
        logger.warning("AUDIT: skipped a step-up reset request for user %s", request.user_id)
    return applied


def _discard(path: Path) -> None:
    try:
        resource_manager.remove_file_no_follow(path)
    except Exception:  # 連結迴圈、代理人區的連結等也不能中斷啟動
        logger.warning("Could not remove step-up reset request %s", path.name, exc_info=True)


def apply_step_up_reset_requests(auth: AuthService | None = None) -> int:
    """套用所有請求並刪掉請求檔，回套用了幾個；只在 Proxy 啟動時呼叫，任何錯誤都不往外丟."""
    try:
        auth = auth or AuthService()
        folder = reset_request_dir(auth)
        names = resource_manager.list_child_names(folder)
    except Exception:  # 連結迴圈、代理人區的連結等也不能中斷啟動
        logger.warning("Could not list step-up reset requests", exc_info=True)
        return 0
    applied = 0
    for name in sorted(names):
        path = folder / name
        try:
            request = StepUpResetRequest.model_validate_json(
                resource_manager.read_file_text_no_follow(path)
            )
            applied += _apply(auth, request)
        except Exception:
            logger.warning(
                "AUDIT: ignored an unusable step-up reset request %s", name, exc_info=True
            )
        _discard(path)
    return applied
