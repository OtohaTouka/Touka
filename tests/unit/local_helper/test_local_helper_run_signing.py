"""跑程式的章（ADR-0353 PR 4c-1）：固定測資先定好，Touka 端 PR 6 用同一組。"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from touka_local.protocol import DECIDED_BY_MODES, DECIDED_BY_RUN, Decision
from touka_local.signing import (
    run_confirm_signature_ok,
    args_digest,
    run_signature_ok,
    sign_decision,
    sign_poll,
    sign_run,
    sign_run_confirm,
)

KEY = bytes(range(32))
NONCE = "n" * 22
ARGS = {
    "command": "python -",
    "input": 'print("完成")\n',
    "folder": "ComfyUI",
    "path": "相片/家 2026",
    "subfolder": "",
    "lease": "L" * 22,
    "account": "a" * 64,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}
DIGEST = "26c8a67aa990cd3e9d33f8485566b8c9266bba3fc1e4582b2dce2dac29a3b29b"
SIGNATURE = "81e71841abb423a35a224b82e67f81957ca91f1e73d40de56c38ea201e9a752d"


def _decision(**overrides: str) -> Decision:
    values = {
        "nonce": NONCE,
        "digest": DIGEST,
        "shown": "",
        "decided_by": "auto_review",
        "signature": SIGNATURE,
        **overrides,
    }
    return Decision(**values)


def _by_hand(key: bytes, fields: dict[str, object]) -> str:
    message = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac.new(key, message.encode("ascii"), hashlib.sha256).hexdigest()


def test_the_digest_and_the_stamp_match_the_shared_vectors() -> None:
    text = json.dumps(ARGS, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    assert args_digest(ARGS) == hashlib.sha256(text.encode("ascii")).hexdigest() == DIGEST
    assert args_digest(dict(reversed(ARGS.items()))) == DIGEST
    stamp = sign_run(KEY, job_id="job-1", nonce=NONCE, digest=DIGEST, decided_by="auto_review")
    fields = {"act": "run", "by": "auto_review", "digest": DIGEST, "job": "job-1", "nonce": NONCE}
    assert stamp == _by_hand(KEY, {**fields, "v": 2}) == SIGNATURE


def test_a_good_stamp_is_accepted() -> None:
    assert run_signature_ok(KEY, "job-1", ARGS, _decision())


@pytest.mark.parametrize("field", sorted(ARGS))
def test_every_part_of_the_job_is_under_the_stamp(field: str) -> None:
    changed = {**ARGS, field: ARGS[field] + "x"}
    assert not run_signature_ok(KEY, "job-1", changed, _decision())
    # 連雜湊一起改，章就不對
    assert not run_signature_ok(KEY, "job-1", changed, _decision(digest=args_digest(changed)))


@pytest.mark.parametrize(
    ("job_id", "key", "decision"),
    [
        ("job-2", KEY, _decision()),  # 別件工作的章
        ("job-1", bytes(32), _decision()),  # 別把鑰匙蓋的
        ("job-1", None, _decision()),  # 舊配對沒有鑰匙
        ("job-1", KEY, _decision(nonce="m" * 22)),
        ("job-1", KEY, _decision(nonce="n" * 21)),
        ("job-1", KEY, _decision(decided_by="yolo")),  # 章蓋的是審查員
        ("job-1", KEY, _decision(signature="0" * 64)),
        ("job-1", KEY, _decision(signature="")),
    ],
)
def test_anything_wrong_means_no_stamp(job_id: str, key: bytes | None, decision: Decision) -> None:
    assert not run_signature_ok(key, job_id, ARGS, decision)


@pytest.mark.parametrize("decided_by", ["user_card", "helper_window", "owner_request", "", "YOLO"])
def test_only_the_three_ways_to_decide_count(decided_by: str) -> None:
    """章是對的也不行：網頁上按的卡片不能叫小幫手跑程式。"""
    stamp = sign_run(KEY, job_id="job-1", nonce=NONCE, digest=DIGEST, decided_by=decided_by)
    decision = _decision(decided_by=decided_by, signature=stamp)
    assert not run_signature_ok(KEY, "job-1", ARGS, decision)


def test_the_ways_to_decide_are_their_own_list() -> None:
    assert DECIDED_BY_RUN == ("auto_review", "yolo", "helper_prompt")
    assert DECIDED_BY_MODES == ("user_card", "auto_review", "yolo")


@pytest.mark.parametrize("shown", ["", DIGEST])
def test_a_stamp_for_moving_files_does_not_run_anything(shown: str) -> None:
    """欄位一樣、用途不同的章不能互用。"""
    stamp = sign_decision(
        KEY, job_id="job-1", nonce=NONCE, digest=DIGEST, shown=shown, decided_by="auto_review"
    )
    assert not run_signature_ok(KEY, "job-1", ARGS, _decision(shown=shown, signature=stamp))


# --- 啟動前向 Touka 確認：回覆原文的章 ---

HELPER_NONCE = "H" * 22
CONFIRM_BODY = (
    b'{"act":"run_confirm","helper_nonce":"HHHHHHHHHHHHHHHHHHHHHH","job":"job-1",'
    b'"nonce":"nnnnnnnnnnnnnnnnnnnnnn","start":true}'
)
CONFIRM_SIGNATURE = "482704a5cdaa900821bf60fe1ab96fa9441d4646911a9733a7c991898522bbc8"


def test_the_confirm_stamp_matches_the_shared_vector() -> None:
    channel = hmac.new(KEY, b"touka-local/v5/channel", hashlib.sha256).digest()
    body = hashlib.sha256(CONFIRM_BODY).hexdigest()
    by_hand = _by_hand(channel, {"act": "run_confirm", "body": body, "hn": HELPER_NONCE, "v": 2})
    stamp = sign_run_confirm(KEY, nonce=HELPER_NONCE, body=CONFIRM_BODY)
    assert stamp == by_hand == CONFIRM_SIGNATURE
    assert run_confirm_signature_ok(KEY, HELPER_NONCE, CONFIRM_BODY, CONFIRM_SIGNATURE)


@pytest.mark.parametrize(
    ("key", "nonce", "body", "stamp"),
    [
        (KEY, HELPER_NONCE, CONFIRM_BODY + b" ", CONFIRM_SIGNATURE),
        (KEY, "G" * 22, CONFIRM_BODY, CONFIRM_SIGNATURE),  # 上一次問的回答
        (bytes(32), HELPER_NONCE, CONFIRM_BODY, CONFIRM_SIGNATURE),
        (KEY, HELPER_NONCE, CONFIRM_BODY, ""),
        (KEY, HELPER_NONCE, CONFIRM_BODY, CONFIRM_SIGNATURE.upper()),
        # poll 的章不能互用
        (
            KEY,
            HELPER_NONCE,
            CONFIRM_BODY,
            sign_poll(KEY, nonce=HELPER_NONCE, body=CONFIRM_BODY),
        ),
    ],
)
def test_anything_wrong_means_no_confirm(key: bytes, nonce: str, body: bytes, stamp: str) -> None:
    assert not run_confirm_signature_ok(key, nonce, body, stamp)
