"""一則存下的訊息算不算某個人「親口說的」（第二批 PR-B0；純函式，禁令 18）.

只有一種來源：那個人從網頁輸入框送出、開始那一輪的交易裡，伺服器寫下的送出紀錄
（``utils/sent_messages_db.py``），而且那一則現在的文字和紀錄一字不差。對話樹怎麼存、怎麼整理、
誰最後存，一律不用來判斷；沒有紀錄的一律不算任何人說的。一句話的效力只認說那句話時的專案世代
（專案編號與 ``scope_token``），每次用到都和現在的比。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, TypeGuard

if TYPE_CHECKING:
    from src.utils.user_intent import AttendedIntent

# dispatcher 在開始一輪之後寫進 ctx 的鍵；請求本文進不了 ctx，子代理與群聊成員沒有它
SENT_STATE_KEY: Final = "sent_message_state"


@dataclass(frozen=True)
class SentState:
    """這一輪那則的送出紀錄，和開始那一輪時比對的結果；只由 ``admit_ui_stream`` 建立."""

    author_user_id: str
    content_matches: bool  # 那則現在的文字和紀錄相同
    project_id: str | None  # 說那句話時的專案世代
    scope_token: str | None
    seq: int
    edit_root_node_id: str  # 編輯鏈最早那一則
    written_now: bool  # 紀錄是這一輪寫的（重新產生沿用原本那則時是 False）
    is_latest: bool  # 這段對話裡，同一個人的全部紀錄中最新的一筆
    # 以下和上面同一個交易、同一棵樹算好：審查員看到的話和核對的話是同一份，之後不再讀對話
    has_attachment: bool = False  # 那則另外夾了檔案或圖片（審查員看不到）
    intent: AttendedIntent | None = None  # 不是他自己的對話、點對話裡的東西送出的就沒有
    earlier: tuple[OwnMessage, ...] = ()  # 這之前他親口說的、請得了審查員看的，新的在前
    # 審查本機指令看的（ADR-0353）：這之前他說過的話審查員全部看得到的那一段，新的在前。None＝這一輪
    # 那則之後他又說過看不到的話，或沒有原意
    unbroken: tuple[OwnMessage, ...] | None = None
    missing_earlier: bool = True  # 更早還有上面沒列的話


@dataclass(frozen=True)
class OwnMessage:
    """一則有送出紀錄、文字沒變的話：伺服器存的完整原文，和說那句話時的專案世代.

    太長的不會變成這個型別：看不到全文，就不知道有沒有限制或例外。夾了附件的同理，不能當依據。
    """

    node_id: str
    root_node_id: str  # 編輯鏈最早那一則
    seq: int
    project_id: str | None
    scope_token: str | None
    text: str
    has_attachment: bool = False  # 檔案或圖片存在節點的另一個欄位，不在文字裡


@dataclass(frozen=True)
class ProjectScopeNow:
    """這段對話現在的專案世代（每次用到都重讀）."""

    project_id: str
    scope_token: str | None
    folder_matches: bool  # 資料夾和換記號那一刻相同；舊版本換過資料夾時不會換記號


def content_fingerprint(content: Any) -> str | None:
    """文字的指紋；不是字串回 None（不寫紀錄、也比不上任何紀錄）."""
    if not isinstance(content, str):
        return None
    return hashlib.sha256(content.encode("utf-8", "surrogatepass")).hexdigest()


def in_current_scope(state: SentState | OwnMessage, scope: ProjectScopeNow | None) -> bool:
    """說那句話時的專案世代就是現在的；沒有專案、記號是空的、資料夾對不上都不算."""
    return (
        scope is not None
        and scope.folder_matches
        and bool(scope.scope_token)
        and state.project_id == scope.project_id
        and state.scope_token == scope.scope_token
    )


def said_by(state: object, requester_id: str) -> TypeGuard[SentState]:
    """這一輪那則是不是請求者自己說的（不看專案）.

    這一輪沒有寫新紀錄的（重新產生沿用原本那則），要是他在這段對話最新的一筆才算：不然別人把他
    很久以前的一句話搬到最後、再誘他按重新產生，就能讓那句話重新生效。
    """
    return (
        isinstance(state, SentState)
        and bool(requester_id)
        and state.author_user_id == requester_id
        and state.content_matches
        and (state.written_now or state.is_latest)
    )


def latest_usable(state: object, requester_id: str, scope: ProjectScopeNow | None) -> bool:
    """這一輪那則是請求者自己說的，而且說那句話時的專案世代就是現在的."""
    return said_by(state, requester_id) and in_current_scope(state, scope)
