"""從設定頁送出、還沒做完的那一份工作區設定，和這次勾的靈魂（ADR-0384）.

只放記憶體、一次一件，**不算數**：誰能用哪個資料夾只看名單檔（``local_folder_souls``）。小幫手做好、
``local_workspaces`` 存進名單檔之後才算。Touka 重開就沒了，那時要自己在那一列挑。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal

from src.services.local_bridge import CODE_RESULT_UNKNOWN
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from src.models.local_bridge import (
        LocalWorkspaceRequest,
        LocalWorkspaceResult,
        WorkspaceLease,
    )

# 小幫手每 30 秒回報一次；這麼久沒有新消息就說不確定
QUIET_SECONDS: Final = 75.0
# 有結果、或不確定的留這麼久給人看
KEEP_SECONDS: Final = 30 * 60.0

WishState = Literal["asking", "checking", "done", "not_done", "unsure"]


@dataclass
class Wish:
    """一份送出去的設定。``ended`` 是結論（狀態、代碼），定了就不再改."""

    ticket: str
    person: str
    generation: int
    key: str
    name: str
    asked: LocalWorkspaceRequest
    adding: bool
    souls: tuple[str, ...]
    heard_at: float
    job: str | None = None
    start: str | None = None  # 送出後第一次回報是小幫手哪一次啟動
    window_until: float = 0.0  # 小幫手的視窗最晚開到什麼時候；沒有結果的還可能有人去按
    restarted: bool = False  # 之後重開過，也沒再提這一件：視窗和檢查都沒了
    answer: LocalWorkspaceResult | None = None
    seen: bool = False  # 小幫手的回報裡出現過：有人按過同意
    ended: tuple[Literal["done", "not_done"], str | None] | None = None
    lost: bool = False  # 等的時候有勾的靈魂被拿掉、刪掉：整份不存
    saving: bool = False
    lease: WorkspaceLease | None = None  # 小幫手說順便開的租約怎樣了；記下就不再改
    saved: bool | None = None  # 只存一次；沒存成的由人重選，不會之後又自己冒出來

    def look(self, now: float) -> tuple[WishState, str | None]:
        """現在的狀態與代碼."""
        if self.ended is not None:
            return self.ended
        if self.answer is None and not self.seen:
            return "asking", None
        agreed = self.seen or self.answer is None or self.answer.code is None
        if agreed and not self.restarted and now - self.heard_at <= QUIET_SECONDS:
            return "checking", None
        return "unsure", self.answer.code if self.answer is not None else None

    def busy(self, now: float) -> bool:
        """還在等、正在存靈魂，或沒有結果但視窗可能還開著：不能換成別件."""
        state, code = self.look(now)
        lost_track = state == "unsure" and code == CODE_RESULT_UNKNOWN and not self.restarted
        may_be_open = lost_track and now < self.window_until
        return self.saving or state in ("asking", "checking") or may_be_open


class LocalWorkspaceWishes:
    """手上的那一件。全部是同步的：查完到改完之間不會插進別的."""

    def __init__(self, clock: Callable[[], float] = lambda: get_monotonic_ms() / 1000) -> None:
        self.clock = clock
        self._wish: Wish | None = None

    @property
    def current(self) -> Wish | None:
        """手上的那一件；太久沒消息的丟掉."""
        wish = self._wish
        old = wish is not None and self.clock() - wish.heard_at > KEEP_SECONDS
        if wish is not None and old and not wish.busy(self.clock()):
            self._wish = None
        return self._wish

    def begin(self, wish: Wish) -> bool:
        """換成這一件；上一件還沒結束就不換."""
        if self._wish is not None and self._wish.busy(self.clock()):
            return False
        self._wish = wish
        return True

    def end(self, wish: Wish) -> None:
        """不送了."""
        if self._wish is wish:
            self._wish = None

    def clear(self) -> None:
        """換了配對、解除配對."""
        self._wish = None

    def forget_folder(self, key: str) -> None:
        """從 Touka 拿掉了這個資料夾."""
        if self._wish is not None and self._wish.key == key:
            self._wish = None

    def chosen_again(self, key: str) -> None:
        """人在那一列選好了。說過沒有存的不用再說；說不確定的照這次選的，之後做好了也不補原本勾的."""
        wish = self._wish
        if wish is None or wish.key != key:
            return
        if wish.saved is False:
            self._wish = None
        elif wish.look(self.clock())[0] == "unsure":
            # 只忘掉靈魂：視窗可能還開著，還不能收新的
            wish.souls = ()

    def forget_souls(self, souls: Iterable[str], key: str | None = None) -> None:
        """這些靈魂被拿掉、刪掉、多了別的擁有者（``key`` 是只有那個資料夾）：之後也不能存."""
        wish = self._wish
        if wish is not None and key in (None, wish.key) and set(souls) & set(wish.souls):
            wish.lost = True


@lru_cache(maxsize=1)
def get_local_workspace_wishes() -> LocalWorkspaceWishes:
    """全行程共用的一份."""
    return LocalWorkspaceWishes()
