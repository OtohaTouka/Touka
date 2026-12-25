"""本人驗證的通行密鑰（ADR-0352 PR 1b）：登記、驗證、用恢復碼重新登記、移除.

規則同 ``step_up_service``：寫入都經 users.json 的鎖，方式組合改變照 ``step_up_core`` 的失效規則。
套件只經 ``utils.webauthn_ceremony``（任何例外都轉成失敗）。通行密鑰的核對失敗不算兩層失敗、
不受暫停影響（簽章猜不到，暫停只防猜碼），改由路由依 sid 限速。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.step_up import (
    PendingWebAuthn,
    TotpConfirmResult,
    WebAuthnAssertionOptions,
    WebAuthnChallenge,
    WebAuthnCredential,
    WebAuthnRegistrationStart,
)
from src.services import step_up_core as core
from src.services.auth_service import AuthService
from src.services.step_up_core import Outcome, is_step_up_enrolled
from src.services.step_up_service import restore_running
from src.utils import step_up_policy as policy
from src.utils import webauthn_ceremony as ceremony
from src.utils.ui_origin import UI_ORIGIN_POLICY

if TYPE_CHECKING:
    from src.models.step_up import PendingPurpose, StepUpVerifyResult
    from src.models.user import User
    from src.services.step_up_core import FreshVerification, Result

logger = logging.getLogger(__name__)


def _pending_ttl(purpose: PendingPurpose) -> int:
    return (
        policy.RECOVERY_PENDING_TTL_SEC if purpose == "recovery"
        else policy.WEBAUTHN_CHALLENGE_TTL_SEC
    )


def _start(
    user: User, sid: str, purpose: PendingPurpose, at: int
) -> WebAuthnRegistrationStart | None:
    """存這次的登記（新的蓋掉舊的），回選項與一次性登記憑證；使用者 id 太長回 ``None``.

    ``recovery`` 的 ``excludeCredentials`` 給空的：舊的每一把確認時都會被移除，排除反而讓同一個
    驗證器不能重新登記。
    """
    state = user.step_up
    challenge = ceremony.new_challenge()
    exclude = [] if purpose == "recovery" else [key.credential_id for key in state.webauthn]
    options = ceremony.registration_options(
        user_id=user.id, user_name=str(user.email), challenge=challenge, exclude_ids=exclude
    )
    if options is None:
        return None
    token = policy.new_token()
    state.pending_webauthn = PendingWebAuthn(
        challenge=challenge,
        challenge_issued_at=at,
        sid=sid,
        purpose=purpose,
        issued_at=at,
        token_hash=policy.token_hash(token),
        epoch=state.methods_epoch,
    )
    return WebAuthnRegistrationStart(
        options=options, pending_token=token, expires_in=_pending_ttl(purpose)
    )


def _registered_elsewhere(users: list[User], credential_id: str, skip: User | None) -> bool:
    """這個憑證 id 已經登記在任何帳號（``skip`` 那個帳號不算）."""
    return any(
        key.credential_id == credential_id
        for other in users
        if other is not skip
        for key in other.step_up.webauthn
    )


class StepUpWebAuthnService:
    """通行密鑰的流程；``auth_service`` 與允許的來源可注入（測試用）."""

    def __init__(
        self, auth_service: AuthService | None = None, origins: list[str] | None = None
    ) -> None:
        self.auth = auth_service or AuthService()
        self.origins = origins if origins is not None else policy.webauthn_origins(UI_ORIGIN_POLICY)

    # ── 登記 ─────────────────────────────────────────────────────────

    def begin(
        self, user_id: str, sid: str, *, current_password: str | None, fresh: FreshVerification
    ) -> WebAuthnRegistrationStart:
        """沒登記的帳號要密碼（``enable``）；已登記的要票（``add``），滿 10 把拒絕."""
        snapshot = self.auth.get_user_by_id(user_id)
        if snapshot is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        if not is_step_up_enrolled(snapshot) and not (
            AuthSecretManager.is_persistent() and core.can_enable(snapshot)
        ):
            raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
        password_ok = bool(current_password) and self.auth.verify_password(
            current_password or "", snapshot.hashed_password
        )

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            result.outcome = Outcome.UNAVAILABLE
            if core.recovery_until(user, at) is not None:
                return
            if is_step_up_enrolled(user):
                if not core.fresh_holds(fresh, user):
                    result.outcome = Outcome.REQUIRED
                    return
                if len(user.step_up.webauthn) >= policy.WEBAUTHN_MAX_CREDENTIALS:
                    return
                purpose: PendingPurpose = "add"
            else:
                if not core.can_enable(user):
                    result.outcome = Outcome.UNAVAILABLE
                    return
                if not core.check_password(
                    session, user, password_ok=password_ok,
                    pw_snapshot=snapshot.hashed_password, result=result,
                ):
                    return
                purpose = "enable"
            result.value = _start(user, sid, purpose, at)
            if result.value is not None:
                result.outcome = Outcome.OK

        start = core.value_or_error(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s started passkey enrollment", user_id)
        return start

    def confirm(
        self, user_id: str, sid: str, *, pending_token: str, credential: dict[str, Any], name: str
    ) -> TotpConfirmResult:
        """核對登記回應並加進帳號；``enable``／``recovery`` 附新的恢復碼.

        登記憑證、期限或那一處不對：拒絕、不算失敗、不動登記。``enable``／``add`` 核對過憑證就清掉
        登記（不論成敗）；``recovery`` 不綁那一處，儀式失敗只清掉用過的 challenge，等 retry。
        """

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            state = user.step_up
            pending = state.pending_webauthn
            result.outcome = Outcome.FAILED
            if pending is None:
                return
            recovery = pending.purpose == "recovery"
            if (
                (not recovery and pending.sid != sid)
                or not policy.within_ttl(pending.issued_at, at, _pending_ttl(pending.purpose))
                or not policy.token_matches(pending_token, pending.token_hash)
            ):
                return
            challenge = pending.challenge
            if recovery:
                pending.challenge = None
            else:
                state.pending_webauthn = None
                if pending.epoch != state.methods_epoch:
                    return
            if not core.purpose_holds(user, pending.purpose, totp=False):
                state.pending_webauthn = None
                return
            if challenge is None or not policy.within_ttl(
                pending.challenge_issued_at, at, policy.WEBAUTHN_CHALLENGE_TTL_SEC
            ):
                return
            key = ceremony.verify_registration(
                credential, challenge=challenge, origins=self.origins
            )
            if key is None or _registered_elsewhere(
                users, key.credential_id, user if recovery else None
            ):
                return
            new = WebAuthnCredential(
                credential_id=key.credential_id, public_key=key.public_key,
                sign_count=key.sign_count, created_at=at, name=name, backed_up=key.backed_up,
            )
            if recovery:
                state.totp = None
                state.webauthn = [new]
            else:
                state.webauthn.append(new)
            codes = core.finish_enrollment(user, session, pending.purpose, at)
            result.value = TotpConfirmResult(enrolled=True, verified_at=at, recovery_codes=codes)
            result.outcome = Outcome.OK

        result = core.write(self.auth, _mutate)
        logger.warning(
            "AUDIT: user %s passkey enrollment %s", user_id,
            "confirmed" if result.outcome is Outcome.OK else "failed",
        )
        return core.value_or_error(result)

    # ── 驗證 ─────────────────────────────────────────────────────────

    def options(self, user_id: str, sid: str) -> WebAuthnAssertionOptions:
        """驗證用的選項：列這個帳號能用的每一把；challenge 存在這處（新的蓋掉舊的）."""

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            usable = core.usable_keys(user, at)
            if not usable or restore_running():
                result.outcome = Outcome.UNAVAILABLE
                return
            challenge = ceremony.new_challenge()
            session.webauthn_challenge = WebAuthnChallenge(challenge=challenge, issued_at=at)
            result.value = WebAuthnAssertionOptions(
                options=ceremony.authentication_options(
                    challenge=challenge, allow_ids=[key.credential_id for key in usable]
                ),
                expires_in=policy.WEBAUTHN_CHALLENGE_TTL_SEC,
            )
            result.outcome = Outcome.OK

        return core.value_or_error(core.write(self.auth, _mutate))

    def verify(
        self, user_id: str, sid: str, *, credential: dict[str, Any], digest: str | None
    ) -> StepUpVerifyResult:
        """核對驗證回應：只在這個帳號自己能用的那幾把裡找；challenge 不論成敗都清掉."""

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if restore_running() or core.recovery_until(user, at) is not None:
                result.outcome = Outcome.UNAVAILABLE
                return
            stored = session.webauthn_challenge
            session.webauthn_challenge = None
            result.outcome = Outcome.FAILED
            if stored is None or not policy.within_ttl(
                stored.issued_at, at, policy.WEBAUTHN_CHALLENGE_TTL_SEC
            ):
                return
            raw_id = ceremony.assertion_credential_id(credential)
            key = next((k for k in core.usable_keys(user, at) if k.credential_id == raw_id), None)
            if key is None:
                return
            count = ceremony.verify_assertion(
                credential, challenge=stored.challenge, origins=self.origins,
                public_key=key.public_key, sign_count=key.sign_count,
            )
            if count is None:
                return
            key.sign_count, key.last_used_at = count, at
            result.value = core.grant(session, at, digest, user.step_up.methods_epoch)
            result.outcome = Outcome.OK

        result = core.write(self.auth, _mutate)
        if result.outcome is Outcome.FAILED:
            logger.warning("AUDIT: user %s failed passkey verification", user_id)
        return core.value_or_error(result)

    # ── 恢復 ─────────────────────────────────────────────────────────

    def recover(
        self, user_id: str, sid: str, *, current_password: str, code: str
    ) -> WebAuthnRegistrationStart:
        """密碼＋恢復碼，開始用通行密鑰重新登記（見 ``step_up_core.recover``）."""
        if len(user_id.encode("utf-8")) > policy.WEBAUTHN_USER_ID_MAX_BYTES:
            raise ToukaException(ErrorCode.AUTH_STEP_UP_UNAVAILABLE)
        result = core.recover(
            self.auth, user_id, sid, current_password=current_password, code=code,
            restoring=restore_running(),
            start=lambda user, pending_sid, at: _start(user, pending_sid, "recovery", at),
        )
        logger.warning(
            "AUDIT: user %s passkey recovery attempt %s", user_id,
            "succeeded" if result.outcome is Outcome.OK else "failed",
        )
        return core.value_or_error(result)

    def retry_recovery(
        self, user_id: str, sid: str, *, pending_token: str
    ) -> WebAuthnRegistrationStart:
        """恢復登記失敗後重拿 challenge 與選項，不必再用掉一組恢復碼；期限照原本的登記."""

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, _ = found
            pending = user.step_up.pending_webauthn
            result.outcome = Outcome.FAILED
            if (
                pending is None
                or pending.purpose != "recovery"
                or not policy.within_ttl(pending.issued_at, at, policy.RECOVERY_PENDING_TTL_SEC)
                or not policy.token_matches(pending_token, pending.token_hash)
            ):
                return
            challenge = ceremony.new_challenge()
            options = ceremony.registration_options(
                user_id=user.id, user_name=str(user.email), challenge=challenge, exclude_ids=[]
            )
            if options is None:
                return
            pending.challenge, pending.challenge_issued_at = challenge, at
            result.value = WebAuthnRegistrationStart(
                options=options, pending_token=pending_token,
                expires_in=pending.issued_at + policy.RECOVERY_PENDING_TTL_SEC - at,
            )
            result.outcome = Outcome.OK

        return core.value_or_error(core.write(self.auth, _mutate))

    # ── 移除 ─────────────────────────────────────────────────────────

    def remove_key(
        self, user_id: str, sid: str, credential_id: str, *, fresh: FreshVerification
    ) -> None:
        """移除一把；之後沒有能用的方式就等於關閉。要票."""

        def _mutate(users: list[User], result: Result) -> None:
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            state = user.step_up
            remaining = [k for k in state.webauthn if k.credential_id != credential_id]
            if len(remaining) == len(state.webauthn):
                result.outcome = Outcome.UNAVAILABLE
                return
            if not core.fresh_holds(fresh, user):
                result.outcome = Outcome.REQUIRED
                return
            state.webauthn = remaining
            core.remove_or_turn_off(user, session, core.current_time())
            result.outcome = Outcome.OK

        core.raise_for(core.write(self.auth, _mutate))
        logger.warning("AUDIT: user %s removed a passkey", user_id)
