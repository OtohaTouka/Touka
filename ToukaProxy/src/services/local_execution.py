"""在使用者電腦上跑程式：誰能用、準備、說過「不」、啟動前最後一次確認（ADR-0353 PR 6a）.

一個值走到底：``prepare_local_call`` 在政策之前把參數、資料夾、帳號、租約都核對好，凍結成
``LocalCall``。政策、審查員、送給小幫手的內容全部從它取，之後不再碰模型送來的參數。

不建立網頁的審批卡：人的核准只在小幫手的視窗。程式開始前小幫手會再問一次，Touka 那一刻用
``StartCheck`` 全部重看；有一樣不確定就是不要。
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

from src.models.local_bridge import MAX_REQUESTER_CHARS, UNSAFE_TEXT_PATTERN
from src.models.safety import local_level
from src.services import destructive_ops, tool_errors
from src.services.attended_review import own_web_turn, own_web_turn_present
from src.services.authorization_gateway import has_another_owner
from src.services.human_voice import human_refused
from src.services.interjection_queue import interjection_queue
from src.services.local_bridge import (
    ACTION_RUN_PRESENCE,
    CODE_FOLDER_TAKEN,
    CODE_FOLDER_UNCLEAR,
    get_local_bridge,
)
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_access import (
    NO_REPORT,
    SEE_HELPER,
    UNCLEAR,
    by_name,
    folders_ready,
    network_now,
    not_open,
    offline_now,
    pass_for,
    programs_state,
)
from src.services.local_review import local_review_for
from src.services.local_runs import get_local_runs
from src.services.paired_account import paired_account_now
from src.services.parent_turn import own_turn_over
from src.services.running_commands import TURN_MARK_KEY, command_owner, running_commands
from src.services.stream_buffer_service import stream_buffer_service
from src.tools.contracts import validate_native_arguments
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.async_db import session_service
from src.utils.isolation_policy import LOCAL_EXECUTE_ACTION, LOCAL_TERMINAL_TOOL
from src.utils.local_bridge_gate import (
    AVAILABILITY_HIDDEN,
    AVAILABILITY_NO_LEASE,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_OLD_HELPER,
    AVAILABILITY_SEE_HELPER,
    AVAILABILITY_SHARED_SOUL,
    LOCAL_TURN_KEY,
    LocalTurn,
    MayUse,
    asker_of,
    local_run_availability,
    settled,
)
from src.utils.local_bridge_signing import (
    DECIDED_BY_HELPER_PROMPT,
    DECIDED_BY_REVIEWER,
    DECIDED_BY_YOLO,
)
from src.utils.presence import PRESENCE_LAPSED, TURN_STREAM_ID, turn_lapsed
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from src.models.identity import AgentIdentity
    from src.models.local_bridge import LocalFolderSeen
    from src.models.policy import PolicyContext, PolicyDecision
    from src.services.local_folder_access import Basis, FolderPass
    from src.services.local_review import LocalReview
    from src.services.local_runs import LocalRun
    from src.services.running_commands import CommandOwner
    from src.services.stream_buffer_service import TurnAnswers
    from src.utils.local_bridge_gate import Asker

logger = logging.getLogger(__name__)

RUN: Final = "run"
RESULT: Final = "result"
# 為什麼要人按：小幫手的視窗照代碼說明。政策給的是 manual、unclear、no_words、refused
WHY_HOOK: Final = "hook"
WHY_REVIEWER: Final = "reviewer"
WHY_SPOKE: Final = "spoke"
WHY_REFUSED: Final = "refused"
WHY_UNSURE: Final = "unsure"
# 不能開始的原因（``StartCheck.why``；另外有 ``WHY_REFUSED``、``WHY_SPOKE``、``CODE_FOLDER_*``）
GONE: Final = "gone"  # 這一輪停止或結束了
CHANGED: Final = "changed"  # 帳號、租約和這一輪開始時不同，或被叫停
TOO_MANY: Final = "too_many"  # 還在跑的記不下了
NETWORK_UNCLEAR: Final = "network_unclear"  # 審查員以為不能上網，現在不確定了：要重審
LAST_LOOKS: Final = 3  # 開始前最後那幾項剛好讀不到時，最多從頭問幾次；小幫手只等 10 秒

_UNSAFE: Final = re.compile(UNSAFE_TEXT_PATTERN)


@dataclass(frozen=True)
class LocalCommand:
    """要跑的一個指令。``heard`` 是準備時這一輪人說過幾次話，開始前再比一次."""

    command: str
    given: str
    folder: str
    path: str
    subfolder: str
    may_use: FolderPass
    turn: LocalTurn
    conversation: str
    owner: CommandOwner
    heard: int | None
    review: LocalReview | None = None
    decided_by: str = DECIDED_BY_HELPER_PROMPT
    why: str = ""
    review_reason: str | None = None

    def shown(self) -> dict[str, str]:
        """審查員看到的；完整路徑有使用者名稱，不給."""
        return {
            "command": self.command,
            "input": self.given,
            "folder": self.folder,
            "subfolder": self.subfolder,
        }

    @property
    def reviewed_as_offline(self) -> bool:
        """審查員放行時以為它不能上網（ADR-0383）。這個前提也蓋章送給小幫手（ADR-0384）."""
        by_reviewer = self.decided_by == DECIDED_BY_REVIEWER
        return by_reviewer and self.review is not None and self.review.offline

    def asks(self, why: str) -> LocalCommand:
        """改成要人在小幫手的視窗按."""
        return replace(self, decided_by=DECIDED_BY_HELPER_PROMPT, why=why)


@dataclass(frozen=True)
class LocalCall:
    """核對過的一次呼叫。``facts`` 是政策要看的；``run`` 是看輸出、停止的那一個."""

    facts: Mapping[str, Any]
    command: LocalCommand | None = None
    run: LocalRun | None = None
    action: str = RUN
    start: int | None = None
    wait: int = 0

    def seen_by_policy(self, context: PolicyContext) -> PolicyContext:
        """政策看的是這一份，不是模型送來的參數."""
        changes: dict[str, Any] = {"environment": {**context.environment, **self.facts}}
        if self.command is not None:
            changes |= {"action": LOCAL_EXECUTE_ACTION, "resource": self.command.command}
        return context.model_copy(update=changes)

    def cleared(
        self,
        ask: str | None,
        approved_by: str | None,
        review_reason: str | None,
        *,
        allowed: bool,
    ) -> LocalCall:
        """核准段之後填上誰決定的；``ask`` 是要人按的原因，``allowed`` 是政策直接放行."""
        if self.command is None:
            return self
        if ask is None and approved_by == APPROVED_BY_AUTO_REVIEWER:
            command = replace(self.command, decided_by=DECIDED_BY_REVIEWER)
        elif ask is None and allowed:
            command = replace(self.command, decided_by=DECIDED_BY_YOLO)
        else:
            command = replace(self.command.asks(ask or WHY_UNSURE), review_reason=review_reason)
        return replace(self, command=command)


def why_ask(decision: PolicyDecision, *, hook: bool, reviewed: bool) -> str:
    """要人按的原因代碼：hook ＞ 審查員 ＞ 政策."""
    if hook:
        return WHY_HOOK
    return WHY_REVIEWER if reviewed else str(decision.metadata.get("why", "manual"))


# --- 誰能用 ---


async def begin_local_turn(ctx: Any, requester: AgentIdentity, owner_id: str | None) -> None:
    """聊天端點驗過登入卡、讀過對話之後記下這一輪的起點；只寫一次。

    起點的標記是驗卡之後才讀的：中間改了密碼，``running_commands`` 從驗卡之前就記著
    （``TURN_MARK_KEY``），開始前會比出來。沒有登入卡就沒有那個記號，用不到這個工具。
    """
    person = requester.agent_id
    pairing = get_local_pairing_store().current()
    if pairing is None or pairing.human_id != person or owner_id != person:
        return
    if not isinstance(ctx.get(TURN_MARK_KEY), int):
        return
    lease = get_local_bridge().lease_for_run()
    mark = await asyncio.to_thread(paired_account_now, person) if lease is not None else None
    ctx[LOCAL_TURN_KEY] = LocalTurn(person, mark, lease)


def local_availability(
    ctx: Any, *, request_model: str | None, own_turn: bool = True, basis: Basis | None = None
) -> str:
    """這一輪能不能在使用者電腦上跑程式；列工具與每次執行共用。執行時不給 ``basis``，重新問."""
    pairing, bridge = get_local_pairing_store().current(), get_local_bridge()
    return local_run_availability(
        ctx,
        request_model=request_model,
        human_id=pairing.human_id if pairing is not None else None,
        helper_version=bridge.helper_version,
        lease=bridge.lease_for_run(),
        has_other_owner=has_another_owner,
        folders=lambda asker: programs_state(asker, basis),
        own_turn=own_turn,
    )


# --- 準備 ---


def refused(message: str, reason: str, suggestion: str) -> str:
    """沒有做，以及接下來該怎麼辦."""
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        message,
        suggestion=suggestion,
        denied_tool=LOCAL_TERMINAL_TOOL,
        reason=reason,
    )


NOT_OFFERED: Final = refused(
    "Programs run on the user's computer only in a turn the paired person started on the web, in "
    "their own conversation with their own soul.",
    "local_terminal_unavailable",
    "Do not try another way to reach the user's computer.",
)
SHARED_SOUL: Final = refused(
    "This soul has another owner, who can read its conversations, so it cannot use the user's "
    "computer.",
    "shared_soul",
    "Ask the user to switch to a soul only they own. Do not try another way.",
)
NOT_CHECKED: Final = refused(
    "Touka could not check this request just now, so nothing was done.",
    "not_checked",
    "Tell the user. Do not try another way to reach the user's computer.",
)
NO_LEASE: Final = refused(
    "There is no lease for running programs right now: not started, ended or paused (it lasts 7 "
    "days at a time).",
    "no_lease",
    "Ask the user to look at the lease row in the local helper's main window. If there is none, "
    "they right-click the helper icon in the taskbar corner and choose 開始租約; if it is paused, "
    "the row says why. Do not try another way.",
)
OLD_HELPER: Final = refused(
    "The user's local helper is too old to run programs.",
    "old_helper",
    "Ask the user to update the local helper. Do not try another way.",
)
NO_FOLDER: Final = refused(
    "No folder on the user's computer is open for running programs.",
    "no_folder",
    "Ask the user to open one in the local helper. Do not try another way.",
)
NOT_CHOSEN: Final = refused(
    "The user has not let this soul use any folder that runs programs.",
    "folder_not_chosen",
    "Ask the user to press 選靈魂 and tick this soul on a folder marked 可以跑程式, in Touka's "
    "settings under 本機小幫手, or to add that folder to this conversation's project. Do not try "
    "another way.",
)
PRESENCE_LAPSED_RUN: Final = refused(
    "The user stepped away, or has not done anything in this conversation for over an hour, so "
    "nothing runs on their computer until they do.",
    PRESENCE_LAPSED,
    "Do not try another way to reach the user's computer; say what you would run.",
)
START_OVER: Final = refused(
    "The user's sign-in, this soul's owners or the lease in the local helper changed since this "
    "turn started, so nothing more runs in it.",
    "start_over",
    "Tell the user, and wait for their next message.",
)
_NOT_NOW: Final = {
    AVAILABILITY_NO_LEASE: NO_LEASE,
    AVAILABILITY_NOT_CHOSEN: NOT_CHOSEN,
    AVAILABILITY_SEE_HELPER: SEE_HELPER,
}
_NO_SUCH_RUN: Final = tool_errors.build_tool_error(
    tool_errors.RESOURCE_NOT_FOUND,
    "This conversation has no such run: wrong id, an earlier lease, or Touka was restarted.",
    suggestion="The user can see what is running in the local helper.",
)


async def prepare_local_call(
    args: dict[str, Any], ctx: Any, session_id: str | None, *, model: str | None
) -> LocalCall | str:
    """政策之前核對一次；不能做就回給模型看的錯誤."""
    values, error = validate_native_arguments(LOCAL_TERMINAL_TOOL, args)
    if error is not None:
        return error
    state = local_availability(ctx, request_model=model, own_turn=own_web_turn(ctx))
    turn, identity = ctx.get(LOCAL_TURN_KEY), ctx.get("identity")
    if state == AVAILABILITY_HIDDEN or session_id is None:
        return NOT_OFFERED
    if state == AVAILABILITY_SHARED_SOUL:  # 之前跑的也不給看輸出、停止
        return SHARED_SOUL
    if state == AVAILABILITY_OLD_HELPER:  # 看輸出、停止它也看不懂
        return OLD_HELPER
    # 在等任何東西之前數：準備的期間人說了話，開始前才比得出來
    heard = stream_buffer_service.human_inputs(session_id, ctx.get(TURN_STREAM_ID))
    owner = _owner(ctx, identity, turn, session_id)
    if values["action"] != RUN:
        return _about_a_run(values, ctx, turn, owner, session_id)
    if turn_lapsed(ctx, get_current_epoch()):  # 降級後不跑（ADR-0366）；看輸出、停止照常
        return PRESENCE_LAPSED_RUN
    if state != AVAILABILITY_OFFERED:
        return _NOT_NOW.get(state, NO_FOLDER)
    asker = asker_of(ctx, turn.person)
    folder = await _find_folder(asker, values.get("folder", ""))
    if isinstance(folder, str):
        return folder
    mark = await asyncio.to_thread(paired_account_now, turn.person)
    if not _still_the_same(turn, mark, owner):
        return START_OVER
    stream_id, level = ctx.get(TURN_STREAM_ID), ctx.get("auth_level", "Manual")
    facts: dict[str, Any] = {
        "auth_level": level,
        "given": values.get("input", ""),
        "own_web_turn": own_web_turn(ctx),
        "person_present": level == "YOLO" and await _person_present(identity.agent_id),
    }
    review = await local_review_for(ctx, session_id) if local_level(facts) == "Auto" else None
    if review is not None:
        review = replace(review, offline=folder.network is False)
    answers = stream_buffer_service.answers(session_id, stream_id)
    facts["own_words"] = review is not None
    facts["refused_this_turn"] = answers is None or answers.refused
    command = LocalCommand(
        command=values["command"],
        given=facts["given"],
        folder=folder.name,
        path=folder.path,
        subfolder=values.get("subfolder", ""),
        may_use=pass_for(asker, [folder]),
        turn=turn,
        conversation=await _conversation_title(session_id),
        owner=owner,
        heard=heard,
        review=review,
    )
    return LocalCall(facts, command)


def _owner(ctx: Any, identity: AgentIdentity, turn: LocalTurn, session_id: str) -> CommandOwner:
    """改密碼、停權、刪對話、靈魂換主人、還原都從這一輪驗登入卡之前算起（ADR-0363）."""
    return command_owner(
        identity,
        user_id=turn.person,
        sessions=(session_id,),
        project_id=None,
        folder=None,
        since=running_commands.mark(),
        turn_since=ctx.get(TURN_MARK_KEY),
    )


def _still_the_same(turn: LocalTurn, mark: str | None, owner: CommandOwner) -> bool:
    """帳號、租約都和這一輪開始時相同，中間也沒有被叫停過."""
    return (
        turn.mark is not None
        and turn.lease is not None
        and mark == turn.mark
        and get_local_bridge().lease_for_run() == turn.lease
        and running_commands.called_off(owner) is None
    )


def _about_a_run(
    values: dict[str, Any], ctx: Any, turn: LocalTurn, owner: CommandOwner, session_id: str
) -> LocalCall | str:
    """看輸出、停止：只限同一個人、靈魂、對話開的；看輸出另外要同一個帳號標記與租約."""
    action = values["action"]
    run = get_local_runs().find(
        values["run"],
        person=turn.person,
        soul=str(ctx.get("agent_id") or ""),
        session_id=session_id,
    )
    if run is None:
        return _NO_SUCH_RUN
    if action == RESULT and (
        (run.mark, run.lease) != (turn.mark, turn.lease)
        or not _still_the_same(turn, turn.mark, owner)
    ):
        return _NO_SUCH_RUN
    return LocalCall(
        {"own_web_turn": own_web_turn(ctx), "tool_action": action},
        run=run,
        action=action,
        start=values.get("start"),
        wait=values.get("wait_seconds", 0),
    )


async def _find_folder(asker: Asker, name: str) -> LocalFolderSeen | str:
    mine = await folders_ready(asker, [name])
    if mine is None:
        return NO_REPORT
    runs = [one for one in mine.entries if one.executable]
    found = by_name(runs, name)
    if found is None:
        if mine.unsure:
            return UNCLEAR
        message = "No folder with that name is open to this soul for running programs."
        return not_open(message, [one for one in runs if one.usable])
    return found if found.usable else SEE_HELPER


async def _person_present(soul: str) -> bool:
    """人在不在電腦前；不是明確說在就當成不在。只拿來變嚴，小幫手自己還會再看."""
    result = await get_local_bridge().submit(ACTION_RUN_PRESENCE, {}, soul)
    return result.status == "ok" and result.data == {"away": False}


async def _conversation_title(session_id: str) -> str:
    """視窗上顯示是哪一段對話；拿不到就用編號."""
    try:
        session = await session_service.get_session_by_id(session_id)
    except Exception:
        logger.warning("The conversation title could not be read", exc_info=True)
        session = None
    return shown_name((session or {}).get("title"), session_id)


def shown_name(value: object, fallback: str) -> str:
    """小幫手視窗上能顯示的名字：拿掉控制字元與改變顯示方向的字元，限制長度."""
    text = value if isinstance(value, str) else ""
    text = _UNSAFE.sub(" ", text).encode("utf-8", errors="ignore").decode("utf-8").strip()
    return text[:MAX_REQUESTER_CHARS] or fallback[:MAX_REQUESTER_CHARS]


# --- 說過「不」 ---


def answers_of(ctx: Any) -> TurnAnswers | None:
    """這一輪裡人的回答；這一輪已經結束是 ``None``."""
    return stream_buffer_service.answers(ctx.get("session_id"), ctx.get(TURN_STREAM_ID))


async def note_no(ctx: Any) -> None:
    """人說了「不」：這一輪剩下的都要他按，審查員那一套也跟著變嚴."""
    await human_refused(ctx.get("session_id"), ctx.get(TURN_STREAM_ID))


def changed_since(command: LocalCommand, ctx: Any) -> str | None:
    """照模式放行之後，人說了「不」、又說了話，或說過的話靈魂還沒讀到；要人按的不看."""
    if command.decided_by == DECIDED_BY_HELPER_PROMPT:
        return None
    answers = answers_of(ctx)
    if answers is None or answers.refused:
        return WHY_REFUSED
    turn = (str(ctx.get("session_id")), str(ctx.get(TURN_STREAM_ID)))
    unread = any(one.status == "queued" for one in interjection_queue.list_items(*turn))
    heard = stream_buffer_service.human_inputs(*turn)
    return WHY_SPOKE if unread or heard is None or heard != command.heard else None


class StartCheck:
    """小幫手要啟動程式了，Touka 最後看一次.

    要等的先做（送出紀錄、資料夾、最後才讀帳號），``_decide`` 回到事件迴圈後一口氣比完，不再等。
    ``why`` 是沒答應的原因，``run`` 是答應時登記的那一個。
    """

    def __init__(self, command: LocalCommand, ctx: Any) -> None:
        self._command = command
        self._ctx = ctx
        self.why: str | None = None
        self.run: LocalRun | None = None

    async def __call__(self) -> Callable[[str], bool] | None:
        """``RunTicket.check``."""
        command = self._command
        if command.decided_by == DECIDED_BY_REVIEWER and (
            command.review is None or not await command.review.still_owned()
        ):
            self.why = WHY_SPOKE
            return None
        mark = None
        for _ in range(LAST_LOOKS):
            await settled(command.may_use)
            mark = await asyncio.to_thread(self._account_now)
            if command.may_use() is not MayUse.UNKNOWN:  # 讀帳號時資料庫剛好忙：人按的核准不能作廢
                break
        return lambda job: self._decide(job, mark)

    def _account_now(self) -> str | None:
        """帳號現在的標記；靈魂多了別的擁有者就當成沒有."""
        person = self._command.turn.person
        if has_another_owner(self._ctx["identity"], person):
            return None
        return paired_account_now(person)

    def _decide(self, job: str, mark: str | None) -> bool:
        command, ctx, allowed = self._command, self._ctx, self._command.may_use()
        held = destructive_ops.is_held(ctx["identity"])  # 正在重置或刪除這個靈魂
        if held or own_turn_over(ctx) or not own_web_turn_present(ctx, get_current_epoch()):
            self.why = GONE
        elif not _still_the_same(command.turn, mark, command.owner):
            self.why = CHANGED
        elif allowed is not MayUse.YES:
            self.why = CODE_FOLDER_TAKEN if allowed is MayUse.NO else CODE_FOLDER_UNCLEAR
        elif command.reviewed_as_offline and not offline_now(command.path):
            self.why = NETWORK_UNCLEAR
        else:
            self.why = changed_since(command, ctx)
        if self.why is None:
            self.run = get_local_runs().begin(
                job,
                person=command.turn.person,
                mark=str(mark),
                lease=str(command.turn.lease),
                owner=command.owner,
                may_use=command.may_use,
                network=network_now(command.path),
                ctx=ctx,
            )
            self.why = None if self.run is not None else TOO_MANY
        return self.run is not None
