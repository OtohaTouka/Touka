"""在使用者電腦上開始過的程式（ADR-0353 PR 6a）：誰開的、輸出、停止.

只在記憶體：Touka 重開就忘了，程式照舊由小幫手看著（租約結束就停）。

- 主人：執行編號只給開它的那個人、那個靈魂、那段對話用。
- 停止一定送到：小幫手沒有明確回成功就一直重送，直到它回成功、換配對、換租約或租約到期。小幫手離線、
  滿了、電腦睡著都不算送到。
- 人按了聊天的停止，這一輪開始的都停；這一輪正常結束、被新的一輪取代都不停。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final

from src.models.local_bridge import LocalJobResult
from src.services.hooks.stopping import stop_marks, stopped_since_start
from src.services.local_bridge import (
    ACTION_RUN_OUTPUT,
    ACTION_RUN_STOP,
    CODE_BAD_RESULT,
    get_local_bridge,
)
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.presence import TURN_STREAM_ID
from src.utils.secrets import redact_secrets_from_content
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.services.local_bridge import LocalBridge

MAX_REMEMBERED_RUNS: Final = 200
# 小幫手每一份輸出最多留這麼多（和它相同，parity 測試核對）；從這裡讀只拿得到狀態
MAX_OUTPUT_BYTES: Final = 8 * 1024 * 1024
# 給模型的一頁；模型看的工具結果上限是 40,000 字，一個字至少一個位元組
PAGE_BYTES: Final = 30_000
# 先遮金鑰再截：多留一段，切在開頭的金鑰離給模型的那一頁很遠
_KEPT_BYTES: Final = PAGE_BYTES + 10_000
# 一次呼叫最多給畫面這麼多；分小段遮，碰到特別慢的內容也不會卡住別人（見 ``utils/secrets``）
MAX_STREAMED_CHARS: Final = 100_000
_STREAMED_PIECE: Final = 16_000
LOOK_AGAIN_SECONDS: Final = 1.0
STOP_AGAIN_SECONDS: Final = 2.0

# 小幫手說的「為什麼停下來」裡，人在小幫手的視窗按了停止
STOPPED_IN_HELPER: Final = "stopped"


@dataclass(eq=False)
class LocalRun:
    """開始過的一個程式。``id`` 是小幫手的編號，回報到了才有；停止用 Touka 的工作編號也找得到."""

    job: str
    person: str
    soul: str
    session_id: str
    mark: str
    lease: str
    generation: int | None
    until: float
    id: str = ""
    finished: bool = False
    stop_asked: bool = False
    person_stopped: bool = False  # 人在小幫手停掉的，還沒算進「不」
    retrying: bool = False


@dataclass(frozen=True)
class OutputPart:
    """小幫手回的一段輸出與現在的狀態."""

    data: bytes
    next: int
    running: bool
    code: int | None
    why: str
    cut: bool


@dataclass(frozen=True)
class Seen:
    """這次看到的：``text`` 已經遮過金鑰、截過長度；``earlier`` 是前面還有沒顯示的."""

    text: str
    last: OutputPart
    earlier: bool


def _seconds() -> float:
    return get_monotonic_ms() / 1000


def _redacted(data: bytes) -> str:
    return redact_secrets_from_content(data.decode("utf-8", errors="replace"))[0]


def _parsed(data: Any, start: int) -> OutputPart | None:
    """格式不對回 ``None``：不能把看不懂的當成「跑完了」."""
    if not isinstance(data, dict) or set(data) != {"data", "next", "running", "code", "why", "cut"}:
        return None
    running, code, why = data["running"], data["code"], data["why"]
    if (
        type(running) is not bool
        or type(data["cut"]) is not bool
        or not isinstance(why, str)
        or not (code is None or type(code) is int)
        or not isinstance(data["data"], str)
    ):
        return None
    try:
        raw = base64.b64decode(data["data"], validate=True)
    except (binascii.Error, ValueError):
        return None
    if type(data["next"]) is not int or data["next"] != start + len(raw):
        return None
    return OutputPart(raw, data["next"], running, code, why, data["cut"])


class LocalRuns:
    """記得最近開始過的程式。"""

    def __init__(
        self,
        bridge: Callable[[], LocalBridge] = get_local_bridge,
        *,
        clock: Callable[[], float] = _seconds,
        pause: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._bridge = bridge
        self._clock = clock
        self._pause = pause
        self._runs: dict[str, LocalRun] = {}  # 工作編號 → 程式

    # --- 誰的 ---

    def begin(self, job: str, *, person: str, mark: str, lease: str, ctx: Any) -> LocalRun | None:
        """Touka 答應開始的那一刻登記，並跟著這一輪；記不下回 ``None``，就不能開始."""
        if not self._make_room():
            return None
        bridge = self._bridge()
        run = LocalRun(
            job=job,
            person=person,
            soul=str(ctx.get("agent_id") or ""),
            session_id=str(ctx.get("session_id") or ""),
            mark=mark,
            lease=lease,
            generation=bridge.generation,
            until=self._clock() + (bridge.lease_status().remaining_seconds or 0),
        )
        self._runs[job] = run
        spawn_logged(
            self._follow_turn(run, stop_marks(ctx), ctx.get(TURN_STREAM_ID)),
            name=f"local-run-turn:{job}",
        )
        return run

    def _make_room(self) -> bool:
        """只淘汰已經結束的：還在跑的忘了就停不掉."""
        while len(self._runs) >= MAX_REMEMBERED_RUNS:
            done = next((job for job, run in self._runs.items() if self._over(run)), None)
            if done is None:
                return False
            del self._runs[done]
        return True

    def find(self, run_id: str, *, person: str, soul: str, session_id: str) -> LocalRun | None:
        """這個人、這個靈魂、這段對話開的那一個；別人的和沒有一樣."""
        if not run_id:
            return None
        owner = (person, soul, session_id)
        return next(
            (
                run
                for run in self._runs.values()
                if run.id == run_id and (run.person, run.soul, run.session_id) == owner
            ),
            None,
        )

    def _over(self, run: LocalRun) -> bool:
        """結束了，或不是這個配對、這個租約的了（那時小幫手自己已經停掉）."""
        bridge = self._bridge()
        if (
            bridge.generation != run.generation
            or bridge.lease_replaced(run.lease)
            or self._clock() >= run.until
        ):
            run.finished = True
        return run.finished

    # --- 輸出 ---

    async def read(self, run: LocalRun, start: int) -> OutputPart | LocalJobResult:
        """從 ``start`` 起的一段；拿不到回小幫手的說法."""
        result = await self._bridge().submit(
            ACTION_RUN_OUTPUT,
            {"run": run.id, "start": start, "lease": run.lease, "account": run.mark},
            run.soul,
        )
        if result.status != "ok":
            return result
        part = _parsed(result.data, start)
        if part is None:
            return LocalJobResult(status="error", code=CODE_BAD_RESULT)
        if not part.running and not run.finished:
            run.finished = True
            run.person_stopped = part.why == STOPPED_IN_HELPER and not run.stop_asked
        return part

    async def latest(
        self, run: LocalRun, *, seconds: float, show: Callable[[str], Awaitable[None]]
    ) -> Seen | LocalJobResult:
        """看到最後，最多等 ``seconds``；新的輸出一邊給畫面."""
        deadline = self._clock() + seconds
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        kept, position, streamed = b"", 0, 0
        while True:
            part = await self.read(run, position)
            if isinstance(part, LocalJobResult):
                return part
            kept, position = (kept + part.data)[-_KEPT_BYTES:], part.next
            fresh = decoder.decode(part.data)[: MAX_STREAMED_CHARS - streamed]
            streamed += len(fresh)
            for at in range(0, len(fresh), _STREAMED_PIECE):
                await show(redact_secrets_from_content(fresh[at : at + _STREAMED_PIECE])[0])
            if not part.data:
                if not part.running or self._clock() >= deadline:
                    break
                await self._pause(LOOK_AGAIN_SECONDS)
        text = _redacted(kept)
        hidden = position > len(kept) or len(text) > PAGE_BYTES
        return Seen(text[-PAGE_BYTES:], part, earlier=hidden)

    async def page(self, run: LocalRun, start: int, *, seconds: float) -> Seen | LocalJobResult:
        """從 ``start`` 往後的一頁；還沒有新的就等，最多 ``seconds``."""
        deadline = self._clock() + seconds
        while True:
            part = await self.read(run, start)
            if isinstance(part, LocalJobResult):
                return part
            if part.data or not part.running or self._clock() >= deadline:
                break
            await self._pause(LOOK_AGAIN_SECONDS)
        data = part.data
        if len(data) > PAGE_BYTES:
            # 切在換行，字與金鑰才不會斷在中間；一頁都沒有換行就只顧字
            data = data[:PAGE_BYTES]
            data = data[: data.rfind(b"\n") + 1] or _whole_characters(data)
        shown = OutputPart(data, start + len(data), part.running, part.code, part.why, part.cut)
        return Seen(_redacted(data), shown, earlier=start > 0)

    # --- 停止 ---

    async def stop(self, run: LocalRun) -> bool:
        """停掉它；這一次就送到了回 True，沒送到就一直重送."""
        run.stop_asked = True
        if await self._stop_once(run):
            return True
        if not run.retrying:
            run.retrying = True
            spawn_logged(self._keep_stopping(run), name=f"local-run-stop:{run.job}")
        return False

    async def _stop_once(self, run: LocalRun) -> bool:
        """``helper_busy`` 也是回覆，但什麼都沒停：只認成功."""
        result = await self._bridge().submit(
            ACTION_RUN_STOP, {"run": run.id, "job": run.job}, run.soul
        )
        if result.status != "ok":
            return False
        run.finished = True
        return True

    async def _keep_stopping(self, run: LocalRun) -> None:
        while not self._over(run):
            await self._pause(STOP_AGAIN_SECONDS)
            if await self._stop_once(run):
                return

    async def _follow_turn(self, run: LocalRun, marks: dict[str, Any], stream_id: Any) -> None:
        """這一輪被人按了停止，就停掉它開始的這一個."""
        while (
            not run.finished
            and not stopped_since_start(marks)
            and stream_buffer_service.is_stream_active(run.session_id, stream_id)
        ):
            await self._pause(LOOK_AGAIN_SECONDS)
        if stopped_since_start(marks) and not run.finished:
            await self.stop(run)

    # --- 人在小幫手停掉的 ---

    async def stopped_by_person(self, session_id: str) -> bool | None:
        """這段對話的程式有沒有被人在小幫手停掉的（每個只算一次）；問不到是 ``None``."""
        asked = [
            run
            for run in self._runs.values()
            if run.session_id == session_id
            and run.id
            and not run.stop_asked
            and not self._over(run)
        ]
        parts = await asyncio.gather(*(self.read(run, MAX_OUTPUT_BYTES) for run in asked))
        stopped = [self.take_person_stop(run) for run in asked]  # 每個都要問：問過就不再算
        if any(stopped):
            return True
        if any(isinstance(part, LocalJobResult) for part in parts):
            return None
        return False

    def take_person_stop(self, run: LocalRun) -> bool:
        """這個是不是人在小幫手停掉的；問過就不再算."""
        stopped, run.person_stopped = run.person_stopped, False
        return stopped


def _whole_characters(data: bytes) -> bytes:
    """去掉最後一個只有一半的 UTF-8 字；本來就不是 UTF-8 的照原樣."""
    for cut in range(1, 4):
        last = data[-cut]
        if last & 0xC0 == 0x80:
            continue
        wanted = 4 if last >= 0xF0 else 3 if last >= 0xE0 else 2 if last >= 0xC0 else 1
        return data[:-cut] if wanted > cut else data
    return data


@lru_cache(maxsize=1)
def get_local_runs() -> LocalRuns:
    """全行程共用的一份."""
    return LocalRuns()
