"""重新確認還原帶回來的驗證方式（ADR-0352 PR 1b），分兩步.

第一步要三樣：當下驗證的票（只有能用的方式發得出）、密碼、指定那個待確認的方式；存一次性憑證在
這處（通行密鑰另發一個只給那一把的 challenge）。第二步不再要票，只要那個方式本身的證明。
第二步核對過憑證就清掉（不論成敗），所以猜 TOTP 每猜一次都要重新拿票與密碼。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.step_up import PendingReconfirm, ReconfirmStart
from src.services import step_up_core as core
from src.services.auth_service import AuthService
from src.services.step_up_core import Outcome
from src.utils import step_up_policy as policy
from src.utils import webauthn_ceremony as ceremony
from src.utils.totp import match_counter
from src.utils.ui_origin import UI_ORIGIN_POLICY

if TYPE_CHECKING:
    from src.models.step_up import MethodType
    from src.models.user import User
    from src.services.step_up_core import FreshVerification, Result

logger = logging.getLogger(__name__)


def _waiting(user: User, method: MethodType, credential_id: str | None) -> bool:
    state = user.step_up
    if method == "totp":
        return state.totp is not None and state.totp.needs_reconfirm
    return any(k.credential_id == credential_id and k.needs_reconfirm for k in state.webauthn)


def _prove_totp(user: User, code: str | None, at: int) -> bool:
    totp = user.step_up.totp
    if code is None or totp is None or not totp.needs_reconfirm:
        return False
    secret = policy.open_secret(AuthSecretManager.get_secret(), user.id, totp.secret_sealed)
    counter = None if secret is None else match_counter(secret, code, at)
    if counter is None or (totp.last_counter is not None and counter <= totp.last_counter):
        return False
    totp.last_counter, totp.needs_reconfirm = counter, False
    return True


class StepUpReconfirmService:
    """重新確認的兩步；``auth_service`` 與允許的來源可注入（測試用）."""

    def __init__(
        self, auth_service: AuthService | None = None, origins: list[str] | None = None
    ) -> None:
        self.auth = auth_service or AuthService()
        self.origins = origins if origins is not None else policy.webauthn_origins(UI_ORIGIN_POLICY)

    def begin(
        self,
        user_id: str,
        sid: str,
        *,
        current_password: str,
        method: MethodType,
        credential_id: str | None,
        fresh: FreshVerification,
    ) -> ReconfirmStart:
        """第一步：票（方式版本要等於現在的）＋密碼＋指定的方式要待確認."""
        snapshot = self.auth.get_user_by_id(user_id)
        if snapshot is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        password_ok = fresh.consumed and self.auth.verify_password(
            current_password, snapshot.hashed_password
        )

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            if not core.fresh_holds(fresh, user):
                result.outcome = Outcome.REQUIRED
                return
            if not core.check_password(
                session, user, password_ok=password_ok,
                pw_snapshot=snapshot.hashed_password, result=result,
            ):
                return
            if not _waiting(user, method, credential_id):
                result.outcome = Outcome.UNAVAILABLE
                return
            token = policy.new_token()
            key_id = credential_id if method == "webauthn" else None
            challenge = ceremony.new_challenge() if key_id is not None else None
            session.pending_reconfirm = PendingReconfirm(
                method=method, credential_id=key_id, token_hash=policy.token_hash(token),
                issued_at=at, epoch=user.step_up.methods_epoch, challenge=challenge,
            )
            options = None
            if key_id is not None and challenge is not None:
                options = ceremony.authentication_options(challenge=challenge, allow_ids=[key_id])
            result.value = ReconfirmStart(
                reconfirm_token=token, expires_in=policy.RECONFIRM_TTL_SEC, options=options
            )
            result.outcome = Outcome.OK

        return core.value_or_error(core.write(self.auth, _mutate))

    def confirm(
        self,
        user_id: str,
        sid: str,
        *,
        reconfirm_token: str,
        code: str | None,
        credential: dict[str, Any] | None,
    ) -> None:
        """第二步：方式本身的證明；成功後那個方式改成能用的，照失效規則處理."""

        def _mutate(users: list[User], result: Result) -> None:
            at = core.current_time()
            found = core.find(users, user_id, sid)
            if found is None:
                return
            user, session = found
            pending = session.pending_reconfirm
            result.outcome = Outcome.FAILED
            if (
                pending is None
                or not policy.within_ttl(pending.issued_at, at, policy.RECONFIRM_TTL_SEC)
                or not policy.token_matches(reconfirm_token, pending.token_hash)
                or pending.epoch != user.step_up.methods_epoch
            ):
                return
            session.pending_reconfirm = None
            if pending.method == "totp":
                proved = _prove_totp(user, code, at)
            else:
                proved = self._prove_key(user, pending, credential, at)
            if proved:
                core.methods_changed(user, keep=session)
                result.outcome = Outcome.OK

        result = core.write(self.auth, _mutate)
        logger.warning(
            "AUDIT: user %s reconfirmation %s", user_id,
            "succeeded" if result.outcome is Outcome.OK else "failed",
        )
        core.raise_for(result)

    def _prove_key(
        self, user: User, pending: PendingReconfirm, credential: dict[str, Any] | None, at: int
    ) -> bool:
        """伺服器端核對回應的 ``rawId`` 就是綁定的那把，用它的公鑰與計數核對."""
        key = next(
            (k for k in user.step_up.webauthn if k.credential_id == pending.credential_id), None
        )
        if (
            key is None
            or not key.needs_reconfirm
            or pending.challenge is None
            or ceremony.assertion_credential_id(credential) != key.credential_id
        ):
            return False
        count = ceremony.verify_assertion(
            credential, challenge=pending.challenge, origins=self.origins,
            public_key=key.public_key, sign_count=key.sign_count,
        )
        if count is None:
            return False
        key.sign_count, key.last_used_at, key.needs_reconfirm = count, at, False
        return True
