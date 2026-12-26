"""工作區設定的視窗上寫什麼（ADR-0383）：變了什麼、給誰用、要先知道的事，與要不要再按一次。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from touka_local.executable_scan import AutoRunItem, ScanResult
from touka_local.grants import Grant, Seen
from touka_local.lease import LeaseStatus
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE
from touka_local.run_text import LABEL, ODD, Piece
from touka_local.starter_python import PYTHON_FOLDER, Starter
from touka_local.view import exec_confirm_rules, refusal_text
from touka_local.workspace import (
    ADD,
    EXECUTABLE,
    WIDEN,
    WorkspaceRequest,
    has_something,
    without_ours,
)
from touka_local.workspace_text import (
    about_workspace,
    workspace_done_text,
    workspace_intro,
    workspace_reason,
    workspace_rules,
    workspace_title,
)

PATH = "D:\\AI\\ComfyUI"
OFFLINE = Grant("ComfyUI", PATH, writable=True, executable=True)
ASKED = WorkspaceRequest(
    PATH,
    writable=True,
    executable=True,
    network=True,
    python=False,
    souls=("小明",),
    digest="d",
    kind=EXECUTABLE,
    state=STATE_OPENABLE,
    folder=PATH,
)


def _text(found: list[Piece]) -> str:
    return "".join(piece.shown for piece in found)


def _about(request: WorkspaceRequest, *, leased: bool = False, following: bool = True) -> str:
    lease = LeaseStatus(end=0, remaining=3 * 86400, paused=()) if leased else None
    return _text(about_workspace(request, lease, following=following))


def test_what_changes_stands_out() -> None:
    request = replace(ASKED, kind=WIDEN, seen=Seen(OFFLINE, "c", 0))
    found = about_workspace(request, None, following=True)
    rows = {piece.shown.strip("\n"): piece.tag for piece in found if "\n・" in piece.shown}
    assert rows["・上網：不行 → 可以"] == LABEL
    assert rows["・跑程式：可以"] != LABEL
    assert rows["・改裡面的東西：可以"] != LABEL
    # 重新開放時也可能變窄，一樣看得到
    online = replace(OFFLINE, network=True)
    narrower = replace(ASKED, network=False, seen=Seen(online, None, 0))
    assert "・上網：可以 → 不行" in _about(narrower)


def test_reopening_a_paused_one_says_so() -> None:
    """停用的現在用不到：不能只寫「可以」，像是什麼都不會變。"""
    paused = replace(ASKED, network=False, seen=Seen(OFFLINE, None, 0))
    found = about_workspace(paused, None, following=True)
    assert [p.tag for p in found if "現在停用了" in p.shown] == [LABEL]
    assert "停用前 → 之後" in _text(found)
    assert "重新開放" in workspace_title(paused)
    # 一般的改成可以跑程式、已經開著的放寬，都不是停用
    plain = replace(paused, seen=Seen(replace(OFFLINE, executable=False), None, 0))
    for other in (ASKED, plain, replace(paused, kind=WIDEN)):
        assert "停用" not in _about(other)
        assert "停用" not in workspace_title(other)


def test_the_whole_path_is_there_and_odd_characters_stand_out() -> None:
    sneaky = PATH + "\u202egpj"
    request = replace(ASKED, folder=sneaky, souls=("小\u200b明",))
    found = about_workspace(request, None, following=True)
    assert PATH in _text(found)
    assert sum(piece.tag not in (LABEL, "plain") for piece in found) == 2
    assert ODD
    assert "\u202e" not in _text(found)
    assert "\u200b" not in _text(found)


def test_souls_are_what_touka_says() -> None:
    text = _about(replace(ASKED, souls=tuple(f"靈魂{n}" for n in range(12))))
    assert "Touka 說的" in text
    assert ("靈魂9" in text, "靈魂10" in text, "另外還有 2 個" in text) == (True, False, True)
    assert "另外還有" not in _about(replace(ASKED, souls=tuple("abcdefghij")))
    # 空的不是「沒有人用得到」：Touka 記得以前選過的
    assert "以前在 Touka 選過的靈魂和專案，同意之後就用得到" in _about(replace(ASKED, souls=()))


def test_what_a_lease_means_for_it() -> None:
    assert "還不能跑程式" in _about(ASKED)
    assert "不會再問你" in _about(ASKED, leased=True)
    assert "每個指令都會跳視窗" in _about(ASKED, leased=True, following=False)
    assert "租約" not in _about(replace(ASKED, kind=ADD, executable=False, network=False))


def test_python_and_a_closed_internet_are_mentioned_only_when_true() -> None:
    assert "touka-python" not in _about(ASKED)
    assert "關掉過上網" not in _about(ASKED)
    text = _about(replace(ASKED, python=True, was_closed=True))
    assert "touka-python" in text
    assert "關掉過上網" in text


@pytest.mark.parametrize("online", [True, False])
def test_opening_to_programs_shows_the_same_rules_as_the_main_window(online: bool) -> None:
    text = _text(workspace_rules(replace(ASKED, network=online)))
    assert text.endswith(exec_confirm_rules(online=online))
    # 沒東西要看的，同意之後不會再問一次
    assert "沒有要你看的東西就直接開放" in text
    once = _text(workspace_rules(replace(ASKED, once=True)))
    assert ("再按一次才開放" in once, "直接開放" in once) == (True, False)
    assert "檢查" not in _text(workspace_rules(replace(ASKED, kind=WIDEN)))


def test_each_kind_says_what_it_does() -> None:
    wider = replace(ASKED, kind=WIDEN)
    assert "會停" in _text(workspace_rules(wider))
    assert "傳得出去" in _text(workspace_rules(wider))
    plain = replace(ASKED, kind=ADD, executable=False, network=False)
    assert "搬移" in _text(workspace_rules(plain))
    assert "改不了" in _text(workspace_rules(replace(plain, writable=False)))


def test_titles_and_who_sent_it() -> None:
    assert "放寬" in workspace_title(replace(ASKED, kind=WIDEN, seen=Seen(OFFLINE, "c", 0)))
    assert "放寬" not in workspace_title(ASKED)
    assert "不能開放" in workspace_title(replace(ASKED, state=STATE_NOT_OPENABLE))
    assert "請按拒絕" in workspace_intro(ASKED, "")
    assert "owner" in workspace_intro(ASKED, "owner")
    # 只有「知道了」可以按
    refused = replace(ASKED, state=STATE_NOT_OPENABLE)
    assert "請按拒絕" not in workspace_intro(refused, "owner")
    assert "owner" in workspace_intro(refused, "owner")


def test_why_it_cannot_be_opened() -> None:
    refused = replace(ASKED, state=STATE_NOT_OPENABLE, reason="overlap", near=("照片", "文件"))
    text = _text(workspace_reason(refused))
    assert refusal_text("overlap") in text
    assert "『照片』『文件』" in text
    assert PATH in text
    # 不是因為重疊的，不提旁邊有哪些
    assert "照片" not in _text(workspace_reason(replace(refused, reason="link")))


def test_the_result_says_what_it_can_do_now() -> None:
    assert workspace_done_text(OFFLINE, "") == "已開放「ComfyUI」：可以改、可以跑程式、不能上網。"
    plain = Grant("Notes", "D:\\Notes", writable=False)
    assert workspace_done_text(plain, "") == "已開放「Notes」：只能看。"


# --- 自己剛放的 Python 不用人看 ---

_CLEAN = ScanResult(PATH, 0.0, 1, (), (), (), ())


def _starter(tmp_path) -> Starter:
    starter = Starter(tmp_path, lambda _path: None)  # type: ignore[arg-type,return-value]
    starter._made = {"Lib": "", "Lib/a.pth": "aa"}
    return starter


def test_only_exactly_what_was_put_there_is_left_out(tmp_path) -> None:
    top = PYTHON_FOLDER
    scan = replace(
        _CLEAN,
        auto_run=(
            AutoRunItem(f"{top}\\Lib\\a.pth", "aa"),
            AutoRunItem(f"{top}\\Lib\\a.pth", "changed"),
            AutoRunItem(f"{top}\\Lib\\a.pth", "aa", opened=True),
            AutoRunItem(f"{top}\\Lib\\b.pth", "aa"),
            AutoRunItem("Lib\\a.pth", "aa"),
        ),
        secrets=(f"{top}\\Lib\\a.pth", f"{top}\\id_rsa", "id_rsa"),
        special_acl=(top, f"{top}\\Lib", f"{top}\\Other", f"x\\{top}"),
        odd_names=(f"{top}\\odd",),
    )
    left = without_ours(scan, _starter(tmp_path).placed)
    assert left.auto_run == scan.auto_run[1:]
    assert left.secrets == scan.secrets[1:]
    assert left.special_acl == scan.special_acl[2:]
    assert left.odd_names == scan.odd_names


def test_a_python_that_was_already_there_is_shown(tmp_path) -> None:
    scan = replace(_CLEAN, special_acl=(PYTHON_FOLDER,))
    nothing_put = Starter(tmp_path, lambda _path: None)  # type: ignore[arg-type,return-value]
    assert without_ours(scan, nothing_put.placed) == scan


@pytest.mark.parametrize("kind", ["auto_run", "secrets", "special_acl", "odd_names"])
def test_anything_found_asks_again(kind: str) -> None:
    assert not has_something(_CLEAN)
    found = (AutoRunItem("a.lnk", "x"),) if kind == "auto_run" else ("a",)
    assert has_something(replace(_CLEAN, **{kind: found}))
