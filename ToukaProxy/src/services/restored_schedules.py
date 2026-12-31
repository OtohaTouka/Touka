"""還原帶回來、還沒放回心跳服務的排程（ADR-0150 補記）.

``scripts/manage_backup.py`` 還原時寫在資料根，打開排程頁時由 ``HeartbeatScheduleBridge.list``
放回去。改這個檔要握著 ``ONE_CHANGE_AT_A_TIME``：一邊放回去、一邊刪靈魂，刪掉的會被寫回來。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.models.identity import AgentIdentity
from src.services import mission_boards
from src.services.resource_manager import resource_manager
from src.utils.agent_spellings import LEGACY_SOUL_PREFIX


def place() -> Path:
    """清單檔；腳本那邊是 ``WAITING_SCHEDULES``."""
    return Path(resource_manager.get_base_path()).absolute() / "config" / "restored_schedules.json"


def waiting() -> list[dict[str, Any]]:
    """等著放回去的；沒有、讀不到、看不懂都當成沒有（檔案留著，原因在紀錄裡）."""
    found = resource_manager.read_json(place())
    rows = found.get("schedules") if isinstance(found, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def keep(rows: list[dict[str, Any]]) -> None:
    """只留這些；一個都不剩就刪掉檔案。全部寫成 ASCII：後面有寫不出來的字也不擋前面的."""
    if rows:
        resource_manager.write_file_text(place(), json.dumps({"schedules": rows}))
    else:
        resource_manager.remove_file(place())


def forget_soul(spellings: tuple[str, str]) -> None:
    """靈魂刪掉了，或名字要給新的用."""
    before = waiting()
    after = [row for row in before if row.get("agent_id") not in spellings]
    if after != before:
        keep(after)


def soul_is_gone(name: str) -> bool:
    """排程的靈魂不在了（備份之後刪掉、又沒有一起還原）；看不出來往外丟."""
    names = {name, name.removeprefix(LEGACY_SOUL_PREFIX)}
    return all(mission_boards.is_unclaimed(AgentIdentity(agent_id=one)) for one in names if one)
