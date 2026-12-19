"""一件核對到一半的 ``run``（ADR-0353 PR 4d）：照模式的直接往下走，要人按的放進核准關卡等。

號碼在收到工作的那一刻就記下，之後整件事都用這一份：重新問一次的話，會漏掉中間停過又好了的。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from touka_local.protocol import Decision, Job


@dataclass(frozen=True)
class RunRequest:
    """``args`` 是核對過格式的；``decision`` 的章也對過。"""

    job: Job
    args: Mapping[str, str]
    decision: Decision
    # 收到的那一刻：按過幾次全部停止、那個位置的籠子與它的號碼（不能跑的是 None）
    stops: int
    cage: str
    cage_number: int | None
