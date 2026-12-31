"""小幫手決定的簽名（ADR-0317）：固定測資和小幫手那份相同，兩邊才對得上。"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.local_bridge_signing import (
    DECIDED_BY_OPEN_REQUEST,
    DECISION_KEY_BYTES,
    args_digest,
    decision_key_from_hex,
    derive_decided_by,
    key_id,
    new_decision_key,
    pairing_code,
    sign_decision,
    sign_hello,
    sign_open_request,
    sign_poll,
    sign_revoke,
    sign_workspace,
    text_fingerprint,
)

KEY = bytes(range(32))
DECISION_SIGNATURE = "981856c8c8cc7cf5a9e1f9e8b2bb08e2bdc509345b564545be91801387a4ac9a"


def test_decision_signature_matches_the_shared_vector() -> None:
    signature = sign_decision(
        KEY,
        job_id="job-1",
        nonce="n" * 22,
        digest="a" * 64,
        shown="b" * 64,
        decided_by="yolo",
    )
    assert signature == DECISION_SIGNATURE


@pytest.mark.parametrize(
    "change",
    [
        {"job_id": "job-2"},
        {"nonce": "m" * 22},
        {"digest": "c" * 64},
        {"shown": "d" * 64},
        {"decided_by": "user_card"},
    ],
)
def test_every_field_is_covered_by_the_signature(change: dict[str, str]) -> None:
    fields = {
        "job_id": "job-1",
        "nonce": "n" * 22,
        "digest": "a" * 64,
        "shown": "b" * 64,
        "decided_by": "yolo",
    }
    assert sign_decision(KEY, **{**fields, **change}) != DECISION_SIGNATURE


def test_text_fingerprint_is_sha256_of_utf8() -> None:
    assert (
        text_fingerprint("清單\n")
        == "d7e25ab0c84b7218ce454828510c957e080f3ff7416ff6bd61d6d5d23a27d2b3"
    )


def test_new_key_is_32_random_bytes() -> None:
    first, second = new_decision_key(), new_decision_key()
    assert len(first) == DECISION_KEY_BYTES == 32
    assert first != second


def test_pairing_code_carries_the_key_after_a_dot() -> None:
    sample = "tok_en-123"
    code = pairing_code(sample, KEY)
    token, _, key_text = code.partition(".")
    assert token == sample
    assert len(key_text) == 43
    assert "=" not in key_text


def test_pairing_code_matches_the_helper_vector() -> None:
    # 小幫手的 test_a_new_pairing_code_carries_a_key 用同一個字串拆回 KEY
    assert pairing_code("tok", KEY) == "tok.AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


@pytest.mark.parametrize("value", [None, "", "zz" * 32, "ab" * 31, "AB" * 32])
def test_bad_stored_keys_are_not_used(value: str | None) -> None:
    assert decision_key_from_hex(value) is None


def test_stored_key_round_trips() -> None:
    assert decision_key_from_hex(KEY.hex()) == KEY


# --- 誰決定的：只看 Touka 內部的可信值 ---


def _decide(**overrides: object) -> str | None:
    values: dict[str, object] = {
        "hitl_preapproved": False,
        "preview_shown_complete": False,
        "resolver_matches": False,
        "approved_by": None,
        "auth_level": "Manual",
    }
    values.update(overrides)
    return derive_decided_by(**values)  # type: ignore[arg-type]


def test_the_paired_person_approving_a_complete_card() -> None:
    assert (
        _decide(hitl_preapproved=True, preview_shown_complete=True, resolver_matches=True)
        == "user_card"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"hitl_preapproved": True, "preview_shown_complete": False, "resolver_matches": True},
        {"hitl_preapproved": True, "preview_shown_complete": True, "resolver_matches": False},
        {"hitl_preapproved": False, "preview_shown_complete": True, "resolver_matches": True},
    ],
)
def test_a_card_counts_only_when_shown_whole_and_pressed_by_the_paired_person(
    overrides: dict[str, object],
) -> None:
    assert _decide(**overrides) is None


def test_the_auto_reviewer_allowing() -> None:
    # utils 不往上匯入服務層，這裡釘住兩邊的值相同
    assert _decide(approved_by=APPROVED_BY_AUTO_REVIEWER, auth_level="Auto") == "auto_review"


def test_yolo_without_a_card_or_reviewer() -> None:
    assert _decide(auth_level="YOLO") == "yolo"


@pytest.mark.parametrize(
    "overrides",
    [
        {"auth_level": "YOLO", "hitl_preapproved": True},
        {"auth_level": "YOLO", "approved_by": "someone"},
        {"auth_level": "Auto"},
        {"auth_level": "Manual"},
        {"auth_level": "yolo"},
        {"approved_by": "auto_reviewer_x", "auth_level": "Auto"},
    ],
)
def test_anything_else_leaves_the_decision_to_the_helper_window(
    overrides: dict[str, object],
) -> None:
    assert _decide(**overrides) is None


# --- 開放請求的章（ADR-0320）：固定測資和小幫手那份相同 ---

OPEN_PATH = "相片/家 2026"
OPEN_NONCE = "A" * 22
OPEN_SIGNATURE = "7873824c0b7a87298dfa71848a8895bceca3d793394974aebf8e6e0b38bffb9f"


def test_open_signature_matches_the_helper_vector() -> None:
    assert (
        sign_open_request(KEY, job_id="job-1", nonce=OPEN_NONCE, path=OPEN_PATH)
        == OPEN_SIGNATURE
    )


@pytest.mark.parametrize(
    "change",
    [{"job_id": "job-2"}, {"nonce": "B" * 22}, {"path": "相片/家 2027"}],
)
def test_every_open_field_is_covered(change: dict[str, str]) -> None:
    fields = {"job_id": "job-1", "nonce": OPEN_NONCE, "path": OPEN_PATH, **change}
    assert sign_open_request(KEY, **fields) != OPEN_SIGNATURE


def test_an_open_stamp_is_not_a_list_stamp() -> None:
    fingerprint = text_fingerprint(OPEN_PATH)
    as_list = sign_decision(
        KEY,
        job_id="job-1",
        nonce=OPEN_NONCE,
        digest=fingerprint,
        shown=fingerprint,
        decided_by=DECIDED_BY_OPEN_REQUEST,
    )
    assert as_list != OPEN_SIGNATURE


# 設定頁縮小名單的章（ADR-0330 2b），和小幫手那份相同
REVOKE_NAME = "家 2026"
REVOKE_PATH = "相片/家 2026"
REVOKE_SIGNATURE = "b38e5a7a63d367c30c4232b0da227b7e2c8c0abf28a687e8f297619b96ac9c59"
_REVOKE_FIELDS = {
    "job_id": "job-1", "nonce": OPEN_NONCE, "name": REVOKE_NAME, "path": REVOKE_PATH,
    "change": "read_only",
}


def test_revoke_signature_matches_the_helper_vector() -> None:
    assert sign_revoke(KEY, **_REVOKE_FIELDS) == REVOKE_SIGNATURE


@pytest.mark.parametrize(
    "change",
    [
        {"job_id": "job-2"},
        {"nonce": "B" * 22},
        {"name": "家 2027"},
        {"path": "相片/家 2027"},
        {"change": "remove"},
    ],
)
def test_every_revoke_field_is_covered(change: dict[str, str]) -> None:
    assert sign_revoke(KEY, **{**_REVOKE_FIELDS, **change}) != REVOKE_SIGNATURE


def test_a_revoke_stamp_is_not_an_open_stamp() -> None:
    assert sign_open_request(KEY, job_id="job-1", nonce=OPEN_NONCE, path=REVOKE_PATH) != (
        REVOKE_SIGNATURE
    )


# 一整份工作區設定的章（ADR-0384）：固定測資另外手算，和小幫手那份相同
WORKSPACE = {
    "path": "相片/家 2026", "writable": True, "executable": True, "network": False,
    "python": True, "souls": ["小明"],
}  # fmt: skip
WORKSPACE_DIGEST = "d9337be0f373580e0b46fb850bedef578d80f0cec6c803a1ac64ed6cd50b814a"
WORKSPACE_SIGNATURE = "9a77aa3ae36b5ce87c48f498a92d995f1d9e6bb003702f9edfa979f1ef57df3c"
# 請小幫手建資料夾的那一種（ADR-0398）
NEW_WORKSPACE_DIGEST = "669870623a535175e8e7aff2fa566016f90f07c7f594b54ed29b646dc38d468a"
NEW_WORKSPACE_SIGNATURE = "40926ff6a59a0fa83f126c28cd29dfccb3e5536d2390198e2f39d77a3d0f13a0"


def test_workspace_signature_matches_the_helper_vector() -> None:
    assert args_digest(WORKSPACE) == WORKSPACE_DIGEST
    stamp = sign_workspace(KEY, job_id="job-1", nonce=OPEN_NONCE, digest=WORKSPACE_DIGEST)
    assert stamp == WORKSPACE_SIGNATURE
    # 請小幫手建資料夾的那一種（ADR-0398）
    assert args_digest({**WORKSPACE, "create": True}) == NEW_WORKSPACE_DIGEST
    stamp = sign_workspace(KEY, job_id="job-1", nonce=OPEN_NONCE, digest=NEW_WORKSPACE_DIGEST)
    assert stamp == NEW_WORKSPACE_SIGNATURE


@pytest.mark.parametrize(
    "change", [{"job_id": "job-2"}, {"nonce": "B" * 22}, {"digest": "0" * 64}]
)
def test_every_workspace_field_is_covered(change: dict[str, str]) -> None:
    fields = {"job_id": "job-1", "nonce": OPEN_NONCE, "digest": WORKSPACE_DIGEST, **change}
    assert sign_workspace(KEY, **fields) != WORKSPACE_SIGNATURE


@pytest.mark.parametrize("field", sorted(WORKSPACE))
def test_every_setting_changes_the_fingerprint(field: str) -> None:
    value = WORKSPACE[field]
    other = not value if isinstance(value, bool) else value + value[:1]
    assert args_digest({**WORKSPACE, field: other}) != WORKSPACE_DIGEST


def test_a_workspace_stamp_is_not_a_list_stamp() -> None:
    as_list = sign_decision(
        KEY, job_id="job-1", nonce=OPEN_NONCE, digest=WORKSPACE_DIGEST, shown=WORKSPACE_DIGEST,
        decided_by=DECIDED_BY_OPEN_REQUEST,
    )  # fmt: skip
    assert as_list != WORKSPACE_SIGNATURE


# ── 協議第 5 版：打招呼與 poll 回覆原文的章（通道鑰匙由配對鑰匙推導）──────────────────
KEY_ID = "5249803156ce5cac"
HELLO_NONCE = "H" * 22
HELLO_PROOF = "0773313f7cf72ff59138563bfe9b7999ee5b93094dd58aaadc3f6e46b4535464"
POLL_NONCE = "P" * 22
POLL_BODY = (
    '{"cancelled":[],"end_lease":null,"host_mount_roots":[],'
    '"job":{"args":{"path":"E2E/相片"},"decide_within":120.0}}'
).encode()
POLL_SIGNATURE = "294ba69e53af98dd4354eaa2d4875db5b155738a04370e8821470da6f34c7216"


def test_channel_stamps_match_the_helper_vectors() -> None:
    assert key_id(KEY) == KEY_ID
    assert sign_hello(KEY, nonce=HELLO_NONCE, protocol=5) == HELLO_PROOF
    assert sign_poll(KEY, nonce=POLL_NONCE, body=POLL_BODY) == POLL_SIGNATURE


@pytest.mark.parametrize(
    "change", [{"nonce": "G" * 22}, {"protocol": 6}],
)
def test_every_hello_field_is_covered(change: dict[str, object]) -> None:
    fields: dict[str, object] = {"nonce": HELLO_NONCE, "protocol": 5}
    assert sign_hello(KEY, **{**fields, **change}) != HELLO_PROOF  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change", [{"nonce": "Q" * 22}, {"body": POLL_BODY + b" "}],
)
def test_every_poll_field_is_covered(change: dict[str, object]) -> None:
    fields: dict[str, object] = {"nonce": POLL_NONCE, "body": POLL_BODY}
    assert sign_poll(KEY, **{**fields, **change}) != POLL_SIGNATURE  # type: ignore[arg-type]


def test_channel_stamps_are_not_made_with_the_raw_key() -> None:
    """打招呼誰都能叫 Touka 蓋；用推導出的鑰匙，蓋出來的不能當決定、開放、拿掉的章。"""
    message = json.dumps(
        {"act": "hello", "hn": HELLO_NONCE, "protocol": 5, "v": 2},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    assert hmac.new(KEY, message, hashlib.sha256).hexdigest() != HELLO_PROOF
    assert sign_hello(KEY, nonce=OPEN_NONCE, protocol=5) != sign_open_request(
        KEY, job_id="job-1", nonce=OPEN_NONCE, path=OPEN_PATH
    )


def test_hello_and_poll_stamps_differ() -> None:
    assert sign_hello(KEY, nonce=POLL_NONCE, protocol=5) != sign_poll(
        KEY, nonce=POLL_NONCE, body=b""
    )
