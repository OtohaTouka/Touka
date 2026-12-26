"""Touka 在小幫手的決定上蓋的章（ADR-0317，禁令 18：跨切面安全邏輯抽成純函式）.

金鑰只有 Touka 和配對的小幫手知道；冒充 Touka 的程式蓋不出對的章，小幫手就改跳視窗。
小幫手的 ``touka_local/signing.py`` 存一份同樣的算法，兩邊用同一組固定測資核對。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

DECISION_KEY_BYTES: Final = 32
SIGNATURE_VERSION: Final = 2
PAIRING_CODE_SEPARATOR: Final = "."

ACT_PROPOSE: Final = "propose"
ACT_REQUEST_OPEN: Final = "request_open"
ACT_REVOKE: Final = "revoke"
ACT_REQUEST_WORKSPACE: Final = "request_workspace"
ACT_RUN: Final = "run"
# 協議第 5 版：小幫手先確認對方是 Touka（打招呼），poll 回覆的原文蓋章。
# 用配對鑰匙推導出的通道鑰匙蓋：打招呼沒驗證身分、誰都能叫 Touka 蓋任意隨機數，
# 蓋出來的章不能當上面三種章用。標籤永久不改（打招呼的格式之後的版本也不變）。
ACT_HELLO: Final = "hello"
ACT_POLL: Final = "poll"
ACT_RUN_CONFIRM: Final = "run_confirm"
CHANNEL_KEY_LABEL: Final = "touka-local/v5/channel"
KEY_ID_LABEL: Final = "touka-local/key-id"
KEY_ID_CHARS: Final = 16

DECIDED_BY_CARD: Final = "user_card"
DECIDED_BY_REVIEWER: Final = "auto_review"
DECIDED_BY_YOLO: Final = "yolo"
# 照模式的決定只有這三種；在小幫手視窗按的由小幫手自己記
DECIDED_BY_MODES: Final = (DECIDED_BY_CARD, DECIDED_BY_REVIEWER, DECIDED_BY_YOLO)
# 開放請求的章（ADR-0320）：只證明是 Touka 送的，小幫手一定跳視窗
DECIDED_BY_OPEN_REQUEST: Final = "owner_request"

# 跑程式要人在小幫手的視窗按（ADR-0353）
DECIDED_BY_HELPER_PROMPT: Final = "helper_prompt"

# 和 tools/execution_context.APPROVED_BY_AUTO_REVIEWER 相同（utils 不往上匯入服務層，測試釘住）
_APPROVED_BY_AUTO_REVIEWER: Final = "auto_reviewer"
_YOLO_LEVEL: Final = "YOLO"

_KEY_HEX: Final = re.compile(r"[0-9a-f]{64}")


def new_decision_key() -> bytes:
    """產生新的金鑰，配對時才產生一次。"""
    return secrets.token_bytes(DECISION_KEY_BYTES)


def decision_key_from_hex(value: str | None) -> bytes | None:
    """存起來的金鑰；格式不對就當作沒有，不送決定。"""
    if value is None or _KEY_HEX.fullmatch(value) is None:
        return None
    return bytes.fromhex(value)


def pairing_code(token: str, key: bytes) -> str:
    """配對碼：權杖、點、金鑰（base64url、不帶補齊）。只顯示一次。"""
    encoded = base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii")
    return f"{token}{PAIRING_CODE_SEPARATOR}{encoded}"


def text_fingerprint(text: str) -> str:
    """顯示文字的指紋：UTF-8 的 SHA-256。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(fields: Mapping[str, object]) -> bytes:
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "ascii"
    )


def _sign(key: bytes, fields: dict[str, object]) -> str:
    message = _canonical({**fields, "v": SIGNATURE_VERSION})
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def sign_decision(
    key: bytes, *, job_id: str, nonce: str, digest: str, shown: str, decided_by: str
) -> str:
    """搬移、刪除清單的決定。工作編號、預覽的一次性號碼、清單與顯示文字的指紋都綁進去。"""
    return _sign(
        key,
        {
            "act": ACT_PROPOSE,
            "by": decided_by,
            "digest": digest,
            "job": job_id,
            "nonce": nonce,
            "shown": shown,
        },
    )


def sign_open_request(key: bytes, *, job_id: str, nonce: str, path: str) -> str:
    """開放請求的章（ADR-0320）。``act`` 不同，和清單的章不能互用；兩個指紋都是路徑的。"""
    fingerprint = text_fingerprint(path)
    return _sign(
        key,
        {
            "act": ACT_REQUEST_OPEN,
            "by": DECIDED_BY_OPEN_REQUEST,
            "digest": fingerprint,
            "job": job_id,
            "nonce": nonce,
            "shown": fingerprint,
        },
    )


def sign_revoke(key: bytes, *, job_id: str, nonce: str, name: str, path: str, change: str) -> str:
    """設定頁縮小名單的章（ADR-0330 2b）。

    ``act`` 不同，和開放請求、清單的章都不能互用；路徑與名稱的指紋、改法都綁進去。
    章只證明是 Touka 送的，小幫手不跳視窗。
    """
    return _sign(
        key,
        {
            "act": ACT_REVOKE,
            "by": DECIDED_BY_OPEN_REQUEST,
            "change": change,
            "digest": text_fingerprint(path),
            "job": job_id,
            "nonce": nonce,
            "shown": text_fingerprint(name),
        },
    )


def args_digest(args: Mapping[str, object]) -> str:
    """一件 ``run`` 或 ``request_workspace`` 全部內容的指紋（ADR-0353、ADR-0383）。"""
    return hashlib.sha256(_canonical(args)).hexdigest()


def sign_workspace(key: bytes, *, job_id: str, nonce: str, digest: str) -> str:
    """工作區設定的章（ADR-0383）：路徑、每一項設定、靈魂名單都在指紋裡。"""
    return _sign(
        key,
        {
            "act": ACT_REQUEST_WORKSPACE,
            "by": DECIDED_BY_OPEN_REQUEST,
            "digest": digest,
            "job": job_id,
            "nonce": nonce,
            "shown": digest,
        },
    )


def sign_run(key: bytes, *, job_id: str, nonce: str, digest: str, decided_by: str) -> str:
    """跑一個程式的章（ADR-0353）。``act`` 不同，和清單、開放請求的章都不能互用。"""
    return _sign(
        key,
        {"act": ACT_RUN, "by": decided_by, "digest": digest, "job": job_id, "nonce": nonce},
    )


def _channel_key(key: bytes) -> bytes:
    return hmac.new(key, CHANNEL_KEY_LABEL.encode("ascii"), hashlib.sha256).digest()


def key_id(key: bytes) -> str:
    """鑰匙編號：小幫手打招呼時帶上，對不上就是配對換了。由鑰匙單向算出，看不出鑰匙。"""
    return hmac.new(key, KEY_ID_LABEL.encode("ascii"), hashlib.sha256).hexdigest()[:KEY_ID_CHARS]


def sign_hello(key: bytes, *, nonce: str, protocol: int) -> str:
    """打招呼的章：證明 Touka 拿著同一把配對鑰匙。綁小幫手的隨機數與 Touka 的版號。"""
    return _sign(_channel_key(key), {"act": ACT_HELLO, "hn": nonce, "protocol": protocol})


def _sign_body(key: bytes, act: str, nonce: str, body: bytes) -> str:
    fields = {"act": act, "body": hashlib.sha256(body).hexdigest(), "hn": nonce}
    return _sign(_channel_key(key), fields)


def sign_poll(key: bytes, *, nonce: str, body: bytes) -> str:
    """Poll 回覆原文的章。綁這次 poll 的隨機數，錄下來的舊回覆核對不過。"""
    return _sign_body(key, ACT_POLL, nonce, body)


def sign_run_confirm(key: bytes, *, nonce: str, body: bytes) -> str:
    """啟動程式前那次確認的回覆原文的章（ADR-0353）；和 poll 的章不能互用。"""
    return _sign_body(key, ACT_RUN_CONFIRM, nonce, body)


def derive_decided_by(
    *,
    hitl_preapproved: bool,
    preview_shown_complete: bool,
    resolver_matches: bool,
    approved_by: str | None,
    auth_level: str,
) -> str | None:
    """誰決定的。只看 Touka 內部的可信值，回 None 就不送決定，小幫手跳視窗。"""
    if hitl_preapproved:
        if preview_shown_complete and resolver_matches:
            return DECIDED_BY_CARD
        return None
    if approved_by is not None:
        return DECIDED_BY_REVIEWER if approved_by == _APPROVED_BY_AUTO_REVIEWER else None
    if auth_level == _YOLO_LEVEL:
        return DECIDED_BY_YOLO
    return None
