"""其他核准畫面也照實畫看不見的字（ADR-0347；延伸 ADR-0346 的 ``card_text``）.

審批卡上的審查員與 hook 理由、演化部署視窗、技能安裝視窗、舊終端通道：看不見的字畫成
``⟨U+XXXX⟩``，畫不出執行端讀法的內容不跳出來。怪字一律用 ``chr()`` 寫，原始碼裡不放原字元。
"""

from __future__ import annotations

import asyncio
import io
import itertools

import pytest
from src.services import approval_flow
from src.services.approval_service import approval_service
from src.utils import approval_window, tool_events

BS = chr(92)
CR = chr(13)
LF = chr(10)
FF = chr(12)
NUL = chr(0)
NBSP = chr(0xA0)
ZWSP = chr(0x200B)
RLO = chr(0x202E)
LS = chr(0x2028)
BOM = chr(0xFEFF)
ALEF = chr(0x05D0)
FW_COMMA = chr(0xFF0C)


def _mark(ch: str) -> str:
    return f"{chr(0x27E8)}U+{ord(ch):04X}{chr(0x27E9)}"


@pytest.fixture(autouse=True)
def _clean_broker():
    approval_service.reset_for_test()
    yield
    approval_service.reset_for_test()


# ── approval_window：只顯示的值 ─────────────────────────────────────────────────


def test_shown_marks_hidden_characters_in_a_string():
    assert approval_window.shown("a" + NBSP + "b" + ZWSP) == "a" + _mark(NBSP) + "b" + _mark(ZWSP)


def test_shown_draws_each_string_of_a_list_and_leaves_other_values():
    assert approval_window.shown(["x", "a" + RLO]) == ["x", "a" + _mark(RLO)]
    assert approval_window.shown(("y" + ZWSP,)) == ["y" + _mark(ZWSP)]
    assert approval_window.shown(5) == 5
    assert approval_window.shown(None) is None


def test_shown_keeps_line_breaks_only_when_multiline():
    assert approval_window.shown("a" + LF + "b", multiline=True) == "a" + LF + "b"
    assert approval_window.shown("a" + LF + "b") == "a" + chr(0x23CE) + "b"


def test_shown_as_a_name_marks_spaces_and_tabs():
    assert approval_window.shown("a b\tc", name=True) == "a" + _mark(" ") + "b" + _mark("\t") + "c"
    assert approval_window.shown(["-y", "My Tool"], name=True) == ["-y", "My" + _mark(" ") + "Tool"]


def test_shown_never_cuts():
    text = "x" * 100_000
    assert approval_window.shown(text) == text


def test_ordinary_text_is_unchanged():
    for text in ("審查員轉人：這個指令會刪檔", "npx", "@scope/pkg", "print('hi')"):
        assert approval_window.shown(text) == text


# ── approval_window：會被執行的值 ───────────────────────────────────────────────


def test_value_problems_follow_card_text_rules():
    assert approval_window.value_problems("echo ok # note", executed=True) == ()
    assert approval_window.value_problems("echo ok" + FW_COMMA + "#x", executed=True)
    # 不會被執行的欄位只看換行字
    assert approval_window.value_problems("ok" + FW_COMMA + "#x", executed=False) == ()
    assert approval_window.value_problems("ok" + FF, executed=False)


def test_value_problems_name_the_list_item_and_skip_non_strings():
    found = approval_window.value_problems(["ok", "a" + FF + "b", 3], executed=False)
    assert len(found) == 1
    assert found[0].startswith("[1] ")
    assert "U+000C" in found[0]


# ── approval_window：由 CPython 讀的 Python 原始碼檔 ─────────────────────────────


def test_file_text_reads_line_breaks_like_python():
    assert approval_window.file_text("a" + CR + LF + "b") == "a" + LF + "b"
    assert approval_window.file_text("a" + CR + "b") == "a" + LF + "b"
    assert approval_window.file_text("a" + CR + CR + LF + "b") == "a" + LF + LF + "b"


def test_file_text_matches_python_universal_newlines():
    """以標準函式庫的通用換行當對照：所有短組合都一樣."""
    alphabet = [CR, LF, "a", BS, "#"]
    for size in range(1, 7):
        for combo in itertools.product(alphabet, repeat=size):
            text = "".join(combo)
            oracle = io.TextIOWrapper(
                io.BytesIO(text.encode()), encoding="utf-8", newline=None
            ).read()
            assert approval_window.file_text(text) == oracle, repr(text)


def test_file_text_drops_only_the_leading_bom():
    assert approval_window.file_text(BOM + "# hi") == "# hi"
    assert approval_window.file_text(BOM + BOM + "x = 1") == BOM + "x = 1"
    assert approval_window.file_text("x = 1" + BOM) == "x = 1" + BOM


@pytest.mark.parametrize(
    "source",
    [
        "a = 1" + CR + LF + "print(a)" + CR + LF,
        "a = 1 + " + BS + CR + LF + "2" + LF,
        "a = 1 + " + BS + CR + "2" + LF,
        "# note" + CR + "evil()" + LF,
        "x = 1" + CR + CR + LF + "y = 2" + LF,
        BOM + "# hi" + LF,
        "x = 1  # 說明" + LF,
    ],
)
def test_file_problems_accept_what_python_reads_the_same_way(source):
    assert approval_window.file_problems(source) == ()


@pytest.mark.parametrize(
    "source",
    [
        "x = 1" + FF + LF,
        "x = 1" + LS + "y = 2" + LF,
        "print('done" + FW_COMMA + "#1')" + LF,
        "a = 1 + " + BS + " " + LF + "2" + LF,
        "# -*- coding: utf-7 -*-" + LF + "x = 1" + LF,
        "#" + CR + "# -*- coding: latin-1 -*-" + LF + "x = 1" + LF,
        "x = 1" + NUL + LF,
    ],
)
def test_file_problems_refuse_what_the_window_cannot_show(source):
    assert approval_window.file_problems(source)


def test_lone_cr_is_drawn_as_the_line_break_python_reads():
    shown = approval_window.shown(
        approval_window.file_text("# note" + CR + "evil()"), multiline=True
    )
    assert shown.split(LF) == ["# note", "evil()"]


# ── approval_window：當鍵用的名稱 ───────────────────────────────────────────────


def test_usable_as_key_accepts_plain_names_only():
    assert approval_window.usable_as_key("API_KEY")
    for name in ("API KEY", "A\tB", "A" + LF + "B", "A" + ZWSP, "A" + NBSP, "A" + ALEF, "A" + CR):
        assert not approval_window.usable_as_key(name), repr(name)


# ── 審批卡上的審查員理由與 hook 理由 ────────────────────────────────────────────


def _card(**reasons: str | None) -> dict:
    return tool_events.tool_approval_request_event(
        exec_id="appr_1",
        call_id="c1",
        tool="execute_command",
        args_preview={"command": "ls"},
        agent_id="Alice",
        risk="dangerous",
        timeout_s=180,
        **reasons,
    )


@pytest.mark.parametrize("field", ["review_reason", "hook_reason"])
def test_reasons_on_the_card_mark_hidden_characters(field):
    event = _card(**{field: "safe" + ZWSP + RLO + " " + ALEF + NBSP})
    assert event[field] == "safe" + _mark(ZWSP) + _mark(RLO) + " " + _mark(ALEF) + _mark(NBSP)


@pytest.mark.parametrize("field", ["review_reason", "hook_reason"])
def test_reasons_keep_line_feeds_and_mark_other_breaks(field):
    event = _card(**{field: "a" + LF + "b" + CR + LF + "c" + CR + "d" + LS + "e"})
    assert event[field] == (
        "a" + LF + "b" + _mark(CR) + LF + "c" + _mark(CR) + "d" + _mark(LS) + "e"
    )


def test_ordinary_reasons_are_unchanged_and_absent_ones_stay_absent():
    reason = "這個指令會刪掉專案外的檔案，使用者沒有要求。"
    event = _card(review_reason=reason, hook_reason="")
    assert event["review_reason"] == reason
    assert event["hook_reason"] == ""  # 前端據此顯示「hook 要人確認」
    bare = _card()
    assert "review_reason" not in bare
    assert "hook_reason" not in bare


async def test_the_card_sent_to_the_chat_carries_the_drawn_reason():
    sent: list[dict] = []

    async def emit(event: dict) -> None:
        sent.append(event)

    task = asyncio.create_task(
        approval_flow.await_human_approval(
            name="write",
            args={"path": "a.txt", "content": "x"},
            call_id="c-reason",
            agent_id="Alice",
            session_id="s-reason",
            risk="dangerous",
            emit=emit,
            review_reason="ok" + RLO + "evil",
            hook_reason="hook" + ZWSP,
        )
    )
    for _ in range(200):
        if approval_service._pending:  # noqa: SLF001
            break
        await asyncio.sleep(0.01)
    exec_id = next(iter(approval_service._pending))  # noqa: SLF001
    await approval_service.resolve(exec_id, approved=False, resolver="tester")
    await task
    (card,) = [event for event in sent if event["type"] == tool_events.TOOL_APPROVAL_REQUEST]
    assert card["review_reason"] == "ok" + _mark(RLO) + "evil"
    assert card["hook_reason"] == "hook" + _mark(ZWSP)
