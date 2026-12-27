"""子代理做了什麼（ADR-0359 PR 2）：步驟與完整輸出的紀錄，只給畫面看，不送給任何模型.

- 一筆的鍵是（對話編號, 派它的那一步的工具編號；群組是 ``<編號>#<序號>``）。沒有對話（IDE）或沒有
  編號的不記。同一個鍵又派一次時，新的蓋掉舊的。
- 還在跑的在記憶體。做完時遮過金鑰，存進 data 底下的系統暫存 ``temp/subagent_runs``
  （檔名與清理見 ``temp_records``，保留期限和耐久結果一樣）。
- 無痕的、硬碟寫不進去的、派它的那一輪整個被取消的，只放記憶體：``MEMORY_KEEP_SECONDS``、最多
  ``MEMORY_KEEP`` 筆，Touka 重啟就沒有了。

誰看得到由 ``routers/subagent_runs.py`` 決定。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.models.session_activity import ACTIVITY_LABEL_CHARS
from src.models.subagent_run import SubagentRunRecord
from src.services.resource_manager import resource_manager
from src.services.subagent_outputs import MEMORY_KEEP, MEMORY_KEEP_SECONDS, shortened
from src.services.subagent_results import RESULT_RETENTION_SECONDS
from src.services.temp_records import prune_older_than, record_name
from src.services.turn_records import seal_records
from src.utils.step_redaction import mask_notice, mask_step, mask_text
from src.utils.time_utils import get_current_epoch, get_current_epoch_ms
from src.utils.tool_step_collector import STEPS_DROPPED_FIELD, TRUNCATED_NOTE, ToolStepCollector
from src.utils.turn_notices import NOTICES_FIELD

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.models.subagent_run import SubagentOutcome
    from src.services.turn_records import TurnRecorder

logger = logging.getLogger(__name__)

_SUBDIR = "subagent_runs"
_LABEL_SCAN_CHARS = 1000  # 代號是模型寫的、沒有上限，畫面每幾秒讀一次，不能每次都掃完
RunKey = tuple[str, str]


@dataclass(eq=False)
class SubagentRun:
    """一個子代理的紀錄：跑的時候 ``steps`` 收步驟，結束後 ``record`` 才有值。"""

    key: RunKey
    parent_agent_id: str
    label: str
    incognito: bool
    requester: AgentIdentity | None
    started_at: int = field(default_factory=get_current_epoch_ms)
    steps: ToolStepCollector = field(default_factory=ToolStepCollector)
    record: SubagentRunRecord | None = None

    @property
    def shown_label(self) -> str:
        """存檔與畫面用的代號：先遮再截，截在金鑰中間才認得出來。"""
        label = self.label
        if len(label) > _LABEL_SCAN_CHARS:  # 附上說明，切在這裡的半把金鑰才會一起拿掉
            label = label[:_LABEL_SCAN_CHARS] + TRUNCATED_NOTE
        return mask_text(label)[:ACTIVITY_LABEL_CHARS]


_live: dict[RunKey, SubagentRun] = {}
# 結束了、只放記憶體的：鍵 →（結束的時間, 紀錄），舊的在前
_kept: dict[RunKey, tuple[float, SubagentRun]] = {}


def masked_steps(fields: dict[str, Any]) -> dict[str, Any]:
    """收集器的 ``node_fields()`` 換成紀錄與回應的欄位：步驟遮過金鑰、太多而沒記的步數、小提示。"""
    return {
        "steps": [mask_step(step) for step in fields.get("steps", [])],
        "steps_dropped": fields.get(STEPS_DROPPED_FIELD, 0),
        "notices": [mask_notice(notice) for notice in fields.get(NOTICES_FIELD, [])],
    }


def _runs_dir() -> Path:
    return Path(resource_manager.get_temp_path(_SUBDIR))


def _run_path(key: RunKey) -> Path:
    return _runs_dir() / record_name(*key)


def prune_expired_runs() -> int:
    """刪掉超過保留期限的紀錄，回刪掉幾個（做法與例外見 ``prune_older_than``）。"""
    return prune_older_than(_runs_dir(), get_current_epoch() - RESULT_RETENTION_SECONDS)


def _prune_logged() -> None:
    try:
        prune_expired_runs()
    except OSError:
        logger.warning("expired subagent runs were not pruned", exc_info=True)


def _prune_kept() -> None:
    cutoff = get_current_epoch() - MEMORY_KEEP_SECONDS
    fresh = [item for item in _kept.items() if item[1][0] > cutoff]
    _kept.clear()
    _kept.update(fresh[-MEMORY_KEEP:])


def open_run(
    session_id: str | None,
    call_id: str | None,
    *,
    parent_agent_id: str,
    label: str,
    incognito: bool,
    requester: AgentIdentity | None,
    records: TurnRecorder | None = None,
) -> SubagentRun | None:
    """子代理開始跑時開一筆；沒有對話或沒有工具編號的不記，回 None.

    同一個鍵的舊紀錄這時就拿掉：新的那筆若只留在記憶體，之後不能又查到舊的那一次。
    """
    if not session_id or not call_id:
        return None
    run = SubagentRun(
        (session_id, call_id), parent_agent_id, label, incognito, requester,
        steps=ToolStepCollector(records),  # 完整版存在派它的那則回覆底下（ADR-0382）
    )  # fmt: skip
    _live[run.key] = run
    _kept.pop(run.key, None)
    if not incognito:
        try:
            resource_manager.remove_file(_run_path(run.key))
        except Exception:  # 派工不能因為記不下來而失敗
            logger.warning("An older sub-agent record could not be removed", exc_info=True)
    return run


def _finished(run: SubagentRun, outcome: SubagentOutcome, text: str) -> SubagentRunRecord:
    output = shortened(mask_text(text))
    return SubagentRunRecord(
        parent_agent_id=run.parent_agent_id,
        label=run.shown_label,
        outcome=outcome,
        started_at=run.started_at,
        finished_at=get_current_epoch_ms(),
        output=output.text,
        output_chars=output.total_chars,
        **masked_steps(run.steps.node_fields()),
    )


def _write(run: SubagentRun, outcome: SubagentOutcome, text: str) -> bool:
    """遮過、寫進硬碟；回有沒有寫成（無痕不寫）。"""
    run.record = _finished(run, outcome, text)
    if run.incognito:
        return False
    _prune_logged()
    if _live.get(run.key, run) is not run:  # 整理的時候又派了新的：舊的不蓋回去
        return False
    try:
        resource_manager.write_json(_run_path(run.key), run.record.model_dump())
    except Exception:
        logger.warning("A sub-agent's steps could not be saved; kept in memory", exc_info=True)
        return False
    return True


def _close(run: SubagentRun, *, keep: bool) -> None:
    """從「還在跑」拿掉；``keep``：硬碟上沒有，留在記憶體。同一個鍵的新派工不受影響。"""
    if _live.get(run.key) is not run:
        return
    del _live[run.key]
    if keep:
        _kept[run.key] = (get_current_epoch(), run)
        _prune_kept()


async def finish_run(run: SubagentRun | None, outcome: SubagentOutcome, text: str) -> None:
    """子代理結束：寫下結果種類與完整輸出；出什麼錯都不影響交付。"""
    if run is not None:
        seal_records(run.steps, text)
    if run is None or _live.get(run.key) is not run:  # 同一個鍵又派了新的：舊的不寫
        return
    saved = False
    try:
        saved = await asyncio.to_thread(_write, run, outcome, text)
    except Exception:
        logger.warning("A sub-agent's record could not be finished", exc_info=True)
    finally:
        # 沒有紀錄可看的不留（寫到一半被取消、整理時出錯）：留著會一直寫「還在跑」
        _close(run, keep=not saved and run.record is not None)


def abandon_run(run: SubagentRun | None) -> None:
    """派它的那一輪整個被取消（含 Touka 停止），沒有人會收尾：標成已取消，只留在記憶體.

    出什麼錯都不往外丟：呼叫端正在處理 ``CancelledError``，蓋掉它會讓等結果的一方空等。
    """
    if run is not None:
        seal_records(run.steps)
    if run is None or _live.get(run.key) is not run:
        return
    try:
        run.record = _finished(run, "cancelled", "")
    except Exception:
        logger.warning("A cancelled sub-agent's record could not be finished", exc_info=True)
    finally:
        _close(run, keep=run.record is not None)


def held_run(key: RunKey) -> SubagentRun | None:
    """記憶體裡的：還在跑的，或結束後只放記憶體的。"""
    _prune_kept()
    kept = _kept.get(key)
    return _live.get(key) or (kept[1] if kept else None)


def _read(key: RunKey) -> SubagentRunRecord | None:
    # 這裡不清過期的檔：畫面每幾秒讀一次，整個資料夾掃一遍太慢。過期的當成沒有，存下一筆時才刪
    try:
        record = SubagentRunRecord.model_validate(resource_manager.read_json(_run_path(key)))
    except ValidationError:  # 沒有這個檔（None）或內容看不懂
        return None
    expired = record.finished_at / 1000 < get_current_epoch() - RESULT_RETENTION_SECONDS
    return None if expired else record


async def stored_run(key: RunKey) -> SubagentRunRecord | None:
    """硬碟上的紀錄；沒有、過期或看不懂都回 None。"""
    return await asyncio.to_thread(_read, key)


def reset_for_test() -> None:
    """測試之間清空記憶體。"""
    _live.clear()
    _kept.clear()
