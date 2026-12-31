"""一輪的帳（ADR-0372）：這一輪到目前花了多少、上限是多少.

一輪一個 ``TurnSpend``，放在 ctx；群聊成員與子代理複製 ctx 時共用同一個。每一筆只記一次，只有兩個
記帳點：主迴圈（含子代理自己的迴圈）每一步的用量，和旁路呼叫 ``complete_once``（審查員、互審、創建
評分、整理）。旁路拿不到 ctx，靠工具與整理自己的 task 裡綁的 ContextVar；沒綁的（回合結束後的剪裁、
換家摘要）不記。只比對實際花費，在送出下一步之前看：已經付錢的那一步，工具照跑完。

主人離開後照離開許可做事的那一段（ADR-0374）另外算：記進許可的總額，在場那一段照舊和每輪上限比。
``follow_permit`` 在送出、整理與工具輪之前重查許可；時鐘與到期每次現看。

同一份也記這一輪因為廠商忙線一共等了多久（ADR-0373）：整輪、群聊成員共用同一個總時間。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

from src.services.autonomy import autonomy_service
from src.services.providers import pricing
from src.services.rhythm_service import HEADLESS_FALLBACK_ROUNDS, rhythm_service
from src.services.telemetry import usage_cost_usd
from src.utils.away_permit import PermitUnknownError, permit_rules
from src.utils.presence import TURN_PRESENCE, clock_lapsed, turn_lapsed
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from src.utils.away_permit import PermitRules

TURN_SPEND: Final = "turn_spend"  # ctx 的鍵；只由伺服器寫


class TurnSpend:
    """一輪的帳；複製回傳自己（同 ``TurnPresence``），子代理與群聊成員才不會各算各的."""

    def __init__(self, cap_usd: float | None) -> None:
        """``cap_usd`` 是 None＝沒開上限."""
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self.estimated = False  # 有任何一筆的單價是估的（價目表上沒有這個型號）
        self.waited_s = 0.0  # 耐心等廠商的秒數，含被拒絕那次送出花的時間
        self.away_usd = 0.0  # ``spent_usd`` 裡照許可花的那一段
        self._rules: PermitRules | None = None
        self._clock: object = None
        self.leave: tuple[str, int] | None = None  # 工具輪算到哪一張許可、第幾次離開

    def __copy__(self) -> TurnSpend:
        return self

    def __deepcopy__(self, _memo: dict[int, Any]) -> TurnSpend:
        return self

    def book_usage(self, usage: dict[str, int], *, model: str | None) -> None:
        """記一次呼叫的四欄用量."""
        cost = usage_cost_usd(usage, model=model)
        self.spent_usd += cost
        permit = self.permit()
        if permit is not None:
            self.away_usd += cost
            permit.meter.add(cost)
        self.estimated = self.estimated or pricing.is_estimated(model)

    def reached(self) -> bool:
        """已經花到上限；沒開上限、也沒照許可是 False。算不出來（NaN）當成到了，不放行."""
        permit = self.permit()
        if permit is not None:
            return permit.left_usd() <= 0
        return self.cap_usd is not None and not self.spent_usd - self.away_usd < self.cap_usd

    def follow(self, rules: PermitRules | None, clock: object) -> None:
        """換成現在的許可；花完的查不到了，但主人還沒回來就留著，不接著花在場那一段."""
        permit = self.permit()
        if rules is not None or permit is None or permit.left_usd() > 0:
            self._rules, self._clock = rules, clock

    def permit(self) -> PermitRules | None:
        """現在照哪一張許可；主人回來了、到期或結束了就沒有，花完的留著（不接著花在場那一段）."""
        rules, now = self._rules, get_current_epoch()
        if rules is None or not clock_lapsed(self._clock, now):
            return None
        usable = now < rules.expires_at and rules.meter.ended is None
        return rules if usable or rules.left_usd() <= 0 else None

    def shown_cap_usd(self) -> float | None:
        """畫面上的上限，和整輪合計（``spent_usd``）比；都沒有是 None."""
        permit = self.permit()
        if permit is not None:
            return self.spent_usd + permit.left_usd()
        return None if self.cap_usd is None else self.cap_usd + self.away_usd


_bound: ContextVar[TurnSpend | None] = ContextVar("turn_spend", default=None)


def turn_spend(ctx: Any) -> TurnSpend:
    """這一輪的帳；還沒有就照現在的設定開一個放進 ctx."""
    found = ctx.get(TURN_SPEND)
    if not isinstance(found, TurnSpend):
        found = ctx[TURN_SPEND] = TurnSpend(autonomy_service.turn_cap_usd())
    return found


def rounds_while_away(ctx: Any) -> int | None:
    """已降級的一輪從那一刻起最多再跑幾輪；沒降級回 None（ADR-0366）；離開許可照它的輪數."""
    if not turn_lapsed(ctx, get_current_epoch()):
        return None
    permit = turn_spend(ctx).permit()
    return HEADLESS_FALLBACK_ROUNDS if permit is None else permit.max_rounds


async def follow_permit(ctx: Any) -> None:
    """重查離開許可，之後的花費與工具輪照它（換一張、又離開一次就從頭算輪數）；子代理不能換.

    查不出來就照上一次查到的：錢照樣記在那一張，工具輪也不會因為讀檔失敗一次就收尾。
    """
    if ctx.get("subagent_run") is True:
        return
    try:
        rules = await permit_rules(ctx, get_current_epoch())
    except PermitUnknownError:
        return
    spend = turn_spend(ctx)
    if rules and spend.leave != (rules.permit_id, rules.absence):
        spend.leave = rules.permit_id, rules.absence
        rhythm_service.forget_lapse(ctx.get("request_id") or "")
    spend.follow(rules, ctx.get(TURN_PRESENCE))


def bind_turn_spend(ctx: Any) -> None:
    """這個 task 之後的旁路呼叫記進這一輪；只在工具與整理自己的 task 裡叫."""
    _bound.set(turn_spend(ctx))


def book_side_call(usage: dict[str, int], *, model: str | None) -> None:
    """旁路呼叫的用量；沒綁在哪一輪就不記."""
    spend = _bound.get()
    if spend is not None:
        spend.book_usage(usage, model=model)
