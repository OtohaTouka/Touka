"""工作區設定的視窗上寫什麼（ADR-0384）。路徑與靈魂的名稱是 Touka 送來的，不一定可信。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from touka_local.paths import same_path
from touka_local.run_text import LABEL, PLAIN, Piece, pieces
from touka_local.view import (
    EXEC_ALSO_REACHED,
    EXEC_ALSO_SENT,
    EXEC_CONFIRM_LABEL,
    LEASE_FOLDER_OFFLINE,
    LEASE_FOLDER_PAUSED,
    LEASE_LIMITS,
    LEASE_NO_NAMES,
    OPEN_INTRO,
    OPEN_NOT_OPENABLE_TITLE,
    OPEN_SENT_PATH_LABEL,
    OPEN_WRITABLE_WARNING,
    PICTURES_SEEN,
    display_safe,
    exec_confirm_rules,
    key_like_names,
    lease_status_text,
    open_stopped_text,
    refusal_text,
    requester_text,
)
from touka_local.workspace import EXECUTABLE, WIDEN

if TYPE_CHECKING:
    from touka_local.grants import Grant
    from touka_local.lease import LeaseStatus
    from touka_local.workspace import WorkspaceRequest

AGREE: Final = "同意"
SEND_AGAIN: Final = "要做的話，請從 Touka 重新送。"
LOOK_AGAIN_NOTICE: Final = "資料夾檢查完了，請看過清單，再按一次才會照做。"
# 順便開始租約的（ADR-0398）：還開得成的時候才用這一組字
LOOK_AGAIN_NOTICE_WITH_LEASE: Final = (
    "資料夾檢查完了，請看過清單，再按一次才會照做，並開始 7 天的租約。"
)
LEASE_LAPSED: Final = (
    "這次不會一起開始租約了：隔太久，或等的時候租約有變動。做完會寫怎麼開。"
)
LEASE_UNSURE: Final = "不確定租約有沒有開始，請看主視窗的租約那一列。"
_RESULT_TITLE: Final = "照 Touka 送來的設定開放資料夾"
_TOO_LATE: Final = f"太久沒有按，沒有照做。{SEND_AGAIN}"
_LOOK_AGAIN: Final = "檢查完了。請看完清單，再按一次才會照做{also}（{left} 後自動取消）。"
_ALSO_LEASE: Final = "，同時開始 7 天的租約"
_NEITHER: Final = "這次也沒有開始租約。"
_CONFIRM_WITH_LEASE: Final = "確認開放，並開始 7 天租約"
_TITLE_WITH_LEASE: Final = "開放資料夾並開始 7 天租約"
_TITLE_TURNS_WITH_LEASE: Final = "把資料夾改成可以跑程式，並開始 7 天租約"
_LEASE_BOX: Final = "7 天的租約："
_SEE_LEASE_BOX: Final = (
    "同意之後，資料夾開放好就開始 7 天的租約，見下面「7 天的租約」那一格。"
)
_LEASE_COVERS: Final = (
    "開始之後 7 天內，靈魂可以透過 Touka，在你開放成「可以跑程式」的資料夾裡跑程式，"
    "這 7 天裡新開放的也算。\n\n"
)
_THIS_ONE: Final = "（這次要開放的）"
_LEASE_NAMES: Final = (
    "\n\n環境變數裡，這些名稱像金鑰或密碼（只看名稱，沒有讀內容）："
)
_LEASE_NAMES_THEN: Final = "\n是的話，先按「拒絕」，移到別的地方再送一次。"
_LEASE_ENDS: Final = (
    "\n\n7 天後自動結束，隨時可以從右下角小幫手圖示或 Touka 的設定頁收回。"
    "按了同意之後，在它做完之前又按取消、關掉視窗、全部停止或結束小幫手，租約就不會開始。"
)
_TITLE_NEW: Final = "Touka 想請你開放一個資料夾"
_TITLE_WIDER: Final = "Touka 想請你放寬一個已經開放的資料夾"
_TITLE_AGAIN: Final = "Touka 想請你重新開放一個停用的資料夾"
_TITLE_STAYS: Final = "Touka 送來的設定，這個資料夾不能照做"
_TITLE_CREATE: Final = "Touka 想請你建一個新資料夾並開放"
_NEW_FOLDER: Final = (
    "還沒有這個資料夾：按同意之後，小幫手才會建一個空的（只建這一層），再開放。"
)
_THERE: Final = "已經有這個資料夾，不會新建。裡面原本的東西會一起開放。"
_THERE_GONE: Final = "讀不到這個資料夾：可能剛被刪掉或改名，或沒有權限"
# 要新建的：同樣的代碼，說的是上一層或同名的東西（ADR-0398）
_NEW_REASONS: Final = {
    "not_found": (
        "要放新資料夾的位置不存在（小幫手只建最後一層）。請先建好那個位置，或換一個已經有的"
    ),
    "not_a_folder": "要放新資料夾的位置不是資料夾，或那裡已經有同名的檔案",
    "link": (
        "要放新資料夾的位置有連結或雲端佔位檔，或那裡已經有同名的連結，為了安全不能使用。"
        "請換一個名稱或位置"
    ),
}
_PAUSED: Final = "這個資料夾現在停用了，靈魂用不到。同意之後會重新開放。"
_ON_HOLD: Final = "這個資料夾現在暫停，靈魂用不到"
_SOULS_SHOWN: Final = 10
_WAS_CLOSED: Final = "這裡之前不能上網，這次會打開。"
_ONCE: Final = (
    "這裡曾經可以跑程式（或紀錄讀不懂）：同意之後會先檢查，你看過清單、再按一次才照做。\n\n"
)
_SOULS_NOT_SAID: Final = (
    "\n這次沒有說。以前在 Touka 選過的靈魂和專案，同意之後就用得到；沒選過的要到 Touka 選"
)
_LOOKS: Final = (
    "同意之後會先檢查整個資料夾：沒有要你看的東西就直接照做，有的話會列出來，請你再按一次。\n\n"
)
_LOOKS_NEW: Final = (
    "同意之後會先建資料夾，再檢查一遍：正常不會再問你；"
    "找到要你看的東西會列出來，請你再按一次。\n\n"
)
_ONLINE: Final = (
    "・同意之後，正在這個資料夾裡跑的程式會停，等你按的指令也會收掉。\n"
    "・之後裡面的程式可以上網，裡面的東西也就傳得出去：重要的檔案先搬走。\n"
    f"・{EXEC_ALSO_SENT}\n"
    f"・{EXEC_ALSO_REACHED}\n"
    "・不需要了，可以在 Touka 的設定頁關掉。"
)
_SEES: Final = (
    "靈魂看得到裡面檔案的名稱與內容，讀到的可能經它自己的工具送出去，小幫手擋不到。"
    f"{PICTURES_SEEN}\n"
)
_READ_ONLY: Final = "只能看：靈魂改不了裡面的東西。"
_TURNS: Final = (
    "改成可以跑程式之後，靈魂還是直接看得到裡面的檔案（不用租約），"
    "但不能直接改：要改只能在裡面跑程式，那就要有租約。"
    "要改回來，得先拿掉這個資料夾，再重新開放。\n\n"
)
_PYTHON: Final = "放一份 Python（在 touka-python 裡）："
_PYTHON_NEW: Final = "要。已經有的不動，放不了也照樣開放"
_PYTHON_AGAIN: Final = "這次不會放。要放的話，先拿掉這個資料夾，再重新開放"
_LEASE_UNKNOWN: Final = "現在讀不到租約檔，不確定有沒有租約。有的話，開放後馬上就能跑程式。"
_NO_LEASE: Final = "沒有租約的話，開放了也還不能跑程式，但靈魂看得到裡面的檔案。"
_ASKS_LESS: Final = "Touka 放行的指令不會再問你。"
_ASKS_ALL: Final = "每個指令都會跳視窗問你。"


def workspace_title(request: WorkspaceRequest, *, offered: bool) -> str:
    """大標題。``offered`` 是這個視窗上有 7 天租約那一格。"""
    if not request.openable:
        return _TITLE_STAYS if request.stays else OPEN_NOT_OPENABLE_TITLE
    if offered:
        return _TITLE_TURNS_WITH_LEASE if request.turns else _TITLE_WITH_LEASE
    if request.reopens:
        return _TITLE_AGAIN
    if request.builds:
        return _TITLE_CREATE
    return _TITLE_NEW if request.seen.grant is None else _TITLE_WIDER


def workspace_intro(request: WorkspaceRequest, requester: str) -> str:
    """標題底下：不是自己送的就按拒絕（只有「知道了」的不說），與誰送的。"""
    lines = [OPEN_INTRO] * request.openable + [requester_text(requester)] * bool(requester)
    return "\n".join(lines)


def scan_title(*, offered: bool) -> str:
    """同意之後那個視窗的標題。"""
    return _TITLE_WITH_LEASE if offered else _RESULT_TITLE


def confirm_label(*, offered: bool) -> str:
    """第二次要按的那個鍵。"""
    return _CONFIRM_WITH_LEASE if offered else EXEC_CONFIRM_LABEL


def look_again_text(left: int, *, offered: bool) -> str:
    """檢查完了，等人再按一次。"""
    also = _ALSO_LEASE if offered else ""
    return _LOOK_AGAIN.format(left=f"{left // 60}:{left % 60:02d}", also=also)


def too_late_text(request: WorkspaceRequest) -> str:
    """第二次等太久。"""
    return _TOO_LATE + _NEITHER * request.with_lease


def workspace_parts(
    request: WorkspaceRequest,
    lease: LeaseStatus | None,
    *,
    unknown: bool,
    following: bool,
    offered: tuple[Piece, ...] | None,
    lease_note: str,
) -> list[tuple[str, list[Piece], int]]:
    """視窗上的每一格（標題、內容、幾行高）。

    ``offered`` 是順便開始租約那一格的字（``lease_offer_pieces``），有就照原樣畫；
    ``lease_note`` 是要求了卻不能一起開的原因。
    """
    if not request.openable:
        return [("", workspace_reason(request), 8)]
    about = about_workspace(
        request,
        lease,
        following=following,
        unknown=unknown,
        offered=offered is not None,
        lease_note=lease_note,
    )
    rules = ("開放之前要知道的事：", workspace_rules(request))
    if offered is None:
        return [("", about, 14), (*rules, 10)]
    return [("", about, 9), (*rules, 7), (_LEASE_BOX, list(offered), 9)]


def lease_offer_pieces(
    request: WorkspaceRequest,
    folders: list[tuple[str, bool, bool]],
    variables: list[str] | None,
    *,
    following: bool,
) -> list[Piece]:
    """順便開始租約那一格（ADR-0398）：系統匣確認框說的都要有。這裡捲得動，全部列、不截短。

    ``folders`` 是名單上可以跑程式的（路徑、現在能不能用、能不能上網）；``variables`` 是全部的
    環境變數名稱，讀不到是 None。
    """
    opening = request.folder or request.path
    found = [
        Piece(PLAIN, "", _LEASE_COVERS),
        Piece(LABEL, "", _ASKS_LESS if following else _ASKS_ALL),
        Piece(PLAIN, "", "\n\n會涵蓋的資料夾：\n・"),
        *pieces(opening),
        Piece(LABEL, "", _THIS_ONE),
        Piece(PLAIN, "", LEASE_FOLDER_OFFLINE * (not request.network) + "\n"),
    ]
    for path, usable, network in folders:
        if same_path(path, opening):
            continue
        marks = LEASE_FOLDER_OFFLINE * (not network) + LEASE_FOLDER_PAUSED * (not usable)
        found += [Piece(PLAIN, "", "・"), *pieces(path), Piece(PLAIN, "", f"{marks}\n")]
    found.append(Piece(PLAIN, "", f"\n{LEASE_LIMITS}"))
    if variables is None:
        found.append(Piece(PLAIN, "", LEASE_NO_NAMES))
    elif names := key_like_names(variables):
        found.append(Piece(PLAIN, "", _LEASE_NAMES))
        for name in names:
            found += [Piece(PLAIN, "", "\n・"), *pieces(name)]
        found.append(Piece(PLAIN, "", _LEASE_NAMES_THEN))
    return [*found, Piece(PLAIN, "", _LEASE_ENDS)]


def _change(label: str, before: bool, after: bool) -> Piece:
    """一項設定；有變的用粗體。"""
    now, then = (("可以" if on else "不行") for on in (before, after))
    changes = before != after
    return Piece(LABEL if changes else PLAIN, "", f"\n・{label}：{now}{f' → {then}' * changes}")


def about_workspace(
    request: WorkspaceRequest,
    lease: LeaseStatus | None,
    *,
    following: bool,
    unknown: bool = False,
    offered: bool = False,
    lease_note: str = "",
) -> list[Piece]:
    """哪個資料夾、會變成怎樣、給誰用。``unknown`` 是租約檔讀不到。

    ``offered``、``lease_note`` 見 ``workspace_parts``。
    """
    grant = request.seen.grant
    before = (False,) * 4
    if grant is not None and not request.paused:
        before = (True, grant.writable, grant.executable, grant.network)
    after = (True, request.writable, request.executable, request.network)
    # 上網只管裡面的程式：一般的資料夾寫「不行」，會讓人以為內容出不去
    names = ("看裡面的檔案", "改裡面的東西", "跑程式", "裡面的程式上網")[: 3 + request.executable]
    python = _PYTHON + (_PYTHON_AGAIN if request.reopens else _PYTHON_NEW)
    found = [
        Piece(LABEL, "", "哪個資料夾：\n"),
        *pieces(request.folder or request.path),
        *(Piece(LABEL, "", f"\n\n{_NEW_FOLDER}") for _ in range(request.builds)),
        *(Piece(LABEL, "", f"\n\n{_THERE}") for _ in range(request.there)),
        *(Piece(LABEL, "", f"\n\n{_PAUSED}") for _ in range(request.reopens)),
        *(Piece(LABEL, "", f"\n\n{_ON_HOLD}。") for _ in range(request.paused)),
        Piece(LABEL, "", f"\n\n靈魂的權限（{'停用前' if request.reopens else '現在'} → 之後）："),
        *(_change(*row) for row in zip(names, before, after, strict=False)),
        *(Piece(LABEL, "", f"\n・{python}") for _ in range(request.python)),
        *(Piece(LABEL, "", f"\n{_WAS_CLOSED}") for _ in range(request.was_closed)),
        Piece(LABEL, "", "\n\n給哪些靈魂用（Touka 說的，之後在 Touka 改，不會再問這裡）："),
        *_souls(request.souls),
    ]
    if request.executable and offered:
        found.append(Piece(PLAIN, "", f"\n\n{_SEE_LEASE_BOX}"))
    elif request.executable:
        text = _LEASE_UNKNOWN if unknown else f"{lease_status_text(lease)}{_NO_LEASE}"
        if lease is not None:
            text = f"{lease_status_text(lease)}。{_ASKS_LESS if following else _ASKS_ALL}"
        # 只寫一次：視窗開著時去開了租約，這裡不會跟著變
        found.append(Piece(PLAIN, "", f"\n\n視窗打開時，{text}"))
        found += [Piece(LABEL, "", f"\n{lease_note}")] * bool(lease_note)
    return found


def _souls(souls: tuple[str, ...]) -> list[Piece]:
    if not souls:
        # Touka 照位置記著以前選過的（ADR-0376）：不能說成沒有人用得到
        return [Piece(PLAIN, "", _SOULS_NOT_SAID)]
    found: list[Piece] = []
    for soul in souls[:_SOULS_SHOWN]:
        found += [Piece(PLAIN, "", "\n・"), *pieces(soul)]
    if more := len(souls) - _SOULS_SHOWN:
        found += [Piece(PLAIN, "", f"\n…另外還有 {more} 個")] * (more > 0)
    return found


def workspace_rules(request: WorkspaceRequest) -> list[Piece]:
    """按同意之前要知道的事。"""
    if request.kind == EXECUTABLE:
        text = _TURNS * request.turns + exec_confirm_rules(online=request.network)
    elif request.kind == WIDEN and request.executable:
        text = _ONLINE
    else:
        text = _SEES + (OPEN_WRITABLE_WARNING if request.writable else _READ_ONLY)
    looks = _LOOKS_NEW if request.builds else _LOOKS * request.walks
    first = _ONCE if request.once else looks
    return [Piece(PLAIN, "", f"{first}{text}")]


def workspace_reason(request: WorkspaceRequest) -> list[Piece]:
    """為什麼不能開放，與 Touka 送來的路徑。"""
    near = "".join(f"『{display_safe(name)}』" for name in request.near)
    beside = f"（{near}）" if near and request.reason == "overlap" else ""
    stays = "。原本的開放不變" if request.stays else ""
    if request.paused:
        stays = f"。名單沒有動，{_ON_HOLD}"
    code = request.reason or ""
    why = (_NEW_REASONS.get(code) if request.create else None) or refusal_text(code)
    return [
        Piece(LABEL, "", f"{why}{beside}{stays}"),
        Piece(PLAIN, "", f"\n\n{OPEN_SENT_PATH_LABEL}\n"),
        *pieces(request.path),
    ]


def workspace_refused_text(
    request: WorkspaceRequest, code: str, detail: str = "", changed: int = 0
) -> str:
    """沒有做成。本來就開著的，不能說成沒有開放；也不說它還開著，可能剛好在 Touka 拿掉了。"""
    neither = _NEITHER * request.with_lease
    undone = "沒有開放"
    if request.stays:
        undone = "沒有改成可以跑程式" if request.turns else "沒有改"
    if request.there and code == "unreadable" and not changed and not detail:
        # 視窗說過已經有了、不會新建：現在不見了。說得出是哪一個檔的，是它裡面有讀不到的
        return f"{undone}：{_THERE_GONE}。\n{SEND_AGAIN}{neither}"
    return f"{open_stopped_text(code, detail, changed, undone)}\n{SEND_AGAIN}{neither}"


def left_folder_text(path: str) -> str:
    """剛建好、沒有開成的資料夾（ADR-0398）。不保證再送一定接得下去。"""
    return (
        f"剛建的資料夾留在 {display_safe(path)}，還沒有開放，小幫手不會刪它。"
        "之後用同一個名稱再送，可能要多按一次確認；不要了就自己刪掉。"
    )


def gone_again_text(grant: Grant, lease: str) -> str:
    """開放之後、租約有結果之前，又從名單拿掉了。"""
    return f"「{display_safe(grant.name)}」又從名單拿掉了，現在不能用。{lease}"


def workspace_done_text(grant: Grant, note: str, lease: str = "") -> str:
    """做好了。``note`` 是為什麼沒有放 Python，``lease`` 是順便開的租約怎麼樣了。"""
    able = ["可以改" if grant.writable else "只能看"]
    if grant.executable:
        able += ["可以跑程式", "可以上網" if grant.network else "不能上網"]
    return f"已開放「{display_safe(grant.name)}」：{'、'.join(able)}。{lease}{note}"
