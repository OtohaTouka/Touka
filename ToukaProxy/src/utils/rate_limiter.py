"""滑動視窗頻率限制器 (Sliding-Window Rate Limiter).

純記憶體實作，無外部依賴，適用於 FastAPI 依賴注入。
單例由各路由模組維護；此類別本身完全可單元測試（SOLID - SRP）。
"""

from __future__ import annotations


class RateLimiter:
    """Sliding-window in-memory rate limiter keyed by arbitrary string (e.g. IP).

    Thread-safety note: FastAPI runs in a single-threaded asyncio event loop,
    so no locking is needed for typical usage. Do NOT use across threads.

    Args:
        max_attempts: Maximum allowed attempts within the window.
        window_sec: Width of the sliding window in seconds.
    """

    def __init__(self, max_attempts: int, window_sec: int) -> None:
        """初始化頻率限制器.

        Args:
            max_attempts: 滑動視窗內允許的最大嘗試次數。
            window_sec: 滑動視窗的寬度（秒）。
        """
        self._max = max_attempts
        self._window = window_sec
        self._attempts: dict[str, list[float]] = {}
        self._swept_at = 0.0

    def is_allowed(self, key: str, now: float) -> bool:
        """Return True when key has not yet exceeded max_attempts in the window.

        Evicts stale timestamps as a side-effect; does NOT record the current attempt.
        Call record() separately to count an attempt.

        Args:
            key: Identifying string (e.g. client IP address).
            now: Current epoch timestamp in seconds.
        """
        current = [t for t in self._attempts.get(key, ()) if self._counts(t, now)]
        if current:
            self._attempts[key] = current
        else:
            self._attempts.pop(key, None)  # 只是問過的來源不留在表裡
        return len(current) < self._max

    def record(self, key: str, now: float) -> None:
        """Record one attempt for key at timestamp now.

        Once per window it also drops every expired key: keys can carry an email an outsider typed.

        Args:
            key: Identifying string (e.g. client IP address).
            now: Current epoch timestamp in seconds.
        """
        if not self._counts(self._swept_at, now):
            self._swept_at = now
            self._attempts = {k: v for k, v in self._attempts.items() if self._counts(v[-1], now)}
        self._attempts.setdefault(key, []).append(now)

    def _counts(self, at: float, now: float) -> bool:
        """兩邊都看：時鐘往回調很多時，留在「未來」的紀錄不會把人一直擋住."""
        return abs(now - at) < self._window

    def reset(self, key: str) -> None:
        """Clear all recorded attempts for key (e.g. after a successful auth).

        Args:
            key: Identifying string to reset.
        """
        self._attempts.pop(key, None)


def take(now: float, *checks: tuple[RateLimiter, str]) -> bool:
    """每一格都還沒滿才各記一次；有一格滿了就都不記、回 False（中間沒有 await，同時送也算得準）."""
    if not all(limiter.is_allowed(key, now) for limiter, key in checks):
        return False
    for limiter, key in checks:
        limiter.record(key, now)
    return True
