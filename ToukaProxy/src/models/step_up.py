"""本人驗證的資料與 API 模型（ADR-0352）。

存在 users.json：``User.step_up``（帳號層）與 ``RefreshSession`` 的幾個欄位（每處）。
秘密只存封存後的字串，恢復碼、票與登記憑證只存雜湊。
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from src.utils import step_up_policy as policy

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SEALED = re.compile(r"^v\d+:[A-Za-z0-9_=-]+$")
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")

# enable：從關閉打開；add：已登記再加一種；replace：換 TOTP；recovery：用恢復碼重新開始
PendingPurpose = Literal["enable", "recovery", "replace", "add"]
MethodType = Literal["totp", "webauthn"]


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


def _require_b64url(value: str | None) -> str | None:
    if value is not None and not _B64URL.fullmatch(value):
        raise StepUpFieldError
    return value


class TotpCredential(BaseModel):
    """登記好的 TOTP：封存的秘密，以及最後用過的時間步（同一組碼不能用兩次）。

    ``needs_reconfirm``：還原帶回來、還沒重新確認的；不能拿來驗證。
    """

    secret_sealed: str
    created_at: int
    last_counter: int | None = None
    needs_reconfirm: bool = False

    _check_sealed = field_validator("secret_sealed")(_require_sealed)


class PendingTotp(BaseModel):
    """登記中的 TOTP：綁那一處（sid）、用途、一次性登記憑證與當時的方式版本；一個帳號只有一個。"""

    secret_sealed: str
    sid: str = Field(min_length=1)
    purpose: PendingPurpose
    issued_at: int
    token_hash: str
    epoch: int = 0

    _check_sealed = field_validator("secret_sealed")(_require_sealed)
    _check_token = field_validator("token_hash")(_require_hex64)


class WebAuthnCredential(BaseModel):
    """登記好的一把通行密鑰：憑證 id 與 COSE 公鑰（base64url）、計數、使用者取的名字。"""

    credential_id: str
    public_key: str
    sign_count: int = Field(ge=0)
    created_at: int
    last_used_at: int | None = None
    name: str = Field(min_length=1, max_length=policy.WEBAUTHN_NAME_MAX_CHARS)
    backed_up: bool = False
    needs_reconfirm: bool = False

    _check_ids = field_validator("credential_id", "public_key")(_require_b64url)


class PendingWebAuthn(BaseModel):
    """登記中的通行密鑰；``challenge`` 在恢復登記失敗後清空，等 retry 重發。"""

    challenge: str | None
    challenge_issued_at: int
    sid: str = Field(min_length=1)
    purpose: PendingPurpose
    issued_at: int
    token_hash: str
    epoch: int = 0

    _check_challenge = field_validator("challenge")(_require_b64url)
    _check_token = field_validator("token_hash")(_require_hex64)


class WebAuthnChallenge(BaseModel):
    """這處驗證用的 challenge；一處一個，核對時不論成敗都清掉。"""

    challenge: str
    issued_at: int

    _check_challenge = field_validator("challenge")(_require_b64url)


class PendingReconfirm(BaseModel):
    """重新確認的第一步存下的：綁方式、那把通行密鑰、一次性憑證與當時的方式版本。"""

    method: MethodType
    credential_id: str | None = None
    token_hash: str
    issued_at: int
    epoch: int
    challenge: str | None = None

    _check_token = field_validator("token_hash")(_require_hex64)
    _check_ids = field_validator("credential_id", "challenge")(_require_b64url)


class FreshTicket(BaseModel):
    """當下驗證的單次票：綁那一處、請求摘要與發票當時的方式版本；只存票的雜湊。"""

    ticket_hash: str
    digest: str
    issued_at: int
    epoch: int = 0

    _check_hashes = field_validator("ticket_hash", "digest")(_require_hex64)


class StepUpState(BaseModel):
    """帳號層的本人驗證狀態；沒有 TOTP 也沒有通行密鑰＝關閉（預設）。

    ``methods_epoch``：驗證方式組合的版本，組合一改變就加一，舊的登記、票一起失效。
    """

    totp: TotpCredential | None = None
    webauthn: list[WebAuthnCredential] = Field(default_factory=list)
    pending_totp: PendingTotp | None = None
    pending_webauthn: PendingWebAuthn | None = None
    recovery_code_hashes: list[str] = Field(default_factory=list)
    recovery_codes_issued_at: int | None = None
    methods_epoch: int = 0
    failures: int = 0
    failure_window_start: int | None = None
    locked_at: int | None = None
    lock_sec: int = 0
    enabled_at: int | None = None
    # 從開改成關的時間：小幫手據此收回租約（PR 3）
    disabled_at: int | None = None
    # 最後套用過的管理員重設請求（同一份請求只套用一次）
    last_reset_request_id: str | None = None
    # 主機重設用暫時密碼的時間（PR 2a D13）；本人或管理員改密碼時清掉。不用 is_temp_password：
    # 那個旗標同時決定系統有沒有人認領（ADR-0144）
    temp_password_set_at: int | None = None

    @field_validator("recovery_code_hashes")
    @classmethod
    def _check_recovery_hashes(cls, value: list[str]) -> list[str]:
        for item in value:
            _require_hex64(item)
        return value


class StepUpResetRequest(BaseModel):
    """管理員重設請求檔（主機上的指令寫、Proxy 啟動時套用）；只放密碼雜湊，不放明文。"""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    user_id: str = Field(min_length=1)
    keep_sessions: bool = False
    temp_password_hash: str | None = None
    created_at: int

    _check_id = field_validator("request_id")(_require_hex64)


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


def _check_credential_size(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is not None and len(json.dumps(value)) > policy.WEBAUTHN_CREDENTIAL_JSON_MAX_BYTES:
        raise StepUpFieldError
    return value


class _ProofRequest(_Strict):
    """``totp`` 帶 ``code``、``webauthn`` 帶 ``credential``，剛好一個。"""

    method: MethodType = "totp"
    code: str | None = Field(default=None, min_length=1, max_length=16)
    credential: dict[str, Any] | None = None

    _check_size = field_validator("credential")(_check_credential_size)

    @model_validator(mode="after")
    def _one_proof(self) -> _ProofRequest:
        wanted = self.code if self.method == "totp" else self.credential
        other = self.credential if self.method == "totp" else self.code
        if wanted is None or other is not None:
            raise StepUpFieldError
        return self


class StepUpVerifyRequest(_ProofRequest):
    """驗證這處；帶 ``digest``（403 回應給的摘要）時另發一張單次票。"""

    digest: str | None = None

    @field_validator("digest")
    @classmethod
    def _check_digest(cls, value: str | None) -> str | None:
        return None if value is None else _require_hex64(value)


class WebAuthnBeginRequest(_Strict):
    """開始登記通行密鑰：帳號是關閉的才要密碼；已登記的要當下驗證的票。"""

    current_password: str | None = Field(default=None, max_length=1024)


class WebAuthnRegistrationStart(BaseModel):
    """給 ``navigator.credentials.create()`` 的選項與一次性登記憑證（只出現一次）。"""

    options: dict[str, Any]
    pending_token: str
    expires_in: int


class WebAuthnConfirmRequest(_Strict):
    """確認登記：一次性憑證、瀏覽器的回應、這把的名字。"""

    pending_token: str = Field(min_length=1, max_length=256)
    credential: dict[str, Any]
    name: str = Field(min_length=1, max_length=policy.WEBAUTHN_NAME_MAX_CHARS)

    _check_size = field_validator("credential")(_check_credential_size)


class PendingTokenRequest(_Strict):
    """只帶一次性登記憑證（通行密鑰恢復登記失敗後重拿選項）。"""

    pending_token: str = Field(min_length=1, max_length=256)


class WebAuthnAssertionOptions(BaseModel):
    """給 ``navigator.credentials.get()`` 的選項。"""

    options: dict[str, Any]
    expires_in: int


class ReconfirmBeginRequest(_Strict):
    """重新確認還原帶回來的方式，第一步：密碼＋指定哪一個（另外要當下驗證的票）。"""

    current_password: str = Field(min_length=1, max_length=1024)
    method: MethodType
    credential_id: str | None = Field(default=None, max_length=2048)


class ReconfirmStart(BaseModel):
    """第二步要用的一次性憑證；通行密鑰附只列那一把的選項。"""

    reconfirm_token: str
    expires_in: int
    options: dict[str, Any] | None = None


class ReconfirmConfirmRequest(_ProofRequest):
    """重新確認第二步：一次性憑證＋那個方式本身的證明（不再要票）。"""

    reconfirm_token: str = Field(min_length=1, max_length=256)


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


class StepUpMethod(BaseModel):
    """登記的一個方式（給設定頁）；不含公鑰、challenge 與計數。"""

    type: MethodType
    id: str | None = None
    name: str | None = None
    created_at: int
    last_used_at: int | None = None
    backed_up: bool | None = None
    needs_reconfirm: bool


class StepUpStatus(BaseModel):
    """這個帳號與這處的本人驗證狀態；不含任何秘密。

    ``usable``：有沒有能用的方式（待確認的、恢復進行中都不算）。``webauthn_origins``：通行密鑰
    接受的網頁來源，前端用自己的 ``location.origin`` 比對，不在裡面就提示改用 localhost 開。
    """

    enrolled: bool
    totp: bool
    recovery_codes_left: int
    verified_at_age_sec: int | None = None
    retry_after_sec: int = 0
    methods: list[StepUpMethod] = Field(default_factory=list)
    usable: bool = False
    recovery_in_progress_until: int | None = None
    recovery_codes_issued_at: int | None = None
    webauthn_origins: list[str] = Field(default_factory=list)
    # 主機重設帶了暫時密碼、還沒改（PR 2a D13；前端據此提示「請改密碼」）
    temp_password_pending: bool = False
