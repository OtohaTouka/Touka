"""工作區設定的視窗上寫什麼（ADR-0384）：變了什麼、給誰用、要先知道的事，與要不要再按一次。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from touka_local.executable_scan import AutoRunItem, ScanResult
from touka_local.grants import Grant, Seen
from touka_local.lease import LeaseStatus
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE
from touka_local.run_text import LABEL, ODD, Piece
from touka_local.starter_python import PYTHON_FOLDER, Starter
from touka_local.view import (
    LEASE_FOLDER_OFFLINE,
    LEASE_FOLDER_PAUSED,
    LEASE_LIMITS,
    PICTURES_SEEN,
    TRAY_NOTICE_LIMIT,
    exec_confirm_rules,
    lease_confirm_text,
    refusal_text,
)
from touka_local.workspace import (
    ADD,
    EXECUTABLE,
    WIDEN,
    WorkspaceRequest,
    has_something,
    without_ours,
)
from touka_local.workspace_text import (
    LEASE_LAPSED,
    LOOK_AGAIN_NOTICE,
    LOOK_AGAIN_NOTICE_WITH_LEASE,
    about_workspace,
    confirm_label,
    lease_offer_pieces,
    left_folder_text,
    look_again_text,
    scan_title,
    too_late_text,
    workspace_done_text,
    workspace_intro,
    workspace_parts,
    workspace_reason,
    workspace_refused_text,
    workspace_rules,
    workspace_title,
)

PATH = "D:\\AI\\ComfyUI"
OFFLINE = Grant("ComfyUI", PATH, writable=True, executable=True)
PLAIN_ONE = Grant("ComfyUI", PATH, writable=False)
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
    assert rows["・裡面的程式上網：不行 → 可以"] == LABEL
    assert rows["・看裡面的檔案：可以"] != LABEL
    assert rows["・跑程式：可以"] != LABEL
    assert rows["・改裡面的東西：可以"] != LABEL
    # 重新開放時也可能變窄，一樣看得到
    online = replace(OFFLINE, network=True)
    narrower = replace(ASKED, network=False, seen=Seen(online, None, 0))
    assert "・裡面的程式上網：可以 → 不行" in _about(narrower)


def test_a_plain_folder_does_not_say_nothing_gets_out() -> None:
    """上網只管裡面的程式：一般的資料夾沒有東西擋著靈魂讀到的內容。"""
    for writable in (True, False):
        plain = replace(ASKED, kind=ADD, writable=writable, executable=False, network=False)
        assert "・看裡面的檔案：不行 → 可以" in _about(plain)
        assert "上網" not in _about(plain)
        rules = _text(workspace_rules(plain))
        assert "名稱與內容" in rules
        assert "送出去" in rules


@pytest.mark.parametrize(
    "asked",
    [
        replace(ASKED, kind=ADD, writable=False, executable=False, network=False),
        replace(ASKED, kind=ADD, writable=True, executable=False, network=False),
        ASKED,
        replace(ASKED, network=False),
    ],
)
def test_every_folder_says_pictures_leave_with_their_location(asked: WorkspaceRequest) -> None:
    """三種開放方式都看得到圖（ADR-0399），視窗上是同一句。"""
    assert _text(workspace_rules(asked)).count(PICTURES_SEEN) == 1


def test_turning_a_plain_folder_into_one_that_runs_programs_says_what_stops() -> None:
    turning = replace(ASKED, seen=Seen(PLAIN_ONE, None, 0))
    text = _text(workspace_rules(turning))
    assert "還是直接看得到裡面的檔案（不用租約）" in text
    assert "不能直接改：要改只能在裡面跑程式" in text
    # 新開放的、停用後重新開放的，本來就沒有直接改檔
    for other in (ASKED, replace(ASKED, seen=Seen(OFFLINE, None, 0))):
        assert "不能直接改" not in _text(workspace_rules(other))


@pytest.mark.parametrize("network", [True, False])
def test_every_folder_that_runs_programs_says_souls_see_the_files(network) -> None:
    """不用租約就看得到：同意之前一定要寫。"""
    text = _text(workspace_rules(replace(ASKED, network=network)))
    assert "靈魂經小幫手看得到裡面的檔案" in text
    assert "這個資料夾只有你、系統和隔離環境裡的程式能用" not in text
    # 關掉上網擋不住的那一條，兩種都要寫
    assert "靈魂看得到裡面檔案的名稱與內容" in text
    assert "經它自己的工具送出去" in text
    assert ("關掉也擋不住這一條：" in text) == network
    lines = _about(replace(ASKED, network=network))
    assert "還不能跑程式，但靈魂看得到裡面的檔案" in lines


def test_a_plain_folder_on_hold_is_not_said_to_be_in_use() -> None:
    """名單上有、現在卻用不到的（例如裡面後來有了 .git）：「現在」要照實寫。"""
    held = replace(ASKED, seen=Seen(replace(PLAIN_ONE, writable=True), None, 0), paused=True)
    text = _about(held)
    assert "這個資料夾現在暫停，靈魂用不到" in text
    assert "・看裡面的檔案：不行 → 可以" in text
    assert "・改裡面的東西：不行 → 可以" in text
    assert "停用" not in text
    assert "暫停" not in _about(replace(held, paused=False))
    # 不能照做的：名單沒有動，但不是還用得到
    refused = replace(held, kind=WIDEN, state=STATE_NOT_OPENABLE, reason="git_repo")
    reason = _text(workspace_reason(refused))
    assert "名單沒有動，這個資料夾現在暫停，靈魂用不到" in reason
    assert "原本的開放不變" not in reason


def test_reopening_a_paused_one_says_so() -> None:
    """停用的現在用不到：不能只寫「可以」，像是什麼都不會變。"""
    paused = replace(ASKED, network=False, seen=Seen(OFFLINE, None, 0))
    found = about_workspace(paused, None, following=True)
    assert [p.tag for p in found if "現在停用了" in p.shown] == [LABEL]
    assert "停用前 → 之後" in _text(found)
    assert "重新開放" in workspace_title(paused, offered=False)
    # 一般的改成可以跑程式、已經開著的放寬，都不是停用
    plain = replace(paused, seen=Seen(replace(OFFLINE, executable=False), None, 0))
    for other in (ASKED, plain, replace(paused, kind=WIDEN)):
        assert "停用" not in _about(other)
        assert "停用" not in workspace_title(other, offered=False)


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
    # 只在打開時寫一次：照它說的去開了租約，這裡不會跟著變
    for leased in (True, False):
        assert "視窗打開時，租約：" in _about(ASKED, leased=leased)


def test_a_lease_that_cannot_be_read_is_not_no_lease() -> None:
    text = _text(about_workspace(ASKED, None, following=True, unknown=True))
    assert "不確定有沒有租約" in text
    assert "還不能跑程式" not in text


def test_python_and_a_closed_internet_are_mentioned_only_when_true() -> None:
    assert "touka-python" not in _about(ASKED)
    assert "之前不能上網" not in _about(ASKED)
    text = _about(replace(ASKED, python=True, was_closed=True))
    assert "touka-python 裡）：要" in text
    assert "之前不能上網" in text
    # 重新開放停用的一定不放，按之前就知道
    again = _about(replace(ASKED, python=True, seen=Seen(OFFLINE, None, 0)))
    assert "touka-python 裡）：這次不會放" in again


@pytest.mark.parametrize("online", [True, False])
def test_opening_to_programs_shows_the_same_rules_as_the_main_window(online: bool) -> None:
    text = _text(workspace_rules(replace(ASKED, network=online)))
    assert text.endswith(exec_confirm_rules(online=online))
    # 沒東西要看的，同意之後不會再問一次
    assert "沒有要你看的東西就直接照做" in text
    once = _text(workspace_rules(replace(ASKED, once=True)))
    assert ("再按一次才照做" in once, "直接照做" in once) == (True, False)
    assert "檢查" not in _text(workspace_rules(replace(ASKED, kind=WIDEN)))


def test_each_kind_says_what_it_does() -> None:
    wider = replace(ASKED, kind=WIDEN)
    assert "會停" in _text(workspace_rules(wider))
    assert "傳得出去" in _text(workspace_rules(wider))
    # 不只資料夾裡的東西：兩種打開上網都要說
    for online in (wider, ASKED):
        assert "環境變數（常有金鑰）" in _text(workspace_rules(online))
        assert "同一個網路的其他裝置" in _text(workspace_rules(online))
    closed = _text(workspace_rules(replace(ASKED, network=False)))
    assert "常有金鑰" not in closed
    assert "同一個網路" not in closed
    plain = replace(ASKED, kind=ADD, executable=False, network=False)
    assert "搬移" in _text(workspace_rules(plain))
    assert "改不了" in _text(workspace_rules(replace(plain, writable=False)))


def test_titles_and_who_sent_it() -> None:
    wider = replace(ASKED, kind=WIDEN, seen=Seen(OFFLINE, "c", 0))
    assert "放寬" in workspace_title(wider, offered=False)
    assert "放寬" not in workspace_title(ASKED, offered=False)
    assert "不能開放" in workspace_title(replace(ASKED, state=STATE_NOT_OPENABLE), offered=False)
    # 原本就開著的：不能照做，不是不能開放
    stays = replace(ASKED, state=STATE_NOT_OPENABLE, seen=Seen(PLAIN_ONE, None, 0))
    assert "不能照做" in workspace_title(stays, offered=False)
    assert "原本的開放不變" in _text(workspace_reason(stays))
    assert "原本的開放" not in _text(workspace_reason(replace(stays, seen=ASKED.seen)))
    assert "請按拒絕" in workspace_intro(ASKED, "")
    # 專案頁也送得出來：只寫設定頁的話，會以為不是自己送的
    assert "設定頁或專案頁" in workspace_intro(ASKED, "")
    assert "owner" in workspace_intro(ASKED, "owner")
    # 只有「知道了」可以按
    refused = replace(ASKED, state=STATE_NOT_OPENABLE)
    assert "請按拒絕" not in workspace_intro(refused, "owner")
    assert "owner" in workspace_intro(refused, "owner")


@pytest.mark.parametrize("code", ["cancelled", "io_error", "open_failed", "list_changed"])
@pytest.mark.parametrize(
    ("changes", "undone"),
    [
        ({}, "沒有開放："),
        ({"seen": Seen(OFFLINE, None, 0)}, "沒有開放："),
        ({"seen": Seen(PLAIN_ONE, None, 0)}, "沒有改成可以跑程式："),
        ({"kind": WIDEN, "seen": Seen(PLAIN_ONE, None, 0)}, "沒有改："),
        ({"kind": WIDEN, "seen": Seen(OFFLINE, "c", 0)}, "沒有改："),
    ],
)
def test_what_did_not_go_through_never_says_an_open_folder_is_closed(
    code: str, changes: dict, undone: str
) -> None:
    text = workspace_refused_text(replace(ASKED, **changes), code)
    assert text.startswith(undone)
    assert text.count("沒有開放") == undone.count("沒有開放")
    assert "請從 Touka 重新送" in text
    # 設權限設到一半的，改了多少還是要說；改了的不會自己變回去，不能說不算數
    halfway = workspace_refused_text(replace(ASKED, **changes), code, "", 2)
    assert "其中 2 項" in halfway
    assert "不算數" not in halfway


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


# --- 請小幫手建資料夾（ADR-0398）---

MAKING = replace(ASKED, create=True)
THERE = replace(ASKED, create=True, there=True)


def _bold(request: WorkspaceRequest) -> str:
    found = about_workspace(request, None, following=True)
    return "".join(piece.shown for piece in found if piece.tag == LABEL)


def test_the_window_says_a_folder_will_be_made() -> None:
    assert "建一個新資料夾" in workspace_title(MAKING, offered=False)
    assert "還沒有這個資料夾" in _bold(MAKING)
    assert "建一個空的（只建這一層）" in _bold(MAKING)
    assert "已經有這個資料夾" not in _about(MAKING)
    rules = _text(workspace_rules(MAKING))
    assert "先建資料夾，再檢查一遍" in rules
    assert "檢查整個資料夾" not in rules
    # 開放之後能做什麼、會怎樣，一樣要寫
    assert rules.endswith(exec_confirm_rules(online=True))


def test_the_window_says_when_it_is_already_there() -> None:
    assert "建" not in workspace_title(THERE, offered=False)
    assert "已經有這個資料夾，不會新建" in _bold(THERE)
    assert "裡面原本的東西會一起開放" in _bold(THERE)
    assert "還沒有這個資料夾" not in _about(THERE)
    assert workspace_rules(THERE) == workspace_rules(ASKED)


def test_a_folder_nobody_asked_to_make_says_neither() -> None:
    title = workspace_title(ASKED, offered=False)
    for text in (_about(ASKED), _text(workspace_rules(ASKED)), title):
        assert "這個資料夾，不會新建" not in text
        assert "還沒有這個資料夾" not in text
        assert "先建資料夾" not in text


def test_a_place_seen_before_still_asks_twice() -> None:
    rules = _text(workspace_rules(replace(MAKING, once=True)))
    assert "再按一次才照做" in rules
    assert "正常不會再問你" not in rules


@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("not_found", "要放新資料夾的位置不存在（小幫手只建最後一層）"),
        ("not_a_folder", "那裡已經有同名的檔案"),
        ("link", "那裡已經有同名的連結"),
    ],
)
def test_why_a_new_folder_cannot_go_there(code: str, said: str) -> None:
    refused = replace(MAKING, state=STATE_NOT_OPENABLE, reason=code)
    assert said in _text(workspace_reason(refused))
    assert said not in _text(workspace_reason(replace(refused, create=False)))
    assert "不能開放" in workspace_title(refused, offered=False)
    # 其他原因照舊
    other = replace(refused, reason="exec_location")
    assert refusal_text("exec_location") in _text(workspace_reason(other))


def test_one_file_that_cannot_be_read_does_not_mean_the_folder_is_gone() -> None:
    """已經有的資料夾，裡面有一個讀不到：要說是哪一個，不能說資料夾不見了。"""
    text = workspace_refused_text(THERE, "unreadable", "secret.key")
    assert "secret.key" in text
    assert "可能剛被刪掉" not in text


def test_a_folder_that_went_away_is_said() -> None:
    """視窗說過「已經有了、不會新建」：按同意時不見了，不能只說讀不到這個位置。"""
    gone = workspace_refused_text(THERE, "unreadable")
    assert gone.startswith("沒有開放：讀不到這個資料夾：可能剛被刪掉")
    assert "請從 Touka 重新送" in gone
    usual = refusal_text("unreadable")
    assert usual not in gone
    for request, changed in ((ASKED, 0), (MAKING, 0), (THERE, 2)):
        assert usual in workspace_refused_text(request, "unreadable", "", changed)
    assert refusal_text("exists") in workspace_refused_text(THERE, "exists")


def test_what_is_left_is_written_safely() -> None:
    text = left_folder_text(PATH + "\u202egpj")
    assert PATH in text
    assert "\u202e" not in text
    assert "還沒有開放" in text
    assert "不會刪它" in text
    # 上次已經走到開放那一步的會多按一次：不說「再送就會接著做」
    assert "可能要多按一次" in text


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


# --- 順便開始租約（ADR-0398）---

WITH_LEASE = replace(ASKED, with_lease=True)
NOTE = "這次不能一起開租約：某個原因。按同意只會開放資料夾。"


def _offer(
    request: WorkspaceRequest = WITH_LEASE,
    folders: list[tuple[str, bool, bool]] | None = None,
    variables: list[str] | None = None,
    *,
    following: bool = True,
) -> list[Piece]:
    names = [] if variables is None else variables
    return lease_offer_pieces(request, folders or [], names, following=following)


def _parts(request: WorkspaceRequest, offered: tuple[Piece, ...] | None, note: str = "") -> list:
    return workspace_parts(
        request, None, unknown=False, following=True, offered=offered, lease_note=note
    )


def test_the_offer_is_a_box_of_its_own() -> None:
    """有租約那一格就一定畫得出來、一字不改；沒有的時候和沒有要求一模一樣。"""
    words = tuple(_offer())
    parts = _parts(WITH_LEASE, words)
    assert [heading for heading, _found, _lines in parts] == [
        "",
        "開放之前要知道的事：",
        "7 天的租約：",
    ]
    assert parts[2][1] == list(words)
    assert _parts(WITH_LEASE, None) == _parts(ASKED, None)
    assert len(_parts(ASKED, None)) == 2
    refused = replace(WITH_LEASE, state=STATE_NOT_OPENABLE, reason="not_found")
    assert len(_parts(refused, None)) == 1


def test_the_offer_keeps_every_fact_of_the_tray_confirm() -> None:
    """人在這裡按同意，看到的不能比系統匣那個確認框少。"""
    text = _text(_offer(variables=["OPENAI_API_KEY"]))
    assert LEASE_LIMITS in text
    for fact in ("7 天", "這 7 天裡新開放的也算", "像金鑰或密碼（只看名稱，沒有讀內容）"):
        assert fact in text
        assert fact in lease_confirm_text([], ["OPENAI_API_KEY"], replacing=False)
    assert "隨時可以" in text and "收回" in text
    assert "・OPENAI_API_KEY\n" in text
    assert "先按「拒絕」" in text


def test_the_offer_lists_everything_in_full() -> None:
    """這裡捲得動：不像確認框只列 5 個、路徑截短。"""
    long = "D:\\" + "\\".join(["很長的資料夾名稱"] * 30)
    folders = [(f"D:\\Run{n}", True, True) for n in range(6)] + [(long, False, False)]
    names = [f"KEY_{n}" for n in range(12)]
    text = _text(_offer(folders=folders, variables=names))
    for path, _usable, _network in folders:
        assert f"・{path}" in text
    assert f"・{long}{LEASE_FOLDER_OFFLINE}{LEASE_FOLDER_PAUSED}" in text
    for name in names:
        assert f"・{name}\n" in text
    assert "另外還有" not in text


@pytest.mark.parametrize("listed", [PATH, PATH.lower()])
def test_the_folder_being_opened_is_listed_once(listed: str) -> None:
    """重新開放停用的：名單上也有它，寫的是這次之後的樣子。"""
    folders = [(listed, False, False), ("D:\\Other", True, True)]
    text = _text(_offer(folders=folders))
    assert text.lower().count(PATH.lower()) == 1
    assert f"・{PATH}（這次要開放的）\n・D:\\Other\n" in text
    offline = _text(_offer(replace(WITH_LEASE, network=False)))
    assert f"・{PATH}（這次要開放的）{LEASE_FOLDER_OFFLINE}\n" in offline


def test_odd_characters_in_the_offer_stand_out() -> None:
    odd = replace(WITH_LEASE, folder="D:\\A\u0406")
    for found in (_offer(odd), _offer(folders=[("D:\\B\u0406", True, True)])):
        assert any(piece.tag == ODD and "\u0406" in piece.shown for piece in found)
    named = _text(_offer(variables=["KEY\u202e"]))
    assert "\u202e" not in named


def test_names_that_cannot_be_read_are_said() -> None:
    found = lease_offer_pieces(WITH_LEASE, [], None, following=True)
    assert "讀不到環境變數的名稱" in _text(found)
    assert "像金鑰或密碼（" not in _text(_offer(variables=["Path"]))


def test_the_offer_says_whether_commands_are_asked() -> None:
    for following, said, other in (
        (True, "Touka 放行的指令不會再問你。", "每個指令都會跳視窗問你。"),
        (False, "每個指令都會跳視窗問你。", "Touka 放行的指令不會再問你。"),
    ):
        found = _offer(following=following)
        assert next(piece for piece in found if said in piece.shown).tag == LABEL
        assert other not in _text(found)


def test_an_offer_and_no_lease_are_never_said_together() -> None:
    """寫了「會開始租約」就不能又寫「沒有租約、還不能跑程式」。"""
    offered = _text(about_workspace(WITH_LEASE, None, following=True, offered=True))
    assert "見下面「7 天的租約」" in offered
    assert "租約：沒有" not in offered
    assert "還不能跑程式" not in offered
    assert "見下面「7 天的租約」" not in _about(WITH_LEASE)


def test_a_lease_that_cannot_be_offered_says_why() -> None:
    found = about_workspace(WITH_LEASE, None, following=True, lease_note=NOTE)
    assert next(piece for piece in found if NOTE in piece.shown).tag == LABEL
    assert "還不能跑程式" in _text(found)
    assert _parts(WITH_LEASE, None, NOTE)[0][1] == found


def test_only_an_offer_puts_the_lease_in_the_title_and_the_second_press() -> None:
    turning = replace(WITH_LEASE, seen=Seen(PLAIN_ONE, None, 0))
    assert workspace_title(WITH_LEASE, offered=True) == "開放資料夾並開始 7 天租約"
    assert workspace_title(turning, offered=True) == "把資料夾改成可以跑程式，並開始 7 天租約"
    refused = replace(WITH_LEASE, state=STATE_NOT_OPENABLE)
    for title in (
        workspace_title(WITH_LEASE, offered=False),
        workspace_title(refused, offered=True),
        scan_title(offered=False),
        confirm_label(offered=False),
        look_again_text(299, offered=False),
        LOOK_AGAIN_NOTICE,
    ):
        assert "租約" not in title
    for title in (
        scan_title(offered=True),
        confirm_label(offered=True),
        look_again_text(299, offered=True),
        LOOK_AGAIN_NOTICE_WITH_LEASE,
    ):
        assert "開始 7 天" in title
    assert "4:59" in look_again_text(299, offered=True)
    assert "不會一起開始租約" in LEASE_LAPSED


@pytest.mark.parametrize("asked", [False, True])
def test_what_did_not_open_did_not_start_a_lease_either(asked: bool) -> None:
    request = replace(ASKED, with_lease=asked)
    gone = replace(request, create=True, there=True)
    for text in (
        workspace_refused_text(request, "cancelled"),
        workspace_refused_text(gone, "unreadable"),
        too_late_text(request),
    ):
        assert ("這次也沒有開始租約。" in text) == asked


def test_the_lease_comes_before_why_python_is_missing() -> None:
    """通知太長時截的是後面。"""
    text = workspace_done_text(OFFLINE, "Python 沒有放成。", "7 天的租約也開始了。")
    assert text.endswith("不能上網。7 天的租約也開始了。Python 沒有放成。")
    assert workspace_done_text(OFFLINE, "") == "已開放「ComfyUI」：可以改、可以跑程式、不能上網。"
    assert len(LOOK_AGAIN_NOTICE_WITH_LEASE) <= TRAY_NOTICE_LIMIT
