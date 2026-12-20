"""把指令的完整輸出存進個人空間（第 22 項 E2）.

靈魂下 ``execute_command(save_output=true)`` 時，Touka 把它收到的輸出寫成
``outputs/commands/<UTC 時間>-<執行編號>.txt``，靈魂不能指定位置。檔名、檔頭、截斷與指紋在
``utils/command_output_file.py``；這裡決定存到哪個個人空間、寫檔、刪掉超過保留數的舊檔。

- 主代理存在指令跑的那個個人空間。子代理沒有個人空間，存進派它的靈魂的（檔名後面加子代理代號）；
  派它的不是靈魂、正在重置或刪除，或它的個人空間還不存在（不替它建）時不存。
- 經 ResourceManager 的區內方法寫（禁令 68：不跟隨連結）。``zone_write_binary`` 是就地寫入、
  不是原子置換：寫到一半的檔案比對指紋就會發現。
- 同一個個人空間同時存好幾個時，寫檔加刪舊檔用每個代理人一把行程內的鎖（Touka 是單一行程，
  ADR-0207；結果存放區本來就在行程內）。寫不進去只回原因，不影響指令結果。
- 重置與刪除在停掉指令之後、清除之前呼叫 ``wait_for_saves``：已經在寫的存檔先寫完；之後才拿到
  鎖的存檔看到重置或刪除的標記就不寫，不會在清除之後又寫回去。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from memory_server.utils.no_follow import WalkReport

from src.models.identity import SYSTEM_AGENT_IDS
from src.services import destructive_ops
from src.services.resource_manager import resource_manager
from src.utils import command_output_file as cof
from src.utils.presence import project_subagent_parent

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.utils.command_output_buffer import CommandOutput

logger = logging.getLogger(__name__)

NOT_A_SOUL = "the agent that dispatched this subagent has no personal drive to save into"
AGENT_BUSY = "this agent is being reset, deleted or cleared"
NO_DRIVE = "the personal drive does not exist yet"
WRITE_FAILED = "the file could not be written to the personal drive"
SAVE_OUTPUT_NOT_BOOL = "save_output must be true or false"

# 每個代理人一把行程內的鎖；記下建立時的事件迴圈（換了迴圈就換一把，鎖不能跨迴圈用）
_LOCKS: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


@dataclass(frozen=True)
class OutputTarget:
    """存到誰的個人空間；子代理另帶代號（放在檔名後面），``drive`` 說是自己的還是派它的靈魂的."""

    identity: AgentIdentity
    sub_tag: str | None = None
    drive: str = cof.OWN_DRIVE


def _is_soul(identity: AgentIdentity) -> bool:
    """派子代理的是不是靈魂：人類、管理員代打、系統身分都不算（同 ``dev_channel_gate``）."""
    return (
        not identity.is_human
        and identity.human_role is None
        and identity.agent_id not in SYSTEM_AGENT_IDS
    )


def resolve_target(identity: AgentIdentity, ctx: dict[str, object]) -> OutputTarget | cof.NotSaved:
    """這次指令的輸出存到哪裡：主代理存自己的，子代理存派它的靈魂的."""
    if ctx.get("subagent_run") is True:
        parent = project_subagent_parent(ctx)
        if parent is None or not _is_soul(parent):
            return cof.NotSaved(NOT_A_SOUL)
        return OutputTarget(parent, cof.subagent_tag(identity.agent_id), cof.DISPATCHER_DRIVE)
    return OutputTarget(identity)


def _lock_for(identity: AgentIdentity) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = identity.agent_id.casefold()
    entry = _LOCKS.get(key)
    if entry is None or entry[0] is not loop:
        entry = (loop, asyncio.Lock())
        _LOCKS[key] = entry
    return entry[1]


async def wait_for_saves(identity: AgentIdentity) -> None:
    """重置與刪除在停掉指令之後、清除之前呼叫：已經在寫這個個人空間的存檔先寫完.

    之後才開始的存檔拿到鎖時會看到重置或刪除的標記，不寫（子代理存進派它的靈魂的也一樣）。
    這個事件迴圈上還沒有這個代理人的鎖，就是沒有存檔在寫，直接回（不為子代理這種用完即丟的
    身分留下鎖）。
    """
    entry = _LOCKS.get(identity.agent_id.casefold())
    if entry is None or entry[0] is not asyncio.get_running_loop():
        return
    async with entry[1]:
        return


def _trim_saved_outputs(folder_owner: AgentIdentity, keep: str) -> None:
    """超過保留數時刪最舊的.

    只動 Touka 檔名格式的一般檔案：資料夾、連結、別的檔名、剛寫好的都不碰。
    """
    outputs = resource_manager.outputs_dir(folder_owner)
    if outputs is None:
        return
    folder = outputs.child(cof.COMMANDS_DIR)
    entries = list(resource_manager.zone_walk(folder, WalkReport(), list_depth=1))
    names = [entry.parts[0] for entry in entries if entry.kind == "file" and len(entry.parts) == 1]
    for name in cof.names_to_remove(names, keep):
        resource_manager.zone_remove_file(folder.child(name))


def _write_saved_output(target: OutputTarget, name: str, data: bytes) -> cof.SaveNote:
    """寫進 ``outputs/commands``；正在重置或刪除、個人空間不存在（不替它建）時不存."""
    owner = target.identity
    if destructive_ops.is_held(owner):  # 拿到鎖之後再查一次：重置在等這把鎖
        return cof.NotSaved(AGENT_BUSY)
    drive = resource_manager.agent_drive(owner)
    outputs = resource_manager.outputs_dir(owner)
    if drive is None or outputs is None or resource_manager.zone_kind(drive) != "dir":
        return cof.NotSaved(NO_DRIVE)
    folder = outputs.child(cof.COMMANDS_DIR)
    resource_manager.zone_make_dir(folder)
    saved = folder.child(name)
    resource_manager.zone_write_binary(saved, data)
    try:
        _trim_saved_outputs(owner, name)
    except Exception:  # 刪舊檔失敗不影響這次存檔
        logger.warning("Failed to trim saved command outputs for %s", owner.agent_id, exc_info=True)
    relative = "/".join(saved.relative_parts(drive))
    return cof.SavedOutput(
        path=relative, size=len(data), sha256=cof.sha256_hex(data), drive=target.drive
    )


async def save_command_output(
    target: OutputTarget,
    *,
    exec_id: str,
    command: str,
    exit_code: int | None,
    stopped: bool,
    started_at: float,
    finished_at: float,
    output: CommandOutput,
) -> cof.SaveNote:
    """存一次；正在重置或刪除時不存，任何失敗都只回原因、不拋例外（取消照常往外傳）."""
    try:
        if destructive_ops.is_held(target.identity):
            return cof.NotSaved(AGENT_BUSY)
        data = cof.build_saved_file(
            command=command,
            exit_code=exit_code,
            stopped=stopped,
            started_at=started_at,
            finished_at=finished_at,
            output=output,
        )
        # 檔名用存檔（結束）的時間：跑很久的指令才不會排在最舊、被下一次存檔刪掉
        name = cof.saved_file_name(finished_at, exec_id, target.sub_tag)
        async with _lock_for(target.identity):
            return await asyncio.to_thread(_write_saved_output, target, name, data)
    except Exception:
        logger.warning(
            "Failed to save command output for %s", target.identity.agent_id, exc_info=True
        )
        return cof.NotSaved(WRITE_FAILED)
