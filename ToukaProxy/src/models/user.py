"""User models for ToukaProxy."""

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, EmailStr, Field, StrictBool, model_validator  # noqa: TC002
from src.models.step_up import FreshTicket, PendingReconfirm, StepUpState, WebAuthnChallenge


class UserBase(BaseModel):
    """Base user model containing common fields."""
    email: EmailStr
    role: str = Field(default="normal")
    display_name: str | None = None
    avatar_url: str | None = None
    bio: str | None = None
    status: str = Field(default="active") # active, suspended

    @property
    def is_active(self) -> bool:
        """DA23: True only when the account is not suspended — the single source of
        truth for the suspension check enforced at every auth gate. (Plain property,
        not a field, so it is never serialised into API responses.)"""
        return self.status == "active"

class UserCreate(UserBase):
    """Model for creating a new user."""
    password: str


class RegistrationSetting(BaseModel, extra="forbid"):
    """能不能自己註冊（ADR-0381）：管理員的端點和 ``config/registration.json`` 共用."""

    open: StrictBool


class RefreshSession(BaseModel):
    """一個裝置（瀏覽器）的續期卡：每處各自輪替、各自寬限（login-refresh PR 2）."""

    sid: str
    jti: str
    previous_jti: str | None = None  # 上一次輪替前的 jti，給同一處多分頁的寬限用
    rotated_at: int | None = None
    exp: int
    created_at: int
    last_used_at: int
    legacy_jti: str | None = None  # 從升級前沒有 sid 的舊卡轉換來時，那張舊卡的 jti
    # 本人驗證（ADR-0352）：這處最後一次通過驗證的時間。續期不重設；這處被移除就跟著消失。
    verified_at: int | None = None
    step_up_failures: int = 0
    step_up_locked_at: int | None = None
    step_up_lock_sec: int = 0
    recovery_attempts: int = 0
    recovery_window_start: int | None = None
    fresh_ticket: FreshTicket | None = None
    webauthn_challenge: WebAuthnChallenge | None = None
    pending_reconfirm: PendingReconfirm | None = None


def latest_refresh_exp(sessions: Iterable[RefreshSession], legacy_exp: int | None) -> int | None:
    """所有裝置與升級前舊欄位裡最晚的續期卡到期時間；都沒有回 None（SSOT：心跳、UserOut 共用）."""
    candidates = [session.exp for session in sessions]
    if legacy_exp:
        candidates.append(legacy_exp)
    return max(candidates) if candidates else None


class User(UserBase):
    """Full user model including sensitive and internal fields."""
    id: str
    hashed_password: str
    is_temp_password: bool = False
    # 修復 1（07-11 事故餘波）：最近一次密碼變更的 epoch 秒。此前簽發（iat 較小或
    # 無 iat）的 access token 於兩道 Bearer 閘一律失效——改密碼不再留下 1h 殘活窗。
    password_changed_at: int | None = None
    # P3（認證縫）：最近一次登出/撤銷的 epoch 秒＝access 撤銷水位（與 password_changed_at
    # 取 max）。此前簽發的 access token 立即失效——登出即撤，不再殘活至 1h 自然過期。
    tokens_revoked_at: int | None = None
    # 最近一次還原備份的隨機編號，還原腳本寫（ADR-0353 PR 3c-2）：本機租約靠它收回。
    # 不是時間、不併入上面的水位，不會把人登出
    restore_id: str | None = None
    # 以下四個是升級前「一個帳號一張續期卡」的欄位，只給升級前沒有 sid 的舊卡轉換用。
    refresh_token_exp: int | None = None
    refresh_token_jti: str | None = None      # P13 fix: jti for replay detection
    previous_refresh_jti: str | None = None   # Grace period: JTI before last rotation
    refresh_jti_rotated_at: int | None = None # Grace period: epoch when current JTI was issued
    refresh_sessions: list[RefreshSession] = Field(default_factory=list)
    legacy_converted_at: int | None = None  # 第一張舊卡轉換成 session 的時間
    last_active_at: int | None = None
    created_at: int | None = None
    owned_agents: list[str] = Field(default_factory=list)
    # 本人驗證（ADR-0352）；沒有 TOTP＝關閉。UserOut 是明確欄位，不會帶出去。
    step_up: StepUpState = Field(default_factory=StepUpState)

    def latest_refresh_exp(self) -> int | None:
        """這個帳號最晚的續期卡到期時間。"""
        return latest_refresh_exp(self.refresh_sessions, self.refresh_token_exp)

    def account_mark(self) -> str:
        """帳號狀態的指紋：改過密碼、撤銷過所有登入、還原過備份就不同（ADR-0353 PR 3c-2）。

        只拿來比同不同，不比先後，所以不受兩邊時鐘的差距影響。停權與角色要另外看。
        """
        state = [self.id, self.password_changed_at, self.tokens_revoked_at, self.restore_id]
        return hashlib.sha256(json.dumps(state).encode("ascii")).hexdigest()

class UserOut(UserBase):
    """User model for public API responses, excluding sensitive data."""
    id: str
    refresh_token_exp: int | None = None
    last_active_at: int | None = None
    created_at: int | None = None
    owned_agents: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _latest_refresh_exp(cls, data: Any) -> Any:
        """回應的 refresh_token_exp 是所有裝置裡最晚的；session 本身不進回應。

        端點回傳 User、由 FastAPI 驗成 UserOut（讀屬性），不會經過 User 自己的方法，所以在這裡算。
        """
        if isinstance(data, User):
            return data.model_copy(update={"refresh_token_exp": data.latest_refresh_exp()})
        if not isinstance(data, dict) or "refresh_sessions" not in data:
            return data
        sessions = [RefreshSession.model_validate(s) for s in data.get("refresh_sessions") or []]
        latest = latest_refresh_exp(sessions, data.get("refresh_token_exp"))
        return {**data, "refresh_token_exp": latest}


class LogoutResult(BaseModel):
    """登出的回應：``revoked`` 說這張續期卡有沒有真的撤銷了登入（ADR-0334 修訂）。

    作廢的舊卡（那一處已重新登入、被擠掉或已登出）照樣清 cookie，但 ``revoked`` 是 false。
    """

    message: str
    revoked: bool
