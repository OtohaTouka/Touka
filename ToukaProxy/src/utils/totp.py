"""TOTP（RFC 6238，HMAC-SHA1、30 秒、6 位數）的純函式（ADR-0352 本人驗證）。

只用標準庫。時間由呼叫端傳入（禁令 43）；碼或秘密不對一律回 ``None``，不丟例外。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote, urlencode

from src.utils.step_up_policy import (
    TOTP_DIGITS,
    TOTP_ISSUER,
    TOTP_PERIOD_SEC,
    TOTP_SECRET_BYTES,
    TOTP_WINDOW_STEPS,
)


def generate_secret() -> str:
    """產生 160-bit 秘密，base32、不帶補位（驗證碼 App 都收這種格式）。"""
    return base64.b32encode(secrets.token_bytes(TOTP_SECRET_BYTES)).decode("ascii").rstrip("=")


def _secret_bytes(secret_b32: str) -> bytes | None:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    try:
        return base64.b32decode(padded, casefold=True)
    except (binascii.Error, ValueError):
        return None


def _code_for(key: bytes, counter: int) -> str:
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)


def totp_code(secret_b32: str, counter: int) -> str | None:
    """第 ``counter`` 個時間步的碼；秘密讀不出來回 ``None``。"""
    key = _secret_bytes(secret_b32)
    return None if key is None else _code_for(key, counter)


def match_counter(secret_b32: str, code: object, now: int) -> int | None:
    """``code`` 對上 ``now`` 前後各 ``TOTP_WINDOW_STEPS`` 步的哪一步；都不對回 ``None``。

    每一步都比對完（常數時間比對、不提早結束），呼叫端再檢查回傳的步數有沒有用過。
    """
    if not isinstance(code, str) or len(code) != TOTP_DIGITS:
        return None
    if not (code.isascii() and code.isdigit()):
        return None
    current = now // TOTP_PERIOD_SEC
    matched: int | None = None
    for counter in range(current - TOTP_WINDOW_STEPS, current + TOTP_WINDOW_STEPS + 1):
        expected = totp_code(secret_b32, counter) if counter >= 0 else None
        if expected is not None and hmac.compare_digest(expected, code):
            matched = counter
    return matched


def otpauth_uri(secret_b32: str, account: str) -> str:
    """給驗證碼 App 掃的 ``otpauth://totp/...`` 網址。"""
    label = quote(f"{TOTP_ISSUER}:{account}", safe=":")
    query = urlencode(
        {
            "secret": secret_b32,
            "issuer": TOTP_ISSUER,
            "algorithm": "SHA1",
            "digits": TOTP_DIGITS,
            "period": TOTP_PERIOD_SEC,
        }
    )
    return f"otpauth://totp/{label}?{query}"
