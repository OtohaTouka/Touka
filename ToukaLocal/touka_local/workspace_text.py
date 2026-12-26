"""工作區設定的視窗上寫什麼（ADR-0383）。路徑與靈魂的名稱是 Touka 送來的，不一定可信。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from touka_local.run_text import LABEL, PLAIN, Piece, pieces
from touka_local.view import (
    OPEN_INTRO,
    OPEN_NOT_OPENABLE_TITLE,
    OPEN_SENT_PATH_LABEL,
    OPEN_WRITABLE_WARNING,
    display_safe,
    exec_confirm_rules,
    lease_status_text,
    refusal_text,
    requester_text,
)
from touka_local.workspace import EXECUTABLE, WIDEN

if TYPE_CHECKING:
    from touka_local.grants import Grant
    from touka_local.lease import LeaseStatus
    from touka_local.workspace import WorkspaceRequest

AGREE: Final = "同意"
RESULT_TITLE: Final = "照 Touka 送來的設定開放資料夾"
SEND_AGAIN: Final = "要做的話，請從 Touka 重新送。"
TOO_LATE: Final = f"太久沒有按，沒有照做。{SEND_AGAIN}"
LOOK_AGAIN: Final = "檢查完了。請看完清單，再按一次才會開放（{left} 後自動取消）。"
LOOK_AGAIN_NOTICE: Final = "資料夾檢查完了，有東西要你看過、再按一次才會開放。"
_TITLE_NEW: Final = "Touka 想請你開放一個資料夾"
_TITLE_WIDER: Final = "Touka 想請你放寬一個已經開放的資料夾"
_TITLE_AGAIN: Final = "Touka 想請你重新開放一個停用的資料夾"
_PAUSED: Final = "這個資料夾現在停用了，靈魂用不到。同意之後會重新開放。"
_SOULS_SHOWN: Final = 10
_WAS_CLOSED: Final = "這裡之前關掉過上網，這次會打開。"
_ONCE: Final = (
    "這裡曾經可以跑程式（或紀錄讀不懂）：同意之後會先檢查，你看過清單、再按一次才開放。\n\n"
)
_SOULS_NOT_SAID: Final = (
    "\n這次沒有說。以前在 Touka 選過的靈魂和專案，同意之後就用得到；沒選過的要到 Touka 選"
)
_LOOKS: Final = (
    "同意之後會先檢查整個資料夾：沒有要你看的東西就直接開放，有的話會列出來，請你再按一次。\n\n"
)
_ONLINE: Final = (
    "・同意之後，正在這個資料夾裡跑的程式會停，等你按的指令也會收掉。\n"
    "・之後裡面的程式可以上網，裡面的東西也就傳得出去：重要的檔案先搬走。\n"
    "・不需要了，可以在 Touka 的設定頁關掉。"
)
_READ_ONLY: Final = "靈魂看得到裡面檔案的名稱與內容，改不了。"
_PYTHON: Final = "放一份 Python（在 touka-python 裡）：要。已經有的不動，放不了也照樣開放"
_NO_LEASE: Final = "沒有租約的話，開放了也還不能跑程式。"
_ASKS_LESS: Final = "Touka 放行的指令不會再問你。"
_ASKS_ALL: Final = "每個指令都會跳視窗問你。"


def workspace_title(request: WorkspaceRequest) -> str:
    """大標題。"""
    if not request.openable:
        return OPEN_NOT_OPENABLE_TITLE
    if request.reopens:
        return _TITLE_AGAIN
    return _TITLE_NEW if request.seen.grant is None else _TITLE_WIDER


def workspace_intro(request: WorkspaceRequest, requester: str) -> str:
    """標題底下：不是自己送的就按拒絕（只有「知道了」的不說），與誰送的。"""
    lines = [OPEN_INTRO] * request.openable + [requester_text(requester)] * bool(requester)
    return "\n".join(lines)


def _change(label: str, before: bool, after: bool) -> Piece:
    """一項設定；有變的用粗體。"""
    now, then = (("可以" if on else "不行") for on in (before, after))
    changes = before != after
    return Piece(LABEL if changes else PLAIN, "", f"\n・{label}：{now}{f' → {then}' * changes}")


def about_workspace(
    request: WorkspaceRequest, lease: LeaseStatus | None, *, following: bool
) -> list[Piece]:
    """哪個資料夾、會變成怎樣、給誰用。"""
    grant = request.seen.grant
    before = (grant.writable, grant.executable, grant.network) if grant else (False, False, False)
    after = (request.writable, request.executable, request.network)
    names = ("改裡面的東西", "跑程式", "上網")
    found = [
        Piece(LABEL, "", "哪個資料夾：\n"),
        *pieces(request.folder or request.path),
        *(Piece(LABEL, "", f"\n\n{_PAUSED}") for _ in range(request.reopens)),
        Piece(LABEL, "", f"\n\n靈魂的權限（{'停用前' if request.reopens else '現在'} → 之後）："),
        *(_change(*row) for row in zip(names, before, after, strict=True)),
        *(Piece(LABEL, "", f"\n・{_PYTHON}") for _ in range(request.python)),
        *(Piece(LABEL, "", f"\n{_WAS_CLOSED}") for _ in range(request.was_closed)),
        Piece(LABEL, "", "\n\n給哪些靈魂用（Touka 說的，之後在 Touka 改，不會再問這裡）："),
        *_souls(request.souls),
    ]
    if request.executable:
        asks = _ASKS_LESS if following else _ASKS_ALL
        text = (
            f"\n\n{lease_status_text(lease)}{'。' if lease else ''}{asks if lease else _NO_LEASE}"
        )
        found.append(Piece(PLAIN, "", text))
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
        text = exec_confirm_rules(online=request.network)
    elif request.kind == WIDEN and request.executable:
        text = _ONLINE
    else:
        text = OPEN_WRITABLE_WARNING if request.writable else _READ_ONLY
    first = _ONCE if request.once else _LOOKS * request.walks
    return [Piece(PLAIN, "", f"{first}{text}")]


def workspace_reason(request: WorkspaceRequest) -> list[Piece]:
    """為什麼不能開放，與 Touka 送來的路徑。"""
    near = "".join(f"『{display_safe(name)}』" for name in request.near)
    beside = f"（{near}）" if near and request.reason == "overlap" else ""
    return [
        Piece(LABEL, "", f"{refusal_text(request.reason or '')}{beside}"),
        Piece(PLAIN, "", f"\n\n{OPEN_SENT_PATH_LABEL}\n"),
        *pieces(request.path),
    ]


def workspace_done_text(grant: Grant, note: str) -> str:
    """做好了。``note`` 是為什麼沒有放 Python。"""
    able = ["可以改" if grant.writable else "只能看"]
    if grant.executable:
        able += ["可以跑程式", "可以上網" if grant.network else "不能上網"]
    return f"已開放「{display_safe(grant.name)}」：{'、'.join(able)}。{note}"
