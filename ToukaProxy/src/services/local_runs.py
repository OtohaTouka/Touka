"""在使用者電腦上開始過的程式（ADR-0353 PR 6a）：誰開的、輸出、停止.

只在記憶體：Touka 重開就忘了，程式照舊由小幫手看著（租約結束就停）。

- 主人：執行編號只給開它的那個人、那個靈魂、那段對話用。
- 停止一定送到：小幫手沒有明確回成功就一直重送，直到它回成功、換配對、換租約或租約到期。小幫手離線、
  滿了、電腦睡著都不算送到。重送在背景，叫它停的那一輪被收掉也照樣送。
- 人按了聊天的停止，這一輪開始的都停；這一輪正常結束、被新的一輪取代都不停。
- 刪對話、靈魂換主人、停權、還原也停，和容器裡的指令同一份名單（ADR-0363）。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import contextlib
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final, Literal

from src.models.local_bridge import LocalJobResult
from src.services.hooks.stopping import stop_marks, stopped_since_start
from src.services.human_voice import human_refused
from src.services.local_bridge import (
    ACTION_RUN_OUTPUT,
    ACTION_RUN_STOP,
    CODE_BAD_RESULT,
    get_local_bridge,
)
from src.services.local_folder_access import FolderPass
from src.services.running_commands import running_commands
from src.services.stream_buffer_service import stream_buffer_service
from src.utils.local_bridge_gate import Asker, MayUse
from src.utils.presence import TURN_STREAM_ID
from src.utils.secrets import (
    PRIVATE_KEY_TO_END,
    PrivateKeyCover,
    cover_private_keys,
    half_key_mark,
    private_key_spans,
    redact_secrets_from_content,
)
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Iterable

    from src.models.local_bridge import LocalRunList
    from src.services.local_bridge import LocalBridge
    from src.services.local_folder_access import Seen as Looked
    from src.services.running_commands import CommandOwner, RunningCommand

MAX_REMEMBERED_RUNS: Final = 200
# 小幫手每一份輸出最多留這麼多（和它相同，parity 測試核對）；從這裡讀只拿得到狀態
MAX_OUTPUT_BYTES: Final = 8 * 1024 * 1024
# 給模型的一頁；模型看的工具結果上限是 40,000 字，一個字至少一個位元組
PAGE_BYTES: Final = 30_000
# 小幫手一次最多回這麼多（和它相同，parity 測試核對）；不到就是追上了
OUTPUT_PART_BYTES: Final = 384 * 1024
# 先遮金鑰再截：開頭多留一段不給模型，切成一半的金鑰在那一段裡
_MARGIN_BYTES: Final = 10_000
_KEPT_BYTES: Final = PAGE_BYTES + _MARGIN_BYTES
# 一次呼叫最多給畫面這麼多；分小段遮，碰到特別慢的內容也不會卡住別人（見 ``utils/secrets``）
MAX_STREAMED_CHARS: Final = 100_000
_STREAMED_PIECE: Final = 16_000
LOOK_AGAIN_SECONDS: Final = 1.0
STOP_AGAIN_SECONDS: Final = 2.0

# 小幫手說的「為什麼停下來」裡，人在小幫手的視窗按了停止
STOPPED_IN_HELPER: Final = "stopped"
# 小幫手說的：Touka 叫它停的（靈魂、聊天的停止、設定頁都是這一個）
STOPPED_BY_TOUKA: Final = "withdrawn"
# 從設定頁按停止，最多等小幫手確認這麼久；還沒確認的在背景照樣一直送
PAGE_STOP_WAIT_SECONDS: Final = 8.0
# Touka 不認得的程式（重開過）最多重送這麼久：期限只有回報說得出來，那個不能信
STOP_UNKNOWN_SECONDS: Final = 60.0
# 小幫手沒有這一個：它重開過（程式都停了），或輸出太舊丟掉了
_RUN_UNKNOWN: Final = "run_unknown"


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
    may_use: FolderPass  # 靈魂還能不能用那個資料夾
    network: bool | None = None  # 開始時能不能上網；改這個設定會停掉它，所以整段都一樣
    id: str = ""
    entry: RunningCommand | None = None  # 停止名單上的那一筆
    finished: bool = False
    why: str = ""  # 小幫手說的為什麼停下來；看到結束才有
    stopping: asyncio.Event | None = None  # Touka 要它停；第一次送完就設
    stopped: bool = False  # 小幫手確認停了
    gone: bool = False  # 小幫手說它早就沒在跑了
    unseen: bool = False  # 在 Touka 的停止之前就結束了，卻問不到原因
    said_no: bool = False  # 配對的人從 Touka 的設定頁按了停止
    counted: bool = False  # 已經算進「不」
    # Touka 說過「從這裡接著讀」、而那裡在一把私鑰裡面的：位置 → 哪一種。那一頁沒有開頭標記
    inside: dict[int, str] = field(default_factory=dict)

    @property
    def answered(self) -> bool:
        """沒有要它停，或第一次已經有結果."""
        return self.stopping is None or self.stopping.is_set()

    @property
    def by_person(self) -> bool:
        """人在小幫手停掉的；分不出是誰停的就當成是人."""
        return self.unseen or self.why == STOPPED_IN_HELPER


@dataclass(frozen=True)
class FolderGone:
    """剛從哪個資料夾拿掉了誰；名稱照小幫手視窗上顯示的."""

    folders: frozenset[str] | None  # 小寫；改過開放名稱時舊的、新的都算；``None`` 是全部
    souls: frozenset[str]
    others: bool = False  # 反過來：``souls`` 還能用，其他的都拿掉了

    def shows(self, folder: str, soul: str) -> bool:
        """回報裡的這一個是不是."""
        here = self.folders is None or folder.casefold() in self.folders
        return here and (soul in self.souls) != self.others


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
    """這次看到的：``text`` 已經遮過金鑰、截過長度；``earlier``、``later`` 是前後還有沒顯示的."""

    text: str
    last: OutputPart
    earlier: bool
    later: bool = False


def _seconds() -> float:
    return get_monotonic_ms() / 1000


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _open_key(data: bytes, inside: str) -> int:
    """還沒印完的私鑰從哪裡開始；沒有是 -1。``inside``：一開始就在哪一種裡面."""
    return next((start for start, end, _kind in private_key_spans(data, inside) if end < 0), -1)


def _read_on(data: bytes, inside: str) -> int:
    """還在印：最後一行可能只有一半，私鑰可能還沒印完，下次都從它的開頭讀，才遮得到."""
    key = _open_key(data, inside)
    return key if key >= 0 else data.rfind(b"\n") + 1


def _covered(data: bytes, inside: str) -> str:
    """遮掉像金鑰的字；從一把私鑰裡面開始的也寫一次 ``<redacted>``，看得出前面有東西."""
    hidden = "<redacted>" if inside and data else ""
    return hidden + redact_secrets_from_content(_text(cover_private_keys(data, inside)[0]))[0]


def _redacted(data: bytes, inside: str) -> str:
    """遮掉像金鑰的字；沒有結尾的私鑰遮到最後，並說明."""
    key = _open_key(data, inside)
    return _covered(data, inside) if key < 0 else _covered(data[:key], inside) + PRIVATE_KEY_TO_END


def _last_part(data: bytes, inside: str) -> tuple[bytes, str]:
    """只留最後一段；丟掉的那一段停在私鑰裡的話，記得是哪一種。不從標記中間切."""
    cut = half_key_mark(data[: max(0, len(data) - _KEPT_BYTES)])
    return data[cut:], cover_private_keys(data[:cut], inside)[1]


def _remember(run: LocalRun, at: int, before: bytes, inside: str) -> None:
    """下次從 ``at`` 讀的話，那裡在不在一把私鑰裡面。"""
    if kind := cover_private_keys(before, inside)[1]:
        run.inside[at] = kind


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

    def begin(
        self,
        job: str,
        *,
        person: str,
        mark: str,
        lease: str,
        owner: CommandOwner,
        may_use: FolderPass,
        network: bool | None,
        ctx: Any,
    ) -> LocalRun | None:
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
            until=self._clock() + bridge.lease_seconds_left(),
            may_use=may_use,
            network=network,
        )
        self._runs[job] = run
        run.entry = running_commands.add(owner)
        run.entry.on_stop = lambda _reason: self.stop_soon(run)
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
            bridge.generation not in (None, run.generation)  # 剛重開、小幫手還沒來過的不算換了
            or (run.lease and bridge.lease_replaced(run.lease))
            or self._clock() >= run.until
        ):
            self.close(run)
        return run.finished

    def close(self, run: LocalRun) -> None:
        """知道它結束了."""
        run.finished = True
        if run.entry is not None:
            running_commands.forget(run.entry)

    # --- 輸出 ---

    async def read(self, run: LocalRun, start: int) -> OutputPart | LocalJobResult:
        """從 ``start`` 起的一段；拿不到回小幫手的說法."""
        result = await self._bridge().submit(
            ACTION_RUN_OUTPUT,
            {"run": run.id, "start": start, "lease": run.lease, "account": run.mark},
            run.soul,
        )
        if result.status != "ok":
            if result.code == _RUN_UNKNOWN:
                self.close(run)  # 以後也問不到，別每次都當成不確定
            return result
        part = _parsed(result.data, start)
        if part is None:
            return LocalJobResult(status="error", code=CODE_BAD_RESULT)
        if not part.running:
            self.close(run)
            run.why = part.why
        return part

    async def latest(
        self, run: LocalRun, *, seconds: float, show: Callable[[str], Awaitable[None]]
    ) -> Seen | LocalJobResult:
        """看到最後，最多等 ``seconds``；新的輸出一邊給畫面."""
        deadline = self._clock() + seconds
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        cover, streamed = PrivateKeyCover(), 0

        async def tell(data: bytes) -> None:
            nonlocal streamed
            fresh = decoder.decode(data)[: MAX_STREAMED_CHARS - streamed]
            streamed += len(fresh)
            for at in range(0, len(fresh), _STREAMED_PIECE):
                await show(redact_secrets_from_content(fresh[at : at + _STREAMED_PIECE])[0])

        kept, inside, position = b"", "", 0
        while True:
            part = await self.read(run, position)
            if isinstance(part, LocalJobResult):
                return part
            (kept, inside), position = _last_part(kept + part.data, inside), part.next
            await tell(cover.feed(part.data))
            if len(part.data) >= OUTPUT_PART_BYTES:
                continue
            if not part.running or self._clock() >= deadline:
                break
            await self._pause(LOOK_AGAIN_SECONDS)
        await tell(cover.rest())
        whole = _whole_characters(kept) if part.running else kept
        text, hidden = _redacted(whole, inside), position > len(kept)
        if hidden:
            # 照遮過的長度切：遮掉的比原本短，照原本的長度會把後面的輸出也切掉
            front = kept[: half_key_mark(kept[:_MARGIN_BYTES])]
            all_key = 0 <= _open_key(whole, inside) < len(front)
            text = PRIVATE_KEY_TO_END if all_key else text[len(_covered(front, inside)) :]
            if not all_key and cover_private_keys(front, inside)[1]:
                text = "<redacted>" + text  # 停在一把私鑰裡：別讓後面只剩空白，看起來像沒有輸出
        read_to = _read_on(kept, inside) if part.running else len(kept)
        last = replace(part, next=position - len(kept) + read_to)
        _remember(run, last.next, kept[:read_to], inside)
        return Seen(text[-PAGE_BYTES:], last, earlier=hidden or len(text) > PAGE_BYTES)

    async def page(self, run: LocalRun, start: int, *, seconds: float) -> Seen | LocalJobResult:
        """從 ``start`` 往後的一頁；還沒有新的就等，最多 ``seconds``."""
        deadline = self._clock() + seconds
        while True:
            part = await self.read(run, start)
            if isinstance(part, LocalJobResult):
                return part
            # 只有半行的還不算新的
            if b"\n" in part.data or not part.running or self._clock() >= deadline:
                break
            await self._pause(LOOK_AGAIN_SECONDS)
        data, read_to, inside = part.data, len(part.data), run.inside.get(start, "")
        if len(data) > PAGE_BYTES:
            # 切在換行，字與金鑰才不會斷在中間；一頁都沒有換行就只顧字和私鑰的標記
            data = data[:PAGE_BYTES]
            line_end = data.rfind(b"\n") + 1
            data = data[:line_end] or _whole_characters(data[: half_key_mark(data)])
            key = _open_key(data, inside)
            # 下一頁從私鑰的開頭開始，才遮得到整段；整頁都是它就遮掉往下走
            data = data[:key] if key > 0 else data
            read_to = len(data)
        elif part.running:
            data, read_to = _whole_characters(data), _read_on(data, inside)
        last = replace(part, next=start + read_to)
        _remember(run, last.next, part.data[:read_to], inside)
        text = _redacted(data, inside)
        return Seen(text, last, earlier=start > 0, later=read_to < len(part.data))

    # --- 停止 ---

    def stop_soon(self, run: LocalRun) -> asyncio.Event:
        """停掉它：在背景一直送，叫它停的人被取消也照樣送。回的訊號在第一次送完就設."""
        if run.stopping is None:
            run.stopping = asyncio.Event()
            spawn_logged(self._keep_stopping(run, run.stopping), name=f"local-run-stop:{run.job}")
        return run.stopping

    async def stop(self, run: LocalRun) -> bool:
        """停掉它，等第一次送完；小幫手確認停了回 True."""
        await self.stop_soon(run).wait()
        return run.stopped

    async def _stop_once(self, run: LocalRun) -> bool:
        """``helper_busy`` 也是回覆，但什麼都沒停：只認成功."""
        result = await self._bridge().submit(
            ACTION_RUN_STOP, {"run": run.id, "job": run.job}, run.soul
        )
        if result.status != "ok":
            return False
        data = result.data or {}
        run.gone = data.get("stopped") is False
        if data.get("by_person"):
            run.why = STOPPED_IN_HELPER  # 人先按了，程式還沒收完
        elif run.gone and run.entry is not None and run.id and not self._over(run):
            part = await self.read(run, MAX_OUTPUT_BYTES)  # 送到之前它就結束了：看原因
            run.unseen = isinstance(part, LocalJobResult) and part.code != _RUN_UNKNOWN
        self.close(run)
        run.stopped = True
        return True

    async def _keep_stopping(self, run: LocalRun, tried: asyncio.Event) -> None:
        try:
            while not await self._stop_once(run):
                tried.set()
                await self._pause(STOP_AGAIN_SECONDS)
                if self._over(run):
                    return
        finally:
            tried.set()

    async def _follow_turn(self, run: LocalRun, marks: dict[str, Any], stream_id: Any) -> None:
        """這一輪被人按了停止，就停掉它開始的這一個."""
        while (
            not run.finished
            and not stopped_since_start(marks)
            and stream_buffer_service.is_stream_active(run.session_id, stream_id)
        ):
            await self._pause(LOOK_AGAIN_SECONDS)
        if stopped_since_start(marks) and not run.finished:
            self.stop_soon(run)

    # --- 設定頁 ---

    def listed(self, person: str) -> LocalRunList:
        """小幫手回報的程式，補上 Touka 還記得的那段對話."""
        found = self._bridge().run_list()
        for row in [*(found.running or []), *(found.recent or [])]:
            run = self._known(row.job, person, self._bridge().generation)
            row.session_id = (run.session_id or None) if run is not None else None
        return found

    def _known(self, ident: str, person: str, generation: int | None) -> LocalRun | None:
        """這個人在這個配對開的；``ident`` 是工作編號或執行編號."""
        owner = (person, generation)
        return next(
            (
                run
                for run in self._runs.values()
                if ident in (run.job, run.id) and (run.person, run.generation) == owner
            ),
            None,
        )

    def _unknown(self, ident: str, person: str, generation: int) -> LocalRun:
        """Touka 不認得的編號：重開過，或開始時的回覆沒收到（那時回報說得出工作編號）.

        有沒有在跑只問小幫手，不看回報：那個能假造，也可能還沒到。
        """
        for row in self._bridge().run_list().running or []:
            run = self._known(row.job, person, generation) if row.run == ident else None
            if run is not None and not run.id and not run.finished:
                return run
        run = LocalRun(
            job=ident,
            id=ident,
            person=person,
            soul="",
            session_id="",  # 不知道是哪段對話，所以不算「不」
            mark="",
            lease="",
            generation=generation,
            until=0,
            may_use=FolderPass(Asker(person, ""), ()),
        )
        if self._make_room():
            self._runs.setdefault(ident, run)  # 別人的紀錄剛好是這個編號：不蓋掉
        return run

    async def stop_from_page(
        self, ident: str, person: str, generation: int
    ) -> Literal["stopped", "asked", "gone"]:
        """配對的人從設定頁停掉一個；也是一次「不」，和在小幫手停掉一樣."""
        owner = (person, generation)
        run = self._known(ident, *owner) or self._unknown(ident, *owner)
        # 到 ``human_refused`` 記下這一輪之前都沒有 await：同時要送出的指令才不會搶先
        run.said_no = True
        tried = self._stop_again(run)
        turn = stream_buffer_service.active_stream_id(run.session_id)
        if turn is not None and self.take_person_stop(run):
            await human_refused(run.session_id, turn)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(tried.wait(), PAGE_STOP_WAIT_SECONDS)
        if not run.stopped:
            return "asked"
        return "gone" if run.gone else "stopped"

    def _stop_again(self, run: LocalRun) -> asyncio.Event:
        """人要它停：以前放棄過、以為停了的也再送."""
        if run.finished and not run.stopped and run.answered:
            run.stopping = None  # 上次沒送成就放棄了，或只是 Touka 以為它停了：再送
        if (run.finished or not run.lease) and not run.stopped:  # 每按一次都重新算一分鐘
            run.finished, run.until = False, self._clock() + STOP_UNKNOWN_SECONDS
        return self.stop_soon(run)

    def stop_refused(
        self, person: str, generation: int, gone: Collection[FolderGone], looked: Looked
    ) -> tuple[list[LocalRun], bool]:
        """靈魂已經不能用那個資料夾的都開始停；回在停的，和有沒有查不到的（那些不停）.

        也看小幫手回報的：Touka 重開過就不認得了。回報不能信，所以只拿來多停，不拿來少停。
        """
        owner = (person, generation)
        runs = [
            run
            for run in self._runs.values()
            if (run.person, run.generation) == owner and not self._over(run)
        ]
        for row in self._bridge().run_list().running or []:
            known = self._known(row.job, *owner) or self._known(row.run, *owner)
            if known is None and any(one.shows(row.folder, row.soul) for one in gone):
                runs.append(self._unknown(row.run, *owner))
            elif known is not None and self._over(known):
                runs.append(known)  # Touka 以為它停了，小幫手說還在跑
        answers = [(run, run.may_use(looked)) for run in runs]
        stopping = [run for run, may_use in answers if may_use is MayUse.NO]
        for run in stopping:
            self._stop_again(run)
        return stopping, any(may_use is MayUse.UNKNOWN for _run, may_use in answers)

    async def still_stopping(self, runs: Iterable[LocalRun]) -> int:
        """等到第一次都送完，最多到畫面的時限；回還沒確認停下來的有幾個（背景照樣送）."""
        waiting = list(runs)
        tried = [run.stopping.wait() for run in waiting if run.stopping is not None]
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*tried), PAGE_STOP_WAIT_SECONDS)
        return sum(not run.stopped for run in waiting)

    # --- 人停掉的 ---

    async def stopped_by_person(self, session_id: str) -> bool | None:
        """這段對話的程式有沒有被人停掉的（每個只算一次）；問不到是 ``None``."""
        mine = [run for run in self._runs.values() if run.session_id == session_id]
        asked = [run for run in mine if run.id and run.stopping is None and not self._over(run)]
        parts = await asyncio.gather(*(self.read(run, MAX_OUTPUT_BYTES) for run in asked))
        # 第一次停止的回覆才說得出它是不是早就被人停了；等的時候又有新的停止就繼續等
        while waiting := [one.stopping for one in mine if one.stopping and not one.answered]:
            await waiting[0].wait()
        # 每個都要問：問過就不再算。早就看到結束的也算：那時可能沒來得及記
        stopped = [self.take_person_stop(run) for run in mine]
        if any(stopped):
            return True
        if any(isinstance(part, LocalJobResult) for part in parts) or any(
            run.stopping and not run.stopped and not self._over(run) for run in mine
        ):
            return None
        return False

    def take_person_stop(self, run: LocalRun) -> bool:
        """這個是不是人停掉的（在小幫手，或從設定頁）；問過就不再算."""
        fresh = (run.by_person or run.said_no) and not run.counted
        run.counted = run.counted or fresh
        return fresh


def _whole_characters(data: bytes) -> bytes:
    """去掉最後一個只有一半的 UTF-8 字；本來就不是 UTF-8 的照原樣."""
    for cut in range(1, min(4, len(data) + 1)):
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
