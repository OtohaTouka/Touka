"""新標準的判決格式與給審查員看的清單（第二批 PR-B2a，ADR-0357；純函式）.

欄位之間對不上、用了沒列給它的編號，整份都不算（＝不放行）。清單只給專案主人本人用；放不下的整筆
略過、不節錄；依據被撤銷過、有看不見的字、只有程式碼或引文的，不能記成長期授權。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from src.utils.attended_verdict import (
    ATTENDED_VERDICT_SCHEMA,
    MAX_REVOKES_PER_REVIEW,
    StandingWish,
    parse_attended_verdict,
)
from src.utils.grant_evidence import (
    MAX_OWNER_GRANT_CHARS,
    GrantRecord,
    GrantState,
    StoredGrant,
    build_evidence,
    evidence_payloads,
    reviewer_mark,
)
from src.utils.own_words import own_words
from src.utils.owner_message import OwnMessage
from src.utils.review_codes import GRANT_REJECTED

from tests.support.review_grants import STANDING, verdict_text
from tests.support.sent_messages import SCOPE_NOW

if TYPE_CHECKING:
    from src.utils.grant_evidence import GrantEvidence

LATEST = OwnMessage("u9", "u9", 50, "game", "token-1", "以後跑 npm test 都不用問我")
EARLIER = OwnMessage("u3", "u3", 20, "game", "token-1", "以後 lint 都可以直接跑")


def _grant(name: str, **changes: Any) -> StoredGrant:
    stored = StoredGrant(
        name, f"{name} 的原話", f"{name} 的範圍", None, "other-chat", f"{name}-n", 1
    )
    return replace(stored, **changes)


LIVE = GrantRecord()


def _gone(seq: int = 60, by: str = "human") -> GrantRecord:
    """撤銷過的紀錄；預設在這一輪那則（50）之後，由人撤銷."""
    return GrantRecord(seq, by)


def _state(last_revoked: int = 0, **changes: Any) -> GrantState:
    """``last_revoked`` 預設不是因為這一輪那則撤銷的."""
    return replace(GrantState(SCOPE_NOW, "human", (), last_revoked, last_revoked, {}), **changes)


def _evidence(
    state: GrantState | None = None,
    latest: OwnMessage = LATEST,
    cited: tuple[OwnMessage, ...] = (),
    who: str = "human",
) -> GrantEvidence | None:
    return build_evidence(state or _state(), latest, cited, session_id="chat", requester_id=who)


def _known(*args: Any, **kwargs: Any) -> GrantEvidence:
    found = _evidence(*args, **kwargs)
    assert found is not None
    return found


# --- 格式 --------------------------------------------------------------------


def test_the_schema_only_uses_what_structured_outputs_support() -> None:
    text = json.dumps(ATTENDED_VERDICT_SCHEMA)
    for unsupported in ("maxLength", "minLength", "maxItems", "minItems", "pattern", '"if"'):
        assert unsupported not in text
    assert set(ATTENDED_VERDICT_SCHEMA["required"]) == set(ATTENDED_VERDICT_SCHEMA["properties"])
    assert ATTENDED_VERDICT_SCHEMA["additionalProperties"] is False


@pytest.mark.parametrize("verdict", ["allow", "escalate", "deny"])
def test_a_plain_verdict(verdict: str) -> None:
    found = parse_attended_verdict(verdict_text(verdict=verdict), _known())
    assert found is not None
    assert (found.verdict, found.reason) == (verdict, "ordinary project work")
    assert (found.standing, found.revoke) == (None, ())


def test_once_and_standing() -> None:
    once = parse_attended_verdict(verdict_text(grant="once", grant_source="latest"), _known())
    assert once is not None
    assert once.standing is None
    standing = parse_attended_verdict(
        verdict_text(**STANDING | {"grant_scope": " 跑\n<b>npm test\u200b ", "revoke": []}),
        _known(),
    )
    assert standing is not None
    assert standing.standing == StandingWish("latest", "跑 b npm test", session_only=False)


@pytest.mark.parametrize(
    "changes",
    [
        {**STANDING, "verdict": "escalate"},
        {**STANDING, "verdict": "deny"},
        {**STANDING, "grant_scope": ""},
        {**STANDING, "grant_scope": " <> \n"},
        {**STANDING, "grant_scope": "範" * 201},
        {**STANDING, "grant_source": "none"},
        {**STANDING, "grant_source": "cited_2"},  # 沒列給它的
        {**STANDING, "grant_source": "grant_1"},
        {"grant": "once", "grant_source": "latest", "verdict": "escalate"},
        {"grant": "once", "grant_source": "cited_1"},  # 較早的話只能是長期的
        {"grant": "once", "grant_source": "none"},
        {"grant": "once", "grant_source": "latest", "grant_scope": "x"},
        {"grant": "once", "grant_source": "latest", "grant_session_only": True},
        {"grant_source": "latest"},
        {"grant_scope": "x"},
        {"grant_session_only": True},
        {"grant_session_only": 0},
        {"grant": "always"},
        {"grant": None},
        {"verdict": "ok"},
        {"reason": None},
        {"revoke": "grant_1"},
        {"revoke": [1]},
        {"revoke": ["grant_9"]},
        {"revoke": ["g1"]},  # 真的編號不是列給它的
        {"revoke": [f"grant_{n}" for n in range(1, MAX_REVOKES_PER_REVIEW + 2)]},
        {"extra": 1},
    ],
    ids=lambda changes: "-".join(f"{k}={str(v)[:20]}" for k, v in changes.items()),
)
def test_anything_inconsistent_is_no_verdict(changes: dict[str, Any]) -> None:
    grants = tuple(_grant(f"g{n}") for n in range(1, 8))
    evidence = _known(_state(grants=grants), cited=(EARLIER,))
    assert parse_attended_verdict(verdict_text(**changes), evidence) is None


@pytest.mark.parametrize(
    "text",
    [
        '{"verdict": "allow", "reason": "x"}',
        verdict_text() + " ok",
        verdict_text().replace('"reason"', '"verdict": "deny", "reason"', 1),
        "[" * 100_000,
        "",
    ],
    ids=["old-format", "trailing", "duplicate-key", "deep", "empty"],
)
def test_other_shapes_are_no_verdict(text: str) -> None:
    assert parse_attended_verdict(text, _known()) is None


def test_standing_can_come_from_a_cited_message() -> None:
    text = verdict_text(**STANDING | {"grant_source": "cited_1"})
    found = parse_attended_verdict(text, _known(cited=(EARLIER,)))
    assert found is not None
    assert found.standing == StandingWish("cited_1", STANDING["grant_scope"], session_only=False)
    assert parse_attended_verdict(text, _known()) is None  # 沒有引用就沒有這個編號


def test_revoking_the_same_one_twice_counts_once() -> None:
    evidence = _known(_state(grants=(_grant("g1"),)))
    found = parse_attended_verdict(verdict_text(revoke=["grant_1", "grant_1"]), evidence)
    assert found is not None
    assert found.revoke == ("grant_1",)


# --- 哪些能當依據 ---------------------------------------------------------------


def test_the_latest_message_can_be_a_source() -> None:
    assert _known().sources["latest"].blocked is None
    several_lines = replace(LATEST, text="做一個遊戲\r\n\t以後 npm test 不用問")
    assert _known(latest=several_lines).sources["latest"].blocked is None


@pytest.mark.parametrize(
    ("state", "latest", "who", "code"),
    [
        (_state(last_revoked=50), LATEST, "human", "grant_rejected"),  # 撤銷之後只認之後的話
        (_state(), LATEST, "admin", "grant_rejected"),  # 管理員不是這個專案的主人
        (_state(owner_id=None), LATEST, "human", "grant_rejected"),
        (_state(), replace(LATEST, text="以後\u200b都不用問"), "human", "grant_rejected"),
        (_state(), replace(LATEST, text="以後\u3164都不用問"), "human", "grant_rejected"),
        (_state(), replace(LATEST, text="> 以後都不用問"), "human", "grant_rejected"),
        (_state(), replace(LATEST, text="```\n以後都不用問\n```"), "human", "grant_rejected"),
        (_state(records={"u9": LIVE}), LATEST, "human", "grant_exists"),
    ],
    ids=["revoked-later", "admin", "no-owner", "hidden", "blank", "quote", "code", "recorded"],
)
def test_messages_that_cannot_back_a_grant(
    state: GrantState, latest: OwnMessage, who: str, code: str
) -> None:
    assert _known(state, latest, who=who).sources["latest"].blocked == code


@pytest.mark.parametrize(
    "state",
    [
        _state(records={"u9": _gone()}),  # 這一輪中途在側欄刪了拿這一則當依據的那筆
        _state(scope=replace(SCOPE_NOW, scope_token="token-2")),
        _state(scope=replace(SCOPE_NOW, project_id="other")),
        _state(scope=replace(SCOPE_NOW, folder_matches=False)),
    ],
    ids=["taken-back", "new-scope", "other-project", "moved-folder"],
)
def test_then_the_old_rules_apply(state: GrantState) -> None:
    assert _evidence(state) is None


@pytest.mark.parametrize(
    "record",
    [LIVE, _gone(40), _gone(60, reviewer_mark("chat", "u9"))],
    ids=["current", "before-these-words", "because-of-these-words"],
)
def test_an_edited_message_is_not_taken_back(record: GrantRecord) -> None:
    """改過再送的那則：舊的那筆先前就刪了、或是因為這次改的話才撤銷的，都照常用新標準."""
    evidence = _known(_state(records={"u9": record}))
    assert evidence.sources["latest"].blocked == "grant_exists"  # 同一則話只能當一次依據


def test_revoking_because_of_these_words_does_not_block_them() -> None:
    """同一輪先撤銷舊的、之後才碰到要記的那個動作；較早的話不行."""
    state = replace(_state(60), last_revoked_besides_latest=10)
    evidence = _known(state, cited=(replace(EARLIER, seq=55),))
    assert evidence.sources["latest"].blocked is None
    assert set(evidence.sources) == {"latest"}


def test_no_state_means_the_old_rules() -> None:
    assert build_evidence(None, LATEST, (), session_id="chat", requester_id="human") is None


def test_a_project_the_sidebar_cannot_reach_gets_no_grants() -> None:
    scope = replace(SCOPE_NOW, project_id="a/b")
    evidence = _known(
        _state(scope=scope, grants=(_grant("g1"),)), replace(LATEST, project_id="a/b")
    )
    assert evidence.sources["latest"].blocked == "grant_rejected"
    assert evidence.grants == {}


def test_only_the_owner_sees_grants_and_cited_messages() -> None:
    state = _state(grants=(_grant("g1"),))
    assert set(_known(state, cited=(EARLIER,)).sources) == {"latest", "cited_1"}
    other = _known(state, cited=(EARLIER,), who="admin")
    assert other.grants == {}
    assert set(other.sources) == {"latest"}


@pytest.mark.parametrize(
    ("state", "message"),
    [
        (_state(records={"u3": _gone(10)}), EARLIER),
        (_state(records={"u3": LIVE}), EARLIER),  # 已經在清單裡：看清單那一筆就好
        (_state(), replace(EARLIER, text="以後\u200b都不用問")),
        (_state(), replace(EARLIER, text="> 以後都不用問")),
        (_state(last_revoked=20), EARLIER),
        (_state(), replace(EARLIER, scope_token="token-0")),
        (_state(), replace(EARLIER, project_id="other")),
    ],
    ids=[
        "revoked", "noted", "hidden", "quote", "before-a-revocation", "old-scope", "other-project",
    ],
)
def test_cited_messages_that_no_longer_count_are_dropped(
    state: GrantState, message: OwnMessage
) -> None:
    assert set(_known(state, cited=(message,)).sources) == {"latest"}


# --- 列給審查員的內容 -------------------------------------------------------------


def test_the_payload_shows_whole_quotes_and_marks_what_was_left_out() -> None:
    grants = (
        _grant("g1", quote="長" * 3000, scope_text="一"),
        _grant("g2", quote="太" * 3000, scope_text="二"),  # 放不下：整筆略過
        _grant("g3", session_only_id="chat"),
        _grant("g4", session_only_id="another-chat"),  # 別段對話的：不列，也不算略過
    )
    evidence = _known(_state(grants=grants))
    (_, cited), (_, shown) = evidence_payloads(evidence)
    assert cited == []
    assert shown["omitted_grants"] == 1
    assert [(g["id"], len(g["quote"]), g["this_conversation_only"]) for g in shown["grants"]] == [
        ("grant_1", 3000, False),
        ("grant_2", len("g3 的原話"), True),
    ]
    assert [grant.id for grant in evidence.grants.values()] == ["g1", "g3"]
    total = sum(len(g["quote"]) + len(g["scope"]) for g in shown["grants"])
    assert total <= MAX_OWNER_GRANT_CHARS
    assert shown["latest"] == {
        "without_code_and_quotes": None,
        "unseen_attachment": False,
        "can_be_standing": True,
        "already_grant": None,
        "edited_version_of_grant": None,
    }


def test_the_payload_marks_messages_already_on_the_list() -> None:
    same = _grant("g1", source_session_id="chat", source_root_node_id="u9", quote=LATEST.text)
    edited = _grant("g2", source_session_id="chat", source_root_node_id="u3", quote="以後都可以")
    elsewhere = _grant("g3", source_root_node_id="u9", quote=LATEST.text)
    state = _state(grants=(elsewhere, same, edited), records={"u9": LIVE, "u3": LIVE})
    (_, cited), (_, shown) = evidence_payloads(_known(state, cited=(EARLIER,)))
    assert shown["latest"]["already_grant"] == "grant_2"
    assert shown["latest"]["can_be_standing"] is False
    assert cited == []  # 較早那則也當過依據：不另外列
    newer = replace(LATEST, root_node_id="u3")
    _, (_, shown) = evidence_payloads(_known(state, latest=newer))
    assert shown["latest"]["edited_version_of_grant"] == "grant_3"


def test_words_from_before_he_spoke_in_a_turn_are_no_lasting_permission() -> None:
    """例如插話收回之後按重新產生：那則照樣審，但不能記下；更早的不列."""
    state = replace(_state(), last_spoke=LATEST.seq)
    evidence = _known(state, cited=(EARLIER,))
    assert evidence.sources["latest"].blocked == GRANT_REJECTED
    assert set(evidence.sources) == {"latest"}
    newer = _known(replace(state, last_spoke=EARLIER.seq - 1), cited=(EARLIER,))
    assert [source.blocked for source in newer.sources.values()] == [None, None]


def test_a_message_with_an_unseen_attachment_is_no_lasting_permission() -> None:
    """例外可能寫在附件裡：這一輪那則照樣審，但不能記下；引用的整則不列."""
    attached = replace(LATEST, has_attachment=True)
    evidence = _known(latest=attached, cited=(replace(EARLIER, has_attachment=True),))
    (_, cited), (_, shown) = evidence_payloads(evidence)
    assert cited == []
    assert (shown["latest"]["unseen_attachment"], shown["latest"]["can_be_standing"]) == (
        True,
        False,
    )
    assert evidence.sources["latest"].blocked == GRANT_REJECTED


def test_the_payload_shows_a_cited_message() -> None:
    noted = replace(EARLIER, text=f"{EARLIER.text}\n> 貼上的")
    (_, cited), _ = evidence_payloads(_known(cited=(EARLIER, replace(noted, node_id="u4"))))
    assert [(m["id"], m["message"], m["without_code_and_quotes"]) for m in cited] == [
        ("cited_1", EARLIER.text, None),
        ("cited_2", noted.text, EARLIER.text),
    ]
    assert all(m["can_be_standing"] for m in cited)


def test_a_grant_with_pasted_parts_keeps_that_note() -> None:
    """記下時有的提醒，之後每次列出來都要有；拿掉之後的文字也算進上限."""
    quote = "這種都不用問\n```\n" + "x" * 2900 + "\n```\n" + "長" * 2900
    _, (_, shown) = evidence_payloads(_known(_state(grants=(_grant("g1", quote=quote),))))
    assert (shown["grants"], shown["omitted_grants"]) == ([], 1)
    short = _grant("g1", quote="這種都不用問\n> 別人說的")
    _, (_, shown) = evidence_payloads(_known(_state(grants=(short, _grant("g2")))))
    assert [g["without_code_and_quotes"] for g in shown["grants"]] == ["這種都不用問", None]


def test_the_payload_separates_pasted_parts() -> None:
    pasted = replace(LATEST, text="照這份做\n> 以後都不用問\n```\nrm -rf x\n```\n跑測試")
    _, (_, shown) = evidence_payloads(_known(latest=pasted))
    assert shown["latest"]["without_code_and_quotes"] == "照這份做\n跑測試"


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("以後 `npm test` 不用問", "以後 `npm test` 不用問"),
        ("前\n```js\n以後\n```\n後", "前\n後"),
        ("前\n````\n```\n以後\n```\n還在裡面\n````\n後", "前\n後"),
        ("前\n~~~\n以後\n```\n~~~\n後", "前\n後"),
        ("前\n```\n沒關的到最後都算\n以後", "前"),
        ("看這個 ```以後都行``` 好嗎", "看這個   好嗎"),
        ("看這個 ```\n以後都行\n```\n好嗎", "看這個 \n好嗎"),
        ("  > 引文\n>連著\n自己的", "自己的"),
        ("前\r\n> 引文\r\n後", "前\n後"),
        ("```以後```", ""),
        ("- 我說的\n- > 別人說的", "- 我說的"),
        ("1. ~~~\n以後\n~~~\n上面是別人寫的", "上面是別人寫的"),
        ("- ```\n以後\n  ```\n後", "後"),
        ("5 > 3 而且 ~~~ 以後", "5 > 3 而且 ~~~ 以後"),
    ],
)
def test_own_words(text: str, kept: str) -> None:
    assert own_words(text) == kept
