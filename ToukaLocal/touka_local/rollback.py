"""換版本（ADR-0358）：能換回哪一版，以及真的換。不碰視窗。

- 兩個版本都是這台電腦上核對過的；換版本只是改指標裡的兩個指紋，重開才生效。
- 寫之前重新看一次磁碟：指標還指著自己、要換的那版檔案完整，才寫。小幫手開著時有人裝了別的版本，
  就不寫。
- 換過之後，重開之前不能再換。

``switch_to`` 只准 ``rollback_panel.py`` 的確認框呼叫，``adopt`` 只准 ``update_desk.py`` 在人按過
「更新」之後呼叫（``tests/lint`` 釘住）：Touka、靈魂、開放請求都叫不到。
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local import versions
from touka_local.errors import Refused
from touka_local.fsops import durable_replace_text, remove_tree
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

    def _look(self) -> tuple[Pointer, Manifest] | None:
        self.trouble = None
        if self._running is None:
            return None
        try:
            pointer = versions.read_pointer(self._helper)
            if pointer.current == self._running:
                return pointer, versions.verify(self._helper, self._running)
            self.trouble = REPLACED
        except VersionUnusable as exc:
            logger.warning("%s: %s", THIS_BROKEN, exc)
            self.trouble = THIS_BROKEN
        return None

    def mine(self) -> Manifest | None:
        """這一版的清單，每次都重讀、重新核對。``trouble`` 有事，或換過還沒重開時是 None。"""
        found = self._look()
        return found[1] if found is not None else None

    def offer(self) -> Offer | None:
        """每次都重讀、重新核對。沒有上一版，或 ``trouble`` 有事時是 None。"""
        found = self._look()
        if found is None or found[0].previous is None:
            return None
        pointer, mine = found
        try:
            return Offer(pointer.previous, mine, versions.verify(self._helper, pointer.previous))
        except VersionUnusable as exc:
            logger.warning("%s: %s", OTHER_BROKEN, exc)
            self.trouble = OTHER_BROKEN
            return None

    def switch_to(self, offer: Offer) -> None:
        """人按了確定。換不成就丟 ``Refused``，指標不變。"""
        if self.offer() != offer:
            raise Refused(VERSION_CHANGED)
        problem = versions.switch_problem(offer.mine, offer.other)
        if problem is not None:
            raise Refused(problem)
        self._point_to(offer.digest, offer.other)

    def adopt(self, digest: str) -> None:
        """換成剛放好的新版，這一版變成上一版。只看磁碟上核對過的，不看呼叫的人怎麼說。"""
        found = self._look()
        if found is None:
            raise Refused(VERSION_CHANGED)
        pointer, mine = found
        try:
            new = versions.verify(self._helper, digest)
        except VersionUnusable as exc:
            raise Refused(VERSION_CHANGED) from exc
        if versions.upgrade_problem(mine, new) is not None:
            raise Refused(VERSION_CHANGED)
        self._point_to(digest, new)
        # 只刪原本的上一版：整個資料夾掃過去的話，會刪到安裝程式剛放好、還沒寫進指標的那一版
        if pointer.previous not in (None, digest):
            with contextlib.suppress(OSError):
                remove_tree(self._helper / versions.folder_name(str(pointer.previous)))

    def _point_to(self, digest: str, manifest: Manifest) -> None:
        text = versions.pointer_text(Pointer(digest, self._running))
        try:
            durable_replace_text(self._helper / versions.POINTER_FILE, text)
        except OSError as exc:
            # 寫檔說失敗，也要照讀得到的說話
            if self._current() != digest:
                raise Refused(VERSION_WRITE) from exc
        self.switched = manifest
        logger.info("switched to %s; it starts the next time", manifest.version)

    def _current(self) -> str | None:
        try:
            return versions.read_pointer(self._helper).current
        except VersionUnusable:
            return None
