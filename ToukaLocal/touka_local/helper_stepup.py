"""小幫手自己的驗證（ADR-0353 PR 3c-1）：開租約前，人在主視窗輸入驗證碼 App 的碼.

- 只有人在這台解鎖的電腦前能用：登記、核對、移除、重設都只從主視窗的租約區呼叫。
- 驗證過拿到一次性的 ``LeaseProof``，60 秒內有效；``LeaseBook.start_lease`` 要回頭向這裡核銷，
  別處自己建的物件、重設前拿到的證明都過不了。
- 秘密用 DPAPI 加密後才存檔（經 ``Protector``，測試換成假的）；登記後不再顯示。
- 用過的時間步存檔，同一組碼不能用兩次（含登記用的那一組，ADR-0352 決定 4）。
- 開租約與移除共用打錯的計數：連錯 5 次鎖 5 分鐘（單調時鐘，只在記憶體）。
- 全部重設不用驗證：這裡的驗證只證明「有人在這台解鎖的電腦前」，能按重設的人本來就能刪這個檔。
  重設會留下時間，主視窗常駐顯示。

和 Touka 那邊登記的驗證無關（上層計畫）。
"""

from __future__ import annotations

import base64
import json
import logging
import math
import secrets
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from touka_local.errors import Refused
from touka_local.fsops import durable_write_text, read_durable_text
from touka_local.lease import EnrollmentUnknown
from touka_local.protocol import NONCE
from touka_local.totp import (
    TOTP_SECRET_BYTES,
    TOTP_WINDOW_STEPS,
    matching_step,
    secret_text,
    time_step,
)
from touka_local.winapi import protect_data, unprotect_data

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

logger = logging.getLogger(__name__)

STEP_UP_FILE: Final = "helper_stepup.json"
MAX_WRONG_CODES: Final = 5
LOCK_SECONDS: Final = 5 * 60
PROOF_SECONDS: Final = 60
_FORMAT: Final = 1
_ID_BYTES: Final = 16
# DPAPI 的額外 entropy：同一個使用者的其他資料解不出這一份
_ENTROPY: Final = b"ToukaLocal helper step-up v1"
_MAX_SECRET_TEXT: Final = 4096
# 用過的時間步比現在多這麼多，就是時鐘被往回調過
_CLOCK_SUSPECT_STEPS: Final = TOTP_WINDOW_STEPS + 1
_FIELDS: Final = frozenset({"v", "enrollment", "totp", "reset_at"})
_TOTP_FIELDS: Final = frozenset({"secret", "last_step"})

STEP_UP_OK: Final = "ok"
STEP_UP_NEWER: Final = "newer"
STEP_UP_BROKEN: Final = "broken"
STEP_UP_UNAVAILABLE: Final = "unavailable"
_STATE_CODES: Final = {
    STEP_UP_NEWER: "stepup_newer",
    STEP_UP_BROKEN: "stepup_broken",
    STEP_UP_UNAVAILABLE: "stepup_unavailable",
}


class Protector(Protocol):
    """把秘密加密成只有這個使用者在這台電腦解得開的資料。"""

    def protect(self, data: bytes) -> bytes:
        """加密；做不到丟 ``OSError``。"""
        ...

    def unprotect(self, data: bytes) -> bytes:
        """解密；解不開丟 ``OSError``。"""
        ...


class DpapiProtector:
    """Windows 的 DPAPI，用目前登入的使用者（不用整台電腦的金鑰）。"""

    def protect(self, data: bytes) -> bytes:
        """加密。"""
        return protect_data(data, _ENTROPY)

    def unprotect(self, data: bytes) -> bytes:
        """解密。"""
        return unprotect_data(data, _ENTROPY)


@dataclass(frozen=True)
class LeaseProof:
    """驗證碼對了換來的證明：一次性，``expires`` 是單調時鐘。"""

    nonce: str
    expires: float
    enrollment: str


@dataclass(frozen=True)
class PendingTotp:
    """登記到一半：秘密只在這時顯示一次。"""

    nonce: str
    secret: bytes = field(repr=False)
    shown: str = field(repr=False)


@dataclass(frozen=True)
class StepUpStatus:
    """給主視窗顯示。"""

    state: str
    registered: bool
    reset_at: int | None
    locked_seconds: int
    clock_suspect: bool


@dataclass(frozen=True)
class _Stored:
    enrollment: str | None = None
    secret: bytes | None = field(default=None, repr=False)
    blob_text: str | None = field(default=None, repr=False)
    last_step: int = 0
    reset_at: int | None = None


class HelperStepUp:
    """小幫手自己的驗證方式。Tk 執行緒登記與核對；poll 執行緒經租約讀登記編號。"""

    def __init__(
        self,
        file: Path,
        protector: Protector,
        *,
        wall: Callable[[], float],
        mono: Callable[[], float],
    ) -> None:
        """``wall`` 是牆上時鐘（epoch 秒），``mono`` 是單調時鐘。"""
        self._file = file
        self._protector = protector
        self._wall = wall
        self._mono = mono
        self._lock = threading.Lock()
        self._state = STEP_UP_OK
        self._stored = _Stored()
        self._wrong = 0
        self._locked_until = 0.0
        self._proofs: dict[str, LeaseProof] = {}
        self._pending: PendingTotp | None = None

    # --- 讀檔 ---

    def load(self) -> None:
        """啟動時讀一次。讀不到只暫停（之後 ``retry_load``）；讀不懂或新版寫的不能用，只能重設。"""
        try:
            text = read_durable_text(self._file)
        except FileNotFoundError:
            state, stored = STEP_UP_OK, _Stored()
        except UnicodeDecodeError:
            state, stored = STEP_UP_BROKEN, _Stored()
        except OSError:
            state, stored = STEP_UP_UNAVAILABLE, _Stored()
        else:
            state, stored = _parse(text, self._protector)
        with self._lock:
            self._state, self._stored = state, stored

    def retry_load(self) -> None:
        """讀不到的時候，定時再試。"""
        with self._lock:
            unavailable = self._state == STEP_UP_UNAVAILABLE
        if unavailable:
            self.load()

    # --- 給租約 ---

    def enrollment(self) -> str | None:
        """登記編號；讀不懂是 None（租約結束），讀不到丟 ``EnrollmentUnknown``（租約暫停）。"""
        with self._lock:
            if self._state == STEP_UP_UNAVAILABLE:
                raise EnrollmentUnknown
            return self._stored.enrollment if self._state == STEP_UP_OK else None

    def consume_proof(self, proof: object) -> str | None:
        """核銷證明：要是這裡發出的那一個、沒過期、登記沒換過。對了回登記編號。"""
        with self._lock:
            if not isinstance(proof, LeaseProof):
                return None
            issued = self._proofs.pop(proof.nonce, None)
            if issued is not proof or self._mono() >= proof.expires:
                return None
            if self._state != STEP_UP_OK or self._stored.enrollment != proof.enrollment:
                return None
            return proof.enrollment

    # --- 主視窗 ---

    def verify_for_lease(self, code: object) -> LeaseProof:
        """核對驗證碼。對了先存用過的時間步，再發證明。"""
        with self._lock:
            step = self._checked_step(code)
            enrollment = self._stored.enrollment
            if enrollment is None:
                raise Refused("stepup_missing")
            self._save_locked(_replace_step(self._stored, step))
            proof = LeaseProof(
                secrets.token_urlsafe(_ID_BYTES), self._mono() + PROOF_SECONDS, enrollment
            )
            self._proofs = {proof.nonce: proof}
            return proof

    def begin_totp(self) -> PendingTotp:
        """開始登記驗證碼 App。已經有登記時要先全部重設。"""
        with self._lock:
            self._require_usable()
            if self._stored.secret is not None:
                raise Refused("stepup_registered")
            secret = secrets.token_bytes(TOTP_SECRET_BYTES)
            pending = PendingTotp(secrets.token_urlsafe(_ID_BYTES), secret, secret_text(secret))
            self._pending = pending
            return pending

    def register_totp(self, pending: PendingTotp, code: object) -> None:
        """人輸入手機上的碼，對了才存；那組碼的時間步記成用過。"""
        with self._lock:
            if pending is not self._pending:
                raise Refused("stepup_pending")
            self._require_usable()
            if self._stored.secret is not None:
                raise Refused("stepup_registered")
            step = matching_step(pending.secret, code, self._wall())
            if step is None:
                raise Refused("stepup_wrong")
            try:
                blob = self._protector.protect(pending.secret)
            except OSError as exc:
                raise Refused("stepup_protect") from exc
            stored = _Stored(
                enrollment=_new_enrollment(),
                secret=pending.secret,
                blob_text=base64.b64encode(blob).decode("ascii"),
                last_step=step,
                reset_at=self._stored.reset_at,
            )
            self._save_locked(stored)
            self._pending = None
            self._proofs.clear()

    def cancel_totp(self) -> None:
        """不登記了：忘掉顯示過的秘密。"""
        with self._lock:
            self._pending = None

    def remove_totp(self, code: object) -> None:
        """先用驗證碼核對一次；移除後登記編號換掉，租約一併失效。"""
        with self._lock:
            self._checked_step(code)
            self._save_locked(_Stored(enrollment=_new_enrollment(), reset_at=self._stored.reset_at))
            self._proofs.clear()

    def reset_helper_stepup(self) -> None:
        """手機掉了：清掉全部方式，不用驗證；記下時間。讀不懂的檔也只能這樣清。

        新版小幫手寫的檔不碰（請人更新），重設也不行。
        """
        with self._lock:
            if self._state == STEP_UP_NEWER:
                raise Refused(_STATE_CODES[STEP_UP_NEWER])
            reset_at = int(self._wall())
            self._save_locked(_Stored(enrollment=_new_enrollment(), reset_at=reset_at))
            self._wrong = 0
            self._locked_until = 0.0
            self._proofs.clear()
            self._pending = None
        logger.warning("小幫手的驗證方式被全部重設")

    def status(self) -> StepUpStatus:
        """給主視窗。"""
        with self._lock:
            stored = self._stored
            locked = max(0, math.ceil(self._locked_until - self._mono()))
            suspect = (
                stored.secret is not None
                and stored.last_step > time_step(self._wall()) + _CLOCK_SUSPECT_STEPS
            )
            return StepUpStatus(
                state=self._state,
                registered=self._state == STEP_UP_OK and stored.secret is not None,
                reset_at=stored.reset_at,
                locked_seconds=locked,
                clock_suspect=suspect,
            )

    # --- 內部（呼叫端拿著鎖） ---

    def _require_usable(self) -> None:
        if self._state != STEP_UP_OK:
            raise Refused(_STATE_CODES[self._state])

    def _checked_step(self, code: object) -> int:
        """核對驗證碼並回時間步；錯了、重放了都算一次錯。"""
        self._require_usable()
        secret = self._stored.secret
        if secret is None:
            raise Refused("stepup_missing")
        if self._mono() < self._locked_until:
            raise Refused("stepup_locked")
        step = matching_step(secret, code, self._wall())
        if step is None or step <= self._stored.last_step:
            self._wrong += 1
            if self._wrong >= MAX_WRONG_CODES:
                self._wrong = 0
                self._locked_until = self._mono() + LOCK_SECONDS
            raise Refused("stepup_wrong")
        self._wrong = 0
        return step

    def _save_locked(self, stored: _Stored) -> None:
        try:
            durable_write_text(self._file, _text_for(stored))
        except OSError as exc:
            raise Refused("stepup_write") from exc
        self._state, self._stored = STEP_UP_OK, stored


def _new_enrollment() -> str:
    return secrets.token_urlsafe(_ID_BYTES)


def _replace_step(stored: _Stored, step: int) -> _Stored:
    return _Stored(
        enrollment=stored.enrollment,
        secret=stored.secret,
        blob_text=stored.blob_text,
        last_step=step,
        reset_at=stored.reset_at,
    )


def _text_for(stored: _Stored) -> str:
    totp = (
        None
        if stored.blob_text is None
        else {"secret": stored.blob_text, "last_step": stored.last_step}
    )
    payload = {
        "v": _FORMAT,
        "enrollment": stored.enrollment,
        "totp": totp,
        "reset_at": stored.reset_at,
    }
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _parse(text: str, protector: Protector) -> tuple[str, _Stored]:
    """（狀態、內容）。新版寫的（``v`` 比這版大）不碰；其他不對的都是讀不懂。"""
    try:
        data = json.loads(text)
    except ValueError:
        return STEP_UP_BROKEN, _Stored()
    if not isinstance(data, dict) or not _is_int(data.get("v")):
        return STEP_UP_BROKEN, _Stored()
    if data["v"] > _FORMAT:
        return STEP_UP_NEWER, _Stored()
    if data["v"] != _FORMAT or set(data) != _FIELDS:
        return STEP_UP_BROKEN, _Stored()
    enrollment, reset_at = data["enrollment"], data["reset_at"]
    if not isinstance(enrollment, str) or NONCE.fullmatch(enrollment) is None:
        return STEP_UP_BROKEN, _Stored()
    if reset_at is not None and not _is_int(reset_at):
        return STEP_UP_BROKEN, _Stored()
    if data["totp"] is None:
        return STEP_UP_OK, _Stored(enrollment=enrollment, reset_at=reset_at)
    totp = _parse_totp(data["totp"], protector)
    if totp is None:
        return STEP_UP_BROKEN, _Stored()
    secret, shown, last_step = totp
    return STEP_UP_OK, _Stored(enrollment, secret, shown, last_step, reset_at)


def _parse_totp(data: object, protector: Protector) -> tuple[bytes, str, int] | None:
    """（解開的秘密、存檔的原文、用過的時間步）；不對是 None。"""
    if not isinstance(data, dict) or set(data) != _TOTP_FIELDS:
        return None
    shown, last_step = data["secret"], data["last_step"]
    if not _is_int(last_step) or last_step < 0:
        return None
    if not isinstance(shown, str) or not 0 < len(shown) <= _MAX_SECRET_TEXT:
        return None
    try:
        secret = protector.unprotect(base64.b64decode(shown, validate=True))
    except (ValueError, OSError):
        return None
    if len(secret) != TOTP_SECRET_BYTES:
        return None
    return secret, shown, last_step


def _is_int(value: object) -> bool:
    return type(value) is int
