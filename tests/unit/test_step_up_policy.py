"""本人驗證的純規則（ADR-0352）：期限、暫停、摘要、恢復碼、秘密封存。"""

import hashlib
import json
import re

from src.utils import step_up_policy as policy

# ── 期限（存發出時間；未來的發出時間一律無效） ─────────────────────────


def test_within_ttl_counts_from_issue_time():
    assert policy.within_ttl(1000, 1000, 120)
    assert policy.within_ttl(1000, 1120, 120)
    assert not policy.within_ttl(1000, 1121, 120)


def test_within_ttl_rejects_a_future_issue_time():
    assert not policy.within_ttl(1001, 1000, 120)


def test_within_ttl_rejects_missing_issue_time():
    assert not policy.within_ttl(None, 1000, 120)


# ── 暫停 ─────────────────────────────────────────────────────────────


def test_lock_seconds_start_at_threshold_and_double_up_to_the_cap():
    lock = policy.next_lock_sec
    assert lock(4, threshold=5, base=30, maximum=900) == 0
    assert lock(5, threshold=5, base=30, maximum=900) == 30
    assert lock(6, threshold=5, base=30, maximum=900) == 60
    assert lock(9, threshold=5, base=30, maximum=900) == 480
    assert lock(10, threshold=5, base=30, maximum=900) == 900
    assert lock(500, threshold=5, base=30, maximum=900) == 900


def test_lock_is_active_only_inside_its_span():
    assert not policy.lock_active(None, 30, 1000)
    assert not policy.lock_active(1000, 0, 1000)
    assert policy.lock_active(1000, 30, 1000)
    assert policy.lock_active(1000, 30, 1029)
    assert not policy.lock_active(1000, 30, 1030)


def test_a_clock_jump_back_stretches_a_lock_to_at_most_twice_its_length():
    # 1000 開始暫停 30 秒；時鐘退回 30 秒時，970～1029 都還在暫停，共 60 秒＝兩倍
    assert policy.lock_active(1000, 30, 970)
    assert not policy.lock_active(1000, 30, 969)


def test_lock_remaining_never_exceeds_the_lock_length():
    assert policy.lock_remaining(1000, 30, 1010) == 20
    assert policy.lock_remaining(1000, 30, 980) == 30
    assert policy.lock_remaining(1000, 30, 1030) == 0
    assert policy.lock_remaining(1000, 30, 1100) == 0  # 過了很久也不會變成負數


def test_failure_window_restarts_when_expired_missing_or_in_the_future():
    assert policy.window_expired(None, 1000, 86400)
    # 同一秒內的失敗要算在同一個窗裡，不然一秒試很多次都不會暫停
    assert not policy.window_expired(1000, 1000, 86400)
    assert not policy.window_expired(1000, 1000 + 86400, 86400)
    assert policy.window_expired(1000, 1000 + 86401, 86400)
    assert policy.window_expired(1001, 1000, 86400)


# ── 請求摘要 ─────────────────────────────────────────────────────────


def _digest(**overrides):
    fields = {
        "user_id": "u1", "sid": "s1", "method": "POST", "path": "/a", "query": "x=1",
        "agent_id": "", "body": b"{}",
    }
    fields.update(overrides)
    return policy.request_digest(**fields)


def test_digest_is_stable_hex():
    assert _digest() == _digest()
    assert re.fullmatch(r"[0-9a-f]{64}", _digest())


def test_digest_changes_with_every_field():
    base = _digest()
    assert _digest(user_id="u2") != base
    assert _digest(sid="s2") != base
    assert _digest(method="PUT") != base
    assert _digest(path="/b") != base
    assert _digest(query="x=2") != base
    assert _digest(agent_id="SoulA") != base
    assert _digest(body=b"{ }") != base


def test_digest_method_case_and_agent_id_padding_do_not_matter():
    assert _digest(method="post") == _digest(method="POST")
    assert _digest(agent_id="  SoulA ") == _digest(agent_id="SoulA")
    assert _digest(agent_id=None) == _digest(agent_id="")


def test_digest_fields_cannot_bleed_into_each_other():
    assert _digest(path="/a", query="b") != _digest(path="/a?b", query="")
    assert _digest(path="/a", agent_id="b") != _digest(path="/ab", agent_id="")


def test_digest_is_keyed_so_a_stored_one_cannot_be_recomputed(monkeypatch):
    # 存進 users.json 與備份的摘要沒有金鑰就不能拿來離線猜內容（帶密碼的請求；1b 審查）
    canonical = json.dumps(
        ["u1", "s1", "POST", "/a", "x=1", "", hashlib.sha256(b"{}").hexdigest()],
        ensure_ascii=False, separators=(",", ":"),
    )
    assert _digest() != hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    before = _digest()
    monkeypatch.setattr(policy, "_DIGEST_KEY", b"another process" * 2)
    assert _digest() != before


def test_form_content_types_are_detected_case_insensitively():
    assert policy.is_form_content_type("multipart/form-data; boundary=x")
    assert policy.is_form_content_type("Multipart/Form-Data")
    assert policy.is_form_content_type("application/x-www-form-urlencoded")
    assert not policy.is_form_content_type("application/json")
    assert not policy.is_form_content_type(None)


# ── 恢復碼 ───────────────────────────────────────────────────────────


def test_recovery_codes_are_unique_grouped_and_from_the_alphabet():
    codes = policy.generate_recovery_codes()
    assert len(codes) == policy.RECOVERY_CODE_COUNT
    assert len(set(codes)) == len(codes)
    for code in codes:
        assert re.fullmatch(r"[0-9A-Z]{5}(-[0-9A-Z]{5}){3}", code)
        assert policy.normalize_recovery_code(code) is not None


def test_recovery_code_normalization_forgives_case_dashes_spaces_and_lookalikes():
    code = policy.generate_recovery_codes()[0]
    plain = code.replace("-", "")
    assert policy.normalize_recovery_code(code.lower()) == plain
    assert policy.normalize_recovery_code(" ".join(code.split("-"))) == plain
    assert policy.normalize_recovery_code("O" + plain[1:]) == policy.normalize_recovery_code(
        "0" + plain[1:]
    )
    for looks_like_one in ("I", "L"):
        assert policy.normalize_recovery_code(
            looks_like_one + plain[1:]
        ) == policy.normalize_recovery_code("1" + plain[1:])


def test_recovery_code_normalization_rejects_wrong_length_or_letters():
    assert policy.normalize_recovery_code("") is None
    assert policy.normalize_recovery_code("ABC") is None
    assert policy.normalize_recovery_code("U" * policy.RECOVERY_CODE_LENGTH) is None
    assert policy.normalize_recovery_code("A" * (policy.RECOVERY_CODE_LENGTH + 1)) is None
    assert policy.normalize_recovery_code(None) is None


def test_recovery_code_hash_is_bound_to_the_user():
    plain = policy.normalize_recovery_code(policy.generate_recovery_codes()[0])
    assert policy.hash_recovery_code("u1", plain) == policy.hash_recovery_code("u1", plain)
    assert policy.hash_recovery_code("u1", plain) != policy.hash_recovery_code("u2", plain)


# ── 一次性憑證 ───────────────────────────────────────────────────────


def test_tokens_are_random_and_only_their_hash_matches():
    token = policy.new_token()
    assert token != policy.new_token()
    stored = policy.token_hash(token)
    assert stored != token
    assert policy.token_matches(token, stored)
    assert not policy.token_matches(token + "x", stored)
    assert not policy.token_matches(None, stored)
    assert not policy.token_matches(token, None)


# ── 秘密封存 ─────────────────────────────────────────────────────────


def test_sealed_secret_round_trips_and_is_versioned():
    sealed = policy.seal_secret("k" * 64, "u1", "SECRETVALUE")
    assert sealed.startswith("v1:")
    assert "SECRETVALUE" not in sealed
    assert policy.open_secret("k" * 64, "u1", sealed) == "SECRETVALUE"


def test_every_seal_uses_a_fresh_nonce():
    assert policy.seal_secret("k" * 64, "u1", "S") != policy.seal_secret("k" * 64, "u1", "S")


def test_sealed_secret_fails_closed_on_another_key_user_or_tampering():
    sealed = policy.seal_secret("k" * 64, "u1", "SECRETVALUE")
    assert policy.open_secret("j" * 64, "u1", sealed) is None
    assert policy.open_secret("k" * 64, "u2", sealed) is None
    tampered = sealed[:-2] + ("A" if sealed[-2] != "A" else "B") + sealed[-1]
    assert policy.open_secret("k" * 64, "u1", tampered) is None
    assert policy.open_secret("k" * 64, "u1", "v2:" + sealed[3:]) is None
    assert policy.open_secret("k" * 64, "u1", "garbage") is None
