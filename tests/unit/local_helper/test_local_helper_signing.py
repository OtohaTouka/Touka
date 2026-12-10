"""小幫手核對 Touka 的章（ADR-0317）：固定測資和 Touka 那份相同。"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from touka_local.protocol import Decision
from touka_local.signing import (
    decision_signature_ok,
    hello_proof_ok,
    key_id,
    open_request_signature_ok,
    poll_signature_ok,
    revoke_signature_ok,
    sign_decision,
    sign_hello,
    sign_open_request,
    sign_poll,
    sign_revoke,
    split_pairing_code,
    text_fingerprint,
)

KEY = bytes(range(32))
DECISION_SIGNATURE = "981856c8c8cc7cf5a9e1f9e8b2bb08e2bdc509345b564545be91801387a4ac9a"
# 開放請求的章（ADR-0320），和 Touka 那份相同；路徑不以磁碟代號開頭，Touka 端的測試才能共用
OPEN_PATH = "相片/家 2026"
OPEN_NONCE = "A" * 22
OPEN_SIGNATURE = "7873824c0b7a87298dfa71848a8895bceca3d793394974aebf8e6e0b38bffb9f"


def _decision(**overrides: str) -> Decision:
    values = {
        "nonce": "n" * 22,
        "digest": "a" * 64,
        "shown": "b" * 64,
        "decided_by": "yolo",
        "signature": DECISION_SIGNATURE,
    }
    values.update(overrides)
    return Decision(**values)


def test_signatures_match_the_shared_vectors() -> None:
    assert (
        sign_decision(
            KEY, job_id="job-1", nonce="n" * 22, digest="a" * 64, shown="b" * 64, decided_by="yolo"
        )
        == DECISION_SIGNATURE
    )
    assert (
        text_fingerprint("清單\n")
        == "d7e25ab0c84b7218ce454828510c957e080f3ff7416ff6bd61d6d5d23a27d2b3"
    )


def test_a_good_decision_is_accepted() -> None:
    assert decision_signature_ok(KEY, "job-1", _decision())


@pytest.mark.parametrize(
    ("job_id", "key", "decision"),
    [
        ("job-2", KEY, _decision()),  # 別件工作的章
        ("job-1", bytes(32), _decision()),  # 別把鑰匙蓋的
        ("job-1", None, _decision()),  # 舊配對沒有鑰匙
        ("job-1", KEY, _decision(signature="0" * 64)),
        ("job-1", KEY, _decision(signature=DECISION_SIGNATURE.upper())),
        ("job-1", KEY, _decision(decided_by="helper_window")),
        ("job-1", KEY, _decision(decided_by="")),
        ("job-1", KEY, _decision(nonce="n" * 21)),
        ("job-1", KEY, _decision(digest="A" * 64)),
        ("job-1", KEY, _decision(shown="b" * 63)),
    ],
)
def test_anything_wrong_means_no_decision(
    job_id: str, key: bytes | None, decision: Decision
) -> None:
    assert not decision_signature_ok(key, job_id, decision)


def test_a_new_pairing_code_carries_a_key() -> None:
    token = "t" * 43
    code = f"{token}.AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    assert split_pairing_code(code) == (token, KEY)


@pytest.mark.parametrize(
    "code",
    [
        "t" * 43,  # 舊配對碼，沒有鑰匙
        "t" * 43 + ".",  # 點後面空的
        "t" * 43 + ".AAEC",  # 太短
        "t" * 43 + ".AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",  # 帶補齊
        "t" * 43 + ".AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh+",  # 不是 urlsafe
    ],
)
def test_codes_without_a_usable_key(code: str) -> None:
    token, key = split_pairing_code(code)
    assert token == code.split(".", 1)[0]
    assert key is None


# --- 開放請求的章（ADR-0320） ---


def _open_decision(**overrides: str) -> Decision:
    fingerprint = text_fingerprint(OPEN_PATH)
    values = {
        "nonce": OPEN_NONCE,
        "digest": fingerprint,
        "shown": fingerprint,
        "decided_by": "owner_request",
        "signature": OPEN_SIGNATURE,
    }
    values.update(overrides)
    return Decision(**values)


def test_open_signature_matches_the_shared_vector() -> None:
    assert sign_open_request(KEY, job_id="job-1", nonce=OPEN_NONCE, path=OPEN_PATH) == (
        OPEN_SIGNATURE
    )


def test_a_good_open_request_is_accepted() -> None:
    assert open_request_signature_ok(KEY, "job-1", OPEN_PATH, _open_decision())


@pytest.mark.parametrize(
    ("job_id", "path", "key", "decision"),
    [
        ("job-2", OPEN_PATH, KEY, _open_decision()),
        ("job-1", "相片/家 2027", KEY, _open_decision()),
        ("job-1", OPEN_PATH, None, _open_decision()),
        ("job-1", OPEN_PATH, bytes(32), _open_decision()),
        ("job-1", OPEN_PATH, KEY, _open_decision(decided_by="yolo")),
        ("job-1", OPEN_PATH, KEY, _open_decision(nonce="B" * 22)),
        ("job-1", OPEN_PATH, KEY, _open_decision(shown="0" * 64)),
        ("job-1", OPEN_PATH, KEY, _open_decision(digest="0" * 64)),
    ],
)
def test_anything_wrong_means_no_open_request(
    job_id: str, path: str, key: bytes | None, decision: Decision
) -> None:
    assert not open_request_signature_ok(key, job_id, path, decision)


def test_the_two_kinds_of_stamp_differ() -> None:
    fingerprint = text_fingerprint(OPEN_PATH)
    as_list = sign_decision(
        KEY,
        job_id="job-1",
        nonce=OPEN_NONCE,
        digest=fingerprint,
        shown=fingerprint,
        decided_by="owner_request",
    )
    assert as_list != OPEN_SIGNATURE
    assert not decision_signature_ok(KEY, "job-1", _open_decision())


# 設定頁縮小名單的章（ADR-0330 2b），和 Touka 那份相同
REVOKE_NAME = "家 2026"
REVOKE_PATH = "相片/家 2026"
REVOKE_SIGNATURE = "b38e5a7a63d367c30c4232b0da227b7e2c8c0abf28a687e8f297619b96ac9c59"


def _revoke_decision(**overrides: str) -> Decision:
    values = {
        "nonce": OPEN_NONCE,
        "digest": text_fingerprint(REVOKE_PATH),
        "shown": text_fingerprint(REVOKE_NAME),
        "decided_by": "owner_request",
        "signature": REVOKE_SIGNATURE,
    }
    values.update(overrides)
    return Decision(**values)


def test_revoke_signature_matches_the_shared_vector() -> None:
    signature = sign_revoke(
        KEY,
        job_id="job-1",
        nonce=OPEN_NONCE,
        name=REVOKE_NAME,
        path=REVOKE_PATH,
        change="read_only",
    )
    assert signature == REVOKE_SIGNATURE


def test_a_good_revoke_is_accepted() -> None:
    assert revoke_signature_ok(
        KEY, "job-1", REVOKE_NAME, REVOKE_PATH, "read_only", _revoke_decision()
    )


@pytest.mark.parametrize(
    ("job_id", "name", "path", "change", "key", "decision"),
    [
        ("job-2", REVOKE_NAME, REVOKE_PATH, "read_only", KEY, _revoke_decision()),
        ("job-1", "家 2027", REVOKE_PATH, "read_only", KEY, _revoke_decision()),
        ("job-1", REVOKE_NAME, "相片/家 2027", "read_only", KEY, _revoke_decision()),
        ("job-1", REVOKE_NAME, REVOKE_PATH, "remove", KEY, _revoke_decision()),
        ("job-1", REVOKE_NAME, REVOKE_PATH, "read_only", None, _revoke_decision()),
        ("job-1", REVOKE_NAME, REVOKE_PATH, "read_only", bytes(32), _revoke_decision()),
        ("job-1", REVOKE_NAME, REVOKE_PATH, "read_only", KEY, _revoke_decision(decided_by="yolo")),
        ("job-1", REVOKE_NAME, REVOKE_PATH, "read_only", KEY, _revoke_decision(nonce="B" * 22)),
        (
            "job-1",
            REVOKE_NAME,
            REVOKE_PATH,
            "read_only",
            KEY,
            _revoke_decision(digest=text_fingerprint(REVOKE_NAME)),
        ),
        (
            "job-1",
            REVOKE_NAME,
            REVOKE_PATH,
            "read_only",
            KEY,
            _revoke_decision(shown=text_fingerprint(REVOKE_PATH)),
        ),
    ],
)
def test_anything_wrong_means_no_revoke(
    job_id: str, name: str, path: str, change: str, key: bytes | None, decision: Decision
) -> None:
    assert not revoke_signature_ok(key, job_id, name, path, change, decision)


def test_revoke_and_open_stamps_cannot_stand_in_for_each_other() -> None:
    as_open = sign_open_request(KEY, job_id="job-1", nonce=OPEN_NONCE, path=REVOKE_PATH)
    assert as_open != REVOKE_SIGNATURE
    assert not open_request_signature_ok(KEY, "job-1", REVOKE_PATH, _revoke_decision())
    assert not revoke_signature_ok(
        KEY,
        "job-1",
        REVOKE_PATH,
        REVOKE_PATH,
        "read_only",
        _revoke_decision(shown=text_fingerprint(REVOKE_PATH), signature=as_open),
    )


# ── 協議第 5 版：先確認對方是 Touka（打招呼），poll 的回覆原文蓋章 ──────────────────
# 用配對鑰匙推導出的通道鑰匙蓋，和決定、開放、拿掉的章不能互用。固定測資和 Touka 那份相同。
KEY_ID = "5249803156ce5cac"
HELLO_NONCE = "H" * 22
HELLO_PROOF = "0773313f7cf72ff59138563bfe9b7999ee5b93094dd58aaadc3f6e46b4535464"
POLL_NONCE = "P" * 22
# 原文含非 ASCII 與浮點數：核對的是位元組，不是重新序列化的物件
POLL_BODY = (
    '{"cancelled":[],"end_lease":null,"host_mount_roots":[],'
    '"job":{"args":{"path":"E2E/相片"},"decide_within":120.0}}'
).encode()
POLL_SIGNATURE = "294ba69e53af98dd4354eaa2d4875db5b155738a04370e8821470da6f34c7216"


def _raw_key_stamp(fields: dict[str, object]) -> str:
    """直接用配對鑰匙（沒推導）蓋的章：不能被接受。"""
    message = json.dumps(
        {**fields, "v": 2}, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return hmac.new(KEY, message, hashlib.sha256).hexdigest()


def test_channel_stamps_match_the_shared_vectors() -> None:
    assert key_id(KEY) == KEY_ID
    assert sign_hello(KEY, nonce=HELLO_NONCE, protocol=5) == HELLO_PROOF
    assert sign_poll(KEY, nonce=POLL_NONCE, body=POLL_BODY) == POLL_SIGNATURE


def test_a_good_hello_and_poll_are_accepted() -> None:
    assert hello_proof_ok(KEY, HELLO_NONCE, 5, HELLO_PROOF)
    assert poll_signature_ok(KEY, POLL_NONCE, POLL_BODY, POLL_SIGNATURE)


def test_the_proof_follows_the_protocol_touka_reports() -> None:
    """以後的 Touka 回別的版號時，小幫手用回應裡的版號核對（打招呼格式永久不變）。"""
    proof_6 = sign_hello(KEY, nonce=HELLO_NONCE, protocol=6)
    assert hello_proof_ok(KEY, HELLO_NONCE, 6, proof_6)
    assert not hello_proof_ok(KEY, HELLO_NONCE, 5, proof_6)


@pytest.mark.parametrize(
    ("key", "nonce", "protocol", "proof"),
    [
        (KEY, "G" * 22, 5, HELLO_PROOF),  # 別次打招呼的隨機數
        (bytes(32), HELLO_NONCE, 5, HELLO_PROOF),  # 別把鑰匙
        (None, HELLO_NONCE, 5, HELLO_PROOF),  # 沒有鑰匙
        (KEY, HELLO_NONCE, 5, HELLO_PROOF.upper()),  # 格式不對
        (KEY, HELLO_NONCE, 5, HELLO_PROOF[:-1]),
        (KEY, "short", 5, HELLO_PROOF),
        (KEY, HELLO_NONCE, 5, POLL_SIGNATURE),  # poll 的章
        (KEY, HELLO_NONCE, 5, _raw_key_stamp({"act": "hello", "hn": HELLO_NONCE, "protocol": 5})),
    ],
)
def test_anything_wrong_means_not_touka(
    key: bytes | None, nonce: str, protocol: int, proof: str
) -> None:
    assert not hello_proof_ok(key, nonce, protocol, proof)


@pytest.mark.parametrize(
    ("key", "nonce", "body", "signature"),
    [
        (KEY, "Q" * 22, POLL_BODY, POLL_SIGNATURE),  # 前一次 poll 的回覆（重播）
        (KEY, POLL_NONCE, POLL_BODY.replace(b"120.0", b"120.1"), POLL_SIGNATURE),  # 改一個位元組
        (KEY, POLL_NONCE, POLL_BODY + b" ", POLL_SIGNATURE),
        (bytes(32), POLL_NONCE, POLL_BODY, POLL_SIGNATURE),
        (None, POLL_NONCE, POLL_BODY, POLL_SIGNATURE),
        (KEY, POLL_NONCE, POLL_BODY, ""),
        (KEY, POLL_NONCE, POLL_BODY, sign_hello(KEY, nonce=POLL_NONCE, protocol=5)),
        (
            KEY,
            POLL_NONCE,
            POLL_BODY,
            _raw_key_stamp(
                {"act": "poll", "body": hashlib.sha256(POLL_BODY).hexdigest(), "hn": POLL_NONCE}
            ),
        ),
    ],
)
def test_anything_wrong_means_the_poll_reply_is_not_used(
    key: bytes | None, nonce: str, body: bytes, signature: str
) -> None:
    assert not poll_signature_ok(key, nonce, body, signature)


def test_hello_stamps_cannot_stand_in_for_decisions() -> None:
    """打招呼誰都能叫 Touka 蓋任意隨機數；蓋出來的不能當開放或決定的章。"""
    proof = sign_hello(KEY, nonce=OPEN_NONCE, protocol=5)
    assert not open_request_signature_ok(
        KEY,
        "job-1",
        OPEN_PATH,
        Decision(
            nonce=OPEN_NONCE,
            digest=text_fingerprint(OPEN_PATH),
            shown=text_fingerprint(OPEN_PATH),
            decided_by="owner_request",
            signature=proof,
        ),
    )
    assert not decision_signature_ok(KEY, "job-1", _decision(nonce=OPEN_NONCE, signature=proof))


def test_the_key_id_does_not_reveal_the_key() -> None:
    assert len(key_id(KEY)) == 16
    assert key_id(KEY) != key_id(bytes(32))
    assert KEY.hex()[:16] != key_id(KEY)
