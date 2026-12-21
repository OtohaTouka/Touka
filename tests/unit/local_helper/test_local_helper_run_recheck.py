"""小幫手自己再核一次（ADR-0353 PR 6b）：指令看不看得懂、人在不在、程式真的在、為什麼要人按。"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import presence, run_request, winapi
from touka_local.run_request import WHY_AWAY, WHY_SWITCH, WHY_TOUKA, WHY_UNREADABLE, why_text

from tests.unit.local_helper.test_local_helper_run_jobs import ARGS, _Helper, _reply

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

ROOT = ARGS["path"]
MODES = ["auto_review", "yolo"]


@pytest.fixture
def helper(fs, trash, clock, tmp_path: Path) -> _Helper:
    return _Helper(fs, trash, clock, tmp_path)


# --- 看不懂的要人按 ---


@pytest.mark.parametrize("by", MODES)
@pytest.mark.parametrize(
    "odd",
    [
        {"command": r".\python.exe main.py & echo hi"},
        {"command": "python main.py"},
        {"command": r".\cmd.exe main.py"},
        {"input": "print('\uff3f')"},
    ],
    ids=["two commands", "not in the folder", "reads again", "input"],
)
def test_what_the_helper_cannot_read_needs_a_person(
    helper: _Helper, by: str, odd: dict[str, str]
) -> None:
    """Touka 說可以照模式跑，小幫手自己看不懂就改成跳視窗，沒有問過 Touka 就不會開始。"""
    asked = helper.ask(helper.run(by, **odd))
    assert asked.why == WHY_UNREADABLE
    assert (helper.client.asked, helper.runs.started) == ([], [])
    helper.press(asked)
    assert len(helper.runs.started) == 1
    assert helper.runs.started[0].details["decided_by"] == "helper_window"


# --- 人在不在 ---


def test_yolo_needs_someone_at_the_computer(helper: _Helper) -> None:
    assert helper.refusal(helper.run("yolo")) == "started"
    helper.away = True
    assert helper.ask(helper.run("yolo")).why == WHY_AWAY


def test_the_reviewer_does_not_need_anyone_there(helper: _Helper) -> None:
    helper.away = True
    assert helper.refusal(helper.run("auto_review")) == "started"


def test_touka_can_ask_whether_someone_is_there(helper: _Helper) -> None:
    for away in (False, True):
        helper.away = away
        payload = helper.answer(_reply("run_presence", {}))
        assert (payload["status"], payload["data"]) == ("ok", {"away": away})
    assert helper.answer(_reply("run_presence", {"a": "b"}))["code"] == "bad_request"


def test_by_default_nobody_is_there(helper: _Helper) -> None:
    """漏接了線要變嚴，不能變成一直有人在。"""
    defaults = type(helper.service).__init__.__kwdefaults__
    assert defaults is not None
    assert defaults["away"]() is True


def _broken() -> Any:
    raise OSError


@pytest.mark.parametrize(
    ("idle", "desk", "session", "away"),
    [
        (0.0, True, (1, 0, 1), False),
        (599.9, True, (1, 0, 1), False),
        (600.0, True, (1, 0, 1), True),
        (None, True, (1, 0, 1), True),
        (0.0, False, (1, 0, 1), True),
        (0.0, True, (1, 0, 0), True),
        (0.0, True, (1, 0, -1), True),
        (0.0, True, (1, 4, 1), True),
        (0.0, True, (2, 0, 1), True),
        (0.0, True, None, True),
    ],
    ids=[
        "just now",
        "almost",
        "ten minutes",
        "idle unknown",
        "asking for the administrator",
        "locked but no password box yet",
        "lock unknown",
        "disconnected",
        "another layout",
        "session unknown",
    ],
)
def test_when_a_person_is_away(idle: Any, desk: bool, session: Any, away: bool) -> None:
    assert presence.is_away(lambda: idle, lambda: desk, lambda: session) is away


def test_a_question_that_fails_means_away() -> None:
    fine: tuple[Any, ...] = (lambda: 0.0, lambda: True, lambda: (1, 0, 1))
    assert presence.is_away(*fine) is False
    for broken in range(3):
        assert presence.is_away(*(_broken if n == broken else one for n, one in enumerate(fine)))


# --- 程式真的在 ---


def _gone(fs: Any) -> None:
    fs.remove_tree_for_test(ROOT + r"\python.exe")


def _link(fs: Any) -> None:
    fs.add_file(ROOT + r"\python.exe", reparse=True)


def _folder(fs: Any) -> None:
    _gone(fs)
    fs.add_dir(ROOT + r"\python.exe")


@pytest.mark.parametrize("by", [*MODES, "helper_prompt"])
@pytest.mark.parametrize("how", [_gone, _link, _folder])
def test_the_program_has_to_be_there(
    helper: _Helper, fs: Any, by: str, how: Callable[[Any], None]
) -> None:
    how(fs)
    assert helper.refusal(helper.run(by)) == "run_no_program"
    assert (helper.client.asked, helper.gate.current) == ([], None)


def test_every_folder_on_the_way_is_looked_at(helper: _Helper, fs: Any) -> None:
    deep = {"command": r".\.venv\Scripts\python.exe main.py", "subfolder": "sub"}
    program = ROOT + r"\sub\.venv\Scripts\python.exe"
    fs.add_file(program, b"x")
    assert helper.refusal(helper.run(**deep)) == "started"
    for folder in (r"\sub", r"\sub\.venv", r"\sub\.venv\Scripts"):
        fs.add_dir(ROOT + folder, reparse=True)
        assert helper.refusal(helper.run(**deep)) == "run_no_program"
        fs.add_dir(ROOT + folder)
    assert helper.refusal(helper.run(**deep)) == "started"


def test_it_is_looked_at_again_after_touka_answers(helper: _Helper, fs: Any) -> None:
    def swap() -> bool:
        _link(fs)
        return True

    helper.client.touka_says = swap
    assert helper.refusal(helper.run()) == "run_no_program"
    assert helper.runs.started == []


def test_what_a_person_approved_unread_is_not_looked_for(helper: _Helper) -> None:
    """看不懂的不知道哪一個字是程式：人看過了，交給 cmd。"""
    helper.press(helper.ask(helper.run("helper_prompt", command="where python")))
    assert len(helper.runs.started) == 1


# --- 為什麼要人按 ---


def test_each_reason_has_its_own_fixed_words(helper: _Helper) -> None:
    codes = ("manual", "unclear", "no_words", "refused", "spoke", "reviewer", "hook", "unsure")
    said = {code: why_text(code) for code in codes}
    assert WHY_TOUKA not in said.values()
    assert len(set(said.values())) == len(codes)
    for code in codes:
        asked = helper.ask(helper.run("helper_prompt", reasons=code))
        assert asked.why == said[code]
        helper.press(asked)


@pytest.mark.parametrize("reasons", ["", "something_new", "a,b"])
def test_an_unknown_reason_is_never_shown(reasons: str) -> None:
    assert why_text(reasons) == WHY_TOUKA


def test_several_reasons_are_all_said() -> None:
    assert why_text("spoke,new_one,refused") == why_text("spoke") + why_text("refused")


def test_the_switch_is_said_first(helper: _Helper) -> None:
    helper.following = False
    assert helper.ask(helper.run("yolo", command="python main.py")).why == WHY_SWITCH


def test_the_words_shown_are_ours() -> None:
    """只有固定的句子，沒有空位可以放 Touka 送來的字。"""
    assert all("{" not in text for text in run_request.WHY_CODES.values())


# --- Windows 上真的問得到（只讀） ---


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
def test_windows_answers_every_question() -> None:
    idle = winapi.idle_seconds()
    assert idle is not None
    assert 0 <= idle < 2**32 / 1000
    assert isinstance(winapi.usual_desk_is_open(), bool)
    session = winapi.session_state()
    assert session is not None
    assert session[0] == 1
    assert session[2] in {-1, 0, 1}
