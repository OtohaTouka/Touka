"""租約與程式回報給 Touka（ADR-0353 PR 7a）：什麼時候送、送什麼。

只給人看：能不能跑照舊看 poll 回報的租約，這裡送不出去不影響任何事。``service.py`` 只負責接線。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from touka_local.fsops import Clock
    from touka_local.lease import LeaseTold

# 內容沒變也每隔這麼久送一次，Touka 才知道畫面上的不是舊的；送失敗也等這麼久再試
RUN_REPORT_SECONDS: Final = 30.0
# 有程式在跑時
RUN_REPORT_BUSY_SECONDS: Final = 15.0
# 上一版的 Touka 沒有這個入口
OLD_TOUKA_SECONDS: Final = 600.0
_OK: Final = 200
NOT_FOUND: Final = 404
# 上一版的 Touka 不認得的欄位
UNPROCESSABLE: Final = 422


def run_news(
    *,
    lease: LeaseTold,
    blocked: list[str],
    waiting: str | None,
    running: list[dict[str, Any]],
    recent: list[dict[str, Any]],
) -> dict[str, Any]:
    """現在的樣子。``blocked`` 是現在不能開新的原因，``waiting`` 是在等人按的工作編號。"""
    end = lease.last_end
    return {
        "lease": {
            "state": lease.state,
            "id": lease.id,
            "remaining_seconds": lease.remaining,
            "paused": list(lease.paused),
            "last_end": None if end is None else {"id": end[0], "reason": end[1]},
        },
        "blocked": blocked,
        "waiting": waiting,
        "running": running,
        "recent": recent,
    }


def _without_time(news: dict[str, Any]) -> tuple[object, ...]:
    """會自己變的秒數不算有變。"""
    return (
        {**news["lease"], "remaining_seconds": None},
        news["blocked"],
        news["waiting"],
        [(run["run"], run["stopping"], run["starting"]) for run in news["running"]],
        [run["run"] for run in news["recent"]],
    )


class RunReporter:
    """樣子變了、換了配對、這次連線還沒送過，或隔了一陣子才送；送不出去時隔一陣子再試。

    主視窗換配對時也會叫 ``connection_lost``，可能剛好插在送出和記下結果之間：記著是哪個配對的，
    上一個配對的結果就不會讓新的等。
    """

    def __init__(self, *, clock: Clock) -> None:
        self._clock = clock
        self._pairing: str | None = None
        # 送到了的樣子；沒送到是 None，那時只看時間
        self._sent: tuple[object, ...] | None = None
        self._again_at = 0.0

    def resting(self, pairing: str) -> bool:
        """上次沒送到，還在等：樣子變了也不送。"""
        waiting = self._sent is None and self._clock() < self._again_at
        return waiting and pairing == self._pairing

    def due(self, pairing: str, news: dict[str, Any]) -> bool:
        """這一輪要不要送。"""
        if self.resting(pairing):
            return False
        late = self._clock() >= self._again_at
        return late or pairing != self._pairing or self._sent != _without_time(news)

    def answered(self, pairing: str, news: dict[str, Any] | None, status: int) -> None:
        """記下 Touka 怎麼回；沒連上、``news`` 組不出來是 0。"""
        self._pairing, self._sent = pairing, None
        wait = OLD_TOUKA_SECONDS if status == NOT_FOUND else RUN_REPORT_SECONDS
        if status == _OK and news is not None:
            self._sent = _without_time(news)
            wait = RUN_REPORT_BUSY_SECONDS if news["running"] else RUN_REPORT_SECONDS
        self._again_at = self._clock() + wait

    def connection_lost(self) -> None:
        """連線斷了或換了配對：重新連上時馬上再送。"""
        self._pairing = None
