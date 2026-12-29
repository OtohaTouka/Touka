"""子代理的指令只在派它的那一輪還在回覆時跑（ADR-0333）.

派出時記下那一輪自己的串流編號（``current_stream_id``，dispatcher 建串流時寫進 ctx，不是去查
這個對話現在哪一輪在回覆）；之後每條指令都比對同一個編號（``parent_turn_active``）。新的一輪
會換新的編號，所以那一輪結束後就再也不能跑，就算你之後又送了訊息、或切了模式也一樣。

判斷是否有窄開關（``SUBAGENT_PROJECT_COMMANDS``）在 ``utils.presence``；這裡只多看串流狀態，
所以放在 services（presence 維持純函式）。

心跳的每一步也在這裡問「有沒有人在這段對話說了話」：有就停下，先接他的（ADR-0388）。
"""

from __future__ import annotations

from typing import Any, Final

from src.services.hooks.stopping import request_stopped
from src.services.reply_in_flight import is_replying
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.presence import (
    PARENT_SESSION_ID,
    PARENT_STREAM_ID,
    SUBAGENT_PROJECT_COMMANDS,
    TURN_PRESENCE,
    TURN_STREAM_ID,
    TurnPresence,
    attended_turn,
)

# 心跳寫進 ctx 的三格：這個脈衝什麼時候開始（有這格的才讓人先）、它有沒有因此沒做完；
# 被切斷過、重跑的那一次不再看社群的，免得外人連發幾則就用完靈魂當天的次數
YIELDS_TO_PERSON: Final = "yields_to_person"
CUT_FOR_PERSON: Final = "cut_for_person"
CUT_BEFORE: Final = "cut_before"


class ParentTurnEndedError(Exception):
    """派子代理的那一輪已經結束：指令不開，或開著的被收掉（ADR-0333）."""


def current_stream_id(ctx: Any) -> str | None:
    """這一輪自己的串流編號，而且還在回覆（派子代理時在第一個 await 之前讀）；不是就 None."""
    stream_id = ctx.get(TURN_STREAM_ID)
    return stream_id if turn_active(ctx.get("session_id"), stream_id) else None


def turn_active(session_id: str | None, stream_id: str | None) -> bool:
    """指定對話的那一輪是否還在回覆（比對串流編號）."""
    return stream_buffer_service.is_stream_active(session_id, stream_id)


def on_web_stream(ctx: Any) -> bool:
    """這一輪是網頁那條串流：串流上掛的必須就是 ctx 裡這一個時鐘（C4、C1 的放寬共用）.

    舊路徑（VS Code）也有串流與時鐘，但沒有入口能重新計時或按「我先離開」，所以不算。
    """
    clock = ctx.get(TURN_PRESENCE)
    tracked = stream_buffer_service.owner_clock(ctx.get("session_id"), ctx.get(TURN_STREAM_ID))
    return isinstance(clock, TurnPresence) and tracked is clock


def parent_turn_active(ctx: Any) -> bool:
    """窄開關打開、而且派它的那一輪還在回覆（政策環境與開指令前共用）."""
    if ctx.get(SUBAGENT_PROJECT_COMMANDS) is not True:
        return False
    return turn_active(ctx.get(PARENT_SESSION_ID), ctx.get(PARENT_STREAM_ID))


def subagent_turn_over(ctx: Any) -> bool:
    """窄開關打開的子代理，派它的那一輪已經結束（其他代理人一律 False）."""
    return ctx.get(SUBAGENT_PROJECT_COMMANDS) is True and not parent_turn_active(ctx)


def own_turn_over(ctx: Any) -> bool:
    """這一輪自己按了停止或已經結束：還沒開始的動作不要開始（ADR-0318 2026-12-16 修訂）.

    有人在場的聊天那一輪看自己的串流還在不在（被取代、被系統結束、輸出超過上限之後都不在）。不看派
    子代理的那一輪：它結束後子代理只有指令被收，其他工具照常，報告才寫得完（ADR-0333）。
    """
    if request_stopped(ctx):
        return True
    return attended_turn(ctx) and not turn_active(ctx.get("session_id"), ctx.get(TURN_STREAM_ID))


def person_waiting(ctx: Any) -> bool:
    """這個脈衝開始之後有人在這段對話說了話；子代理不看，做完手上的交回去主代理才停."""
    since, session_id = ctx.get(YIELDS_TO_PERSON), ctx.get("session_id")
    if since is None or ctx.get("subagent_run"):
        return False
    spoken = stream_buffer_service.spoken_since(session_id, since)
    return spoken or (not ctx.get(CUT_BEFORE) and is_replying(session_id))


def should_stop(ctx: Any, *, more: bool = True) -> bool:
    """下一步不做了：按了停止，或還有下一步（``more``）而有人說了話."""
    return request_stopped(ctx) or (more and person_waiting(ctx))


def review_should_stop(ctx: Any) -> bool:
    """排隊等到審查時才問（ADR-0354）：已經按了停止，或這一輪已經結束（轉人、不計數、不問模型）.

    窄開關的子代理另外看派它的那一輪。
    """
    return own_turn_over(ctx) or subagent_turn_over(ctx)
