"""這一次和靈魂說話的是哪一位主人，以及一筆記憶是怎麼知道的."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

# 怎麼知道的；前三種由靈魂填，unsure 只由系統填（填了「他說的」卻對不上他的話）
ORIGIN_LABELS = {
    None: "沒記是誰說的",
    "he_said": "他說的",
    "my_thought": "你想的",
    "looked_up": "你查到的",
    "unsure": "分不清是誰說的",
}


@dataclass(frozen=True)
class Teller:
    """這一次是哪一位主人；只由 Proxy 記憶閘道組成，模型不能提供."""

    person: str | None = None  # 帳號編號；None＝這個靈魂沒有主人
    shared: bool = False  # 還有別的主人（停用的也算）
    note: str = ""  # 閘道要接在「存好了」後面的話
    # 共用的靈魂：沒記是誰說的裡面，看得出是他的那幾段（id）
    unlabelled: frozenset[str] = frozenset()

    def may_see(self, fact: Mapping[str, Any]) -> bool:
        """這一筆能不能讓他知道；共用的靈魂，沒記是誰說的只說看得出是他的."""
        told_by = fact.get("told_by")  # 記憶庫不是目前版本時沒有這一欄
        if told_by:
            return told_by == self.person
        return not self.shared or fact.get("id") in self.unlabelled
