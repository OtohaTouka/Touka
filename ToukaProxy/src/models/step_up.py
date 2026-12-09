"""本人驗證的資料與 API 模型（ADR-0352）。

存在 users.json：``User.step_up``（帳號層）與 ``RefreshSession`` 的幾個欄位（每處）。
秘密只存封存後的字串，恢復碼、票與登記憑證只存雜湊。
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SEALED = re.compile(r"^v\d+:[A-Za-z0-9_=-]+$")

PendingPurpose = Literal["enable", "recovery", "replace"]


class StepUpFieldError(ValueError):
    """本人驗證欄位的格式不對（pydantic 會轉成驗證錯誤）。"""

    def __init__(self) -> None:
        super().__init__("invalid step-up field format")


def _require_hex64(value: str) -> str:
    if not _HEX64.fullmatch(value):
        raise StepUpFieldError
    return value


def _require_sealed(value: str) -> str:
    if not _SEALED.fullmatch(value):
        raise StepUpFieldError
    return value


class TotpCredential(BaseModel):
    """登記好的 TOTP：封存的秘密，以及最後用過的時間步（同一組碼不能用兩次）。"""

    secret_sealed: str
    created_at: int
    last_counter: int | None = None

    _check_sealed = field_validator("secret_sealed")(_require_sealed)


class PendingTotp(BaseModel):
    """登記中的 TOTP：綁那一處（sid）、用途與一次性登記憑證；一個帳號只有一個。"""

    secret_sealed: str
    sid: str = Field(min_length=1)
    purpose: PendingPurpose
    issued_at: int
    token_hash: str

    _check_sealed = field_validator("secret_sealed")(_require_sealed)
    _check_token = field_validator("token_hash")(_require_hex64)


class FreshTicket(BaseModel):
    """當下驗證的單次票：綁那一處與請求摘要；只存票的雜湊。"""

    ticket_hash: str
    digest: str
    issued_at: int

    _check_hashes = field_validator("ticket_hash", "digest")(_require_hex64)


class StepUpState(BaseModel):
    """帳號層的本人驗證狀態；沒有 TOTP＝關閉（預設）。"""

    totp: TotpCredential | None = None
    pending_totp: PendingTotp | None = None
    recovery_code_hashes: list[str] = Field(default_factory=list)
    failures: int = 0
    failure_window_start: int | None = None
    locked_at: int | None = None
    lock_sec: int = 0
    enabled_at: int | None = None
    # 從開改成關的時間：小幫手據此收回租約（PR 3）
    disabled_at: int | None = None

    @field_validator("recovery_code_hashes")
    @classmethod
    def _check_recovery_hashes(cls, value: list[str]) -> list[str]:
        for item in value:
            _require_hex64(item)
        return value


# ── API 請求與回應 ───────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TotpBeginRequest(_Strict):
    """開始登記：帳號是關閉的才要密碼；換手機（已登記）要當下驗證的票。"""

    current_password: str | None = None


class TotpEnrollmentStart(BaseModel):
    """登記用的秘密與一次性登記憑證，只在這個回應裡出現一次。"""

    secret_base32: str
    otpauth_uri: str
    pending_token: str
    expires_in: int


class TotpConfirmRequest(_Strict):
    """確認登記：開始登記時拿到的一次性憑證＋驗證碼 App 上的碼。"""

    pending_token: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=1, max_length=16)


class TotpConfirmResult(BaseModel):
    """確認成功；從關閉打開或用恢復碼換掉時，附上新的恢復碼（只給這一次）。"""

    enrolled: bool
    verified_at: int
    recovery_codes: list[str] | None = None


class StepUpVerifyRequest(_Strict):
    """驗證這處；帶 ``digest``（403 回應給的摘要）時另發一張單次票。"""

    method: Literal["totp"] = "totp"
    code: str = Field(min_length=1, max_length=16)
    digest: str | None = None

    @field_validator("digest")
    @classmethod
    def _check_digest(cls, value: str | None) -> str | None:
        return None if value is None else _require_hex64(value)


class StepUpVerifyResult(BaseModel):
    """驗證成功的時間；有帶摘要時附上單次票（只給這一次）。"""

    verified_at: int
    ticket: str | None = None


class StepUpRecoveryRequest(_Strict):
    """用恢復碼重新登記：密碼＋一組恢復碼。"""

    current_password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=1, max_length=64)


class RecoveryCodesResult(BaseModel):
    """新的 10 組恢復碼（只給這一次）。"""

    recovery_codes: list[str]


class StepUpStatus(BaseModel):
    """這個帳號與這處的本人驗證狀態；不含任何秘密。"""

    enrolled: bool
    totp: bool
    recovery_codes_left: int
    verified_at_age_sec: int | None = None
    retry_after_sec: int = 0
