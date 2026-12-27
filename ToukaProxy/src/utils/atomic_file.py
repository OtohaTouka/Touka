"""先寫好暫存檔再換過去（ADR-0361）：換檔那一步的重試，與整份換掉 ``.env``.

一般檔案走 ``ResourceManager.write_file_text``（它也用這裡的 ``swap_in``）。``.env`` 另外寫：它要
保留原本的權限位元，Linux 主機上 compose 是用主機的使用者讀它。
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RETRY_WHEN_IN_USE = sys.platform == "win32"
"""只有 Windows 的「拒絕」可能只是檔案剛好被別的程式開著；Linux 上就是沒有權限，重試沒有用。"""
REPLACE_ATTEMPTS = 5
_FIRST_PAUSE_SECONDS = 0.01  # 之後每次加倍，合計約 0.15 秒（和 AuthService 寫 users.json 相同）

_NO_NEW_FILE = {errno.EACCES, errno.EPERM, errno.EROFS}

_pause = time.sleep


def swap_in(ready: Path, target: Path) -> None:
    """把寫好的 ``ready`` 換成 ``target``；Windows 上被占用時短暫重試，還是不行就照樣丟出去."""
    attempts = REPLACE_ATTEMPTS if RETRY_WHEN_IN_USE else 1
    for attempt in range(1, attempts + 1):
        try:
            ready.replace(target)
        except PermissionError:
            if attempt == attempts:
                raise
            _pause(_FIRST_PAUSE_SECONDS * 2 ** (attempt - 1))
        else:
            return


def read_env_text(path: Path) -> str:
    """設定檔目前的內容；還沒有設定檔回空字串。"""
    return path.read_text(encoding="utf-8-sig") if path.exists() else ""


def replace_env_text(path: Path, text: str) -> None:
    """換掉整份 ``.env``：出錯時原檔一個位元都不變，權限位元照原檔.

    是連結時換掉它指到的檔，連結留著。資料夾不讓人建新檔時（主機上只放寬了檔案）照舊就地寫。
    暫存檔裡是全部的金鑰，名稱照 ``.env.*`` 取，忽略清單與金鑰檔保護才認得。
    """
    target = path.resolve()
    try:
        handle, name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f"{target.name}.", suffix=".tmp"
        )
    except OSError as exc:
        if exc.errno not in _NO_NEW_FILE:  # 例如磁碟滿了：就地寫會先把原檔清空
            raise
        logger.warning("No new file can be made next to the settings file; writing it in place.")
        with target.open("w", encoding="utf-8") as file:
            file.write(text)
        return
    ready = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        if target.exists():
            ready.chmod(stat.S_IMODE(target.stat().st_mode))
        swap_in(ready, target)
    except BaseException:
        with contextlib.suppress(OSError):
            ready.unlink()
        raise
