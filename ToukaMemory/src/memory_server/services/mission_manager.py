# ruff: noqa: E501, TRY003, RUF100, I001
"""任務看板管理器 (Mission Manager).

本模組負責管理代理人的自主任務看板 (Mission Board)。
提供任務樹的拆解、狀態追蹤、以及持久化到 ``<data>/missions/<sha256(逐字編號)>.json``
（代理人碰不到的系統資料夾，ADR-0325）。``data/missions`` 整個資料夾只歸這裡管。
支援任務狀態更新、產出物 (Artifacts) 關聯以及總體進度判定。

每段對話一張任務清單（ADR-0343）：同一個代理人的清單都在同一個檔，存檔第 2 版
``{"format": 2, "boards": {對話編號: 清單}}``；``""`` 是不屬於任何對話的那張。第 1 版（整份就是
一張）讀成 ``""``，下次寫入時存成第 2 版。檔案讀不懂時一律拒絕寫入、不當成空的。

加、改、拿掉還沒開始的步驟；做到一半的清單不能整張換新；已做完的步驟不能再帶內容或再記審查
（禁令 30；ADR-0343 PR 2）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import uuid
from collections import Counter
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from memory_server import _get_app_data_dir
from memory_server.config_utils import get_current_epoch, get_resource_proxy
from memory_server.models.mission import (
    REVIEW_PASSING_STATES,
    REVIEW_STATES,
    MissionBook,
    MissionState,
    Task,
    TaskStatus,
    review_passing,
)
from memory_server.services.mission_lock import MissionLock
from memory_server.utils.no_follow import LinkRefusedError
from memory_server.utils.zone_paths import ZoneSegmentError, is_zone_segment

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from src.models.identity import AgentIdentity

logger = logging.getLogger(__name__)

# data 根底下放看板的資料夾（ADR-0325）。升級前看板在個人空間根目錄的同名資料夾
# （``missions/current_mission.json``）；檔案動詞照舊不能寫那裡（personal_catalog.SYSTEM_ROOT_DIRS，
# ADR-0324），升級後第一次啟動搬走（``import_legacy_board``）。
MISSIONS_DIR_NAME = "missions"
LEGACY_BOARD_FILE = "current_mission.json"
# 「舊看板搬過了」的記號；看板檔名都是 64 位十六進位，不會撞名
LEGACY_IMPORT_MARKER = ".migrated"
# 「升級的舊看板綁到家對話了」的記號（ADR-0343，和 .migrated 同樣做法）
HOME_BINDING_MARKER = ".conversations"

# --- 每段對話一張（ADR-0343）---
BOOK_FORMAT = 2
NO_CONVERSATION = ""  # 不屬於任何對話的那張（直接打 API、外部派工）
DISPATCH_AGENT_ID = "DispatchAgent"  # 外部派工：一律用 ""、照舊整張覆蓋
MAX_CONVERSATION_KEY_CHARS = 128

# --- 存檔上限（ADR-0343）：寫那一張時套用、只截或只擋這次傳進來的值；讀不截 ---
# 文字截斷：目標、卡住原因、驗收結論、測試紀錄、產出檔案數。超過就拒絕：步驟數、步驟編號、
# 描述、驗證指令、產出檔案路徑（截了會變成錯的路徑或壞掉的指令）
MAX_GOAL_CHARS = 500
MAX_TASK_DESCRIPTION_CHARS = 500  # 也是 blocker_detail 的上限
MAX_TASKS_PER_BOARD = 50
MAX_TASK_ID_CHARS = 64
MAX_VERIFICATION_CMD_CHARS = 2000
MAX_VERDICT_CHARS = 2000
# 測試紀錄留開頭與結尾：互審只看開頭判斷「N passed」（review/evidence.py）
MAX_TEST_LOG_HEAD_CHARS = 1000
MAX_TEST_LOG_TAIL_CHARS = 3000
TEST_LOG_OMITTED = "\n…（中間省略）…\n"
MAX_ARTIFACT_REFS = 50
MAX_ARTIFACT_REF_CHARS = 512
# 步驟的開發規範：筆數與每筆長度（超過就拒絕）；相依步驟的編號去重後不超過每張步數
MAX_BOUNDARY_RULES = 20
MAX_BOUNDARY_RULE_CHARS = 500
# 一個代理人的清單檔：超過時先清最舊的已做完清單（"" 與這次寫的那張不清），還是放不下就拒絕
MAX_BOARDS_PER_AGENT = 200
MAX_BOOK_BYTES = 2 * 1024 * 1024
# 放不下時，已做完的清掉還不夠，再清這麼久沒更新、沒做完的（最舊先；只在放不下時清，不主動清）
STALE_OPEN_BOARD_DAYS = 30
STALE_OPEN_BOARD_SECONDS = STALE_OPEN_BOARD_DAYS * 24 * 3600

# --- 拿掉的步驟（ADR-0343 PR 2）：完整版看得到「拿掉」不是「做完」；編號不能再給新步驟用 ---
REMOVED_TASKS_KEY = "removed_tasks"  # [{id, description, removed_at}]，留最新的幾筆
REMOVED_IDS_KEY = "removed_task_ids"  # 拿掉過的編號，紀錄移掉了也不能再用
MAX_REMOVED_RECORDS = 50
MAX_REMOVED_TASK_IDS = 500
REVIEW_FIXES_PREFIX = "review_fixes:"  # 互審停滯偵測的暫存（metadata 鍵＋步驟編號）

_OPEN_TASK_STATES = frozenset({TaskStatus.TODO, TaskStatus.DOING, TaskStatus.BLOCKED})
# 步驟狀態圖（禁令 30）：做完之後不能再改；失敗只能重設回待辦（禁令 31 另查權限）
_VALID_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.TODO: frozenset({TaskStatus.DOING, TaskStatus.BLOCKED}),
    TaskStatus.DOING: frozenset(
        {TaskStatus.TODO, TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.BLOCKED}
    ),
    TaskStatus.BLOCKED: frozenset({TaskStatus.TODO, TaskStatus.DOING}),
    TaskStatus.DONE: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.TODO}),
}
# 這幾種內容改了，已放行的審查就失效（ADR-0137 §4.4 TOCTOU；卡住原因不算產出）
_REVIEWED_CONTENT = frozenset({"artifact_ref", "artifact_refs", "test_log"})
BOARD_IN_PROGRESS = (
    "This conversation's task list is in progress, so it was not replaced. Change it with "
    "add_tasks, edit_task or remove_task, or mark the remaining tasks DONE or FAILED first."
)


class MissionPersistenceError(RuntimeError):
    """保存提交無法確認；安全訊息不包含受管 I/O 的原始內容或路徑。"""

    def __init__(self) -> None:
        super().__init__("Mission persistence failed")


class MissionBookUnreadableError(Exception):
    """清單檔（或正在讀寫的那一張）讀不懂：不寫、不當成空的（ADR-0343）.

    同一個代理人的清單都在同一個檔，一寫就會把所有對話的清單蓋掉。獨立的例外、不繼承
    ``MissionPersistenceError``（那是「寫了沒有不確定」，這裡確定沒寫）；訊息固定，不含內容與路徑。
    """

    MESSAGE = (
        "The task list file of this conversation cannot be read, so nothing was written. "
        "Tell the user; do not retry."
    )

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


class MissionBookFullError(ValueError):
    """清單太多或檔太大，清掉最舊的已做完清單還是放不下（ADR-0343）；什麼都沒寫.

    請使用者處理（刪掉不要的對話），不叫靈魂去別的對話收（DEV-B 修正）。
    """

    def __init__(self) -> None:
        super().__init__(
            "This agent's task lists are full: other conversations keep too many "
            "unfinished task lists. Nothing was saved. Tell the user; deleting conversations "
            "that are no longer needed frees the room."
        )


class TaskListRuleError(ValueError):
    """清單或步驟的規則不允許這次修改（ADR-0343 PR 2）；訊息寫明原因與該怎麼做，什麼都沒寫.

    繼承 ``ValueError``：外部派工與舊呼叫端的 ``except ValueError`` 照樣接得住。
    """


class ConversationKeyError(ValueError):
    """對話編號不能當清單的鍵（程式錯誤：Proxy 先核對過才傳進來）."""

    def __init__(self) -> None:
        super().__init__("invalid conversation key")


class MissionBoardExistsError(FileExistsError):
    """搬看板的目的地已經有看板：不覆蓋。"""

    def __init__(self) -> None:
        super().__init__("The target agent already has a mission board")


class LegacyImport(StrEnum):
    """搬一份舊看板的結果（``import_legacy_board``）."""

    ABSENT = "absent"  # 舊位置沒有看板
    KEPT = "kept"  # 新位置已有看板：不覆蓋、舊檔不動
    SKIPPED = "skipped"  # 讀不到、是連結、不合規則、別人的、讀回不一致：舊檔不動
    IMPORTED = "imported"


def _board_key(owner_id: str) -> str:
    """看板與鎖檔的檔名：逐字編號（不 casefold）UTF-8 的 sha256；不是單一段丟 ``ZoneSegmentError``.

    只差大小寫的兩個代理人各有各的檔；雜湊沒有大小寫、8.3 短檔名、Unicode 正規化的別名。
    """
    if not is_zone_segment(owner_id):
        raise ZoneSegmentError
    return hashlib.sha256(owner_id.encode("utf-8", "surrogatepass")).hexdigest()


def missions_dir() -> Path:
    """``<data>/missions``：看板與搬過了的記號（和鎖檔資料夾用同一個 data 根）."""
    return Path(_get_app_data_dir()) / MISSIONS_DIR_NAME


def mission_board_path(owner_id: str) -> Path:
    """某個代理人看板的位置（SSOT，ADR-0325）：只看編號，和存取者是誰無關."""
    return missions_dir() / f"{_board_key(owner_id)}.json"


def _check_board_rules(state: MissionState) -> None:
    """互審的落盤不變式（ADR-0137 §4.4）：做完的任務要審過、鎖住的驗證指令不能拿掉."""
    for task in state.tasks:
        if task.status == TaskStatus.DONE and not review_passing(task):
            raise ValueError(  # noqa: RAISE_STRING_BAN
                f"Review gate not passed for task '{task.id}' "
                f"(review_status={task.review_status!r}, risk={task.review_risk})"
            )
        if task.verification_cmd_locked and not task.verification_cmd:
            raise ValueError(  # noqa: RAISE_STRING_BAN
                f"locked verification_cmd cannot be stripped (task '{task.id}')"
            )


def _skip_legacy(owner_id: str, reason: str, exc: Exception | None) -> LegacyImport:
    """略過一份舊看板：記 ERROR（編號、原因、例外類別；不記內容），舊檔不動."""
    detail = f": {type(exc).__name__}" if exc is not None else ""
    logger.error(
        "❌ Old mission board of %s not moved (%s%s); the old file stays", owner_id, reason, detail
    )
    return LegacyImport.SKIPPED


# --------------------------------------------------------------------------- #
# 每段對話一張（ADR-0343）
# --------------------------------------------------------------------------- #


def is_valid_conversation_key(value: str) -> bool:
    """對話編號能不能當清單的鍵：1～128 字、全是可印字元（沒有控制字元）."""
    return 0 < len(value) <= MAX_CONVERSATION_KEY_CHARS and value.isprintable()


def _conversation_key(conversation: str | None) -> str:
    """對話編號 → 清單的鍵：``None`` 或空字串是不屬於任何對話的那張；不合格丟 ``ConversationKeyError``."""
    if not conversation:
        return NO_CONVERSATION
    if not is_valid_conversation_key(conversation):
        raise ConversationKeyError
    return conversation


def _board_slot(owner_id: str, conversation: str | None) -> str:
    """這次讀寫哪一張：外部派工一律 ``""``（照舊整張覆蓋，不管有沒有對話），其他照對話編號."""
    key = _conversation_key(conversation)
    return NO_CONVERSATION if owner_id == DISPATCH_AGENT_ID else key


def _parse_book(content: str) -> dict[str, dict[str, Any]]:
    """清單檔內容 → {對話鍵: 原始清單}；第 1 版放在 ``""``；讀不懂丟 ``MissionBookUnreadableError``."""
    if not content:
        return {}
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise MissionBookUnreadableError from exc
    if not isinstance(data, dict):
        raise MissionBookUnreadableError
    if "format" not in data:  # 第 1 版：整份就是一張（用到時才驗）
        return {NO_CONVERSATION: data}
    try:
        return dict(MissionBook.model_validate(data).boards)
    except ValidationError as exc:
        raise MissionBookUnreadableError from exc


def _encode_book(boards: dict[str, dict[str, Any]]) -> str:
    """整個清單檔，緊湊格式：每張的大小加起來就是整個檔的大小（``_fit_book`` 不用整檔重算）."""
    return json.dumps(
        {"format": BOOK_FORMAT, "boards": boards}, ensure_ascii=False, separators=(",", ":")
    )


_BOOK_FRAME_BYTES = len(_encode_book({}).encode("utf-8"))  # {"format":2,"boards":{}}


def _entry_bytes(key: str, raw: Any) -> int:
    """一張清單在檔裡佔的 bytes（``"鍵":{…}``，不含張與張之間的逗號）."""
    entry = json.dumps({key: raw}, ensure_ascii=False, separators=(",", ":"))
    return len(entry.encode("utf-8")) - 2


def _board_state(raw: Any) -> MissionState:
    """一張清單驗成 ``MissionState``；驗不過算讀不懂（只影響這一張）."""
    try:
        return MissionState.model_validate(raw)
    except ValidationError as exc:
        raise MissionBookUnreadableError from exc


def _finished(raw: Any) -> bool:
    """這張清單做完了：已驗收，或至少一步而且沒有待辦／進行中／卡住的步驟（0 步算待辦）."""
    if not isinstance(raw, dict):
        return False
    if raw.get("final_verdict"):
        return True
    tasks = raw.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return False
    return all(
        isinstance(task, dict) and task.get("status", TaskStatus.TODO) not in _OPEN_TASK_STATES
        for task in tasks
    )


def _updated_at(raw: Any) -> float:
    value = raw.get("updated_at") if isinstance(raw, dict) else None
    return float(value) if isinstance(value, (int, float)) else 0.0


def _readable(raw: Any) -> bool:
    try:
        _board_state(raw)
    except MissionBookUnreadableError:
        return False
    return True


def _spare_boards(boards: dict[str, dict[str, Any]], keep: str) -> list[str]:
    """放不下時可以清的清單，先清的在前：已做完的（最舊先），再來很久沒更新、沒做完的（最舊先）.

    ``""``、這次寫的那張與驗不過的那張不清（不認得的狀態、缺欄位不能當成做完或很久沒動）。
    """
    now = get_current_epoch()
    others = sorted(
        (key for key in boards if key not in (NO_CONVERSATION, keep) and _readable(boards[key])),
        key=lambda key: _updated_at(boards[key]),
    )
    finished = [key for key in others if _finished(boards[key])]
    idle = [
        key
        for key in others
        if not _finished(boards[key])
        and now - _updated_at(boards[key]) > STALE_OPEN_BOARD_SECONDS
    ]
    return finished + idle


def _fit_book(boards: dict[str, dict[str, Any]], keep: str) -> tuple[str, int]:
    """套用張數與大小上限後的檔案內容，與清掉了幾張沒做完的清單.

    整個檔只序列化一次：大小用每張加總（緊湊格式下就是整個檔的大小）。照 ``_spare_boards`` 的
    順序清；還是放不下丟 ``MissionBookFullError``（呼叫端什麼都沒寫）。
    """
    sizes = {key: _entry_bytes(key, raw) for key, raw in boards.items()}
    total = _BOOK_FRAME_BYTES + sum(sizes.values()) + max(len(sizes) - 1, 0)
    spare: list[str] | None = None  # 放得下時不用驗其他張
    cleared_open = 0
    while len(boards) > MAX_BOARDS_PER_AGENT or total > MAX_BOOK_BYTES:
        if spare is None:
            spare = _spare_boards(boards, keep)
        if not spare:
            raise MissionBookFullError
        key = spare.pop(0)
        if not _finished(boards[key]):
            cleared_open += 1
        total -= sizes.pop(key) + 1  # 這次寫的那張不清，一定還有別張：少一個逗號
        del boards[key]
    return _encode_book(boards), cleared_open


def _clip(value: Any, limit: int) -> Any:
    """這次傳進來的文字或清單截到上限；``None`` 原樣（截斷不加呼叫端的分支）."""
    return value[:limit] if isinstance(value, (str, list)) else value


def _clip_test_log(text: str | None) -> str | None:
    """測試紀錄留開頭與結尾，中間標明省略；開頭要留著，互審看開頭判斷「N passed」."""
    if text is None or len(text) <= MAX_TEST_LOG_HEAD_CHARS + MAX_TEST_LOG_TAIL_CHARS:
        return text
    return text[:MAX_TEST_LOG_HEAD_CHARS] + TEST_LOG_OMITTED + text[-MAX_TEST_LOG_TAIL_CHARS:]


def _movable(source: dict[str, Any], target: dict[str, Any] | None) -> bool:
    """來源沒做完、目的地沒有或已做完才搬（換家與升級綁家同一個條件）；兩張都要讀得懂."""
    _board_state(source)
    if target is not None:
        _board_state(target)
    return not _finished(source) and (target is None or _finished(target))


def _renamed_book(content: str, target: AgentIdentity) -> str:
    """改名：讀得懂的每一張把 ``agent_id`` 改成 ``target`` 的編號；讀不懂的那一張原樣，整個檔讀不懂原樣搬."""
    try:
        boards = _parse_book(content)
    except MissionBookUnreadableError:
        return content
    for key, raw in boards.items():
        with contextlib.suppress(MissionBookUnreadableError):
            state = _board_state(raw)
            state.agent_id = target.agent_id
            boards[key] = state.model_dump(mode="json")
    return _encode_book(boards)


# --------------------------------------------------------------------------- #
# 步驟規則（ADR-0343 PR 2）：純函式，建立、更新、加、改、拿掉共用
# --------------------------------------------------------------------------- #


def _check_length(value: Any, limit: int, field: str) -> None:
    if isinstance(value, str) and len(value) > limit:
        raise TaskListRuleError(f"'{field}' is longer than {limit} characters")


def check_task_id(task_id: str) -> None:
    """新步驟的編號：1～64 字、可印字元、不含空白（控制字元與零寬字元都不是可印字元）.

    清單畫面一行一步、編號原樣顯示：換行或零寬字元能偽造一行（ADR-0343 PR 2 審查修正）。
    建立、加步驟與公開合約共用；舊資料照讀，參照既有步驟的欄位不套用。
    """
    _check_length(task_id, MAX_TASK_ID_CHARS, "task_id")
    if not task_id or not task_id.isprintable() or any(ch.isspace() for ch in task_id):
        raise TaskListRuleError(
            "'task_id' must be printable characters without spaces (for example t1)"
        )


def check_boundary_rules(rules: Any) -> None:
    """開發規範的筆數與每筆長度（建立、加步驟與公開合約共用）."""
    rules = rules or []
    if len(rules) > MAX_BOUNDARY_RULES:
        raise TaskListRuleError(f"'boundary_rules' has more than {MAX_BOUNDARY_RULES} entries")
    for rule in rules:
        _check_length(rule, MAX_BOUNDARY_RULE_CHARS, "boundary rule")


def unique_dependencies(dependencies: Any) -> list[str]:
    """相依步驟的編號：筆數不超過每張步數、去重（保留順序；建立、加、改與公開合約共用）."""
    dependencies = list(dependencies or [])
    if len(dependencies) > MAX_TASKS_PER_BOARD:
        raise TaskListRuleError(f"'dependencies' has more than {MAX_TASKS_PER_BOARD} entries")
    return list(dict.fromkeys(dependencies))


def _check_refs(artifact_ref: Any, artifact_refs: Any) -> None:
    """產出檔案路徑超過上限就拒絕（截了會變成錯的路徑）."""
    for ref in [artifact_ref, *(artifact_refs if isinstance(artifact_refs, list) else [])]:
        _check_length(ref, MAX_ARTIFACT_REF_CHARS, "artifact path")


def _new_task(raw: dict[str, Any], now: float) -> Task:
    """一個新步驟（建立、加步驟共用）：上限、截斷；帶驗證指令就上鎖（ADR-0137：考卷不能自己改）."""
    task_id = raw.get("id") or str(uuid.uuid4())[:8]
    check_task_id(task_id)
    _check_length(raw.get("description"), MAX_TASK_DESCRIPTION_CHARS, "description")
    check_boundary_rules(raw.get("boundary_rules"))
    _check_length(raw.get("verification_cmd"), MAX_VERIFICATION_CMD_CHARS, "verification_cmd")
    _check_refs(raw.get("artifact_ref"), raw.get("artifact_refs"))
    return Task(
        id=task_id,
        description=raw.get("description", ""),
        dependencies=unique_dependencies(raw.get("dependencies")),
        status=TaskStatus.TODO,
        verification_cmd=raw.get("verification_cmd"),
        boundary_rules=raw.get("boundary_rules", []),
        test_log=_clip_test_log(raw.get("test_log")),
        artifact_ref=raw.get("artifact_ref"),
        artifact_refs=_clip(raw.get("artifact_refs"), MAX_ARTIFACT_REFS) or [],
        verification_cmd_locked=bool(raw.get("verification_cmd")),
        # review_required/review_risk 為建立時顯式標記（ADR-0137 決策 2）
        review_required=bool(raw.get("review_required", False)),
        review_risk=("high" if raw.get("review_risk") == "high" else "normal"),
        created_at=now,
        updated_at=now,
    )


def check_dependency_graph(tasks: Sequence[Task]) -> None:
    """步驟編號不重複、相依的步驟都在、沒有環（建立、加、改共用）."""
    ids = [task.id for task in tasks]
    duplicate = next((task_id for task_id, n in Counter(ids).items() if n > 1), None)
    if duplicate is not None:
        raise TaskListRuleError(f"Duplicate task id '{duplicate}'")
    for task in tasks:
        missing = next((dep for dep in task.dependencies if dep not in ids), None)
        if missing is not None:
            raise TaskListRuleError(f"Dependency '{missing}' does not exist")
    waiting = {task.id: set(task.dependencies) for task in tasks}
    while waiting:
        ready = [task_id for task_id, deps in waiting.items() if not deps & waiting.keys()]
        if not ready:
            raise TaskListRuleError("Circular dependency detected")
        for task_id in ready:
            del waiting[task_id]


def recompute_status(state: MissionState) -> None:
    """總體狀態一處重算（更新、加、拿掉共用）：0 步是待辦；全部做完而且審過才算做完.

    DONE 聚合同步要求審查放行（ADR-0137，防後門直寫聚合）；有進行中是進行中、有失敗是失敗，
    其他都是待辦（失敗的步驟重設回待辦後，總體也回到待辦）。
    """
    tasks = state.tasks
    if tasks and all(task.status == TaskStatus.DONE and review_passing(task) for task in tasks):
        state.status = TaskStatus.DONE
    elif any(task.status == TaskStatus.DOING for task in tasks):
        state.status = TaskStatus.DOING
    elif any(task.status == TaskStatus.FAILED for task in tasks):
        state.status = TaskStatus.FAILED
    else:
        state.status = TaskStatus.TODO


def _has_exam(task: Task) -> bool:
    """帶驗證指令或要審查：考卷不能自己改，也不能藉換新清單丟掉（ADR-0137）."""
    return bool(task.review_required or task.verification_cmd_locked or task.verification_cmd)


def _never_started(task: Task) -> bool:
    """還沒開始過：現在是 TODO，而且沒有離開過 TODO（舊資料沒有 ``started_at``，照現在的狀態看）."""
    return task.status == TaskStatus.TODO and task.started_at is None


def can_replace(state: MissionState | None) -> bool:
    """這張清單能不能整張換新：沒有、已驗收、全部沒開始過而且沒有考卷、或剩下的都做完或失敗."""
    if state is None or state.final_verdict:
        return True
    tasks = state.tasks
    untouched = all(_never_started(task) and not _has_exam(task) for task in tasks)
    return untouched or not any(task.status in _OPEN_TASK_STATES for task in tasks)


def _can_reset_failed(identity: AgentIdentity) -> bool:
    """失敗的步驟只有監督能力或特權身分能重設（禁令 31；ADR-0141 三元組謂詞）."""
    return "can_supervise_dispatch" in identity.capabilities or identity.is_privileged()


def check_transition(
    identity: AgentIdentity,
    state: MissionState,
    task: Task,
    status: TaskStatus,
    changes: dict[str, Any],
) -> None:
    """一步要改成 ``status``、帶 ``changes`` 內容：照狀態圖、權限、卡住原因與相依檢查.

    已做完的步驟不能再帶任何內容（禁令 30「做完後封鎖任何修改」，ADR-0343 PR 2 補擋）。
    """
    if task.status == TaskStatus.DONE and changes:
        raise TaskListRuleError(f"Task '{task.id}' is done; its output can no longer change")
    if task.status != status and status not in _VALID_TRANSITIONS[task.status]:
        raise TaskListRuleError(f"Invalid status transition from {task.status} to {status}")
    resetting = task.status == TaskStatus.FAILED and status == TaskStatus.TODO
    if resetting and not _can_reset_failed(identity):
        raise TaskListRuleError("Only authorized agents can reset a FAILED task")
    # H1 修復（禁令 35）：轉入 BLOCKED 必須提供非空的 blocker_detail
    if status == TaskStatus.BLOCKED and not changes.get("blocker_detail"):
        raise TaskListRuleError("blocker_detail is required when transitioning to BLOCKED status")
    if status in (TaskStatus.DOING, TaskStatus.DONE):
        done = {t.id for t in state.tasks if t.status == TaskStatus.DONE}
        pending = next((dep for dep in task.dependencies if dep not in done), None)
        if pending is not None:
            raise TaskListRuleError(f"Dependency '{pending}' is not completed")


def _task_changes(
    artifact_ref: str | None,
    artifact_refs: list[str] | None,
    test_log: str | None,
    blocker_detail: str | None,
) -> dict[str, Any]:
    """這次帶來的內容（沒帶的不列；空字串、空清單也算沒帶）：路徑超過上限就拒絕，其他截到上限.

    模型常把選填欄位填成空值：不能因此清掉證據、蓋掉失敗原因，或讓做完的步驟被拒（ADR-0343）。
    """
    _check_refs(artifact_ref, artifact_refs)
    values = {
        "artifact_ref": artifact_ref,
        "artifact_refs": _clip(artifact_refs, MAX_ARTIFACT_REFS),
        "test_log": _clip_test_log(test_log),
        "blocker_detail": _clip(blocker_detail, MAX_TASK_DESCRIPTION_CHARS),
    }
    return {name: value for name, value in values.items() if value not in (None, "", [])}


def _find_task(state: MissionState, task_id: str) -> Task:
    task = next((t for t in state.tasks if t.id == task_id), None)
    if task is None:
        raise TaskListRuleError(f"Task ID {task_id} not found in mission")
    return task


def _open_board(state: MissionState | None) -> MissionState:
    """加、改、拿掉的清單：要存在、還沒做完、還沒驗收（做完的清單不能再加步驟，禁令 30）."""
    if state is None:
        raise TaskListRuleError(
            "There is no task list in this conversation; start one with initialize"
        )
    if state.final_verdict or state.status == TaskStatus.DONE:
        raise TaskListRuleError(
            "This task list is finished; start a new one with initialize for new work"
        )
    return state


def _todo_step(state: MissionState, task_id: str) -> Task:
    """改、拿掉的步驟：只限沒開始過、沒有考卷的（改回 TODO 不算沒開始過：產出紀錄會跟著消失）."""
    task = _find_task(state, task_id)
    if not _never_started(task):
        raise TaskListRuleError(_started_refusal(task))
    if _has_exam(task):
        raise TaskListRuleError(
            f"Task '{task_id}' has a verification command or needs review; "
            "it cannot be edited or removed"
        )
    return task


# 確定不做的步驟怎麼標 FAILED（照狀態圖走得通的路：TODO 與 BLOCKED 不能直接轉 FAILED）
_GIVE_UP_STEPS = {
    TaskStatus.TODO: "start it (DOING) and then mark it FAILED",
    TaskStatus.DOING: "mark it FAILED",
    TaskStatus.BLOCKED: "move it back to DOING and then mark it FAILED",
}


def _started_refusal(task: Task) -> str:
    """開始過的步驟不能改寫、拿掉：說清楚還能做什麼，別讓模型把還能做的步驟丟掉."""
    steps = _GIVE_UP_STEPS.get(task.status)
    hint = f" If it will not be done, {steps}; the task list then counts as failed." if steps else ""
    if task.status == TaskStatus.TODO:
        return (
            f"Task '{task.id}' was started before (it is TODO now): it can still be started "
            "and finished as usual, but it can no longer be edited or removed." + hint
        )
    return (
        f"Task '{task.id}' is {task.status}; only tasks never started can be edited or removed."
        + hint
    )


def _mark_started(task: Task, status: TaskStatus, changes: dict[str, Any], now: float) -> None:
    """第一次離開 TODO、或 TODO 時帶了產出或紀錄，記下開始時間.

    舊資料（沒有 ``started_at``）從別的狀態改回 TODO 時也補記。建立時帶的內容不走這裡。
    """
    leaves_todo = (task.status, status) != (TaskStatus.TODO, TaskStatus.TODO)
    if task.started_at is None and (leaves_todo or changes):
        task.started_at = now


def _record_removed(state: MissionState, task: Task, now: float) -> None:
    """記進「已拿掉的步驟」（留最新的幾筆）；編號另外留著不能再用；它的互審暫存一起刪."""
    record = {"id": task.id, "description": task.description, "removed_at": now}
    records = [*state.metadata.get(REMOVED_TASKS_KEY, []), record]
    state.metadata[REMOVED_TASKS_KEY] = records[-MAX_REMOVED_RECORDS:]
    ids = [*state.metadata.get(REMOVED_IDS_KEY, []), task.id]
    state.metadata[REMOVED_IDS_KEY] = ids[-MAX_REMOVED_TASK_IDS:]
    state.metadata.pop(f"{REVIEW_FIXES_PREFIX}{task.id}", None)


class MissionManager:
    """自主任務看板管理員 (SOLID - SRP).

    負責代理人任務的生命週期管理，確保狀態更新與物理存儲的一致性。
    """

    def __init__(self) -> None:
        # 這個實例寫入時，為了騰出空間清掉了幾張其他對話很久沒動、沒做完的清單（ADR-0343；
        # 工具結果據此告訴靈魂，ADR-0078 失效不沉默）
        self.idle_lists_cleared = 0
        # 最近一次 update_task 有沒有真的寫入（鎖裡決定；已做完的步驟再標完成是 False）。
        # Proxy 與外部派工據此決定要不要發 hook、記活動、送回呼（ADR-0343 PR 2 審查修正）
        self.last_update_written = False

    def _get_lock(self, agent_id: str) -> MissionLock:  # noqa: IDENTITY_SSOT
        """獲取指定代理人任務看板的排他鎖（asyncio.Lock + FileLock，ADR-0049）.

        鎖檔是 ``<data>/temp/locks/missions/<雜湊>.lock``（和看板同一個雜湊，ADR-0325），
        不在代理人寫得到的資料夾（ADR-0293）。
        """
        key = _board_key(agent_id)
        lock_dir = Path(_get_app_data_dir()) / "temp" / "locks" / "missions"
        get_resource_proxy().make_dir(str(lock_dir))
        return MissionLock(agent_id, lock_dir / key)

    def _resolve_target_agent_id(
        self, identity: AgentIdentity, target_agent_id: str | None = None
    ) -> str:
        """根據執行者身分與目標 ID，正規化並核驗最終任務歸屬 Agent ID (DIP)."""
        if target_agent_id and target_agent_id != identity.agent_id:
            if target_agent_id == "DispatchAgent":
                if "can_supervise_dispatch" in identity.capabilities:
                    return "DispatchAgent"
                raise PermissionError(
                    "Permission denied: Unauthorized access to DispatchAgent board"
                )
            raise PermissionError(f"Permission denied: Cannot access board of {target_agent_id}")
        return identity.agent_id

    def _get_mission_path(
        self, identity: AgentIdentity, target_agent_id: str | None = None
    ) -> Path:
        """獲取該代理人任務看板的位置（``mission_board_path``，ADR-0325）.

        C2 修復：不再獨立校驗權限，由呼叫方的 _resolve_target_agent_id 集中負責。
        路徑只看目標編號，和存取者的角色無關（跨身分讀不再需要查註冊身分）。
        """
        return mission_board_path(target_agent_id or identity.agent_id)

    def _load_book_unlocked(self, path: Path) -> dict[str, dict[str, Any]]:
        """讀一個代理人的清單檔（無鎖、不跟隨連結）：沒有檔是空的.

        路上有連結丟 ``LinkRefusedError``（ADR-0293）；讀不到、讀不懂都丟
        ``MissionBookUnreadableError``（固定訊息，不帶路徑），不當成沒有清單（ADR-0343）。
        """
        try:
            content = get_resource_proxy().read_file_text_no_follow(path)
        except FileNotFoundError:
            return {}
        except LinkRefusedError:
            raise
        except OSError as exc:
            logger.exception("❌ [MissionManager] Failed to read task lists")
            raise MissionBookUnreadableError from exc
        return _parse_book(content)

    def _store_book_unlocked(self, path: Path, text: str | None) -> None:
        """寫回整個清單檔（``None``：一張都不剩，連檔刪）；寫不成丟 ``MissionPersistenceError``."""
        proxy = get_resource_proxy()
        try:
            if text is None:
                with contextlib.suppress(FileNotFoundError):
                    proxy.remove_file_no_follow(path)
            else:
                proxy.write_file_text_no_follow(path, text)
        except LinkRefusedError:  # 訊息固定、沒有寫入，不包成「結果未知」（ADR-0293）
            raise
        except Exception as exc:
            logger.exception("❌ [MissionManager] Failed to save task lists")
            raise MissionPersistenceError from exc

    async def _get_current_mission_unlocked(
        self,
        identity: AgentIdentity,
        target_agent_id: str | None = None,
        conversation: str | None = None,
    ) -> MissionState | None:
        """載入這段對話的任務清單（無鎖內部方法）；沒有回 ``None``.

        路上有連結丟 ``LinkRefusedError``（ADR-0293）；檔或這一張讀不懂丟
        ``MissionBookUnreadableError``（ADR-0343）。
        """
        owner_id = target_agent_id or identity.agent_id
        key = _board_slot(owner_id, conversation)
        raw = self._load_book_unlocked(self._get_mission_path(identity, target_agent_id)).get(key)
        return None if raw is None else _board_state(raw)

    async def _save_mission_unlocked(
        self,
        identity: AgentIdentity,
        state: MissionState,
        target_agent_id: str | None = None,
        conversation: str | None = None,
    ) -> None:
        """把這段對話的清單寫回檔案（無鎖內部方法）；其他張原樣寫回.

        Phase 3 互審（ADR-0137 §4.4）：gate 做成**落盤不變式**、放在唯一落盤閘口——
        ``save_mission`` 直呼路徑零 FSM 檢查（後門），只有在這裡擋才堵得住。只驗正在寫的這一張。
        檔讀不懂時不寫（ADR-0343）。
        """
        # --- 互審落盤不變式（先驗證再落盤；raise 不得被下方 try 吞掉）---
        _check_board_rules(state)

        pending = state.model_copy(deep=True)
        pending.updated_at = get_current_epoch()

        owner_id = target_agent_id or identity.agent_id
        key = _board_slot(owner_id, conversation)
        path = self._get_mission_path(identity, target_agent_id)
        boards = self._load_book_unlocked(path)
        boards[key] = pending.model_dump(mode="json")
        text, cleared = _fit_book(boards, key)
        self._store_book_unlocked(path, text)
        if cleared:
            self.idle_lists_cleared += cleared
            logger.warning(
                "Task lists of %s: %d unfinished list(s) idle for over %d days cleared for room",
                owner_id,
                cleared,
                STALE_OPEN_BOARD_DAYS,
            )
        state.updated_at = pending.updated_at
        logger.info("✅ [MissionManager] Mission saved for %s", state.agent_id)

    async def initialize_mission(
        self,
        identity: AgentIdentity,
        goal: str,
        initial_tasks: list[dict[str, Any]] | None = None,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState:
        """建立這段對話的新任務清單並初始化目標與子任務.

        做到一半的清單不能整張換新（``can_replace``），要用加、改、拿掉；外部派工（看板擁有者是
        DispatchAgent）照舊整張覆蓋 ``""``（ADR-0343）。
        """
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        raws = initial_tasks or []
        if len(raws) > MAX_TASKS_PER_BOARD:
            raise TaskListRuleError(f"A task list holds at most {MAX_TASKS_PER_BOARD} tasks")
        now = get_current_epoch()
        tasks = [_new_task(raw, now) for raw in raws]
        check_dependency_graph(tasks)
        async with self._get_lock(agent_id):
            # 這一張讀不懂就不換（只影響這一張）
            current = await self._get_current_mission_unlocked(
                identity, target_agent_id, conversation
            )
            if agent_id != DISPATCH_AGENT_ID and not can_replace(current):
                raise TaskListRuleError(BOARD_IN_PROGRESS)
            state = MissionState(
                mission_id=str(uuid.uuid4()),
                goal=goal[:MAX_GOAL_CHARS],
                agent_id=agent_id,
                tasks=tasks,
                created_at=now,
                updated_at=now,
            )
            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)
            return state

    async def get_current_mission(
        self,
        identity: AgentIdentity,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState | None:
        """載入這段對話的任務清單（不傳對話是不屬於任何對話的那張）."""
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            return await self._get_current_mission_unlocked(identity, target_agent_id, conversation)

    async def save_mission(
        self,
        identity: AgentIdentity,
        state: MissionState,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> None:
        """將這段對話的任務清單持久化至檔案庫 (SSOT)."""
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)

    # --- 加、改、拿掉還沒開始的步驟（ADR-0343 PR 2）---

    async def _change_board(
        self,
        identity: AgentIdentity,
        target_agent_id: str | None,
        conversation: str | None,
        change: Callable[[MissionState], None],
    ) -> MissionState:
        """鎖內讀這段對話的清單（要存在、還沒做完）→ 改 → 重算總體狀態 → 寫回；改的時候出錯什麼都不寫."""
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            state = _open_board(
                await self._get_current_mission_unlocked(identity, target_agent_id, conversation)
            )
            change(state)
            recompute_status(state)
            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)
            return state

    async def add_tasks(
        self,
        identity: AgentIdentity,
        tasks: list[dict[str, Any]],
        after_task_id: str | None = None,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState:
        """在這段對話的清單加步驟：接在最後，或插在 ``after_task_id`` 後面.

        規則和建立一樣（上限、相依、帶驗證指令就上鎖）；編號要給、不能和現有的或拿掉過的撞。
        """
        if not tasks:
            raise TaskListRuleError("add_tasks needs at least one task")
        if not all(raw.get("id") for raw in tasks):
            raise TaskListRuleError("Every added task needs a task_id")
        now = get_current_epoch()
        new = [_new_task(raw, now) for raw in tasks]

        def change(state: MissionState) -> None:
            taken = set(state.metadata.get(REMOVED_IDS_KEY, []))
            reused = next((task.id for task in new if task.id in taken), None)
            if reused is not None:
                raise TaskListRuleError(
                    f"Task id '{reused}' belonged to a removed task; pick another id"
                )
            if len(state.tasks) + len(new) > MAX_TASKS_PER_BOARD:
                raise TaskListRuleError(f"A task list holds at most {MAX_TASKS_PER_BOARD} tasks")
            at = len(state.tasks)
            if after_task_id is not None:
                at = state.tasks.index(_find_task(state, after_task_id)) + 1
            state.tasks[at:at] = new
            check_dependency_graph(state.tasks)

        return await self._change_board(identity, target_agent_id, conversation, change)

    async def edit_task(
        self,
        identity: AgentIdentity,
        task_id: str,
        *,
        description: str | None = None,
        dependencies: list[str] | None = None,
        target_agent_id: str | None = None,
        conversation: str | None = None,
    ) -> MissionState:
        """改寫還沒開始、沒有考卷的步驟：文字與「要先做完哪幾步」（相依重驗）."""
        if description is None and dependencies is None:
            raise TaskListRuleError("edit_task needs description or dependencies")
        _check_length(description, MAX_TASK_DESCRIPTION_CHARS, "description")
        if dependencies is not None:
            unique_dependencies(dependencies)

        def change(state: MissionState) -> None:
            task = _todo_step(state, task_id)
            if description is not None:
                task.description = description
            if dependencies is not None:
                task.dependencies = unique_dependencies(dependencies)
            task.updated_at = get_current_epoch()
            check_dependency_graph(state.tasks)

        return await self._change_board(identity, target_agent_id, conversation, change)

    async def remove_task(
        self,
        identity: AgentIdentity,
        task_id: str,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState:
        """拿掉還沒開始、沒有考卷、沒人依賴的步驟；最後一步不能拿掉（要換整張就照換新規則）."""

        def change(state: MissionState) -> None:
            task = _todo_step(state, task_id)
            if len(state.tasks) == 1:
                raise TaskListRuleError(
                    "The last task cannot be removed; start a new task list instead"
                )
            needed_by = [t.id for t in state.tasks if task_id in t.dependencies]
            if needed_by:
                raise TaskListRuleError(f"Task '{task_id}' is needed by: {', '.join(needed_by)}")
            del state.tasks[state.tasks.index(task)]
            _record_removed(state, task, get_current_epoch())

        return await self._change_board(identity, target_agent_id, conversation, change)

    # --- 看板跟著代理人走（刪除、改名、建立、重置；ADR-0325）：Proxy 一律經這些方法動看板 ---
    # 權限由呼叫端（管理員路由、重置原語）決定；這裡只拿鎖、不跟隨連結地讀寫。

    async def delete_board(self, owner: AgentIdentity) -> bool:
        """刪掉這個編號的看板；回有沒有刪到（不存在不算錯）."""
        async with self._get_lock(owner.agent_id):
            try:
                get_resource_proxy().remove_file_no_follow(mission_board_path(owner.agent_id))
            except FileNotFoundError:
                return False
            return True

    async def has_board(self, owner: AgentIdentity) -> bool:
        """這個編號有沒有清單：檔案在，而且有任何一張或讀不懂（讀不懂不當成沒有）."""
        async with self._get_lock(owner.agent_id):
            try:
                return bool(self._load_book_unlocked(mission_board_path(owner.agent_id)))
            except MissionBookUnreadableError:
                return True

    async def list_boards(self, owner: AgentIdentity) -> dict[str, dict[str, Any]]:
        """這個編號的全部清單（對話編號 → 原始內容，不驗；匯出用）；讀不懂丟例外."""
        async with self._get_lock(owner.agent_id):
            return self._load_book_unlocked(mission_board_path(owner.agent_id))

    async def conversation_keys(self, owner: AgentIdentity) -> list[str]:
        """這個編號有清單的對話編號（含 ``""``；清孤兒用）；讀不懂丟例外."""
        return sorted(await self.list_boards(owner))

    async def delete_conversation_board(
        self, owner: AgentIdentity, conversation: str | None
    ) -> bool:
        """刪掉這段對話的清單；回有沒有刪到。刪到最後一張連檔一起刪；檔讀不懂丟例外、不寫."""
        key = _conversation_key(conversation)
        async with self._get_lock(owner.agent_id):
            path = mission_board_path(owner.agent_id)
            boards = self._load_book_unlocked(path)
            if boards.pop(key, None) is None:
                return False
            self._store_book_unlocked(path, _encode_book(boards) if boards else None)
            return True

    async def move_conversation_board(
        self, owner: AgentIdentity, source: str | None, target: str | None
    ) -> bool:
        """清單從一段對話搬到另一段（換家、升級綁家）；回有沒有搬.

        來源那張存在而且沒做完、目的地沒有清單或那張已做完（沒有待辦／進行中／卡住，或已驗收）
        才搬，否則不動。兩張都要讀得懂，檔讀不懂丟例外、不寫。
        """
        source_key, target_key = _conversation_key(source), _conversation_key(target)
        if source_key == target_key:
            return False
        async with self._get_lock(owner.agent_id):
            path = mission_board_path(owner.agent_id)
            boards = self._load_book_unlocked(path)
            raw = boards.get(source_key)
            if raw is None or not _movable(raw, boards.get(target_key)):
                return False
            boards[target_key] = boards.pop(source_key)
            self._store_book_unlocked(path, _encode_book(boards))
            return True

    async def move_board(self, source: AgentIdentity, target: AgentIdentity) -> bool:
        """看板從舊編號搬到新編號；回有沒有搬（舊的沒有看板就什麼都不做）.

        新編號已有看板丟 ``MissionBoardExistsError``、不覆蓋。每張讀得懂的清單裡的 ``agent_id``
        改成新編號（讀不懂的那一張、或整個讀不懂的檔原樣搬，讀的時候照舊報壞；ADR-0325、0343）。
        刪舊檔失敗時把新檔刪掉再往外丟：不然呼叫端把名字改回去之後，新編號會多一份看板。兩把鎖
        依檔名順序拿（反向改名不互卡）。
        """
        if source.agent_id == target.agent_id:
            return False  # 同一把鎖不能拿兩次
        first, second = sorted((source.agent_id, target.agent_id), key=_board_key)
        async with self._get_lock(first), self._get_lock(second):
            proxy = get_resource_proxy()
            old_path = mission_board_path(source.agent_id)
            new_path = mission_board_path(target.agent_id)
            try:
                content = proxy.read_file_text_no_follow(old_path)
            except FileNotFoundError:
                return False
            if proxy.exists(new_path):
                raise MissionBoardExistsError
            proxy.write_file_text_no_follow(new_path, _renamed_book(content, target))
            try:
                proxy.remove_file_no_follow(old_path)
            except Exception:
                with contextlib.suppress(OSError):
                    proxy.remove_file_no_follow(new_path)
                raise
            return True

    def legacy_import_done(self) -> bool:
        """升級後的舊看板搬過了沒（記號在 ``data/missions`` 裡，跟著備份走）."""
        return bool(get_resource_proxy().exists(missions_dir() / LEGACY_IMPORT_MARKER))

    def mark_legacy_import_done(self) -> None:
        """寫下搬過了的記號；之後舊位置的看板不再被搬、也不會被讀."""
        marker = missions_dir() / LEGACY_IMPORT_MARKER
        get_resource_proxy().write_file_text_no_follow(marker, str(get_current_epoch()))

    def home_binding_done(self) -> bool:
        """升級的舊看板綁到家對話了沒（ADR-0343；記號跟著備份走）."""
        return bool(get_resource_proxy().exists(missions_dir() / HOME_BINDING_MARKER))

    def mark_home_binding_done(self) -> None:
        """寫下綁過了的記號；之後 API 建的 ``""`` 清單不會在重開時被搬走."""
        marker = missions_dir() / HOME_BINDING_MARKER
        get_resource_proxy().write_file_text_no_follow(marker, str(get_current_epoch()))

    async def import_legacy_board(self, identity: AgentIdentity) -> LegacyImport:
        """把升級前個人空間裡的看板搬到新位置（啟動時一次，ADR-0325）.

        舊檔用現在讀看板的同一個解析找（``agent_drive``），區內方法讀（不跟隨連結）。內容要是
        合規則的看板，``agent_id`` 改成這個編號；用和平常存看板相同的序列化寫到新位置（第 2 版、
        放在 ``""``，ADR-0343）、讀回比對一致後才刪舊檔。略過的只記編號與原因，不記內容。
        """
        agent_id = identity.agent_id
        async with self._get_lock(agent_id):
            proxy = get_resource_proxy()
            drive = proxy.agent_drive(identity)
            if drive is None:
                raise ZoneSegmentError
            legacy = drive.child(MISSIONS_DIR_NAME, LEGACY_BOARD_FILE)
            try:
                content = proxy.zone_read_text(legacy)
            except FileNotFoundError:
                return LegacyImport.ABSENT
            except Exception as exc:
                return _skip_legacy(agent_id, "unreadable", exc)
            target = mission_board_path(agent_id)
            if proxy.exists(target):
                logger.info("Mission board of %s already moved; the old file stays", agent_id)
                return LegacyImport.KEPT
            try:
                state = MissionState.model_validate(json.loads(content))
                _check_board_rules(state)
            except Exception as exc:
                return _skip_legacy(agent_id, "not a valid board", exc)
            if state.agent_id != agent_id:
                # 舊版改名只搬資料夾、只差大小寫時用另一種寫法存過：舊檔在這個代理人的個人空間，
                # 一律改成這個編號（擋不了偽造；互審的自簽檢查要的是現在的編號）
                logger.info("Mission board of %s carried another agent id; rewritten", agent_id)
                state.agent_id = agent_id
            text = _encode_book({NO_CONVERSATION: state.model_dump(mode="json")})
            proxy.write_file_text_no_follow(target, text)
            if proxy.read_file_text_no_follow(target) != text:
                proxy.remove_file_no_follow(target)
                return _skip_legacy(agent_id, "read-back mismatch", None)
            proxy.zone_remove_file(legacy)
            logger.info("Mission board of %s moved to the system folder", agent_id)
            return LegacyImport.IMPORTED

    async def finalize_mission(
        self,
        identity: AgentIdentity,
        verdict: str,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState:
        """全 task DONE 後記錄 mission 級最終驗收結論 (Phase 2 finalize 原語).

        僅在總體狀態 DONE（全 task 完成）時可記錄；重複 finalize 以最新結論覆寫
        （時間戳同步更新）。鎖內載入→校驗→寫入，與 update_task 同層原子性。
        """
        if not verdict or not verdict.strip():
            raise TaskListRuleError("finalize requires a non-empty verdict")
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            state = await self._get_current_mission_unlocked(identity, target_agent_id, conversation)
            if state is None:
                raise TaskListRuleError("No active mission to finalize")
            if state.status != TaskStatus.DONE:
                incomplete = [t.id for t in state.tasks if t.status != TaskStatus.DONE]
                raise TaskListRuleError(
                    f"Mission not complete; incomplete tasks: {', '.join(incomplete)}"
                )
            now = get_current_epoch()
            state.final_verdict = verdict.strip()[:MAX_VERDICT_CHARS]
            state.finalized_at = now
            state.updated_at = now
            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)
            return state

    async def record_review(
        self,
        identity: AgentIdentity,
        task_id: str,
        *,
        review_status: str,
        reviewer_id: str,
        critic_verdict: str | None = None,
        evidence_digest: str | None = None,
        attempts_increment: int = 0,
        review_locked: bool | None = None,
        stash_fixes: list[str] | None = None,
        target_agent_id: str | None = None,
        conversation: str | None = None,
    ) -> MissionState:
        """審查結論的**唯一**合法寫路徑（ADR-0137 §4.4 第二層：隔離寫入堵自簽）.

        - 需 ``can_review`` capability（或 Owner/Debugger/admin 角色）——呼叫者通常
          是 review_loop（跑在主 agent 的 request context 內）；模型工具面**永不**
          直接暴露本方法，模型面的自簽防線＝下一條的標籤獨立性；
        - ``reviewer_id`` 不得等於看板擁有者 agent_id（reviewer≠producer，堵自簽）；
        - ``review_status`` 僅限審查 FSM 狀態集合（REVIEW_STATES）；
        - 路徑/跨身分沿用既有 ``_resolve_target_agent_id`` 權限牆（不另開洞）。
        """
        can_review = (
            "can_review" in identity.capabilities
            or identity.is_privileged()  # ADR-0141：三元組 {Owner,Debugger,admin} 謂詞
        )
        if not can_review:
            raise PermissionError(  # noqa: RAISE_STRING_BAN
                "record_review requires the 'can_review' capability"
            )
        if review_status not in REVIEW_STATES:
            raise TaskListRuleError(f"invalid review_status '{review_status}'")

        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            state = await self._get_current_mission_unlocked(identity, target_agent_id, conversation)
            if state is None:
                raise TaskListRuleError("No active mission to review")
            if reviewer_id == state.agent_id:
                raise TaskListRuleError("self-signing rejected: reviewer_id equals the board owner")
            task = _find_task(state, task_id)
            if task.status == TaskStatus.DONE:  # 做完後封鎖任何修改（禁令 30；互審的第二道）
                raise TaskListRuleError(f"Task '{task_id}' is done; its review can no longer change")

            task.review_status = review_status
            task.reviewer_id = reviewer_id
            if critic_verdict is not None:
                task.critic_verdict = critic_verdict
            if evidence_digest is not None:
                task.evidence_digest = evidence_digest
            if attempts_increment:
                task.review_attempts_total += attempts_increment
            if review_locked is not None:
                task.review_locked = review_locked
            if stash_fixes is not None:
                # 停滯偵測暫存：上一輪成功解析的 blocking fixes 正規化集合
                state.metadata[f"{REVIEW_FIXES_PREFIX}{task_id}"] = stash_fixes

            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)
            return state

    async def update_task(
        self,
        identity: AgentIdentity,
        task_id: str,
        status: TaskStatus,
        artifact_ref: str | None = None,
        artifact_refs: list[str] | None = None,
        test_log: str | None = None,
        blocker_detail: str | None = None,
        target_agent_id: str | None = None,
        *,
        conversation: str | None = None,
    ) -> MissionState:
        """更新單一任務狀態與關聯產出物，並自動重新判定 Mission 總進度.

        這次傳進來的測試紀錄、產出檔案、卡住原因截到存檔上限，路徑超過上限就拒絕（ADR-0343；
        其他步驟不動）。同一個狀態再標一次、沒帶內容時當成沒事、不寫；已做完的步驟帶內容就拒絕（禁令 30）。
        """
        self.last_update_written = False
        changes = _task_changes(artifact_ref, artifact_refs, test_log, blocker_detail)
        agent_id = self._resolve_target_agent_id(identity, target_agent_id)
        async with self._get_lock(agent_id):
            state = await self._get_current_mission_unlocked(identity, target_agent_id, conversation)
            if not state:
                msg = f"No active mission found for agent {agent_id}"
                raise ValueError(msg)
            task = _find_task(state, task_id)
            if task.status == status and not changes:  # 同一個狀態再標一次：沒事，不寫
                return state
            check_transition(identity, state, task, status, changes)

            # Phase 3 TOCTOU（ADR-0137 §4.4）：producer 內容重寫（產出/測試紀錄）
            # → 既有「已放行」複審立即失效（stale 化），防「先蓋 PASS 再改產出」。
            # 純狀態轉移（無內容參數）不重設——DOING→DONE 是正常收案路徑。
            if changes.keys() & _REVIEWED_CONTENT and task.review_status in REVIEW_PASSING_STATES:
                task.review_status = None
            now = get_current_epoch()
            _mark_started(task, status, changes, now)
            task.status = status
            for name, value in changes.items():
                setattr(task, name, value)
            task.updated_at = now

            recompute_status(state)
            await self._save_mission_unlocked(identity, state, target_agent_id, conversation)
            self.last_update_written = True
            return state
