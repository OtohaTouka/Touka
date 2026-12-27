"""離開許可：這一輪能不能用、許可給了什麼（ADR-0374）；純函式與介面，不碰資料庫（禁令 18）.

主人離開前開一張有目標、有期限、有總額的許可，離開之後這一輪才能在那個專案裡繼續跑指令。
許可本身在資料庫，每次用到都重查；實作在 ``services/away_permits.py``。政策、終端、花費與工具輪
只匯入這裡，避免循環匯入。

``turn_may_use_permit`` 是第一道：子代理、心跳、派工、SNS、群聊、無痕、別人、別段對話在這裡就
出局，不會多查資料庫。
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.utils.auth_mode import AUTO_MODES, normalize_auth_mode
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG
from src.utils.presence import TURN_BREAKER_SCOPE, attended_turn, turn_lapsed

if TYPE_CHECKING:
    from src.models.away_permit import EndReason
    from src.utils.auth_mode import AuthMode

AWAY_PERMIT: Final = "away_permit"  # ctx 的鍵；只由伺服器寫


class PermitUnknownError(Exception):
    """現在查不出許可還成不成立：指令當成沒有，花費與工具輪照上一次查到的."""


class PermitMeter:
    """一張許可已花多少、結束了沒（行程記憶體，一張一個）；只會往上、結束了不會變回來."""

    def __init__(self, spent_usd: float) -> None:
        """``spent_usd``：資料庫記到的金額."""
        self.spent_usd = spent_usd
        self.ended: EndReason | None = None  # 決定結束就寫，不等資料庫寫好

    def add(self, cost_usd: float) -> None:
        """記一筆；算不出來（NaN、無限大、負數）當成全部花完，不放行."""
        countable = math.isfinite(cost_usd) and cost_usd >= 0
        self.spent_usd += cost_usd if countable else math.inf


@dataclass(frozen=True)
class PermitRules:
    """現在有效的許可給了什麼；``expires_at`` 是秒."""

    permit_id: str
    goal: str
    folder: str  # 專用空間裡的那個專案資料夾；要跑的資料夾要和它相同
    max_rounds: int
    max_usd: float  # 已經和這個帳號現在的最大值取小
    expires_at: float
    meter: PermitMeter
    absence: int = 0  # 主人這一次離開（``TurnPresence.touches``）；回來過就不同

    def left_usd(self) -> float:
        """還能花多少；花完是 0."""
        return 0.0 if self.meter.ended == "spent" else max(0.0, self.max_usd - self.meter.spent_usd)


class PermitHandle(ABC):
    """這一輪手上的「去查許可」；沒有許可也會有，才看得到跑到一半開的.

    子代理與群聊成員複製 ctx 時共用同一個（複製回傳自己，同 ``TurnPresence``）；他們能不能用由
    ``turn_may_use_permit`` 擋。
    """

    session_id: str
    owner_id: str

    @abstractmethod
    async def rules(self, ctx: Any) -> PermitRules | None:
        """現在有效的許可；沒有、不成立是 None，不確定丟 ``PermitUnknownError``."""

    @abstractmethod
    async def flush(self) -> None:
        """這一輪結束：把還沒寫的花費寫進去；失敗只記 log."""

    def __copy__(self) -> PermitHandle:
        return self

    def __deepcopy__(self, _memo: dict[int, Any]) -> PermitHandle:
        return self


@dataclass(frozen=True)
class AwayTurn:
    """這一輪能不能用許可的事實，給開啟的端點看."""

    mode: AuthMode  # 這一輪開始時的模式
    breaker: object  # 這一輪的 ``BreakerScope``
    agent_id: str | None  # 正在回覆的靈魂；對話中途可能改存成別的


def turn_may_use_permit(ctx: Any, now: float) -> bool:
    """這一輪照規則能不能用許可：主人自己從網頁開始、會存檔、已經離開、不是 Manual 的那一輪."""
    handle, requester = ctx.get(AWAY_PERMIT), ctx.get("ui_requester")
    return (
        attended_turn(ctx)  # 子代理、心跳、派工在這裡就是 False
        and turn_lapsed(ctx, now)
        and ctx.get("incognito") is False
        and ctx.get("ui_persistent_turn") is True
        and not ctx.get(GROUP_MEMBER_FLAG)
        and normalize_auth_mode(ctx.get("auth_level")) in AUTO_MODES
        and isinstance(handle, PermitHandle)
        and isinstance(requester, AgentIdentity)
        and requester.is_human
        and (handle.session_id, handle.owner_id) == (ctx.get("session_id"), requester.agent_id)
    )


async def permit_rules(ctx: Any, now: float) -> PermitRules | None:
    """這一輪現在有效的許可（見 ``PermitHandle.rules``）；其他人的呼叫不會多查資料庫."""
    return await ctx.get(AWAY_PERMIT).rules(ctx) if turn_may_use_permit(ctx, now) else None


async def flush_permit(ctx: Any) -> None:
    """這一輪結束：還沒寫的花費寫進去；手上沒有許可物件就不做事."""
    handle = ctx.get(AWAY_PERMIT)
    if isinstance(handle, PermitHandle):
        await handle.flush()


def away_turn(ctx: Any) -> AwayTurn | None:
    """這一輪的事實；手上沒有許可物件（群聊、無痕、舊路徑）是 None."""
    if not isinstance(ctx.get(AWAY_PERMIT), PermitHandle):
        return None
    mode, soul = normalize_auth_mode(ctx.get("auth_level")), ctx.get("identity")
    running = soul.agent_id if isinstance(soul, AgentIdentity) else None
    return AwayTurn(mode, ctx.get(TURN_BREAKER_SCOPE), running)
