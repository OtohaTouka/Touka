"""指令輸出存成檔案的純函式（第 22 項 E2；禁令 18）.

靈魂跑測試要留證據時，叫 Touka 把那次指令的完整輸出存成檔案，證據不經過模型的手。這裡組檔名、
頭尾截斷、檔頭、算指紋、挑要刪的舊檔，以及把存檔位置附到工具結果上；寫檔在
``services/command_output_store.py``。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Final

from src.services import tool_errors
from src.utils.presence import SUBAGENT_ID_PREFIX
from src.utils.time_utils import format_epoch_to_compact_utc, format_epoch_to_iso

MAX_SAVED_OUTPUT_BYTES: Final = 5 * 1024 * 1024  # 單一檔案的輸出上限
SAVED_HEAD_BYTES: Final = 1024 * 1024  # 超過時保留的開頭；其餘留給結尾（測試摘要通常在最後）
MAX_SAVED_OUTPUT_FILES: Final = 50  # 每個個人空間保留最新的這麼多個
COMMANDS_DIR: Final = "commands"  # 在個人空間的 outputs 底下
OUTPUT_MARKER: Final = "----- output -----\n"
OWN_DRIVE: Final = "own"  # 存在指令跑的那個個人空間
DISPATCHER_DRIVE: Final = "dispatching_soul"  # 子代理：存在派它的靈魂的個人空間

_EXEC_ID = re.compile(r"\A[0-9a-f]{8}\Z", re.ASCII)
_SUB_TAG = re.compile(r"\A[0-9a-f]{8}\Z", re.ASCII)
_SUBAGENT_ID = re.compile(r"\A" + re.escape(SUBAGENT_ID_PREFIX) + r"([0-9a-f]{8})__\Z", re.ASCII)
_SAVED_NAME = re.compile(r"\A\d{8}T\d{6}Z-[0-9a-f]{8}(?:-sub[0-9a-f]{8})?\.txt\Z", re.ASCII)
_WHERE = {
    OWN_DRIVE: "your personal drive",
    DISPATCHER_DRIVE: "the personal drive of the soul that dispatched you",
}


@dataclass(frozen=True)
class SavedOutput:
    """存好了：個人空間裡的相對路徑、檔案位元組數、檔案的 sha256、存在誰的個人空間."""

    path: str
    size: int
    sha256: str
    drive: str = OWN_DRIVE


@dataclass(frozen=True)
class NotSaved:
    """沒存：原因（英文一句，給模型看）."""

    reason: str


SaveNote = SavedOutput | NotSaved


def saved_file_name(saved_at: float, exec_id: str, sub_tag: str | None = None) -> str:
    """``<UTC 時間>-<執行編號>[-sub<子代理代號>].txt``：代號放後面，依檔名排序就是依時間.

    時間用存檔（指令結束或被停止）的時間：跑很久的指令才不會因為開始得早而排在最舊。

    兩個編號都由伺服器產生；格式不對（不是 8 碼小寫十六進位）就丟 ``ValueError``，不拿來組檔名。
    """
    if not _EXEC_ID.match(exec_id) or (sub_tag is not None and not _SUB_TAG.match(sub_tag)):
        raise ValueError
    stamp = format_epoch_to_compact_utc(saved_at)
    suffix = f"-sub{sub_tag}" if sub_tag is not None else ""
    return f"{stamp}-{exec_id}{suffix}.txt"


def is_saved_file_name(name: str) -> bool:
    """是不是 Touka 存的檔名（自動刪舊檔只動這些）."""
    return bool(_SAVED_NAME.match(name))


def subagent_tag(agent_id: str) -> str | None:
    """子代理的代號：伺服器派出時產生的 ``__subagent_<8 碼>__`` 那 8 碼；其他回 None."""
    match = _SUBAGENT_ID.match(agent_id)
    return match.group(1) if match else None


def _char_start(data: bytes, index: int) -> int:
    """往後找到 UTF-8 字元的開頭（略過接續位元組）."""
    while index < len(data) and data[index] & 0xC0 == 0x80:
        index += 1
    return index


def _char_end(data: bytes, index: int) -> int:
    """往前退到 UTF-8 字元的開頭，讓 ``data[:index]`` 不會切開字元."""
    while index > 0 and data[index] & 0xC0 == 0x80:
        index -= 1
    return index


def fit_output(data: bytes) -> tuple[bytes, int]:
    """超過上限時保留開頭與結尾、中間註明省略多少；回（內容, 省略的位元組數）."""
    if len(data) <= MAX_SAVED_OUTPUT_BYTES:
        return data, 0
    head_end = _char_end(data, SAVED_HEAD_BYTES)
    tail_start = _char_start(data, len(data) - (MAX_SAVED_OUTPUT_BYTES - SAVED_HEAD_BYTES))
    omitted = tail_start - head_end
    marker = f"\n…[{omitted} bytes omitted]…\n".encode()
    return data[:head_end] + marker + data[tail_start:], omitted


def build_saved_file(
    *,
    command: str,
    exit_code: int | None,
    stopped: bool,
    started_at: float,
    finished_at: float,
    output: str,
) -> bytes:
    """檔頭（指令、結束碼、開始與結束時間、位元組數）＋ Touka 收到的輸出（位元組照原樣）.

    指令用 ASCII 跳脫寫成一行：U+2028 這類會被當成換行的字元偽造不了檔頭的其他行。
    """
    raw = output.encode("utf-8", errors="replace")
    body, omitted = fit_output(raw)
    status = "stopped (output so far)" if stopped else str(exit_code)
    lines = [
        "Touka command output",
        f"command: {json.dumps(command, ensure_ascii=True)}",
        f"exit_code: {status}",
        f"started_at: {format_epoch_to_iso(started_at)}",
        f"finished_at: {format_epoch_to_iso(finished_at)}",
        f"output_bytes: {len(raw)} (omitted {omitted})",
    ]
    return ("\n".join(lines) + "\n" + OUTPUT_MARKER).encode("ascii") + body


def sha256_hex(data: bytes) -> str:
    """檔案位元組的 sha256（指紋）."""
    return hashlib.sha256(data).hexdigest()


def names_to_remove(names: list[str], keep: str) -> list[str]:
    """Touka 檔名裡超過保留數的最舊幾個；其他檔名、剛寫好的那個（``keep``）不在內.

    時鐘往回調、或資料夾裡已有時間在未來的檔名時，剛寫好的可能排在最舊，所以要排除它，不然結果
    說存好了、檔案卻已經被刪掉（下一次存檔時它仍可能被當成最舊刪掉，見 ADR-0340 已知限制）。
    """
    ours = sorted(name for name in names if is_saved_file_name(name) and name != keep)
    return ours[: max(len(ours) + 1 - MAX_SAVED_OUTPUT_FILES, 0)]


def _note_line(note: SaveNote) -> str:
    if isinstance(note, SavedOutput):
        return (
            f"Full output saved: {note.path} ({note.size} bytes, sha256 {note.sha256}) "
            f"in {_WHERE[note.drive]}"
        )
    return f"Output not saved: {note.reason}"


def _note_field(note: SaveNote) -> dict[str, Any]:
    if isinstance(note, SavedOutput):
        return {
            "path": note.path,
            "bytes": note.size,
            "sha256": note.sha256,
            "saved_in": note.drive,
        }
    return {"not_saved": note.reason}


def attach_save_note(result: str, note: SaveNote) -> str:
    """把存檔位置附到工具結果：JSON 結果加一個欄位（排在第一個鍵後面），其他放在第一行.

    JSON 前面不能接文字，不然成功判定（``is_tool_success``）與時間尾綴會跟著變；排在第二個鍵，
    ``message`` 帶很長的指令時，對話存檔的前 2,000 字也看得到。文字結果的第一行不用
    ``Error:``／``❌`` 開頭（``tool_outcome``），結束碼的位置不受影響。
    """
    if tool_errors.is_structured_payload(result):
        try:
            payload = json.loads(result)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            items = list(payload.items())
            merged = dict(items[:1])
            merged["saved_output"] = _note_field(note)
            merged.update(items[1:])
            return json.dumps(merged, ensure_ascii=False)
    return f"{_note_line(note)}\n{result}"
