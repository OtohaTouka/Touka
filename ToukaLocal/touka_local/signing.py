"""核對 Touka 在決定上蓋的章（ADR-0317）。

Touka 端的 ``ToukaProxy/src/utils/local_bridge_signing.py`` 是準；這裡另存一份是因為小幫手
不能載入 Touka 的程式。兩邊用同一組固定測資核對。章不對、格式不對、沒有鑰匙，一律當作
沒有決定，改跳視窗。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from touka_local.protocol import (
    DECIDED_BY_MODES,
    DECIDED_BY_OPEN_REQUEST,
    DECIDED_BY_RUN,
    RUN_CONFIRM,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from touka_local.protocol import Decision

SIGNATURE_VERSION: Final = 2
DECISION_KEY_BYTES: Final = 32
ACT_PROPOSE: Final = "propose"
ACT_REQUEST_OPEN: Final = "request_open"
ACT_REVOKE: Final = "revoke"
ACT_RUN: Final = "run"
ACT_REQUEST_WORKSPACE: Final = "request_workspace"
# 協議第 5 版：先確認對方是 Touka、poll 回覆原文的章。用推導出的通道鑰匙蓋，
# 打招呼誰都能叫 Touka 蓋任意隨機數，蓋出來的不能當上面三種章。標籤永久不改。
ACT_HELLO: Final = "hello"
ACT_POLL: Final = "poll"
CHANNEL_KEY_LABEL: Final = "touka-local/v5/channel"
KEY_ID_LABEL: Final = "touka-local/key-id"
KEY_ID_CHARS: Final = 16

_NONCE: Final = re.compile(r"[A-Za-z0-9_-]{22}")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_KEY_TEXT: Final = re.compile(r"[A-Za-z0-9_-]{43}")


def text_fingerprint(text: str) -> str:
    """顯示文字的指紋：UTF-8 的 SHA-256。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(fields: Mapping[str, object]) -> bytes:
    """同樣的內容只有一種寫法：兩邊各自算，算出來的要一樣。"""
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return text.encode("ascii")


def _sign(key: bytes, fields: dict[str, object]) -> str:
    message = _canonical({**fields, "v": SIGNATURE_VERSION})
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def sign_decision(
    key: bytes, *, job_id: str, nonce: str, digest: str, shown: str, decided_by: str
) -> str:
    """和 Touka 相同的算法，用來核對。"""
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
    """開放請求的章（ADR-0320），和 Touka 相同的算法。``act`` 不同，和清單的章不能互用。"""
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
    """設定頁縮小名單的章（ADR-0330 2b），和 Touka 相同的算法。路徑與名稱的指紋、改法都綁進去。"""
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


def _well_formed(key: bytes | None, decision: Decision) -> bool:
    return (
        key is not None
        and len(key) == DECISION_KEY_BYTES
        and _NONCE.fullmatch(decision.nonce) is not None
        and _HEX64.fullmatch(decision.digest) is not None
        and _HEX64.fullmatch(decision.shown) is not None
        and _HEX64.fullmatch(decision.signature) is not None
    )


def decision_signature_ok(key: bytes | None, job_id: str, decision: Decision) -> bool:
    """章是不是 Touka 用配對的鑰匙蓋在這件工作上的。格式不對也算不對。"""
    if not _well_formed(key, decision) or decision.decided_by not in DECIDED_BY_MODES:
        return False
    assert key is not None  # _well_formed 已確認
    expected = sign_decision(
        key,
        job_id=job_id,
        nonce=decision.nonce,
        digest=decision.digest,
        shown=decision.shown,
        decided_by=decision.decided_by,
    )
    return hmac.compare_digest(expected, decision.signature)


def open_request_signature_ok(
    key: bytes | None, job_id: str, path: str, decision: Decision
) -> bool:
    """開放請求的章：鑰匙、格式、兩個指紋都是這個路徑的、章是蓋在這件工作上的。"""
    fingerprint = text_fingerprint(path)
    if (
        not _well_formed(key, decision)
        or decision.decided_by != DECIDED_BY_OPEN_REQUEST
        or decision.digest != fingerprint
        or decision.shown != fingerprint
    ):
        return False
    assert key is not None  # _well_formed 已確認
    expected = sign_open_request(key, job_id=job_id, nonce=decision.nonce, path=path)
    return hmac.compare_digest(expected, decision.signature)


def revoke_signature_ok(
    key: bytes | None, job_id: str, name: str, path: str, change: str, decision: Decision
) -> bool:
    """縮小名單的章：鑰匙、格式、路徑與名稱的指紋都對、章是蓋在這件工作與這個改法上的。

    名稱與路徑要先確認沒有單獨的代理字元（算不出指紋）。
    """
    if (
        not _well_formed(key, decision)
        or decision.decided_by != DECIDED_BY_OPEN_REQUEST
        or decision.digest != text_fingerprint(path)
        or decision.shown != text_fingerprint(name)
    ):
        return False
    assert key is not None  # _well_formed 已確認
    expected = sign_revoke(
        key, job_id=job_id, nonce=decision.nonce, name=name, path=path, change=change
    )
    return hmac.compare_digest(expected, decision.signature)


def args_digest(args: Mapping[str, object]) -> str:
    """一件 ``run`` 或 ``request_workspace`` 全部內容的指紋（ADR-0353 PR 4c-1、ADR-0383）。"""
    return hashlib.sha256(_canonical(args)).hexdigest()


def sign_run(key: bytes, *, job_id: str, nonce: str, digest: str, decided_by: str) -> str:
    """跑程式的章。``act`` 不同，和搬移、刪除清單的章不能互用。"""
    return _sign(
        key,
        {"act": ACT_RUN, "by": decided_by, "digest": digest, "job": job_id, "nonce": nonce},
    )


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


def workspace_signature_ok(
    key: bytes | None, job_id: str, args: Mapping[str, object], decision: Decision
) -> bool:
    """工作區設定的章：兩個指紋都是整份內容的、章蓋在這件工作上。"""
    digest = args_digest(args)
    if (
        not _well_formed(key, decision)
        or decision.decided_by != DECIDED_BY_OPEN_REQUEST
        or decision.digest != digest
        or decision.shown != digest
    ):
        return False
    assert key is not None  # _well_formed 已確認
    expected = sign_workspace(key, job_id=job_id, nonce=decision.nonce, digest=digest)
    return hmac.compare_digest(expected, decision.signature)


def run_signature_ok(
    key: bytes | None, job_id: str, args: Mapping[str, str], decision: Decision
) -> bool:
    """跑程式的章：內容的指紋對、決定的方式在名單上、章蓋在這件工作上。"""
    digest = args_digest(args)
    if (
        # 這種決定沒有顯示文字的指紋，借內容的那一個過格式檢查
        not _well_formed(key, replace(decision, shown=decision.digest))
        or decision.decided_by not in DECIDED_BY_RUN
        or decision.digest != digest
    ):
        return False
    assert key is not None  # _well_formed 已確認
    expected = sign_run(
        key, job_id=job_id, nonce=decision.nonce, digest=digest, decided_by=decision.decided_by
    )
    return hmac.compare_digest(expected, decision.signature)


def _channel_key(key: bytes) -> bytes:
    return hmac.new(key, CHANNEL_KEY_LABEL.encode("ascii"), hashlib.sha256).digest()


def key_id(key: bytes) -> str:
    """鑰匙編號：打招呼時帶上，Touka 才分得出「配對換了」。由鑰匙單向算出，看不出鑰匙。"""
    return hmac.new(key, KEY_ID_LABEL.encode("ascii"), hashlib.sha256).hexdigest()[:KEY_ID_CHARS]


def sign_hello(key: bytes, *, nonce: str, protocol: int) -> str:
    """打招呼的章，和 Touka 相同的算法。版號用 Touka 回報的那個。"""
    return _sign(_channel_key(key), {"act": ACT_HELLO, "hn": nonce, "protocol": protocol})


def _sign_body(key: bytes, act: str, nonce: str, body: bytes) -> str:
    """回覆原文的章。綁這一次的隨機數，舊回覆不能重播；``act`` 不同就不能互用。"""
    fields = {"act": act, "body": hashlib.sha256(body).hexdigest(), "hn": nonce}
    return _sign(_channel_key(key), fields)


def sign_poll(key: bytes, *, nonce: str, body: bytes) -> str:
    """Poll 回覆原文的章，和 Touka 相同的算法。"""
    return _sign_body(key, ACT_POLL, nonce, body)


def sign_run_confirm(key: bytes, *, nonce: str, body: bytes) -> str:
    """啟動前向 Touka 確認，回覆原文的章（ADR-0353 PR 4c-1；Touka 端 PR 6）。"""
    return _sign_body(key, RUN_CONFIRM, nonce, body)


def _channel_stamp_ok(
    key: bytes | None, nonce: str, stamp: str, expected: Callable[[bytes], str]
) -> bool:
    if (
        key is None
        or len(key) != DECISION_KEY_BYTES
        or _NONCE.fullmatch(nonce) is None
        or _HEX64.fullmatch(stamp) is None
    ):
        return False
    return hmac.compare_digest(expected(key), stamp)


def hello_proof_ok(key: bytes | None, nonce: str, protocol: int, proof: str) -> bool:
    """對方是不是拿著同一把配對鑰匙的 Touka。格式不對、沒有鑰匙都算不是。"""
    return _channel_stamp_ok(
        key, nonce, proof, lambda k: sign_hello(k, nonce=nonce, protocol=protocol)
    )


def poll_signature_ok(key: bytes | None, nonce: str, body: bytes, signature: str) -> bool:
    """Poll 回覆的原文是不是 Touka 為這次 poll 蓋的章。不對就整份不用。"""
    return _channel_stamp_ok(key, nonce, signature, lambda k: sign_poll(k, nonce=nonce, body=body))


def run_confirm_signature_ok(key: bytes | None, nonce: str, body: bytes, signature: str) -> bool:
    """啟動前的確認，回覆的原文是不是 Touka 為這一次問的蓋的章。"""
    return _channel_stamp_ok(
        key, nonce, signature, lambda k: sign_run_confirm(k, nonce=nonce, body=body)
    )


def split_pairing_code(code: str) -> tuple[str, bytes | None]:
    """配對碼拆成權杖和鑰匙。舊的配對碼沒有鑰匙；鑰匙格式不對也當作沒有。"""
    token, separator, key_text = code.partition(".")
    if not separator or _KEY_TEXT.fullmatch(key_text) is None:
        return token, None
    try:
        key = base64.urlsafe_b64decode(key_text + "=")
    except ValueError:  # binascii.Error 是 ValueError 的子類
        return token, None
    return token, key if len(key) == DECISION_KEY_BYTES else None
