"""一次送審給審查員看的授權清單與引用（第二批 PR-B2，ADR-0357；純函式，禁令 18）.

輸入是拿到鎖之後在同一個讀交易裡讀出的 ``GrantState``。編號（``grant_1``、``cited_1``）只在這一次
送審有效，審查員只能用這裡列給它的。能用、能建立清單的只有專案的人類主人本人，管理員不行：清單是
放寬，和只會變嚴的專案規則不同。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.hidden_text import has_hidden_characters
from src.utils.own_words import own_words, own_words_if_changed
from src.utils.owner_message import in_current_scope
from src.utils.review_codes import GRANT_EXISTS, GRANT_REJECTED

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.utils.owner_message import OwnMessage, ProjectScopeNow
    from src.utils.review_codes import GrantCode

MAX_OWNER_GRANT_CHARS: Final = 6000  # 一筆送出的全部文字；放不下的整筆略過，不節錄
LATEST: Final = "latest"
CITED_TAG: Final = "cited_owner_messages"
GRANTS_TAG: Final = "owner_grants"


@dataclass(frozen=True)
class StoredGrant:
    """清單裡現在有效的一筆."""

    id: str
    quote: str
    scope_text: str
    session_only_id: str | None
    source_session_id: str
    source_root_node_id: str
    created_at: int


@dataclass(frozen=True)
class GrantRecord:
    """一則話當過依據的紀錄；撤銷了就有序號與是誰（或哪一則話）撤銷的."""

    revoked_seq: int | None = None
    revoked_by: str | None = None


def reviewer_mark(session_id: str, node_id: str) -> str:
    """審查員撤銷時記的「誰」：是因為這一則話才撤銷的."""
    return f"reviewer:{session_id}:{node_id}"


@dataclass(frozen=True)
class GrantState:
    """同一個讀交易裡讀出的：專案世代、主人、有效的清單（新的在前）與撤銷的情形."""

    scope: ProjectScopeNow
    owner_id: str | None
    grants: tuple[StoredGrant, ...]
    last_revoked: int  # 這個專案或來源是這段對話的，最近一次撤銷的序號
    # 同上，但不算因為這一輪那則話而撤銷的：那是同一句話要改的，不能反過來擋住它
    last_revoked_besides_latest: int
    records: Mapping[str, GrantRecord]  # 這段對話裡當過依據的（編輯鏈最早那一則）
    last_spoke: int = 0  # 他最近一次在一輪進行中開口（審查員看不到說了什麼）的序號

    @property
    def floor(self) -> int:
        """比這個舊的話不能當長期授權的依據."""
        return max(self.last_revoked, self.last_spoke)

    @property
    def floor_for_latest(self) -> int:
        """同上，給這一輪那則：它自己造成的撤銷不算."""
        return max(self.last_revoked_besides_latest, self.last_spoke)


@dataclass(frozen=True)
class GrantSource:
    """可能當成長期授權依據的一則話；``blocked`` 有值就不建立（判決照舊）."""

    message: OwnMessage
    blocked: GrantCode | None
    same_as: str | None = None  # 已經是清單裡的哪一筆
    edited_from: str | None = None  # 是哪一筆原話的編輯版


@dataclass(frozen=True)
class GrantEvidence:
    """這次送審列給審查員的清單與來源."""

    project_id: str
    grants: Mapping[str, StoredGrant]
    omitted: int
    sources: Mapping[str, GrantSource]


def build_evidence(
    state: GrantState | None,
    latest: OwnMessage,
    cited: Sequence[OwnMessage],
    *,
    session_id: str,
    requester_id: str,
) -> GrantEvidence | None:
    """None＝這次不能用新標準：讀不到、專案世代對不上，或拿這一則當依據的那筆剛被刪了."""
    if (
        state is None
        or not in_current_scope(latest, state.scope)
        or _taken_back(state.records.get(latest.root_node_id), latest, session_id)
    ):
        return None
    mine = _owns_the_list(state, requester_id)
    usable = [g for g in state.grants if g.session_only_id in (None, session_id)] if mine else []
    grants = _fitting(usable)
    kept = [message for message in cited if citable(message, state, requester_id)]
    named = {LATEST: latest} | {f"cited_{n}": message for n, message in enumerate(kept, 1)}
    return GrantEvidence(
        project_id=state.scope.project_id,
        grants=grants,
        omitted=len(usable) - len(grants),
        sources={
            name: _source(
                message,
                state,
                grants,
                session_id,
                mine=mine,
                floor=state.floor_for_latest if name == LATEST else state.floor,
            )
            for name, message in named.items()
        },
    )


def _owns_the_list(state: GrantState, requester_id: str) -> bool:
    """專案的人類主人本人；編號含 ``/`` 的專案，側欄的端點到不了：建了就刪不掉."""
    return state.owner_id == requester_id and "/" not in state.scope.project_id


def citable(message: OwnMessage, state: GrantState, requester_id: str) -> bool:
    """較早的一則現在還能不能當長期授權的依據（引用時與每次送審都問）.

    比最近一次撤銷新才算，不管那次撤銷是不是它造成的：同一句話取消了舊的，就請他再說一次。之後他
    在一輪進行中開過口也不算：那可能就是收回，而審查員看不到。
    """
    return (
        _owns_the_list(state, requester_id)
        and in_current_scope(message, state.scope)
        and message.seq > state.floor
        and message.root_node_id not in state.records
        and _speaks_for_itself(message)
    )


def _speaks_for_itself(message: OwnMessage) -> bool:
    """拿掉程式碼區塊與引文還有自己的字、沒有看不見的字元，也沒有另外夾審查員看不到的附件."""
    return (
        not message.has_attachment
        and bool(own_words(message.text))
        and not has_hidden_characters(message.text, allowed="\t\r\n", ignorable=True)
    )


def _taken_back(record: GrantRecord | None, latest: OwnMessage, session_id: str) -> bool:
    """這一輪那則記下的授權，在說了這句話之後被刪了；改過再送的那則自己要改掉舊的不算."""
    return (
        record is not None
        and record.revoked_seq is not None
        and record.revoked_seq > latest.seq
        and record.revoked_by != reviewer_mark(session_id, latest.node_id)
    )


def _fitting(usable: Sequence[StoredGrant]) -> dict[str, StoredGrant]:
    grants: dict[str, StoredGrant] = {}
    left = MAX_OWNER_GRANT_CHARS
    for grant in usable:
        noted = own_words_if_changed(grant.quote) or ""
        size = len(grant.quote) + len(noted) + len(grant.scope_text)
        if size <= left:
            grants[f"grant_{len(grants) + 1}"] = grant
            left -= size
    return grants


def _source(
    message: OwnMessage,
    state: GrantState,
    grants: Mapping[str, StoredGrant],
    session_id: str,
    *,
    mine: bool,
    floor: int,
) -> GrantSource:
    blocked: GrantCode | None = None
    if message.root_node_id in state.records:
        blocked = GRANT_EXISTS
    elif not mine or message.seq <= floor or not _speaks_for_itself(message):
        blocked = GRANT_REJECTED
    for label, grant in grants.items():
        if (grant.source_session_id, grant.source_root_node_id) == (
            session_id,
            message.root_node_id,
        ):
            same = grant.quote == message.text
            return GrantSource(message, blocked, label if same else None, None if same else label)
    return GrantSource(message, blocked)


def _source_payload(source: GrantSource) -> dict[str, Any]:
    return {
        "without_code_and_quotes": own_words_if_changed(source.message.text),
        "unseen_attachment": source.message.has_attachment,
        "can_be_standing": source.blocked is None,
        "already_grant": source.same_as,
        "edited_version_of_grant": source.edited_from,
    }


def evidence_payloads(evidence: GrantEvidence) -> tuple[tuple[str, Any], ...]:
    """新標準多給的兩個區塊（標籤、內容）；跳脫由呼叫端做."""
    cited = [
        {"id": name, "message": source.message.text, **_source_payload(source)}
        for name, source in evidence.sources.items()
        if name != LATEST
    ]
    grants = [
        {
            "id": label,
            "quote": grant.quote,
            "scope": grant.scope_text,
            "this_conversation_only": grant.session_only_id is not None,
            "without_code_and_quotes": own_words_if_changed(grant.quote),
        }
        for label, grant in evidence.grants.items()
    ]
    return (
        (CITED_TAG, cited),
        (
            GRANTS_TAG,
            {
                "grants": grants,
                "omitted_grants": evidence.omitted,
                LATEST: _source_payload(evidence.sources[LATEST]),
            },
        ),
    )
