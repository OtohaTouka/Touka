"""誰拿得到本機檔案工具（ADR-0312），誰能在使用者電腦上跑程式（ADR-0353 PR 6a）.

條件現在和「使用者各自授權的 MCP」相同，但刻意另寫一份：MCP 那邊放寬時，這裡不跟著放寬。
只看伺服器設定的 ctx 欄位，不讀模型參數或客戶端標頭。純函式（禁令 18）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from src.models.identity import AgentIdentity
from src.models.local_bridge import helper_runs_commands
from src.utils.mcp_request_identity import GROUP_MEMBER_FLAG, is_group_model
from src.utils.presence import is_human_present, turn_lapsed

if TYPE_CHECKING:
    from collections.abc import Callable

AVAILABILITY_OFFERED: Final = "offered"
AVAILABILITY_OFFLINE: Final = "offline"
AVAILABILITY_HIDDEN: Final = "hidden"
AVAILABILITY_NO_LEASE: Final = "no_lease"
AVAILABILITY_NO_FOLDER: Final = "no_folder"
AVAILABILITY_OLD_HELPER: Final = "old_helper"
AVAILABILITY_SHARED_SOUL: Final = "shared_soul"
AVAILABILITY_NOT_CHOSEN: Final = "not_chosen"  # 開放的資料夾都沒有挑這個靈魂（ADR-0378）
AVAILABILITY_PROGRAMS_ONLY: Final = "programs_only"  # 挑給它的都是可以跑程式的
AVAILABILITY_SEE_HELPER: Final = "see_helper"  # 暫停中，或小幫手沒列出來：原因在它的主視窗

# 這一輪的起點（``LocalTurn``）：只由聊天端點在驗過登入卡、確認對話是他的之後寫一次。群聊成員與
# 子代理的 ctx 是複製來的，要清成 ``None``
LOCAL_TURN_KEY: Final = "local_turn"


@dataclass(frozen=True)
class LocalTurn:
    """配對的人在自己的對話裡開始的一輪。標記與租約是開始時的；沒有租約或讀不到就是 ``None``."""

    person: str
    mark: str | None
    lease: str | None


def local_files_allowed(ctx: Any, *, request_model: str | None = None) -> bool:
    """人在場、和靈魂的前景對話，而且知道背後是哪個人。無痕對話不留痕，小幫手會留紀錄。"""
    identity = ctx.get("identity")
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
    )


def local_files_availability(
    ctx: Any,
    *,
    now: float,
    request_model: str | None,
    pairing: Any,
    online: bool,
    has_other_owner: Callable[[AgentIdentity, str], bool],
    folders: Callable[[AgentIdentity, str], str],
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
    return folders(ctx["identity"], pairing.human_id) if online else AVAILABILITY_OFFLINE


def local_run_availability(
    ctx: Any,
    *,
    request_model: str | None,
    human_id: str | None,
    helper_version: str | None,
    lease: str | None,
    has_other_owner: Callable[[AgentIdentity, str], bool],
    folders: Callable[[AgentIdentity, str], str],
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
    state = folders(ctx["identity"], human_id)
    # 沒有挑這個靈魂的話，開了租約它也用不到
    return AVAILABILITY_NO_LEASE if lease is None and state != AVAILABILITY_NOT_CHOSEN else state
