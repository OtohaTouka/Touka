"""新標準的判決格式（第二批 PR-B2，ADR-0357）：判決加上長期授權的建立與撤銷（純函式，禁令 18）.

七個鍵全部必填；Claude 的 structured outputs 不支援長度、數量與條件式，這些一律由解析器檢查，
其他廠商用同一個解析器。任何一處對不上就整個當成格式錯誤（＝不放行）：伺服器不依模型附帶的標籤把
不是放行的判決改成放行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.utils.grant_evidence import LATEST
from src.utils.hidden_text import remove_hidden_characters

if TYPE_CHECKING:
    from src.utils.grant_evidence import GrantEvidence

MAX_GRANT_SCOPE_CHARS: Final = 200
MAX_REVOKES_PER_REVIEW: Final = 5
VERDICT_REASON_MAX_CHARS: Final = 300

_VERDICTS: Final = ("allow", "escalate", "deny")
ATTENDED_VERDICT_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(_VERDICTS)},
        "reason": {"type": "string"},
        "grant": {"type": "string", "enum": ["none", "once", "standing"]},
        "grant_source": {
            "type": "string",
            "enum": ["none", LATEST, "cited_1", "cited_2", "cited_3"],
        },
        "grant_scope": {"type": "string"},
        "grant_session_only": {"type": "boolean"},
        "revoke": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "verdict",
        "reason",
        "grant",
        "grant_source",
        "grant_scope",
        "grant_session_only",
        "revoke",
    ],
    "additionalProperties": False,
}
# ``grant`` 不是 standing 時，唯一能配的來源
_FIXED_SOURCE: Final = {"none": "none", "once": LATEST}


@dataclass(frozen=True)
class StandingWish:
    """審查員要記下的一筆長期授權；來源是這次列給它的編號."""

    source: str
    scope: str
    session_only: bool


@dataclass(frozen=True)
class AttendedVerdict:
    """解析通過的判決."""

    verdict: str
    reason: str
    standing: StandingWish | None
    revoke: tuple[str, ...]


def _pairs_or_reject(pairs: list[tuple[str, Any]]) -> Any:
    # 重複鍵（例如先寫 deny 再寫 allow）不得被「最後一個贏」吞掉：回非 dict＝解析失敗
    return dict(pairs) if len({key for key, _ in pairs}) == len(pairs) else pairs


def strict_object(text: str, keys: frozenset[str]) -> dict[str, Any] | None:
    """整段就是一個剛好有這些鍵的物件、不得重複鍵；其他回 None."""
    try:
        data = json.loads(text.strip(), object_pairs_hook=_pairs_or_reject)
    except (ValueError, RecursionError):  # 極深巢狀也只算解析失敗
        return None
    return data if isinstance(data, dict) and set(data) == keys else None


def parse_attended_verdict(text: str, evidence: GrantEvidence) -> AttendedVerdict | None:
    """嚴格解析；欄位之間對不上、用了沒列給它的編號都回 None."""
    data = strict_object(text, frozenset(ATTENDED_VERDICT_SCHEMA["required"]))
    if data is None or not _types_ok(data):
        return None
    revoke = tuple(dict.fromkeys(data["revoke"]))
    if len(revoke) > MAX_REVOKES_PER_REVIEW or any(
        label not in evidence.grants for label in revoke
    ):
        return None
    standing = None
    if data["grant"] == "standing":
        standing = _standing(data, evidence)
        if standing is None:
            return None
    elif not _plain(data):
        return None
    return AttendedVerdict(
        data["verdict"], data["reason"].strip()[:VERDICT_REASON_MAX_CHARS], standing, revoke
    )


def _types_ok(data: dict[str, Any]) -> bool:
    texts = ("verdict", "reason", "grant", "grant_source", "grant_scope")
    return (
        all(isinstance(data[key], str) for key in texts)
        and data["verdict"] in _VERDICTS
        and isinstance(data["grant_session_only"], bool)
        and isinstance(data["revoke"], list)
        and all(isinstance(label, str) for label in data["revoke"])
    )


def _plain(data: dict[str, Any]) -> bool:
    """``none`` 或 ``once``：不能帶範圍；``once`` 只能配放行."""
    return (
        _FIXED_SOURCE.get(data["grant"]) == data["grant_source"]
        and (data["grant"] == "none" or data["verdict"] == "allow")
        and not data["grant_scope"].strip()
        and not data["grant_session_only"]
    )


def _standing(data: dict[str, Any], evidence: GrantEvidence) -> StandingWish | None:
    source = evidence.sources.get(data["grant_source"])
    scope, _ = remove_hidden_characters(
        " ".join(data["grant_scope"].replace("<", " ").replace(">", " ").split()), ignorable=True
    )
    if (
        data["verdict"] != "allow"
        or source is None
        or source.message.truncated
        or not 1 <= len(scope) <= MAX_GRANT_SCOPE_CHARS
    ):
        return None
    return StandingWish(data["grant_source"], scope, data["grant_session_only"])
