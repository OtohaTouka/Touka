"""跑程式的章（ADR-0353 PR 4c-1）：固定測資先定好，Touka 端 PR 6 用同一組。"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from touka_local.protocol import DECIDED_BY_MODES, DECIDED_BY_RUN, Decision
from touka_local.signing import run_digest, run_signature_ok, sign_decision, sign_run

KEY = bytes(range(32))
NONCE = "n" * 22
ARGS = {
    "command": 'python main.py\nWrite-Output "完成"',
    "folder": "ComfyUI",
    "path": "相片/家 2026",
    "subfolder": "",
    "lease": "L" * 22,
    "account": "a" * 64,
    "soul": "soul",
    "conversation": "c-1",
    "reasons": "",
}
DIGEST = "e7eaf03ceb5f85830e14daf03a8cf6cb1ef8e5da71a3e6c79b45883cf0718f05"
SIGNATURE = "38501dd9381006f1460bb3e98a284235d435f81da8b2ea753dcd947dd1361dae"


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
    assert run_digest(ARGS) == hashlib.sha256(text.encode("ascii")).hexdigest() == DIGEST
    assert run_digest(dict(reversed(ARGS.items()))) == DIGEST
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
    assert not run_signature_ok(KEY, "job-1", changed, _decision(digest=run_digest(changed)))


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
