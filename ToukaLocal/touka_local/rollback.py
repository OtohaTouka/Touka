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
# 版本列要說的事：另一版、這一版核對不過，或已經裝了別的版本
OTHER_BROKEN: Final = "other_broken"
THIS_BROKEN: Final = "this_broken"
REPLACED: Final = "replaced"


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
        self.trouble: str | None = None

    def offer(self) -> Offer | None:
        """每次都重讀、重新核對。沒有上一版，或 ``trouble`` 有事時是 None。"""
        self.trouble = None
        if self._running is None:
            return None
        failed = THIS_BROKEN
        try:
            pointer = versions.read_pointer(self._helper)
            if pointer.current != self._running:
                self.trouble = REPLACED
                return None
            mine = versions.verify(self._helper, self._running)
            if pointer.previous is None:
                return None
            failed = OTHER_BROKEN
            return Offer(pointer.previous, mine, versions.verify(self._helper, pointer.previous))
        except VersionUnusable as exc:
            logger.warning("%s: %s", failed, exc)
            self.trouble = failed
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
