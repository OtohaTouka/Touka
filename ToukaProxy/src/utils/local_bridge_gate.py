"""誰拿得到本機檔案工具（ADR-0312），誰能在使用者電腦上跑程式（ADR-0353 PR 6a）.

條件現在和「使用者各自授權的 MCP」相同，但刻意另寫一份：MCP 那邊放寬時，這裡不跟著放寬。
只看伺服器設定的 ctx 欄位，不讀模型參數或客戶端標頭。純函式（禁令 18）。

「能不能用那個資料夾」有三種答案（``MayUse``，ADR-0378）：資料庫剛好忙的時候是不知道，照樣不給用，
但不當成不可以：不會停掉正在跑的，也不會作廢人剛按的核准。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.models.local_bridge import helper_runs_commands
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG, is_group_model
from src.utils.presence import is_human_present, turn_lapsed
from src.utils.soul_tool_selection import ToolSelection

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

AVAILABILITY_OFFERED: Final = "offered"
AVAILABILITY_OFFLINE: Final = "offline"
AVAILABILITY_HIDDEN: Final = "hidden"
AVAILABILITY_NO_LEASE: Final = "no_lease"
AVAILABILITY_NO_FOLDER: Final = "no_folder"
AVAILABILITY_OLD_HELPER: Final = "old_helper"
AVAILABILITY_SHARED_SOUL: Final = "shared_soul"
AVAILABILITY_NOT_CHOSEN: Final = "not_chosen"  # 開放的資料夾都沒有挑這個靈魂（ADR-0376）
AVAILABILITY_PROGRAMS_ONLY: Final = "programs_only"  # 挑給它的都是可以跑程式的
AVAILABILITY_SEE_HELPER: Final = "see_helper"  # 暫停中，或小幫手沒列出來：原因在它的主視窗

# 這一輪的起點（``LocalTurn``）：只由聊天端點在驗過登入卡、確認對話是他的之後寫一次。群聊成員與
# 子代理的 ctx 是複製來的，要清成 ``None``
LOCAL_TURN_KEY: Final = "local_turn"
# 這段對話是誰的（``LocalTalk``）：兩個聊天端點查對話時寫，不管請求從哪裡來。上面那兩種也要清掉
LOCAL_TALK_KEY: Final = "local_talk"
LOCAL_TOOLS: Final = frozenset({"local_files", LOCAL_TERMINAL_TOOL})
# 不知道時隔這麼久再問一次，最多三次
ASK_AGAIN_SECONDS: Final = (0.2, 0.4, 0.8)


@dataclass(frozen=True)
class LocalTurn:
    """配對的人在自己的對話裡開始的一輪。標記與租約是開始時的；沒有租約或讀不到就是 ``None``."""

    person: str
    mark: str | None
    lease: str | None


class Whose(StrEnum):
    """這段對話是誰的，和這一輪背後的人比."""

    OWN = "own"
    NOBODY = "nobody"  # 沒有記主人：心跳建的、很早以前的
    UNSAVED = "unsaved"  # 沒有帶編號，或資料庫裡還沒有
    OTHER = "other"


@dataclass(frozen=True)
class LocalTalk:
    """``web``：網頁的持久模式，而且那邊的檢查全部過了."""

    session_id: str
    whose: Whose
    web: bool = False


@dataclass(frozen=True)
class Asker:
    """誰在問能不能用。``conversation`` 只有本人在網頁上、自己的對話才有：專案那一種依據要它."""

    person: str
    soul: str
    conversation: str = ""


def asker_of(ctx: Any, person: str) -> Asker:
    """這一輪的靈魂替這個人問；兩道閘門與每次執行都用這一個，不各自組."""
    talk = ctx.get(LOCAL_TALK_KEY)
    mine = isinstance(talk, LocalTalk) and talk.whose is Whose.OWN and talk.web
    return Asker(person, ctx["identity"].agent_id, talk.session_id if mine else "")


class MayUse(Enum):
    """能不能用。不能當布林值：不知道當成可以會放行，當成不可以會停錯."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"

    def __bool__(self) -> bool:
        raise TypeError


async def ask_again[Answer](ask: Callable[[], Answer], done: Callable[[Answer], bool]) -> Answer:
    """問到有答案為止，最多等 1.4 秒；最後一次的答案照樣回."""
    answer = ask()
    for seconds in ASK_AGAIN_SECONDS:
        if done(answer):
            break
        await asyncio.sleep(seconds)
        answer = ask()
    return answer


async def settled(may_use: Callable[[], MayUse]) -> MayUse:
    """資料庫忙一下不算：稍等再問."""
    return await ask_again(may_use, lambda answer: answer is not MayUse.UNKNOWN)


def wants_local_tools(desired: Iterable[object] | None) -> bool:
    """這個靈魂有勾動到使用者電腦的工具；沒有自己的清單就是都有."""
    return not desired or any(map(ToolSelection.parse(desired).selects, LOCAL_TOOLS))


def local_files_allowed(ctx: Any, *, request_model: str | None = None) -> bool:
    """人在場、和靈魂的前景對話，而且知道背後是哪個人。無痕對話不留痕，小幫手會留紀錄。

    別人的對話不行：讀進來的檔案會存進那個人看得到的地方。沒有寫這段對話是誰的也不行。
    """
    identity, talk = ctx.get("identity"), ctx.get(LOCAL_TALK_KEY)
    return (
        isinstance(identity, AgentIdentity)
        and not identity.is_human
        and identity.agent_id == ctx.get("agent_id")
        and bool(ctx.get("is_toukasoul"))
        and is_human_present(ctx)
        and not is_group_model(request_model)
        and not ctx.get(GROUP_MEMBER_FLAG)
        and bool(ctx.get("human_principal_id"))
        and not ctx.get("incognito")
        and isinstance(talk, LocalTalk)
        and talk.whose is not Whose.OTHER
    )


def local_files_availability(
    ctx: Any,
    *,
    now: float,
    request_model: str | None,
    pairing: Any,
    online: bool,
    has_other_owner: Callable[[AgentIdentity, str], bool],
    folders: Callable[[Asker], str],
) -> str:
    """列出工具（offered）、什麼都不說（hidden）、不列但告訴配對本人原因（其他）。

    ``folders`` 說這個靈魂有沒有資料夾可用（``local_folder_access.files_state``），前面都過了才問。

    這一輪超過 1 小時沒操作（ADR-0366）時 hidden：降級後不碰使用者電腦上的檔案。
    """
    if (
        pairing is None
        or turn_lapsed(ctx, now)
        or not local_files_allowed(ctx, request_model=request_model)
        or ctx.get("human_principal_id") != pairing.human_id
    ):
        return AVAILABILITY_HIDDEN
    # 別人擁有的靈魂看得到自己的對話和記憶，讀進來的檔案就等於給了那個人
    if has_other_owner(ctx["identity"], pairing.human_id):
        return AVAILABILITY_SHARED_SOUL
    return folders(asker_of(ctx, pairing.human_id)) if online else AVAILABILITY_OFFLINE


def local_run_availability(
    ctx: Any,
    *,
    request_model: str | None,
    human_id: str | None,
    helper_version: str | None,
    lease: str | None,
    has_other_owner: Callable[[AgentIdentity, str], bool],
    folders: Callable[[Asker], str],
    own_turn: bool = True,
) -> str:
    """能不能在使用者電腦上跑程式；列出工具和每次執行都問這一個.

    看登入的那個人（``ui_requester``），不看 ``X-Agent-ID``。``own_turn`` 只有執行時才知道
    （``own_web_turn``）：列工具的時候，這一輪的串流還沒建好。``folders`` 是
    ``local_folder_access.programs_state``。
    """
    turn, requester = ctx.get(LOCAL_TURN_KEY), ctx.get("ui_requester")
    if (
        not isinstance(turn, LocalTurn)
        or human_id is None
        or turn.person != human_id
        or not own_turn
        or not local_files_allowed(ctx, request_model=request_model)
        or ctx.get("ui_authorized") is not True
        or not isinstance(requester, AgentIdentity)
        or not requester.is_human
        or requester.agent_id != human_id
        or helper_version is None
    ):
        return AVAILABILITY_HIDDEN
    # 排在小幫手太舊、沒有租約前面：那些做好了，這個靈魂還是用不到
    if has_other_owner(ctx["identity"], human_id):
        return AVAILABILITY_SHARED_SOUL
    if not helper_runs_commands(helper_version):
        return AVAILABILITY_OLD_HELPER
    state = folders(asker_of(ctx, human_id))
    # 沒有挑這個靈魂的話，開了租約它也用不到
    return AVAILABILITY_NO_LEASE if lease is None and state != AVAILABILITY_NOT_CHOSEN else state
