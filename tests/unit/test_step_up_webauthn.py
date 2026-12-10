"""本人驗證 PR 1b（ADR-0352）：通行密鑰、失效規則、恢復進行中、重新確認、狀態.

全在沙盒 users.json，時間用假時鐘；通行密鑰用測試用的軟體驗證器，走真的 py_webauthn 核對。
"""

from __future__ import annotations

import pytest
from src.core.exceptions import ToukaException
from src.core.security import AuthSecretManager
from src.services import step_up_service as step_module
from src.services.auth_service import AuthService
from src.services.step_up_core import is_step_up_enrolled
from src.services.step_up_reconfirm_service import StepUpReconfirmService
from src.services.step_up_service import StepUpService
from src.services.step_up_webauthn_service import StepUpWebAuthnService
from src.utils import step_up_policy as policy
from src.utils.totp import totp_code

from tests.helpers.soft_authenticator import ORIGIN, SoftAuthenticator, challenge_of
from tests.helpers.step_up_users import (
    NO_TICKET,
    PW,
    err,
    install_clock,
    isolated_users,
    login,
    session_of,
    ticket_for,
    user_of,
)

DIGEST = "a" * 64
EMAIL = "owner@test.com"


@pytest.fixture
def clock(monkeypatch):
    return install_clock(monkeypatch)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with isolated_users():
        monkeypatch.setattr(AuthSecretManager, "is_persistent", classmethod(lambda cls: True))
        step_module.clear_restore_running()
        yield
        step_module.clear_restore_running()


@pytest.fixture
def auth() -> AuthService:
    return AuthService()


@pytest.fixture
def svc(auth) -> StepUpService:
    return StepUpService(auth)


@pytest.fixture
def keys(auth) -> StepUpWebAuthnService:
    return StepUpWebAuthnService(auth, origins=[ORIGIN])


@pytest.fixture
def again(auth) -> StepUpReconfirmService:
    return StepUpReconfirmService(auth, origins=[ORIGIN])


def _mutate_user(auth: AuthService, user_id: str, change) -> None:
    def _apply(users):
        for user in users:
            if user.id == user_id:
                change(user)

    auth._atomic_users_write(_apply)


def _add_key(keys, auth, user_id, sid, *, password=None, name="laptop", key=None):
    """登記一把通行密鑰；沒登記的帳號用密碼，已登記的用票。回 (key, 確認結果)."""
    key = key or SoftAuthenticator()
    fresh = NO_TICKET if password else ticket_for(auth, user_id)
    start = keys.begin(user_id, sid, current_password=password, fresh=fresh)
    done = keys.confirm(
        user_id, sid, pending_token=start.pending_token,
        credential=key.register(challenge_of(start.options)), name=name,
    )
    return key, done


def _enable_key(auth, keys, email=EMAIL):
    auth.create_user(email, PW)
    user_id, sid = login(auth, email)
    key, done = _add_key(keys, auth, user_id, sid, password=PW)
    return user_id, sid, key, done.recovery_codes


def _enable_totp(auth, svc, clock, email=EMAIL):
    auth.create_user(email, PW)
    user_id, sid = login(auth, email)
    start = svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    return user_id, sid, start.secret_base32, done.recovery_codes


def _code(secret: str, clock, offset: int = 0) -> str:
    return totp_code(secret, clock.now // policy.TOTP_PERIOD_SEC + offset)


def _verify_key(keys, user_id, sid, key, digest=None, **kwargs):
    options = keys.options(user_id, sid).options
    return keys.verify(
        user_id, sid, credential=key.assertion(challenge_of(options), **kwargs), digest=digest
    )


# ── 登記 ─────────────────────────────────────────────────────────────


def test_enable_needs_the_password_and_gives_recovery_codes(auth, keys, svc, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = login(auth, "a@test.com")
    with pytest.raises(ToukaException) as exc:
        keys.begin(user_id, sid, current_password="wrong-password", fresh=NO_TICKET)
    assert err(exc) == "AUTH_REAUTH_FAILED"
    key, done = _add_key(keys, auth, user_id, sid, password=PW)
    assert len(done.recovery_codes) == policy.RECOVERY_CODE_COUNT
    user = user_of(auth, user_id)
    assert is_step_up_enrolled(user)
    assert [k.credential_id for k in user.step_up.webauthn] == [key.id]
    assert user.step_up.webauthn[0].name == "laptop"
    assert user.step_up.enabled_at == clock.now
    assert user.step_up.methods_epoch == 1
    assert session_of(auth, user_id, sid).verified_at == clock.now
    assert svc.status(user_id, sid).usable


def test_begin_options_exclude_existing_keys_and_require_verification(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    start = keys.begin(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    assert [c["id"] for c in start.options["excludeCredentials"]] == [key.id]
    assert start.options["authenticatorSelection"]["userVerification"] == "required"
    assert start.expires_in == policy.WEBAUTHN_CHALLENGE_TTL_SEC
    assert user_of(auth, user_id).step_up.pending_webauthn.purpose == "add"


def test_add_needs_a_ticket_of_the_current_epoch_and_gives_no_codes(auth, keys, clock):
    user_id, sid, _, codes = _enable_key(auth, keys)
    with pytest.raises(ToukaException) as exc:
        keys.begin(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert err(exc) == "AUTH_STEP_UP_REQUIRED"
    stale = ticket_for(auth, user_id)
    _add_key(keys, auth, user_id, sid, name="phone")
    with pytest.raises(ToukaException) as exc:
        keys.begin(user_id, sid, current_password=None, fresh=stale)
    assert err(exc) == "AUTH_STEP_UP_REQUIRED"
    user = user_of(auth, user_id)
    assert len(user.step_up.webauthn) == 2
    assert len(user.step_up.recovery_code_hashes) == len(codes)


def test_at_most_ten_keys(auth, keys, clock):
    user_id, sid, _, _ = _enable_key(auth, keys)
    for _ in range(policy.WEBAUTHN_MAX_CREDENTIALS - 1):
        _add_key(keys, auth, user_id, sid)
    with pytest.raises(ToukaException) as exc:
        keys.begin(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_a_wrong_pending_token_counts_nothing_and_keeps_the_pending(auth, keys, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = login(auth, "a@test.com")
    start = keys.begin(user_id, sid, current_password=PW, fresh=NO_TICKET)
    key = SoftAuthenticator()
    credential = key.register(challenge_of(start.options))
    with pytest.raises(ToukaException) as exc:
        keys.confirm(user_id, sid, pending_token="wrong", credential=credential, name="x")
    assert err(exc) == "AUTH_STEP_UP_FAILED"
    assert session_of(auth, user_id, sid).step_up_failures == 0
    keys.confirm(user_id, sid, pending_token=start.pending_token, credential=credential, name="x")


def test_the_pending_is_used_once_even_when_the_ceremony_fails(auth, keys, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = login(auth, "a@test.com")
    start = keys.begin(user_id, sid, current_password=PW, fresh=NO_TICKET)
    key = SoftAuthenticator()
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=start.pending_token, credential={"junk": 1}, name="x"
        )
    assert user_of(auth, user_id).step_up.pending_webauthn is None
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=start.pending_token,
            credential=key.register(challenge_of(start.options)), name="x",
        )
    assert not is_step_up_enrolled(user_of(auth, user_id))


@pytest.mark.parametrize(
    ("make", "case"),
    [
        (lambda k, c: k.register(c, origin="http://localhost:9999"), "origin"),
        (lambda k, c: k.register(c, rp_id="evil.example"), "rp id"),
        (lambda k, c: k.register(c, uv=False), "no user verification"),
        (lambda k, c: k.register(c, cross_origin=True), "cross origin"),
        (lambda k, c: k.register("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"), "challenge"),
        (lambda k, c: SoftAuthenticator(credential_id=b"x" * 1024).register(c), "long id"),
        (lambda k, c: SoftAuthenticator(alg="rs256", rsa_bits=1024).register(c), "rsa 1024"),
    ],
)
def test_each_registration_mismatch_fails_without_counting(auth, keys, clock, make, case):
    auth.create_user("a@test.com", PW)
    user_id, sid = login(auth, "a@test.com")
    start = keys.begin(user_id, sid, current_password=PW, fresh=NO_TICKET)
    with pytest.raises(ToukaException) as exc:
        keys.confirm(
            user_id, sid, pending_token=start.pending_token,
            credential=make(SoftAuthenticator(), challenge_of(start.options)), name="x",
        )
    assert err(exc) == "AUTH_STEP_UP_FAILED", case
    user = user_of(auth, user_id)
    assert not is_step_up_enrolled(user)
    assert user.step_up.pending_webauthn is None
    assert session_of(auth, user_id, sid).step_up_failures == 0


def test_a_credential_id_registered_anywhere_cannot_be_registered_again(auth, keys, clock):
    _, _, shared, _ = _enable_key(auth, keys, "a@test.com")
    auth.create_user("b@test.com", PW)
    other_id, other_sid = login(auth, "b@test.com")
    start = keys.begin(other_id, other_sid, current_password=PW, fresh=NO_TICKET)
    with pytest.raises(ToukaException):
        keys.confirm(
            other_id, other_sid, pending_token=start.pending_token,
            credential=shared.register(challenge_of(start.options)), name="x",
        )
    assert not is_step_up_enrolled(user_of(auth, other_id))


def test_the_same_account_cannot_add_a_key_it_already_has(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    start = keys.begin(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=start.pending_token,
            credential=key.register(challenge_of(start.options)), name="again",
        )
    assert len(user_of(auth, user_id).step_up.webauthn) == 1


def test_enable_is_bound_to_its_session_and_expires(auth, keys, clock):
    auth.create_user("a@test.com", PW)
    user_id, sid = login(auth, "a@test.com")
    _, other_sid = login(auth, "a@test.com")
    start = keys.begin(user_id, sid, current_password=PW, fresh=NO_TICKET)
    credential = SoftAuthenticator().register(challenge_of(start.options))
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, other_sid, pending_token=start.pending_token, credential=credential, name="x"
        )
    clock.tick(policy.WEBAUTHN_CHALLENGE_TTL_SEC + 1)
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=start.pending_token, credential=credential, name="x"
        )
    assert not is_step_up_enrolled(user_of(auth, user_id))


def test_adding_a_key_resets_other_sessions(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    _, other_sid = login(auth, EMAIL)
    _verify_key(keys, user_id, other_sid, key)
    clock.tick(5)
    _add_key(keys, auth, user_id, sid, name="phone")
    assert session_of(auth, user_id, other_sid).verified_at is None
    assert session_of(auth, user_id, sid).verified_at == clock.now


def test_totp_can_be_added_to_a_key_only_account_with_a_ticket(auth, keys, svc, clock):
    user_id, sid, _, codes = _enable_key(auth, keys)
    with pytest.raises(ToukaException) as exc:
        svc.begin_totp(user_id, sid, current_password=PW, fresh=NO_TICKET)
    assert err(exc) == "AUTH_STEP_UP_REQUIRED"
    start = svc.begin_totp(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    assert user_of(auth, user_id).step_up.pending_totp.purpose == "add"
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert done.recovery_codes is None
    user = user_of(auth, user_id)
    assert user.step_up.totp is not None and len(user.step_up.webauthn) == 1
    assert len(user.step_up.recovery_code_hashes) == len(codes)


# ── 驗證 ─────────────────────────────────────────────────────────────


def test_verify_with_a_key_issues_a_ticket_and_updates_the_count(auth, keys, svc, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    _, other_sid = login(auth, EMAIL)
    clock.tick(10)
    result = _verify_key(keys, user_id, other_sid, key, digest=DIGEST)
    assert result.verified_at == clock.now and result.ticket
    stored = user_of(auth, user_id).step_up.webauthn[0]
    assert stored.sign_count == 1 and stored.last_used_at == clock.now
    assert session_of(auth, user_id, other_sid).webauthn_challenge is None
    epoch = user_of(auth, user_id).step_up.methods_epoch
    consumed = svc.consume_fresh_ticket(user_id, other_sid, ticket=result.ticket, digest=DIGEST)
    assert consumed == epoch


def test_a_challenge_is_used_once_and_expires(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    options = keys.options(user_id, sid).options
    keys.verify(user_id, sid, credential=key.assertion(challenge_of(options)), digest=None)
    with pytest.raises(ToukaException):
        keys.verify(user_id, sid, credential=key.assertion(challenge_of(options)), digest=None)
    options = keys.options(user_id, sid).options
    clock.tick(policy.WEBAUTHN_CHALLENGE_TTL_SEC + 1)
    with pytest.raises(ToukaException):
        keys.verify(user_id, sid, credential=key.assertion(challenge_of(options)), digest=None)


def test_unknown_foreign_or_impostor_keys_are_refused(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys, "a@test.com")
    _, _, foreign, _ = _enable_key(auth, keys, "b@test.com")
    for make in (
        lambda c: SoftAuthenticator().assertion(c),
        lambda c: foreign.assertion(c),
        lambda c: key.assertion(c, signing_key=SoftAuthenticator().key),
    ):
        options = keys.options(user_id, sid).options
        with pytest.raises(ToukaException) as exc:
            keys.verify(user_id, sid, credential=make(challenge_of(options)), digest=None)
        assert err(exc) == "AUTH_STEP_UP_FAILED"
    assert user_of(auth, user_id).step_up.webauthn[0].sign_count == 0


def test_a_count_step_back_fails_but_two_zeros_pass(auth, keys, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    _verify_key(keys, user_id, sid, key, count=0)
    _verify_key(keys, user_id, sid, key, count=3)
    with pytest.raises(ToukaException):
        _verify_key(keys, user_id, sid, key, count=2)
    assert user_of(auth, user_id).step_up.webauthn[0].sign_count == 3


def test_key_failures_do_not_count_and_locks_do_not_apply(auth, keys, svc, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    with pytest.raises(ToukaException):
        _verify_key(keys, user_id, sid, key, uv=False)
    assert session_of(auth, user_id, sid).step_up_failures == 0
    assert user_of(auth, user_id).step_up.failures == 0

    def _lock(user):
        user.step_up.locked_at, user.step_up.lock_sec = clock.now, policy.ACCOUNT_LOCK_MAX_SEC

    _mutate_user(auth, user_id, _lock)
    assert _verify_key(keys, user_id, sid, key).verified_at == clock.now


def test_broken_inputs_fail_and_still_clear_the_challenge(auth, keys, clock):
    user_id, sid, _, _ = _enable_key(auth, keys)
    for junk in ({"junk": 1}, {"id": "!!", "rawId": "!!", "response": {}}):
        keys.options(user_id, sid)
        with pytest.raises(ToukaException) as exc:
            keys.verify(user_id, sid, credential=junk, digest=None)
        assert err(exc) == "AUTH_STEP_UP_FAILED"
        assert session_of(auth, user_id, sid).webauthn_challenge is None


def test_options_need_a_usable_key_and_no_restore(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    with pytest.raises(ToukaException) as exc:
        keys.options(user_id, sid)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    _add_key(keys, auth, user_id, sid)
    step_module.mark_restore_running()
    with pytest.raises(ToukaException) as exc:
        keys.options(user_id, sid)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_a_waiting_key_cannot_verify_even_when_another_key_is_usable(auth, keys, clock):
    # A 能用、B 待確認（還原帶回來、可能是被偷的舊手機）：拿 A 換到的 challenge 用 B 簽，要失敗
    user_id, sid, usable, waiting = _two_keys_one_waiting(auth, keys)
    counts = {k.credential_id: k.sign_count for k in user_of(auth, user_id).step_up.webauthn}
    with pytest.raises(ToukaException):
        _verify_key(keys, user_id, sid, waiting, digest="d" * 64)
    after = user_of(auth, user_id)
    assert {k.credential_id: k.sign_count for k in after.step_up.webauthn} == counts
    assert session_of(auth, user_id, sid).fresh_ticket is None
    assert usable.id in counts


def test_methods_waiting_for_reconfirm_cannot_verify(auth, keys, svc, clock):
    user_id, sid, secret, _ = _enable_totp(auth, svc, clock)
    key, _ = _add_key(keys, auth, user_id, sid)

    def _restored(user):
        user.step_up.totp.needs_reconfirm = True
        user.step_up.webauthn[0].needs_reconfirm = True

    _mutate_user(auth, user_id, _restored)
    clock.tick(30)
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, sid, code=_code(secret, clock), digest=None)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    assert session_of(auth, user_id, sid).step_up_failures == 0
    with pytest.raises(ToukaException) as exc:
        keys.options(user_id, sid)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    assert is_step_up_enrolled(user_of(auth, user_id))
    assert not svc.status(user_id, sid).usable


# ── 失效規則 ─────────────────────────────────────────────────────────


def test_removing_totp_voids_an_add_started_elsewhere(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    _add_key(keys, auth, user_id, sid)
    _, thief_sid = login(auth, EMAIL)
    start = keys.begin(user_id, thief_sid, current_password=None, fresh=ticket_for(auth, user_id))
    svc.remove_totp(user_id, sid, fresh=ticket_for(auth, user_id))
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, thief_sid, pending_token=start.pending_token,
            credential=SoftAuthenticator().register(challenge_of(start.options)), name="x",
        )
    user = user_of(auth, user_id)
    assert user.step_up.totp is None and len(user.step_up.webauthn) == 1
    assert session_of(auth, user_id, sid).verified_at is not None


def test_removing_a_key_voids_tickets_challenges_and_reconfirms_elsewhere(auth, keys, svc, clock):
    user_id, sid, key, _ = _enable_key(auth, keys)
    spare, _ = _add_key(keys, auth, user_id, sid, name="spare")
    _, other_sid = login(auth, EMAIL)
    ticket = _verify_key(keys, user_id, other_sid, key, digest=DIGEST).ticket
    keys.options(user_id, other_sid)
    keys.remove_key(user_id, sid, spare.id, fresh=ticket_for(auth, user_id))
    other = session_of(auth, user_id, other_sid)
    assert other.verified_at is None and other.fresh_ticket is None
    assert other.webauthn_challenge is None
    assert svc.consume_fresh_ticket(user_id, other_sid, ticket=ticket, digest=DIGEST) is None
    assert session_of(auth, user_id, sid).verified_at is not None
    assert [k.credential_id for k in user_of(auth, user_id).step_up.webauthn] == [key.id]


def test_a_pending_from_another_epoch_cannot_be_confirmed(auth, keys, svc, clock):
    # 方式組合改變時本來就會清掉登記；這裡直接改版本，釘住確認時的版本核對（第二道）
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    key_start = keys.begin(user_id, sid, current_password=None, fresh=ticket_for(auth, user_id))
    _mutate_user(auth, user_id, lambda u: setattr(u.step_up, "methods_epoch", 99))
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=key_start.pending_token,
            credential=SoftAuthenticator().register(challenge_of(key_start.options)), name="x",
        )
    totp_start = svc.begin_totp(
        user_id, sid, current_password=None, fresh=ticket_for(auth, user_id)
    )
    _mutate_user(auth, user_id, lambda u: setattr(u.step_up, "methods_epoch", 100))
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, sid, pending_token=totp_start.pending_token,
            code=_code(totp_start.secret_base32, clock, 1),
        )
    user = user_of(auth, user_id)
    assert user.step_up.webauthn == [] and user.step_up.pending_totp is None


def test_a_ticket_from_before_a_change_cannot_remove_or_turn_off(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_key(auth, keys)
    spare, _ = _add_key(keys, auth, user_id, sid, name="spare")
    stale = ticket_for(auth, user_id)
    _add_key(keys, auth, user_id, sid, name="third")
    for call in (
        lambda: keys.remove_key(user_id, sid, spare.id, fresh=stale),
        lambda: svc.disable(user_id, sid, fresh=stale),
        lambda: svc.regenerate_recovery_codes(user_id, sid, fresh=stale),
    ):
        with pytest.raises(ToukaException) as exc:
            call()
        assert err(exc) == "AUTH_STEP_UP_REQUIRED"


def test_removing_the_last_usable_method_turns_it_off(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    _add_key(keys, auth, user_id, sid)
    _mutate_user(auth, user_id, lambda u: setattr(u.step_up.webauthn[0], "needs_reconfirm", True))
    svc.remove_totp(user_id, sid, fresh=ticket_for(auth, user_id))
    user = user_of(auth, user_id)
    assert not is_step_up_enrolled(user)
    assert user.step_up.recovery_code_hashes == []
    assert user.step_up.disabled_at == clock.now and user.step_up.enabled_at is None
    assert all(s.verified_at is None for s in user.refresh_sessions)


def test_removing_an_unknown_key_is_unavailable(auth, keys, clock):
    user_id, sid, _, _ = _enable_key(auth, keys)
    with pytest.raises(ToukaException) as exc:
        keys.remove_key(user_id, sid, "AAAA", fresh=ticket_for(auth, user_id))
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_turning_off_clears_both_kinds(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    _add_key(keys, auth, user_id, sid)
    svc.disable(user_id, sid, fresh=ticket_for(auth, user_id))
    user = user_of(auth, user_id)
    assert user.step_up.totp is None and user.step_up.webauthn == []
    assert user.step_up.pending_webauthn is None
    assert all(s.verified_at is None and s.fresh_ticket is None for s in user.refresh_sessions)


# ── 恢復與恢復進行中 ─────────────────────────────────────────────────


def test_old_methods_cannot_be_used_while_recovering(auth, keys, svc, clock):
    user_id, sid, secret, codes = _enable_totp(auth, svc, clock)
    _add_key(keys, auth, user_id, sid)
    _, phone_sid = login(auth, EMAIL)
    start = svc.recover(user_id, sid, current_password=PW, code=codes[0])
    clock.tick(30)
    with pytest.raises(ToukaException) as exc:
        svc.verify(user_id, phone_sid, code=_code(secret, clock), digest=None)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    assert session_of(auth, user_id, phone_sid).step_up_failures == 0
    with pytest.raises(ToukaException) as exc:
        keys.options(user_id, phone_sid)
    assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    for begin in (
        lambda: keys.begin(user_id, phone_sid, current_password=PW, fresh=NO_TICKET),
        lambda: svc.begin_totp(user_id, phone_sid, current_password=PW, fresh=NO_TICKET),
    ):
        with pytest.raises(ToukaException) as exc:
            begin()
        assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"
    assert svc.status(user_id, sid).recovery_in_progress_until == (
        clock.now - 30 + policy.RECOVERY_PENDING_TTL_SEC
    )
    done = svc.confirm_totp(
        user_id, sid, pending_token=start.pending_token, code=_code(start.secret_base32, clock)
    )
    assert len(done.recovery_codes) == policy.RECOVERY_CODE_COUNT
    user = user_of(auth, user_id)
    assert user.step_up.webauthn == [] and user.step_up.totp is not None


def test_an_abandoned_recovery_expires_and_old_methods_work_again(auth, svc, clock):
    user_id, sid, secret, codes = _enable_totp(auth, svc, clock)
    svc.recover(user_id, sid, current_password=PW, code=codes[0])
    clock.tick(policy.RECOVERY_PENDING_TTL_SEC + 1)
    assert svc.verify(user_id, sid, code=_code(secret, clock), digest=None).verified_at


def test_another_recovery_replaces_the_first(auth, keys, svc, clock):
    user_id, sid, _, codes = _enable_totp(auth, svc, clock)
    first = svc.recover(user_id, sid, current_password=PW, code=codes[0])
    second = keys.recover(user_id, sid, current_password=PW, code=codes[1])
    with pytest.raises(ToukaException):
        svc.confirm_totp(
            user_id, sid, pending_token=first.pending_token,
            code=_code(first.secret_base32, clock),
        )
    key = SoftAuthenticator()
    keys.confirm(
        user_id, sid, pending_token=second.pending_token,
        credential=key.register(challenge_of(second.options)), name="new",
    )
    user = user_of(auth, user_id)
    assert user.step_up.totp is None
    assert [k.credential_id for k in user.step_up.webauthn] == [key.id]


def test_recovery_confirm_is_not_bound_to_the_session(auth, keys, svc, clock):
    user_id, sid, _, codes = _enable_totp(auth, svc, clock)
    start = keys.recover(user_id, sid, current_password=PW, code=codes[0])
    assert start.options["excludeCredentials"] == []
    assert start.expires_in == policy.RECOVERY_PENDING_TTL_SEC

    def _drop_session(user):
        user.refresh_sessions = [s for s in user.refresh_sessions if s.sid != sid]

    _mutate_user(auth, user_id, _drop_session)
    _, new_sid = login(auth, EMAIL)
    credential = SoftAuthenticator().register(challenge_of(start.options))
    with pytest.raises(ToukaException):
        keys.confirm(user_id, new_sid, pending_token="wrong", credential=credential, name="x")
    done = keys.confirm(
        user_id, new_sid, pending_token=start.pending_token, credential=credential, name="x"
    )
    assert len(done.recovery_codes) == policy.RECOVERY_CODE_COUNT
    assert session_of(auth, user_id, new_sid).verified_at == clock.now


def test_totp_recovery_confirm_is_not_bound_to_the_session(auth, svc, clock):
    user_id, sid, _, codes = _enable_totp(auth, svc, clock)
    start = svc.recover(user_id, sid, current_password=PW, code=codes[0])
    _, new_sid = login(auth, EMAIL)
    done = svc.confirm_totp(
        user_id, new_sid, pending_token=start.pending_token,
        code=_code(start.secret_base32, clock),
    )
    assert done.recovery_codes


def test_a_failed_key_recovery_can_retry_without_another_code(auth, keys, svc, clock):
    user_id, sid, _, codes = _enable_totp(auth, svc, clock)
    start = keys.recover(user_id, sid, current_password=PW, code=codes[0])
    key = SoftAuthenticator()
    with pytest.raises(ToukaException):
        keys.confirm(
            user_id, sid, pending_token=start.pending_token,
            credential=key.register(challenge_of(start.options), uv=False), name="x",
        )
    pending = user_of(auth, user_id).step_up.pending_webauthn
    assert pending is not None and pending.challenge is None
    with pytest.raises(ToukaException):
        keys.retry_recovery(user_id, sid, pending_token="wrong")
    clock.tick(30)
    again = keys.retry_recovery(user_id, sid, pending_token=start.pending_token)
    assert again.options["challenge"] != start.options["challenge"]
    assert again.expires_in == policy.RECOVERY_PENDING_TTL_SEC - 30
    assert len(user_of(auth, user_id).step_up.recovery_code_hashes) == len(codes) - 1
    keys.confirm(
        user_id, sid, pending_token=start.pending_token,
        credential=key.register(challenge_of(again.options)), name="x",
    )
    assert user_of(auth, user_id).step_up.totp is None


def test_recovery_may_reregister_the_same_authenticator(auth, keys, svc, clock):
    user_id, sid, key, codes = _enable_key(auth, keys)
    start = keys.recover(user_id, sid, current_password=PW, code=codes[0])
    keys.confirm(
        user_id, sid, pending_token=start.pending_token,
        credential=key.register(challenge_of(start.options)), name="same",
    )
    stored = user_of(auth, user_id).step_up.webauthn
    assert [k.name for k in stored] == ["same"]


# ── 重新確認還原帶回來的方式 ─────────────────────────────────────────


def _two_keys_one_waiting(auth, keys):
    user_id, sid, usable, _ = _enable_key(auth, keys)
    waiting, _ = _add_key(keys, auth, user_id, sid, name="waiting")

    def _restored(user):
        for k in user.step_up.webauthn:
            if k.credential_id == waiting.id:
                k.needs_reconfirm = True

    _mutate_user(auth, user_id, _restored)
    return user_id, sid, usable, waiting


def test_reconfirm_two_keys_one_waiting(auth, keys, again, clock):
    user_id, sid, usable, waiting = _two_keys_one_waiting(auth, keys)
    _, other_sid = login(auth, EMAIL)
    _verify_key(keys, user_id, other_sid, usable)
    _verify_key(keys, user_id, sid, usable)
    start = again.begin(
        user_id, sid, current_password=PW, method="webauthn", credential_id=waiting.id,
        fresh=ticket_for(auth, user_id),
    )
    assert [c["id"] for c in start.options["allowCredentials"]] == [waiting.id]
    again.confirm(
        user_id, sid, reconfirm_token=start.reconfirm_token, code=None,
        credential=waiting.assertion(challenge_of(start.options)),
    )
    stored = {k.credential_id: k for k in user_of(auth, user_id).step_up.webauthn}
    assert not stored[waiting.id].needs_reconfirm
    assert stored[waiting.id].sign_count == waiting.sign_count
    assert session_of(auth, user_id, other_sid).verified_at is None
    assert session_of(auth, user_id, sid).verified_at is not None
    assert session_of(auth, user_id, sid).pending_reconfirm is None


def test_reconfirm_begin_needs_ticket_password_and_a_waiting_method(auth, keys, again, clock):
    user_id, sid, usable, waiting = _two_keys_one_waiting(auth, keys)
    with pytest.raises(ToukaException) as exc:
        again.begin(
            user_id, sid, current_password=PW, method="webauthn", credential_id=waiting.id,
            fresh=NO_TICKET,
        )
    assert err(exc) == "AUTH_STEP_UP_REQUIRED"
    with pytest.raises(ToukaException) as exc:
        again.begin(
            user_id, sid, current_password="wrong-password", method="webauthn",
            credential_id=waiting.id, fresh=ticket_for(auth, user_id),
        )
    assert err(exc) == "AUTH_REAUTH_FAILED"
    assert session_of(auth, user_id, sid).step_up_failures == 1
    for method, cred in (("webauthn", usable.id), ("totp", None)):
        with pytest.raises(ToukaException) as exc:
            again.begin(
                user_id, sid, current_password=PW, method=method, credential_id=cred,
                fresh=ticket_for(auth, user_id),
            )
        assert err(exc) == "AUTH_STEP_UP_UNAVAILABLE"


def test_reconfirm_binds_the_key_and_is_single_use(auth, keys, again, clock):
    user_id, sid, usable, waiting = _two_keys_one_waiting(auth, keys)

    def _begin():
        return again.begin(
            user_id, sid, current_password=PW, method="webauthn", credential_id=waiting.id,
            fresh=ticket_for(auth, user_id),
        )

    for make in (
        lambda c: usable.assertion(c),
        lambda c: waiting.assertion(c, signing_key=usable.key),
        # 綁定那把簽的、但回應寫另一把的 id：伺服器要自己核對 rawId，不能只靠簽章
        lambda c: {**waiting.assertion(c), "id": usable.id, "rawId": usable.id},
    ):
        start = _begin()
        with pytest.raises(ToukaException):
            again.confirm(
                user_id, sid, reconfirm_token=start.reconfirm_token, code=None,
                credential=make(challenge_of(start.options)),
            )
        assert session_of(auth, user_id, sid).pending_reconfirm is None
    start = _begin()
    good = waiting.assertion(challenge_of(start.options))
    with pytest.raises(ToukaException):
        again.confirm(user_id, sid, reconfirm_token="wrong", code=None, credential=good)
    again.confirm(user_id, sid, reconfirm_token=start.reconfirm_token, code=None, credential=good)
    with pytest.raises(ToukaException):
        again.confirm(
            user_id, sid, reconfirm_token=start.reconfirm_token, code=None, credential=good
        )


def test_reconfirm_expires_and_dies_with_a_method_change(auth, keys, again, clock):
    user_id, sid, _, waiting = _two_keys_one_waiting(auth, keys)
    start = again.begin(
        user_id, sid, current_password=PW, method="webauthn", credential_id=waiting.id,
        fresh=ticket_for(auth, user_id),
    )
    clock.tick(policy.RECONFIRM_TTL_SEC + 1)
    with pytest.raises(ToukaException):
        again.confirm(
            user_id, sid, reconfirm_token=start.reconfirm_token, code=None,
            credential=waiting.assertion(challenge_of(start.options)),
        )
    start = again.begin(
        user_id, sid, current_password=PW, method="webauthn", credential_id=waiting.id,
        fresh=ticket_for(auth, user_id),
    )
    _mutate_user(auth, user_id, lambda u: setattr(u.step_up, "methods_epoch", 99))
    with pytest.raises(ToukaException):
        again.confirm(
            user_id, sid, reconfirm_token=start.reconfirm_token, code=None,
            credential=waiting.assertion(challenge_of(start.options)),
        )
    assert user_of(auth, user_id).step_up.webauthn[1].needs_reconfirm


def test_reconfirm_totp_needs_a_newer_code(auth, keys, svc, again, clock):
    user_id, sid, secret, _ = _enable_totp(auth, svc, clock)
    _add_key(keys, auth, user_id, sid)
    _mutate_user(auth, user_id, lambda u: setattr(u.step_up.totp, "needs_reconfirm", True))
    used = _code(secret, clock)

    def _begin():
        return again.begin(
            user_id, sid, current_password=PW, method="totp", credential_id=None,
            fresh=ticket_for(auth, user_id),
        )

    start = _begin()
    assert start.options is None
    with pytest.raises(ToukaException):
        again.confirm(
            user_id, sid, reconfirm_token=start.reconfirm_token, code=used, credential=None
        )
    clock.tick(30)
    start = _begin()
    again.confirm(
        user_id, sid, reconfirm_token=start.reconfirm_token, code=_code(secret, clock),
        credential=None,
    )
    assert not user_of(auth, user_id).step_up.totp.needs_reconfirm
    clock.tick(30)
    assert svc.verify(user_id, sid, code=_code(secret, clock), digest=None).verified_at


# ── 狀態 ─────────────────────────────────────────────────────────────


def test_status_lists_methods_without_secrets(auth, keys, svc, clock):
    user_id, sid, _, _ = _enable_totp(auth, svc, clock)
    key, _ = _add_key(keys, auth, user_id, sid, name="laptop")
    status = svc.status(user_id, sid)
    assert status.enrolled and status.totp and status.usable
    assert [(m.type, m.id, m.name) for m in status.methods] == [
        ("totp", None, None), ("webauthn", key.id, "laptop"),
    ]
    assert status.recovery_in_progress_until is None
    assert status.recovery_codes_issued_at == clock.now
    assert status.webauthn_origins
    dumped = status.model_dump_json()
    assert "public_key" not in dumped and "sign_count" not in dumped
