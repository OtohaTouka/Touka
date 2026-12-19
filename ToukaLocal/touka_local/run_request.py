"""一件核對過的 ``run``（ADR-0353 PR 4d）：照模式的直接往下走，要人按的放進核准關卡等。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.signing import run_digest

if TYPE_CHECKING:
    from collections.abc import Mapping

    from touka_local.protocol import Decision, Job
    from touka_local.run_until import RunWindow

# 要人看的最多這麼長：再長就沒有人會看完。照模式的不受這個限制
MAX_ASKED_CHARS: Final = 4_000
MAX_ASKED_LINES: Final = 120
# Touka 等不到這麼久的不開視窗，不然視窗可以一直閃
MIN_ASK_SECONDS: Final = 60.0

# 說給人聽的：按了核准、開始了、開始了但沒有告訴 Touka；其他的就是沒有跑的原因代碼
RUN_ASKING: Final = "asking"
RUN_STARTED: Final = "started"
RUN_NOT_TOLD: Final = "not_told"

WHY_TOUKA: Final = "Touka 要你看過這一個。"
WHY_SWITCH: Final = "你在主視窗關掉了「照 Touka 的模式核准」。"


@dataclass(frozen=True)
class RunRequest:
    """``args`` 核對過格式，``decision`` 的章也對過。

    號碼在收到工作的那一刻就記下，之後整件事都用這一份：重新問一次的話，會漏掉中間停過又好了的。
    """

    job: Job
    args: Mapping[str, str]
    decision: Decision
    # 為什麼要人按；照模式決定的是 None
    why: str | None
    # 要跑的位置：名單上那一筆的寫法，不是 Touka 送來的
    place: str
    window: RunWindow
    # 收到的那一刻：按過幾次全部停止、那個位置的籠子與它的號碼
    stops: int
    cage: str
    cage_number: int

    @property
    def digest(self) -> str:
        """整張卡的指紋：指令、輸入內容、資料夾、租約、帳號、靈魂、對話、理由都在裡面。"""
        return run_digest(self.args)


def check_askable(job: Job, args: Mapping[str, str]) -> None:
    """人看得完、也來得及看。"""
    if (
        len(args["command"]) + len(args["input"]) > MAX_ASKED_CHARS
        or args["input"].count("\n") >= MAX_ASKED_LINES
    ):
        raise Refused("run_window_size")
    if job.decide_within < MIN_ASK_SECONDS:
        raise Refused("bad_request")
