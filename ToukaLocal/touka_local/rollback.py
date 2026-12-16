"""換回上一版（ADR-0358）：能換回哪一版，以及真的換。不碰視窗。

- 兩個版本都是這台電腦上核對過的；換版本只是把指標裡的兩個指紋對調，重開才生效。
- 按確定之後重新看一次：指標還指著自己、上一版還是確認框上那一版、兩份檔案都完整，才寫。小幫手開著時
  有人裝了別的版本，就不寫。
- 換過之後，重開之前不能再換。

``switch_to`` 只准 ``rollback_panel.py`` 的確認框呼叫（``tests/lint`` 釘住）：Touka、靈魂、開放請求
都叫不到。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local import versions
from touka_local.errors import Refused
from touka_local.fsops import durable_replace_text
from touka_local.versions import Pointer, VersionUnusable

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.versions import Manifest

logger = logging.getLogger(__name__)

VERSION_CHANGED: Final = "version_changed"
VERSION_WRITE: Final = "version_write"


@dataclass(frozen=True)
class Offer:
    """可以換回的那一版，以及目前這一版。"""

    digest: str
    mine: Manifest
    other: Manifest


class VersionBook:
    """``running`` 是正在跑的版本的指紋；不是從版本資料夾跑起來的就是 None。"""

    def __init__(self, helper_dir: Path, running: str | None) -> None:
        self._helper = helper_dir
        self._running = running
        self.switched: Manifest | None = None
        # 指標記著另一版，但核對不過：看不出它是不是比較新，所以要說出來
        self.unusable = False

    def offer(self) -> Offer | None:
        """每次都重讀、重新核對。沒有上一版、核對不過、或指標已經不指著自己時是 None。"""
        self.unusable = False
        if self._running is None:
            return None
        try:
            pointer = versions.read_pointer(self._helper)
            if pointer.current != self._running or pointer.previous is None:
                return None
            mine = versions.verify(self._helper, self._running)
            return Offer(pointer.previous, mine, versions.verify(self._helper, pointer.previous))
        except VersionUnusable as exc:
            logger.warning("the version before cannot be used: %s", exc)
            self.unusable = True
            return None

    def switch_to(self, offer: Offer) -> None:
        """人按了確定。換不成就丟 ``Refused``，指標不變。"""
        if self.offer() != offer:
            raise Refused(VERSION_CHANGED)
        problem = versions.switch_problem(offer.mine, offer.other)
        if problem is not None:
            raise Refused(problem)
        text = versions.pointer_text(Pointer(offer.digest, self._running))
        try:
            durable_replace_text(self._helper / versions.POINTER_FILE, text)
        except OSError as exc:
            # 寫檔說失敗，也要照讀得到的說話
            if self._current() != offer.digest:
                raise Refused(VERSION_WRITE) from exc
        self.switched = offer.other
        logger.info("switched to %s; it starts the next time", offer.other.version)

    def _current(self) -> str | None:
        try:
            return versions.read_pointer(self._helper).current
        except VersionUnusable:
            return None
