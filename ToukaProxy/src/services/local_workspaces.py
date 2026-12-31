"""設定頁新增、放寬工作區（ADR-0384）：送出前的檢查、看小幫手做完了沒、把這次勾的靈魂存進名單.

小幫手只說「人同意了」，有沒有做成看它之後的回報；結論只定一次。沒做成、不確定的都不存靈魂。
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import replace
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Final, Literal

from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_bridge import (
    LocalWorkspaceRequest,
    LocalWorkspaceResult,
    helper_takes_workspace,
    shown_safely,
)
from src.models.local_folder_souls import (
    MAX_SOUL_CHARS,
    MAX_SOULS_PER_FOLDER,
    LocalWorkspaceProgress,
)
from src.services.local_bridge import (
    ACTION_REQUEST_WORKSPACE,
    CODE_BUSY,
    CODE_HELPER_TOO_OLD,
    CODE_NEEDS_NEW_PAIRING,
    CODE_NO_DECISION,
    CODE_OFFLINE,
    CODE_PAIRING_CHANGED,
    CODE_RESULT_UNKNOWN,
    CODE_TIMED_OUT,
    WORKSPACE_WAIT_SECONDS,
    get_local_bridge,
    workspace_result_from,
    workspace_signer,
)
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_access import pairing_of
from src.services.local_folder_settings import check_souls, let_use, take_away
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.local_workspace_wishes import Wish, get_local_workspace_wishes
from src.services.project_workspaces import projects_using
from src.utils.local_bridge_signing import decision_key_from_hex
from src.utils.task_utils import spawn_logged

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.models.identity import AgentIdentity
    from src.models.local_bridge import (
        LocalDecision,
        LocalFolderList,
        LocalFolderSeen,
        LocalJobResult,
        WorkspaceLease,
    )
    from src.models.local_folder_souls import LocalFolderProject, LocalWorkspaceWish
    from src.services.local_workspace_wishes import WishState

logger = logging.getLogger(__name__)

SAVING: Final = "local-workspace-souls"
CODE_EXPOSED: Final = "helper_exposed"
# 確定什麼都沒做的代碼；不在這裡的一律是不確定（docs/architecture/PROXY_INTERFACE.md）
NOTHING_DONE: Final = frozenset({
    CODE_OFFLINE, CODE_BUSY, CODE_HELPER_TOO_OLD, CODE_TIMED_OUT, CODE_PAIRING_CHANGED,
    CODE_EXPOSED, "open_paused", "approval_busy", "approval_cooldown", "bad_signature",
    "bad_request", CODE_NEEDS_NEW_PAIRING, "exec_remove_only", "python_only_new", "io_error",
    "internal", "not_opened", CODE_NO_DECISION, "lease_not_with_this",
})  # fmt: skip
_FIELDS: Final = tuple(LocalWorkspaceRequest.model_fields)
_NO_IDEA: Final = LocalWorkspaceResult(status="error", code=CODE_RESULT_UNKNOWN)
_PROJECT_NAME_CHARS: Final = 80
# 小幫手的視窗只列前 10 行：專案多的收成一行，才看得到靈魂
_PROJECTS_SHOWN: Final = 3
_ALL_YOURS: Final = "的對話（只屬於你的靈魂都用得到）"


def _entry(listed: LocalFolderList, key: str) -> LocalFolderSeen | None:
    return next((one for one in listed.folders or [] if folder_key(one.path) == key), None)


def _why_not(
    listed: LocalFolderList, entry: LocalFolderSeen | None, body: LocalWorkspaceWish
) -> str | None:
    """不能送的原因。比現在窄的不送：小幫手不會照著縮小，人看到的也已經是舊的."""
    if listed.state == "offline":
        return CODE_OFFLINE
    new_fields = bool(body.create or body.start_lease)
    if not helper_takes_workspace(get_local_bridge().helper_version, new_fields=new_fields):
        return CODE_HELPER_TOO_OLD
    if listed.state != "ok":
        return "list_not_ready"
    if listed.exposed:
        return CODE_EXPOSED
    if body.adding:
        return None if entry is None else "workspace_listed"
    if entry is None:
        return "workspace_not_listed"
    if body.start_lease and entry.executable:
        # 只有這次才變成可以跑程式的會問租約；已經可以的，人看到的是舊的畫面
        return "workspace_changed"
    narrower = (entry.writable and not body.writable) or (entry.executable and not body.executable)
    # 一般資料夾的上網小幫手不回報；可以跑程式的卻不知道，也請人重看
    if entry.executable:
        narrower = narrower or entry.network is None or (entry.network and not body.network)
    return "workspace_changed" if narrower else None


def _for_the_window(
    using: Mapping[str, Sequence[LocalFolderProject]] | None,
    key: str,
    project: str | None,
    souls: Sequence[str],
) -> list[str]:
    """小幫手的視窗上「給誰用」：專案的對話也用得到，一起說。空的會變成另一句話，所以一定有一行."""
    lines = [f"存好之後，專案「{_short(project)}」{_ALL_YOURS}"] * bool(project)
    if using is None:
        lines.append("讀不到有哪些專案在用")
    else:
        names = [_short(one.name) for one in using.get(key, [])]
        lines += [f"專案「{name}」{_ALL_YOURS}" for name in names[:_PROJECTS_SHOWN]]
        if len(names) > _PROJECTS_SHOWN:
            lines.append(f"另外 {len(names) - _PROJECTS_SHOWN} 個專案{_ALL_YOURS}")
    lines = [*lines, *souls] or ["還沒選：同意之後，誰都還不能用"]
    return [shown_safely(line, MAX_SOUL_CHARS) for line in lines[:MAX_SOULS_PER_FOLDER]]


def _short(name: str | None) -> str:
    return shown_safely(name or "", _PROJECT_NAME_CHARS)


def _souls_now(person: str, key: str) -> list[str]:
    """名單檔裡這個資料夾現在給誰；讀不到不能當成沒有人."""
    picked = get_local_folder_souls().picked(person)
    if picked is None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED)
    return next((one.souls for one in picked if one.key == key), [])


async def ask_helper(admin: AgentIdentity, body: LocalWorkspaceWish) -> LocalWorkspaceProgress:
    """送一份設定給小幫手，不等人按。不能送的馬上說原因，什麼都不改."""
    using = await projects_using(admin.agent_id)
    # 從這裡到登記好都沒有 await：中間不會換配對，也不會有另一件登記進來
    record, person = pairing_of(admin), admin.agent_id
    wishes, bridge = get_local_workspace_wishes(), get_local_bridge()
    asked = LocalWorkspaceRequest(**body.model_dump(include=set(_FIELDS)))
    path, souls = asked.path, tuple(dict.fromkeys(body.souls))
    wish = Wish(
        ticket=secrets.token_urlsafe(16), person=person, generation=record.generation,
        key=folder_key(path), name=PureWindowsPath(path).name or path, asked=asked,
        adding=body.adding, souls=souls, heard_at=wishes.clock(),
    )  # fmt: skip
    listed, key = bridge.folder_list(), decision_key_from_hex(record.decision_key)
    why = _why_not(listed, _entry(listed, wish.key), body)
    if key is None or why is not None:
        return _shown(replace(wish, ended=("not_done", why or CODE_NEEDS_NEW_PAIRING)))
    check_souls(person, souls)
    before = _souls_now(person, wish.key)
    if not wishes.begin(wish):
        return _shown(replace(wish, ended=("not_done", "workspace_busy")))
    try:
        # 人按同意的那一刻，記得的就馬上用得到：這次沒勾的要先拿掉
        if body.adding and (left := set(before) - set(souls)):
            await take_away(person, wish.key, left)
    except BaseException:
        wishes.end(wish)
        raise
    if wishes.current is not wish:
        raise ToukaException(ErrorCode.LOCAL_HELPER_PAIRING_CHANGED)
    said = _for_the_window(using, wish.key, body.project, souls if body.adding else before)
    # 沒有要建的不帶那一格：0.19.0 多看到一格就整件拒絕
    args = {**asked.model_dump(exclude_none=True), "souls": said}
    spawn_logged(_wait_for_the_answer(wish, key, args), name="local-workspace-request")
    return _shown(wish)


async def _wait_for_the_answer(wish: Wish, key: bytes, args: dict[str, object]) -> None:
    sign, clock = workspace_signer(key, args), get_local_workspace_wishes().clock

    def signer(job_id: str) -> LocalDecision:
        wish.job, wish.window_until = job_id, clock() + WORKSPACE_WAIT_SECONDS
        return sign(job_id)

    answer = _NO_IDEA
    try:
        answer = workspace_result_from(
            await get_local_bridge().submit(
                ACTION_REQUEST_WORKSPACE, args, wish.person, signer=signer
            )
        )
    finally:  # 出了錯也要有結果，不然之後的都送不出去
        wish.answer, wish.heard_at = answer, clock()
        _settle(wish)


def note_report() -> None:
    """小幫手剛回報：看手上那一件做完了沒。不等存好：小幫手 10 秒就不等了，檔案的鎖最多 30 秒."""
    wishes = get_local_workspace_wishes()
    wish = wishes.current
    bridge = get_local_bridge()
    if wish is None or wish.job is None or bridge.is_waiting(wish.job):
        # 還沒送出或還排著：會被哪一次啟動拿走還不知道
        return
    working = bridge.workspace_seen(wish.job)
    if working or (working is False and not wish.seen):
        wish.seen, wish.heard_at = True, wishes.clock()
    start = bridge.helper_start
    wish.start = wish.start or start
    wish.restarted = working is None and start not in (None, wish.start)
    if wish.restarted:  # 人可能剛按過，所以是不確定
        wish.answer = wish.answer or _NO_IDEA
    _settle(wish)


def late_answer(job_id: str, result: LocalJobResult) -> None:
    """斷線過、通道不等了才到的回答：人按了拒絕的，視窗已經關了，不用再等.

    同意的不看：小幫手正要開始做，之後的回報會說。
    """
    wish, answer = get_local_workspace_wishes().current, workspace_result_from(result)
    if wish is None or wish.job != job_id or wish.seen or answer.code not in NOTHING_DONE:
        return
    if wish.answer is not None and wish.answer.code == CODE_RESULT_UNKNOWN:
        wish.answer = answer
        _settle(wish)


def progress_for(person: str) -> LocalWorkspaceProgress | None:
    """設定頁看的：這個人送出去的那一件."""
    wish = get_local_workspace_wishes().current
    return None if wish is None or wish.person != person else _shown(wish)


def _shown(wish: Wish) -> LocalWorkspaceProgress:
    state, code = wish.look(get_local_workspace_wishes().clock())
    return LocalWorkspaceProgress(
        ticket=wish.ticket,
        state=state,
        code=code,
        id=wish.key,
        name=wish.name,
        adding=wish.adding,
        souls_saved=wish.saved if state == "done" else None,
        lease=_lease_of(wish, state, code) if wish.asked.start_lease else None,
    )


def _lease_of(
    wish: Wish, state: WishState, code: str | None
) -> Literal["waiting", WorkspaceLease, "unsure"]:
    """順便開的租約怎樣了。只照小幫手說的：沒說就是不確定，不從別處猜."""
    if state in ("asking", "checking"):
        return "waiting"
    if state == "not_done" and code is not None:
        return "not_started"  # 小幫手根本沒有動手
    return wish.lease or "unsure"


def _settle(wish: Wish) -> None:
    """有結論就記下來；做好了而且有勾靈魂的，背景存進名單."""
    wishes = get_local_workspace_wishes()
    if wishes.current is not wish:
        return
    if wish.ended is None:
        # 名單還說不準的時候也先記住
        wish.lease = wish.lease or get_local_bridge().workspace_lease(wish.job)
        wish.ended = _outcome(wish)
        if wish.ended is None:
            return
        wish.heard_at = wishes.clock()
    if wish.ended[0] == "done" and wish.souls and not wish.saving and wish.saved is None:
        wish.saving = True
        spawn_logged(_save_souls(wish), name=SAVING)


def _outcome(wish: Wish) -> tuple[Literal["done", "not_done"], str | None] | None:
    """做好了、沒有做，或還不知道。看名單上有沒有照送出的改."""
    bridge, answer = get_local_bridge(), wish.answer
    if answer is not None and answer.code in NOTHING_DONE:
        return "not_done", answer.code
    listed = bridge.folder_list()
    entry = _entry(listed, wish.key)
    if answer is not None and answer.status == "no_change":
        # 小幫手的名單上已經有、不比要求的窄；這裡看到的比較窄，就是還沒跟上
        behind = entry is None or _narrower(entry, wish.asked)
        same, code = None if behind else _same(entry, wish.asked), "no_change"
    elif bridge.workspace_seen(wish.job) is not False:
        return None
    elif entry is None:
        same, code = None if listed.omitted else False, None
    else:
        same, code = _same(entry, wish.asked), None
    if same is None:
        return None
    return ("done", None) if same else ("not_done", code)


def _narrower(entry: LocalFolderSeen, asked: LocalWorkspaceRequest) -> bool:
    return (
        (asked.writable and not entry.writable)
        or (asked.executable and not entry.executable)
        or (asked.network and entry.network is False)
    )


def _same(entry: LocalFolderSeen, asked: LocalWorkspaceRequest) -> bool | None:
    """名單上的和送出的一樣嗎；不知道能不能上網、暫停中的是 ``None``."""
    if (entry.writable, entry.executable) != (asked.writable, asked.executable):
        return False
    if entry.executable and entry.network not in (None, asked.network):
        return False
    if not entry.usable or (entry.executable and entry.network is None):
        return None
    return True


async def _save_souls(wish: Wish) -> None:
    def still_wanted() -> None:
        """在檔案的鎖裡、寫之前再看一次：等的時候可能換了配對、拿掉了靈魂."""
        pairing = get_local_pairing_store().current()
        same = pairing is not None and pairing.generation == wish.generation
        if not same or wish.lost or get_local_workspace_wishes().current is not wish:
            raise ToukaException(ErrorCode.LOCAL_HELPER_PAIRING_CHANGED)

    saved = False
    try:
        await let_use(wish.person, wish.key, list(wish.souls), still_wanted)
        saved = True
    except ToukaException as exc:
        logger.warning("The souls picked for a new workspace were not saved: %s", exc.code.value)
    finally:
        wish.saved, wish.saving = saved, False
