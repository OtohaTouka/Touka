"""「在場」時鐘的測試小工具（ADR-0366）。

時鐘放在 ctx 裡，降級靠把最後一次操作往回撥，不 patch 時間：一輪有 12 小時上限（從串流開始時間算），
把時間往前 patch 會把串流收掉，``own_turn_over`` 跟著翻轉。純函式的測試直接傳 ``now``。
"""

from __future__ import annotations

from typing import Any

from src.utils.presence import PRESENCE_LAPSE_SECONDS, TURN_PRESENCE, TurnPresence
from src.utils.time_utils import get_current_epoch

# 夠大的有限值（不用 ``math.inf``：倒數會寫進 JSON，``Infinity`` 不是合法的 JSON）
_FAR_FUTURE = 1e12


def fresh(*, idle: float = 0) -> TurnPresence:
    """``idle`` 秒前操作過的時鐘（預設剛剛）。"""
    return TurnPresence(last_action_at=float(get_current_epoch()) - idle)


def never_lapses() -> TurnPresence:
    """``pytest.mark.parametrize`` 用：收集測試時就建好的時鐘。

    跑全套時，收集到執行之間可能已經超過 1 小時，``fresh()`` 會變成已降級；這個永遠不降級。
    """
    return TurnPresence(last_action_at=_FAR_FUTURE)


def attended(ctx: Any, *, idle: float = 0) -> TurnPresence:
    """在 ctx 放一個 ``idle`` 秒前操作過的時鐘，回傳它。"""
    clock = fresh(idle=idle)
    ctx[TURN_PRESENCE] = clock
    return clock


def lapse(clock: TurnPresence) -> None:
    """把最後一次操作往回撥 1 小時：這一輪從現在起算降級。"""
    clock.last_action_at -= PRESENCE_LAPSE_SECONDS
