"""一輪的帳（ADR-0372）：這一輪到目前花了多少、上限是多少.

一輪一個 ``TurnSpend``，放在 ctx；群聊成員與子代理複製 ctx 時共用同一個。每一筆只記一次，只有兩個
記帳點：主迴圈（含子代理自己的迴圈）每一步的用量，和旁路呼叫 ``complete_once``（審查員、互審、創建
評分、整理）。旁路拿不到 ctx，靠工具與整理自己的 task 裡綁的 ContextVar；沒綁的（回合結束後的剪裁、
換家摘要）不記。只比對實際花費，在送出下一步之前看：已經付錢的那一步，工具照跑完。

同一份也記這一輪因為廠商忙線一共等了多久（ADR-0373）：整輪、群聊成員共用同一個總時間。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Final

from src.services.autonomy import autonomy_service
from src.services.providers import pricing
from src.services.telemetry import usage_cost_usd

TURN_SPEND: Final = "turn_spend"  # ctx 的鍵；只由伺服器寫


class TurnSpend:
    """一輪的帳；複製回傳自己（同 ``TurnPresence``），子代理與群聊成員才不會各算各的."""

    def __init__(self, cap_usd: float | None) -> None:
        """``cap_usd`` 是 None＝沒開上限."""
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self.estimated = False  # 有任何一筆的單價是估的（價目表上沒有這個型號）
        self.waited_s = 0.0  # 耐心等廠商的秒數，含被拒絕那次送出花的時間

    def __copy__(self) -> TurnSpend:
        return self

    def __deepcopy__(self, _memo: dict[int, Any]) -> TurnSpend:
        return self

    def book_usage(self, usage: dict[str, int], *, model: str | None) -> None:
        """記一次呼叫的四欄用量."""
        self.spent_usd += usage_cost_usd(usage, model=model)
        self.estimated = self.estimated or pricing.is_estimated(model)

    def reached(self) -> bool:
        """已經花到上限；沒開上限一律 False。算不出來（價目表寫了 NaN）當成到了，不放行."""
        return self.cap_usd is not None and not self.spent_usd < self.cap_usd


_bound: ContextVar[TurnSpend | None] = ContextVar("turn_spend", default=None)


def turn_spend(ctx: Any) -> TurnSpend:
    """這一輪的帳；還沒有就照現在的設定開一個放進 ctx."""
    found = ctx.get(TURN_SPEND)
    if not isinstance(found, TurnSpend):
        found = ctx[TURN_SPEND] = TurnSpend(autonomy_service.turn_cap_usd())
    return found


def bind_turn_spend(ctx: Any) -> None:
    """這個 task 之後的旁路呼叫記進這一輪；只在工具與整理自己的 task 裡叫."""
    _bound.set(turn_spend(ctx))


def book_side_call(usage: dict[str, int], *, model: str | None) -> None:
    """旁路呼叫的用量；沒綁在哪一輪就不記."""
    spend = _bound.get()
    if spend is not None:
        spend.book_usage(usage, model=model)
