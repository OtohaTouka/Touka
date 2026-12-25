"""先寫好暫存檔再換過去（ADR-0361）：換檔那一步的重試、整份換掉 ``.env``，與別人換檔時怎麼看.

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
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

RETRY_WHEN_IN_USE = sys.platform == "win32"
"""只有 Windows 的「拒絕」可能只是檔案剛好被別的程式開著；Linux 上就是沒有權限，重試沒有用。"""
REPLACE_ATTEMPTS = 5
_FIRST_PAUSE_SECONDS = 0.01  # 之後每次加倍，合計約 0.15 秒（和 AuthService 寫 users.json 相同）

_NO_NEW_FILE = {errno.EACCES, errno.EPERM, errno.EROFS}

LOOK_AGAIN_SECONDS = (0.005, 0.02)
"""看不到檔案時停多久再看；換檔時看不到的時間約 1 毫秒（ADR-0380 決定 12）。"""
_GONE = {errno.ENOENT, errno.ENODATA}  # 換檔的瞬間讀檔，容器裡看到的是這兩種
_known_missing: set[Path] = set()

_pause = time.sleep


def really_missing(
    path: Path, exists: Callable[[Path], bool] | None = None, *, remember: bool = True
) -> bool:
    """檔案真的不在。從 Windows 掛進容器的資料夾，別人換檔的瞬間會看成不在，所以停一下再看兩次.

    確認過不在的記下來，之後馬上回答：平常就沒有的檔很常被問，有的在主迴圈上。看到檔案在、或自己
    放好它（``swap_in``、``create_only``）就忘記。``.env`` 很少問，又有別的寫法（``set_key``）會建
    它，所以不記也不查（``remember=False``）。走 ``ResourceManager`` 的人把它的 ``exists`` 傳進來。
    """
    look = exists or type(path).exists
    if look(path):
        _known_missing.discard(path)
        return False
    if remember and path in _known_missing:
        return True
    for seconds in LOOK_AGAIN_SECONDS:
        _pause(seconds)
        if look(path):
            return False
    if remember:
        _known_missing.add(path)
    return True


def read_again(read: Callable[..., str], path: Path | str, **options: str) -> str:
    """讀檔；看到了、讀的時候才不見的也是在換檔，停一下再讀。一直不在或別的錯誤照樣丟出去."""
    for seconds in LOOK_AGAIN_SECONDS:
        try:
            return read(path, **options)
        except OSError as exc:
            if exc.errno not in _GONE:
                raise
        _pause(seconds)
    return read(path, **options)


def create_only(path: Path, content: bytes) -> bool:
    """只建新檔；剛好有人放好了就留他那一份、回 ``False``。寫不完就刪掉，不留寫到一半的檔."""
    try:
        file = path.open("xb")
    except FileExistsError:
        return False
    finally:
        _known_missing.discard(path)
    try:
        with file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return True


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
            _known_missing.discard(target)
            return


def read_env_text(path: Path) -> str:
    """設定檔目前的內容；還沒有設定檔回空字串。"""
    if really_missing(path, Path.is_file, remember=False):
        return ""
    return read_again(Path.read_text, path, encoding="utf-8-sig")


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
