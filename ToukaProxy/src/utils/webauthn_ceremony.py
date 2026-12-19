"""通行密鑰（WebAuthn）的套件包裝（ADR-0352 PR 1b）。

只有這個模組匯入 py_webauthn（測試釘住）。產生登記與驗證的選項、核對登記與驗證的回應；
輸入輸出都是本專案的型別（base64url 字串、dict）。套件或解析丟出的**任何**例外都在這裡轉成
「失敗」（``None``），呼叫端在 users.json 的寫入裡不會收到例外，一次性的 challenge 照樣清得掉。

套件不看 ``crossOrigin``、不檢查 ``credential_id`` 長度與 RSA 金鑰長度，這裡補上。
一律要求使用者驗證（UV）；UV 是驗證器自己回報的，``none`` attestation 排除不了軟體驗證器謊報。
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    decode_credential_public_key,
    parse_client_data_json,
)
from webauthn.helpers.decode_credential_public_key import DecodedRSAPublicKey
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from src.utils import step_up_policy as policy

logger = logging.getLogger(__name__)

_B64URL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


@dataclass(frozen=True)
class NewKey:
    """核對通過的登記：要存的憑證 id 與公鑰（base64url）、計數、是否同步備份."""

    credential_id: str
    public_key: str
    sign_count: int
    backed_up: bool


def _decode(text: str) -> bytes:
    """嚴格的 base64url（不含 ``=``）；字元或長度不對丟例外（套件的解碼會默默丟掉怪字元）."""
    if not text or not set(text) <= _B64URL_CHARS or len(text) % 4 == 1:
        raise ValueError
    return base64url_to_bytes(text)


def new_challenge() -> str:
    """32 bytes 亂數的 challenge（base64url）."""
    return bytes_to_base64url(secrets.token_bytes(policy.WEBAUTHN_CHALLENGE_BYTES))


def registration_options(
    *, user_id: str, user_name: str, challenge: str, exclude_ids: list[str]
) -> dict[str, Any] | None:
    """``navigator.credentials.create()`` 的選項；使用者 id 超過規格上限回 ``None``."""
    handle = user_id.encode("utf-8")
    if len(handle) > policy.WEBAUTHN_USER_ID_MAX_BYTES:
        return None
    options = generate_registration_options(
        rp_id=policy.WEBAUTHN_RP_ID,
        rp_name=policy.WEBAUTHN_RP_NAME,
        user_id=handle,
        user_name=user_name,
        user_display_name=user_name,
        challenge=_decode(challenge),
        timeout=policy.WEBAUTHN_TIMEOUT_MS,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.DISCOURAGED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=_decode(i)) for i in exclude_ids],
    )
    return json.loads(options_to_json(options))


def authentication_options(*, challenge: str, allow_ids: list[str]) -> dict[str, Any]:
    """``navigator.credentials.get()`` 的選項：只列給的那幾把，要求使用者驗證."""
    options = generate_authentication_options(
        rp_id=policy.WEBAUTHN_RP_ID,
        challenge=_decode(challenge),
        timeout=policy.WEBAUTHN_TIMEOUT_MS,
        allow_credentials=[PublicKeyCredentialDescriptor(id=_decode(i)) for i in allow_ids],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return json.loads(options_to_json(options))


def _not_cross_origin(credential: dict[str, Any]) -> bool:
    client = parse_client_data_json(_decode(credential["response"]["clientDataJSON"]))
    return not client.cross_origin


def _strong_enough(public_key: bytes) -> bool:
    decoded = decode_credential_public_key(public_key)
    if isinstance(decoded, DecodedRSAPublicKey):
        return int.from_bytes(decoded.n, "big").bit_length() >= policy.WEBAUTHN_RSA_MIN_BITS
    return True


def _check_registration(credential: object, challenge: str, origins: list[str]) -> NewKey | None:
    if not isinstance(credential, dict) or not _not_cross_origin(credential):
        return None
    verified = verify_registration_response(
        credential=credential,
        expected_challenge=_decode(challenge),
        expected_rp_id=policy.WEBAUTHN_RP_ID,
        expected_origin=list(origins),
        require_user_verification=True,
    )
    if len(verified.credential_id) > policy.WEBAUTHN_CREDENTIAL_ID_MAX_BYTES:
        return None
    if not _strong_enough(verified.credential_public_key):
        return None
    return NewKey(
        credential_id=bytes_to_base64url(verified.credential_id),
        public_key=bytes_to_base64url(verified.credential_public_key),
        sign_count=verified.sign_count,
        backed_up=verified.credential_backed_up,
    )


def verify_registration(
    credential: object, *, challenge: str, origins: list[str]
) -> NewKey | None:
    """核對登記回應；任何不對（含壞輸入與套件例外）回 ``None``."""
    try:
        found = _check_registration(credential, challenge, origins)
    except Exception as exc:
        logger.info("WebAuthn registration rejected (%s)", type(exc).__name__)
        return None
    return found


def assertion_credential_id(credential: object) -> str | None:
    """驗證回應的 ``rawId``（base64url）；格式不對或和 ``id`` 不同回 ``None``."""
    if not isinstance(credential, dict):
        return None
    raw_id, cred_id = credential.get("rawId"), credential.get("id")
    if not isinstance(raw_id, str) or raw_id != cred_id:
        return None
    try:
        _decode(raw_id)
    except ValueError:
        return None
    return raw_id


def _check_assertion(
    credential: object, challenge: str, origins: list[str], public_key: str, sign_count: int
) -> int | None:
    if not isinstance(credential, dict) or not _not_cross_origin(credential):
        return None
    handle = credential["response"].get("userHandle")
    if handle is not None:
        _decode(handle)
    verified = verify_authentication_response(
        credential=credential,
        expected_challenge=_decode(challenge),
        expected_rp_id=policy.WEBAUTHN_RP_ID,
        expected_origin=list(origins),
        credential_public_key=_decode(public_key),
        credential_current_sign_count=sign_count,
        require_user_verification=True,
    )
    return verified.new_sign_count


def verify_assertion(
    credential: object, *, challenge: str, origins: list[str], public_key: str, sign_count: int
) -> int | None:
    """核對驗證回應，回新的計數；任何不對（含計數倒退、壞輸入、套件例外）回 ``None``."""
    try:
        count = _check_assertion(credential, challenge, origins, public_key, sign_count)
    except Exception as exc:
        logger.info("WebAuthn assertion rejected (%s)", type(exc).__name__)
        return None
    return count
