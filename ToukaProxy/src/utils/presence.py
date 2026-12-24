"""在場判斷（ADR-0246 U2c-2）：這次 run 有沒有人能回答審批卡。純函式（禁令 18）。

子代理在專用空間的專案裡跑指令的窄開關（ADR-0333）也在這裡判斷：派出時算一次
（``subagent_project_commands``），結果由伺服器寫進子代理的 ctx，模型改不到。

「在場」看最後一次操作（ADR-0366）：聊天端點在 ctx 放一個 ``TurnPresence`` 時鐘，請求者本人在這段
對話裡的操作會更新它；距離最後一次操作滿 ``PRESENCE_LAPSE_SECONDS`` 就「降級」，權限點改用沒人在場
的規則，直到下一次操作。``is_human_present`` 不變（它也管這一輪結束了沒與擋下計數用哪一格）。
``now`` 一律由呼叫端用 ``get_current_epoch()`` 取（禁令 43）。
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Final

from src.models.identity import AgentIdentity
from src.utils.auth_mode import AUTO_MODES, normalize_auth_mode

# 這些 run 都沒有人在場：子代理只收文字（卡會被吞掉）、派工是代理人交辦、心跳是排程。
# 判斷只看伺服器設定的情境標記，不看角色名稱。
HEADLESS_RUN_FLAGS = ("subagent_run", "dispatch_run", "heartbeat_run")

# 子代理的臨時身分 ``__subagent_<8 碼>__``（``subagent_tools`` 派出時產生；
# 存下的指令輸出用那 8 碼當代號）
SUBAGENT_ID_PREFIX = "__subagent_"
# 子代理的角色：只在派出時給（``AgentIdentity`` 的管理介面不能指派）
SUBAGENT_ROLE: Final = "Subagent"
# 子代理寫不到的範圍：寫了只留在它臨時身分的資料夾，派它的人看不到（第 147 項，ADR-0309 修訂）
SUBAGENT_UNWRITABLE_VAULTS: Final[frozenset[str]] = frozenset({"personal", "legacy"})

# 子代理 ctx 裡由伺服器寫入的欄位（ADR-0333；``subagent_tools._mark_subagent_run`` 寫）
SUBAGENT_PROJECT_COMMANDS = "subagent_project_commands"  # 這個子代理能在專案裡跑指令
PARENT_SESSION_ID = "parent_session_id"  # 派它的對話（擋下次數合併計算、停止）
PARENT_STREAM_ID = "parent_stream_id"  # 派它的那一輪的回覆串流（那一輪結束就不能再跑）
PARENT_IDENTITY = "parent_identity"  # 派它的靈魂（審查員的費用記在這裡）
# 這一輪自己的回覆串流（dispatcher 建好串流緩衝後寫；沒有串流的請求沒有）
TURN_STREAM_ID = "turn_stream_id"
# 派它的那一輪結束、指令被收掉或不開時給模型看的原因碼（政策與終端共用）
PARENT_TURN_ENDED = "parent_turn_ended"

# 「在場」看最後一次操作（ADR-0366）：程式常數，設定檔改不到
PRESENCE_LAPSE_SECONDS: Final = 3600
TURN_PRESENCE: Final = "turn_presence"  # 這一輪的時鐘（聊天端點建；子代理清成 None）
PARENT_PRESENCE: Final = "parent_presence"  # 子代理：派它那一輪的同一個時鐘
PRESENCE_LAPSED: Final = "presence_lapsed"  # 給模型的原因碼
PARENT_PRESENCE_LAPSED: Final = "parent_presence_lapsed"  # 子代理的指令被拒的原因碼
# 政策 environment 鍵：C 段放寬看的這一輪（ADR-0371；只由伺服器用 ``relaxable_turn`` 算）
RELAXABLE_TURN: Final = "relaxable_turn"
# 政策 environment 鍵：這一條照離開許可（ADR-0374 D4c）；執行器與終端都只填 ``away_rules`` 的結果
AWAY_PERMIT_COMMAND: Final = "away_permit_command"

# P7 擋下次數放在哪（ADR-0354）：值都是 ``auto_reviewer.BreakerScope``，只由伺服器寫
TURN_BREAKER_SCOPE = "turn_breaker_scope"  # 有人在場的聊天那一輪（聊天端點建請求時放）
RUN_BREAKER_SCOPE = "run_breaker_scope"  # 沒人在場的這次執行（第一次送審時取一次）
PARENT_BREAKER_SCOPE = "parent_breaker_scope"  # 子代理：派它的那一輪或那次執行


class BreakerKind(Enum):
    """這次送審的擋下次數算在哪一種（ADR-0354）。"""

    ATTENDED = "attended"  # 有人在場的聊天那一輪
    SUBAGENT = "subagent"  # 子代理：派它那一方的另一格
    UNATTENDED = "unattended"  # 心跳、派工、SNS 這些沒人在場的執行


@dataclass(eq=False)
class TurnPresence:
    """這一輪請求者最後一次操作的時間；只由伺服器寫（``note_owner_action``）。

    群聊成員與子代理複製 ctx 時要共用同一個物件，所以複製回傳自己（比照 ``BreakerScope``）。
    """

    last_action_at: float
    left: bool = False  # 按了「我先離開」：立刻降級（``note_owner_left`` 設成 True，C4）
    reset_breaker: bool = False  # 離開時立起：開離開許可算一次人核准（``take_breaker_reset``）
    touches: int = 0  # 每記一次加 1；前端用來分辨接回串流時重播的舊事件

    def __copy__(self) -> "TurnPresence":
        return self

    def __deepcopy__(self, _memo: dict[int, Any]) -> "TurnPresence":
        return self


def clock_lapsed(clock: object, now: float) -> bool:
    """讀不到時鐘（沒有、型別不對）算降級；按了離開或滿 1 小時沒操作也是。"""
    if not isinstance(clock, TurnPresence):
        return True
    return clock.left or now - clock.last_action_at >= PRESENCE_LAPSE_SECONDS


def presence_lapsed(ctx: Any, now: float) -> bool:
    """這一輪的時鐘已降級；子代理只看派它那一輪的時鐘（不看從父 ctx 複製來的那一個）。"""
    key = PARENT_PRESENCE if ctx.get("subagent_run") is True else TURN_PRESENCE
    return clock_lapsed(ctx.get(key), now)


def clock_for_subagent(parent_ctx: Any) -> TurnPresence | None:
    """派子代理時給它的 ``PARENT_PRESENCE``：派它那一輪的同一個時鐘。

    有人在場的那一輪卻讀不到時鐘（不該發生）時給一個已降級的，不給 None：None 的子代理不封頂。
    心跳、派工派出的本來就沒有時鐘，回 None（照沒人在場的規則、不封頂）。
    """
    clock = parent_ctx.get(TURN_PRESENCE)
    if isinstance(clock, TurnPresence):
        return clock
    if is_human_present(parent_ctx):
        return TurnPresence(last_action_at=0.0, left=True)
    return None


def take_breaker_reset(ctx: Any) -> bool:
    """離開時立的旗標還在就用掉、回 True（ADR-0374）；只在照離開許可做事時問，只認自己的時鐘。"""
    clock = ctx.get(TURN_PRESENCE)
    if not isinstance(clock, TurnPresence) or not clock.reset_breaker:
        return False
    clock.reset_breaker = False
    return True


def lapse_in_seconds(clock: TurnPresence, now: float) -> float:
    """還有幾秒降級（給畫面倒數；不帶絕對時間，接回串流時會重播）。"""
    if clock.left:
        return 0.0
    return max(0.0, float(clock.last_action_at + PRESENCE_LAPSE_SECONDS - now))


def is_human_present(ctx: Any) -> bool:
    """有人在場＝互動 UI 對話（``resumable_stream``），而且不是上面任何一種無人 run。"""
    if not ctx.get("resumable_stream"):
        return False
    return not any(ctx.get(flag) for flag in HEADLESS_RUN_FLAGS)


def attended_turn(ctx: Any) -> bool:
    """有人在場的聊天那一輪：有人在場、有這一輪的回覆串流、有人類主體（ADR-0354）。

    先看 ``is_human_present``：子代理、派工、心跳都標了沒人在場，從父 ctx 複製來的串流與人類
    主體欄位不會讓它算成有人在場。
    """
    if not is_human_present(ctx) or not ctx.get(TURN_STREAM_ID):
        return False
    if ctx.get("human_principal_id"):
        return True
    requester = ctx.get("ui_requester")
    return isinstance(requester, AgentIdentity) and requester.is_human


def attended_now(ctx: Any, now: float) -> bool:
    """有人在場，而且還沒降級：權限點用這個（心跳、派工、子代理一律 False）。"""
    return is_human_present(ctx) and not presence_lapsed(ctx, now)


def relaxable_turn(ctx: Any, now: float, *, web_turn: bool) -> bool:
    """C 段的放寬看這一輪（ADR-0371）：有人在場而且沒降級、請求者是人類的網頁那一輪、確定不是無痕.

    ``web_turn`` 由呼叫端用 ``parent_turn.on_web_stream`` 算：VS Code 也有回覆串流、人類與時鐘，單看
    ctx 分不出來。
    子代理、心跳、派工在 ``attended_now`` 就是 False（``HEADLESS_RUN_FLAGS``）；``ctx`` 可能是
    ``PipelineContext``（``incognito`` 預設 False，兩個聊天端點都會設）。
    """
    attended = web_turn and attended_now(ctx, now) and attended_turn(ctx)
    return attended and ctx.get("incognito") is False


def turn_lapsed(ctx: Any, now: float) -> bool:
    """有人在場的那一輪已降級（心跳、派工、子代理一律 False：它們本來就照沒人在場的規則）。"""
    return is_human_present(ctx) and presence_lapsed(ctx, now)


def _mode_capped(ctx: Any, now: float) -> bool:
    """YOLO 要不要封頂成 Auto：子代理只看派它那一輪有時鐘而且已降級（心跳派出的沒有時鐘）。"""
    if ctx.get("subagent_run") is True:
        parent = ctx.get(PARENT_PRESENCE)
        return isinstance(parent, TurnPresence) and clock_lapsed(parent, now)
    return turn_lapsed(ctx, now)


def effective_auth_level(ctx: Any, now: float, *, level: str | None = None) -> str:
    """降級時 YOLO 一律當 Auto（只降不升）；其他原樣回，不正規化、不寫回 ctx。

    ``level`` 給了就封頂它（工具拿到的模式參數），沒給用 ctx 的值。
    """
    raw = level if level is not None else ctx.get("auth_level", "Manual")
    if normalize_auth_mode(raw) == "YOLO" and _mode_capped(ctx, now):
        return "Auto"
    return raw


def breaker_kind(ctx: Any) -> BreakerKind:
    """這次送審用哪一種計數：子代理優先，其次有人在場的聊天那一輪，其他都是沒人在場。"""
    if ctx.get("subagent_run") is True:
        return BreakerKind.SUBAGENT
    if attended_turn(ctx):
        return BreakerKind.ATTENDED
    return BreakerKind.UNATTENDED


def subagent_project_commands(
    parent_ctx: Any, *, dedicated: bool, read_only: bool, stream_id: str | None, now: float
) -> bool:
    """派出時判斷：這個子代理能不能在專案裡跑指令（ADR-0333）。

    全部成立才算：派它的那一輪有人在場而且沒降級、有對話（停止監看看得到）、有回覆串流（``stream_id``）、
    不是無痕、派出時的模式是 Auto 或 YOLO（Manual 要逐條按卡，子代理那邊沒有卡）；專案在專用空間
    （``dedicated``）；不是只能看。
    """
    return (
        attended_now(parent_ctx, now)
        and bool(parent_ctx.get("session_id"))
        and bool(stream_id)
        and not parent_ctx.get("incognito")
        and normalize_auth_mode(parent_ctx.get("auth_level")) in AUTO_MODES
        and dedicated
        and not read_only
    )


def subagent_writes_held(parent_ctx: Any, *, read_only: bool) -> bool:
    """可寫的子代理在 Manual（無痕一律 Manual）下寫檔、跑指令都要人核准，子代理沒有卡，會一律被拒。

    只用來提醒靈魂（開發者通道回報 #3）：能不能做照舊由政策判定，等不等也不看它（ADR-0341）。
    """
    manual = bool(parent_ctx.get("incognito")) or (
        normalize_auth_mode(parent_ctx.get("auth_level")) not in AUTO_MODES
    )
    return manual and not read_only


def is_subagent_run(ctx: object, identity: object) -> bool:
    """這次是子代理在做：ctx 標了 ``subagent_run``，或身分是子代理角色。

    和上面的在場判斷不同，這裡也看角色：不經執行器、沒有 ctx 的直接呼叫也要算子代理
    （這個判斷只會讓子代理少做事，誤判的方向是擋下）。
    """
    get = getattr(ctx, "get", None)
    flagged = callable(get) and get("subagent_run") is True
    return flagged or getattr(identity, "agent_role", None) == SUBAGENT_ROLE


def subagent_cannot_write(vault: str, *, ctx: object, identity: object) -> bool:
    """子代理要寫自己的個人空間或舊對話庫（第 147 項）：寫了誰都看不到，一律不給。"""
    return vault in SUBAGENT_UNWRITABLE_VAULTS and is_subagent_run(ctx, identity)


def is_project_subagent(ctx: Any) -> bool:
    """窄開關打開的子代理（ADR-0333；兩個欄位都只由伺服器在派出時寫）。"""
    return ctx.get("subagent_run") is True and ctx.get(SUBAGENT_PROJECT_COMMANDS) is True


def project_subagent_parent(ctx: Any) -> AgentIdentity | None:
    """窄開關打開的子代理：派它的靈魂（審查員的費用、存下的指令輸出都歸它）；其他回 None。"""
    parent = ctx.get(PARENT_IDENTITY)
    if is_project_subagent(ctx) and isinstance(parent, AgentIdentity):
        return parent
    return None


def commands_attended(ctx: Any, now: float) -> bool:
    """專用空間的專案指令算不算「有人在場」：有人在場，或是窄開關打開的子代理（ADR-0333）。

    兩種都要還沒降級（子代理看派它那一輪的時鐘）。
    """
    return (is_human_present(ctx) or is_project_subagent(ctx)) and not presence_lapsed(ctx, now)


def commands_lapsed(ctx: Any, now: float) -> bool:
    """專用空間的專案指令因為降級才不算有人在場（心跳、派工、一般子代理一律 False）。"""
    return (is_human_present(ctx) or is_project_subagent(ctx)) and presence_lapsed(ctx, now)


# 沒人在場時，需要核准的動作交給誰（<approval_context> 與被擋建議共用，ADR-0316）
_SUBAGENT_FOLLOWUP = (
    "put the action in your report to the agent that dispatched you, so it can get approval"
)
_NO_HUMAN_FOLLOWUP = (
    "note the action in your reply or on your mission board, so a human can handle it "
    "when they return"
)


def no_human_followup(ctx: Any) -> str:
    """子代理交回派它的主代理；其他沒人在場的（心跳、派工）寫進回覆或看板。"""
    return _SUBAGENT_FOLLOWUP if ctx.get("subagent_run") else _NO_HUMAN_FOLLOWUP


def blocked_call_suggestion(ctx: Any) -> str:
    """動作被擋、而且沒有核准通道時的建議（只換 ``suggestion``，拒絕與 ``reason`` 不變）。

    執行器的三處只在沒人在場時走到；終端的舊通道（YOLO 串接指令、直接呼叫）有人在場也會走到，
    這時說中性的話。
    """
    if is_human_present(ctx):
        return (
            "Do not retry or work around this call; tell the user what it would do so "
            "they can decide or run it themselves."
        )
    return f"Do not retry or work around this call; {no_human_followup(ctx)}."
