"""一輪內清掉較早的工具結果（ADR-0368）：什麼時候清、清到哪裡、不清哪些.

同一則回覆裡每呼叫一次模型就把前面全部重送，工具用得多時會超過模型能讀的範圍。這裡只記帳：
上一次廠商回報的總輸入＋輸出，加上之後新接的估計量。超過 context window 的
``CLEAR_AT_SHARE`` 就從最舊的開始換成一句話，一次清到 ``CLEAR_TO_SHARE`` 以下（每改一次前面的
訊息，提示快取就從那裡失效，比照 ``tool_images`` 的 ``KEEP_*``）。真的換文字的是各家 adapter
（``ResultSlots``），只改這一輪送出去的那份，存檔與畫面不動。

- 最近一步的結果一律留著。
- 太短的（省不到空間，拒絕與錯誤說明多半很短）、``ask_user`` 的回答（人的回答，清掉模型會再問）與
  ``activate_skill`` 給的技能說明（後面每一步都要照著做，ADR-0387）不清；兩邊都記同一個位置，
  順序保持一致。
- 接在結果後面的背景指令通知（A5，ADR-0365）清掉時留著：通知取走就算看過，同一輪不會再給。
  長短只算結果本身（通知反正留著，省不到）。
- 廠商說太長時（``context_too_long``）把最近一步以外可以清的全部清掉，只再送一次；
  下一次成功的一輪（廠商回報用量，沒回報時用估計值）之後才能再來一次。

清完還太滿或說太長而沒得清，就換成摘要（``compactor``，ADR-0369）；連續沒效兩次就不再整理，
整理過而還是太滿就停下這一輪（``stuck``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.utils.token_estimator import IMAGE_TOKENS, estimate_tokens

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from src.handlers.adapters.base import ToolResult

CLEAR_AT_SHARE = 0.75  # 估計下一次送出超過 context window 的這個比例就清
CLEAR_TO_SHARE = 0.5  # 一次清到這以下
MIN_CLEARED_CHARS = 1_000  # 比這短的不清：省不到空間，拒絕與錯誤說明留著
NEVER_CLEARED_TOOLS = frozenset({"ask_user", "activate_skill"})  # 人的回答、技能說明
# 不叫模型「再呼叫一次」：清掉的可能是指令、派工或送訊息，重跑會重複副作用與花費
CLEARED_RESULT_NOTE = (
    "[An earlier tool result was cleared to make room. The call already ran; do not repeat "
    "actions just to see their output. Re-read files or re-run read-only lookups if you "
    "need them.]"
)
_NOTE_TOKENS = estimate_tokens(CLEARED_RESULT_NOTE)
COMPACT_AT_SHARE = CLEAR_AT_SHARE  # 清完還超過同一條線才整理（ADR-0369）
MAX_INEFFECTIVE_COMPACTIONS = 2  # 同一輪連續這麼多次沒效就不再整理


def result_clearable(name: str, text: str, notices: str = "") -> bool:
    """這個結果可不可以清（兩邊用同一個判斷）；``notices`` 清掉時留著，不算長度."""
    return name not in NEVER_CLEARED_TOOLS and len(text) - len(notices) >= MIN_CLEARED_CHARS


def cleared_text(notices: str) -> str:
    """清掉後的文字：那句話，後面接著原本接上的背景指令通知（沒有就只有那句話）."""
    return f"{CLEARED_RESULT_NOTE}\n\n{notices}" if notices else CLEARED_RESULT_NOTE


@dataclass
class ContextRoom:
    """這一輪的空間帳；``window`` 是模型的 context window（token）."""

    window: int
    _sizes: list[int] = field(default_factory=list)  # 每個結果的估計 token，不含通知；不能清的記 0
    _cleared: int = 0  # 前面已處理過的個數（清掉的，或略過不能清的）
    _base: int = 0  # 上一次廠商回報的總輸入＋輸出
    _delta: int = 0  # 之後新接的估計量；清掉的文字扣回，圖不扣
    _last_step: int = 0  # 最近一步有幾個結果
    resent: bool = False  # 「太長」之後已清過、再送了一次
    trimmed: int = 0  # 這一輪總共清掉幾個（小提示帶總數，一輪只留一則）
    ineffective: int = 0  # 連續沒效的整理次數（ADR-0369）
    compactions: int = 0  # 這一輪成功換進去幾次
    _before: int | None = None  # 剛整理過：整理前的沒效次數，下一次回報以回報為準
    # 這一輪有過成功一輪的大小（廠商回報的，或 react_core 給的估計值）；都沒有時整理當下用估計判斷
    _reported: bool = False

    @property
    def guess(self) -> int:
        """下一次送出的估計 token 數."""
        return max(self._base + self._delta, 0)

    def seed(self, opening: Callable[[], int]) -> None:
        """還沒有任何一輪的大小（第一次送出就太長、廠商不回報）：用開始那份請求的估計當底（ADR-0369）."""
        self._base = self._base or opening()

    def reported(self, total_input: int, output: int) -> None:
        """這一次成功的一輪的用量：廠商回報的，沒回報時由 react_core 給估計值."""
        if total_input <= 0:
            return
        self._base, self._delta, self.resent, self._reported = total_input + output, 0, False, True
        if self._before is not None:  # 整理後廠商回報仍超過門檻＝沒效（ADR-0369）
            over = self._base > self.window * COMPACT_AT_SHARE
            self.ineffective = self._before + 1 if over else 0
            self._before = None

    def needs_compaction(self) -> bool:
        """清完還超過門檻、而且還可以整理."""
        return self.may_compact() and self.over()

    def may_compact(self) -> bool:
        """這一輪還沒連續沒效到上限."""
        return self.ineffective < MAX_INEFFECTIVE_COMPACTIONS

    def stuck(self) -> bool:
        """整理過、連續沒效到上限，而且還超過門檻：這一輪不再送（ADR-0369）."""
        return self.compactions > 0 and not self.may_compact() and self.over()

    def over(self) -> bool:
        """下一次送出估計超過門檻."""
        return self.guess > self.window * COMPACT_AT_SHARE

    def compacted(self, *, dropped_results: int, freed: int) -> None:
        """換進去了：估計扣掉省下的，被換掉的結果不再清；等下一次回報確認有沒有效."""
        self._delta -= freed
        self._cleared = max(self._cleared, dropped_results)
        self.compactions += 1
        self._before = self.ineffective
        if not self._reported:  # 不回報用量的廠商：估計仍超過門檻就算沒效
            self.ineffective += self.over()

    def too_long_after_compaction(self) -> None:
        """剛整理過、廠商仍說太長."""
        if self._before is not None:
            self.ineffective = self._before + 1
            self._before = None

    def add_step(self, results: Sequence[ToolResult]) -> None:
        """這一步接進請求的結果（文字與圖都算進估計）."""
        for result in results:
            tokens = estimate_tokens(result.text)
            self._delta += tokens + IMAGE_TOKENS * len(result.images)
            clearable = result_clearable(result.name, result.text, result.notices)
            kept = estimate_tokens(result.notices)  # 清掉時留著，省不到
            self._sizes.append(max(tokens - kept, 1) if clearable else 0)
        self._last_step = len(results)

    def _freed(self, index: int) -> int:
        size = self._sizes[index]
        return max(size - _NOTE_TOKENS, 0) if size else 0

    def _older(self) -> range:
        """最近一步以外、還沒處理過的位置."""
        return range(self._cleared, len(self._sizes) - self._last_step)

    def keep_last_to_fit(self) -> int | None:
        """超過門檻時回要留下最新幾個（``clear`` 的參數）；不用清或沒得清回 None."""
        if self.guess <= self.window * CLEAR_AT_SHARE:
            return None
        guess, stop = self.guess, self._cleared
        for index in self._older():
            if guess <= self.window * CLEAR_TO_SHARE:
                break
            guess -= self._freed(index)
            stop = index + 1
        if not any(self._sizes[self._cleared : stop]):
            return None
        return len(self._sizes) - stop

    def keep_last_to_resend(self, *, has_images: bool) -> int | None:
        """廠商說太長：最近一步以外全部清；已再送過、或沒有可清的也沒有圖時回 None."""
        if self.resent:
            return None
        if not any(self._sizes[index] for index in self._older()) and not has_images:
            return None
        return self._last_step

    def cleared(self, keep_last: int) -> None:
        """記下最新 ``keep_last`` 個以外都處理過了（清掉的文字從估計扣回）."""
        end = max(len(self._sizes) - keep_last, 0)  # 和 ResultSlots.clear 一致
        for index in range(self._cleared, end):
            self._delta -= self._freed(index)
        self._cleared = max(self._cleared, end)
