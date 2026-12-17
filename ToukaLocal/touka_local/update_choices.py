"""更新的設定（ADR-0358 B）：跟哪個分支、要不要自動檢查、上次查成功與提醒的時間。

不放 ``settings.json``：舊版看到那裡多欄位，會整份當成沒設定過。這裡多的欄位不理，從以後的新版
換回來才不會讀不懂。
"""

from __future__ import annotations

import json
import logging
import math
from typing import TYPE_CHECKING, Any, Final

from touka_local.fsops import durable_write_text, read_durable_text
from touka_local.updater import BRANCHES

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.fsops import Clock

logger = logging.getLogger(__name__)

UPDATE_FILE: Final = "update.json"
# 比現在晚這麼多以內，當成電腦時間稍微校正過；再多就不信
_CLOCK_SLACK_SECONDS: Final = 24 * 60 * 60.0


def _is_time(value: Any) -> bool:
    return value is None or (type(value) in (int, float) and math.isfinite(value))


def _parse(text: str) -> tuple[str, bool, tuple[float | None, float | None]]:
    payload = json.loads(text)
    branch, auto = payload["branch"], payload["auto"]
    times = (payload.get("checked_at"), payload.get("warned_at"))
    if branch not in BRANCHES or not isinstance(auto, bool) or not all(map(_is_time, times)):
        raise ValueError
    return branch, auto, times


class UpdateChoices:
    """沒有檔案就用預設（main、自動檢查）。讀不懂就不自動檢查，而且只有人改設定才寫檔。"""

    def __init__(self, folder: Path, wall: Clock) -> None:
        self._file = folder / UPDATE_FILE
        self._wall = wall
        self.branch, self.auto, self.readable = BRANCHES[0], True, True
        # 上次查成功、上次提醒（或起點）
        self._times: tuple[float | None, float | None] = (None, None)
        try:
            self.branch, self.auto, self._times = _parse(read_durable_text(self._file))
        except FileNotFoundError:
            self.note(checked=False)
        except (OSError, ValueError, LookupError, TypeError, ArithmeticError, RecursionError):
            logger.warning("the update settings could not be read; checking is off")
            self.readable = self.auto = False

    def _save(self, branch: str, times: tuple[float | None, float | None], *, auto: bool) -> None:
        payload = {"branch": branch, "auto": auto, "checked_at": times[0], "warned_at": times[1]}
        durable_write_text(self._file, json.dumps(payload))

    def choose(self, *, branch: str, auto: bool) -> None:
        """人改了設定；存不進去丟 ``OSError``，照舊。換了分支、或沒有紀錄時，時間從現在算起。"""
        same = branch == self.branch and any(self._times)
        times = self._times if same else (None, self._wall())
        self._save(branch, times, auto=auto)
        self.branch, self.auto, self._times, self.readable = branch, auto, times, True

    def note(self, *, checked: bool) -> None:
        """查成功了，或提醒過了（也當成第一次的起點）。存不進去只是下次重開忘記。"""
        now = self._wall()
        self._times = (now, self._times[1]) if checked else (self._times[0], now)
        if self.readable:
            try:
                self._save(self.branch, self._times, auto=self.auto)
            except OSError:
                logger.warning("the update settings could not be saved")

    def _age(self, at: float | None) -> float | None:
        now = self._wall()
        return None if at is None or at - now > _CLOCK_SLACK_SECONDS else max(now - at, 0.0)

    def checked_ago(self) -> float | None:
        """幾秒前查成功過；沒有就是 None。"""
        return self._age(self._times[0])

    def quiet_for(self) -> float:
        """多久沒查成功、也沒提醒過。時鐘亂過、兩個時間都不能信時當成很久。"""
        return min(
            (age for age in map(self._age, self._times) if age is not None), default=math.inf
        )
