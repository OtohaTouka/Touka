"""一次送審用到的授權清單（第二批 PR-B2，ADR-0357）：問模型前讀一次，判決定案後才寫.

``auto_reviewer`` 只認這裡的 ``read`` 與 ``settle``，不碰資料庫。寫不進去只是沒記下，判決照舊；
讀不到就照原本的標準審。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.async_db import DATABASE_WAIT_SECONDS, session_service
from src.utils.grant_evidence import LATEST, build_evidence
from src.utils.presence import PARENT_SESSION_ID
from src.utils.review_codes import GRANT_CREATED, GRANT_REJECTED, GRANT_REVOKED
from src.utils.review_grants_db import NewGrant

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.utils.attended_verdict import AttendedVerdict
    from src.utils.grant_evidence import GrantEvidence
    from src.utils.owner_message import OwnMessage
    from src.utils.review_codes import GrantCode

logger = logging.getLogger(__name__)

# 握著那一格的鎖在讀，不能無限等；但要比資料庫自己等的久，不然等一樣久、讀到的卻丟掉
READ_TIMEOUT_S: Final = DATABASE_WAIT_SECONDS + 2


async def words_taken_back(ctx: Any, session_id: str | None) -> bool:
    """審查員會看到的那幾則話裡，有沒有授權是後來收回的；讀不到當成有（只會更嚴）.

    原本的標準只看最近幾則訊息，分不出哪一句收回了，所以看整段對話。子代理看派它的那段對話：它的
    原意是從那裡帶來的。
    """
    said_in = ctx.get(PARENT_SESSION_ID) or session_id
    if not said_in:
        return False
    try:
        async with asyncio.timeout(READ_TIMEOUT_S):
            return await session_service.any_review_grant_revoked(said_in)
    except Exception:
        logger.warning("Withdrawn review grants could not be read", exc_info=True)
        return True


@dataclass(frozen=True)
class GrantChange:
    """授權清單的一個變動；只有記下與撤銷的帶編號和內容（給畫面的提示）."""

    code: GrantCode
    project_id: str = ""
    grant_id: str = ""
    quote: str = ""
    scope: str = ""


@dataclass(frozen=True)
class GrantDesk:
    """這一輪的人、這一則與他引用的話（送審當下的快照）."""

    session_id: str
    requester_id: str
    latest: OwnMessage
    cited: tuple[OwnMessage, ...] = ()

    async def read(self) -> GrantEvidence | None:
        """拿到鎖之後、問模型之前讀一次；None＝這次照原本的標準審."""
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                state = await session_service.review_grant_state(
                    self.session_id, self.latest.node_id
                )
        except Exception:
            logger.warning("Review grants could not be read", exc_info=True)
            return None
        return build_evidence(
            state,
            self.latest,
            self.cited,
            session_id=self.session_id,
            requester_id=self.requester_id,
        )

    async def settle(
        self,
        evidence: GrantEvidence,
        verdict: AttendedVerdict,
        *,
        allowed: bool,
        model: str,
        still_wanted: Callable[[], bool],
    ) -> tuple[GrantChange, ...]:
        """撤銷一律照做；``allowed``（最後結果是放行、已經記帳）才記下新的一筆.

        等資料庫的時候人可能又開口或按停止，所以 ``still_wanted`` 在寫入的交易裡才問。
        """
        standing = verdict.standing if allowed else None
        blocked = evidence.sources[standing.source].blocked if standing else None
        new = None
        if standing is not None and not blocked:
            new = NewGrant(
                source=evidence.sources[standing.source].message,
                from_latest=standing.source == LATEST,
                scope_text=standing.scope,
                session_only=standing.session_only,
                review_model=model,
                reason=verdict.reason,
                still_wanted=still_wanted,
            )
        targets = {evidence.grants[label].id: evidence.grants[label] for label in verdict.revoke}
        changes = [GrantChange(blocked)] if blocked else []
        if not targets and new is None:
            return tuple(changes)
        try:
            revoked, created = await session_service.settle_review_grants(
                evidence.project_id,
                self.session_id,
                self.requester_id,
                self.latest.node_id,
                list(targets),
                new,
            )
        except Exception:
            logger.warning("Review grants were not updated", exc_info=True)
            revoked, created = [], None
        for grant_id in revoked:
            logger.info("AUDIT review grant %s revoked by the reviewer", grant_id)
            old = targets[grant_id]
            changes.append(
                GrantChange(GRANT_REVOKED, evidence.project_id, grant_id, old.quote, old.scope_text)
            )
        if new is not None and created is None:
            changes.append(GrantChange(GRANT_REJECTED))
        elif new is not None and created is not None:
            logger.info("AUDIT review grant %s created by the reviewer", created)
            changes.append(
                GrantChange(
                    GRANT_CREATED, evidence.project_id, created, new.source.text, new.scope_text
                )
            )
        return tuple(changes)
