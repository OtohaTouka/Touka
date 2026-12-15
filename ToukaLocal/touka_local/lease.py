"""每天的租約（ADR-0353 PR 3c-1）：之後的版本只有租約開著時，才讓靈魂在電腦上跑程式.

- 只有人在電腦前、驗證過才開得了（``start_lease`` 要驗證碼換來的證明物件）。
- 變成無效就是終點：到期、時鐘撥回、配對或驗證換了，都寫結束紀錄，之後時鐘校正回來也不會復活。
- 「被看見」、還沒收到掛載位置、驗證檔暫時讀不到：只暫停回報，不結束。
- 結束先改記憶體（從這一刻起不回報），再寫結束紀錄；寫不進去就改成刪掉正式檔，刪不掉每個 tick 重試。
- 租約檔讀不到（不是不存在）時當成「不知道」：不回報、不准開，每個 tick 重讀；人按收回就刪掉正式檔。
- 所有寫檔都經同一把寫檔鎖，每次寫的都是記憶體裡最新的那一份：舊的「開著」紀錄蓋不過結束紀錄。
  鎖的順序一律先寫檔鎖、再狀態鎖；拿著狀態鎖時不去拿寫檔鎖。

牆上時鐘與單調時鐘都由呼叫端注入，這裡不讀時鐘。
"""

from __future__ import annotations

import collections
import contextlib
import json
import secrets
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final, Protocol

from touka_local.errors import Refused
from touka_local.fsops import (
    discard_leftovers,
    durable_write_text,
    read_official_text,
    remove_official,
)
from touka_local.protocol import MAX_LEASE_SECONDS, NONCE

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

LEASE_FILE: Final = "lease.json"
_FORMAT: Final = 1
_ID_BYTES: Final = 16
# 開著時每隔這麼久記一次看過的最晚牆上時間，小幫手重開時拿它檢查時鐘有沒有被撥回
SEEN_EVERY_SECONDS: Final = 10 * 60
# 時間同步的小幅校正不算撥回
CLOCK_TOLERANCE_SECONDS: Final = 120
ENDING_SOON_SECONDS: Final = 10 * 60
MAX_EVENTS: Final = 16
_MAX_TEXT: Final = 128
# 讀得懂的時間上限（epoch 秒，約 5138 年）：再大的數字算讀不懂，避免算時間時溢位
_MAX_EPOCH: Final = 10**11

REASON_STOPPED: Final = "stopped"
REASON_TOUKA: Final = "touka"
REASON_TOUKA_STEP_UP: Final = "touka_step_up"
REASON_PAIRING: Final = "pairing"
REASON_EXPIRED: Final = "expired"
REASON_CLOCK: Final = "clock"
REASON_STEP_UP: Final = "step_up"
EVENT_ENDING_SOON: Final = "ending_soon"

_OPEN_FIELDS: Final = frozenset({"v", "id", "start", "end", "pairing", "stepup", "seen"})
_NONE: Final = "none"
_PENDING: Final = "pending"
_OPEN: Final = "open"
_ENDED: Final = "ended"
# 租約檔讀不到：不知道有沒有開著的租約
_UNKNOWN: Final = "unknown"


class EnrollmentUnknown(Exception):
    """小幫手的驗證檔暫時讀不到：租約只暫停。"""


class LeaseContext(Protocol):
    """租約要看的外部狀態。"""

    def pairing_fingerprint(self) -> str | None:
        """現在配對的指紋（權杖加鑰匙）；沒有配對是 None。"""
        ...

    def enrollment(self) -> str | None:
        """小幫手驗證的登記編號；暫時讀不到丟 ``EnrollmentUnknown``。"""
        ...

    def may_lease(self) -> bool:
        """不是「被看見」，而且已經收到 Touka 的掛載位置。"""
        ...

    def consume_proof(self, proof: object) -> str | None:
        """核銷驗證碼換來的證明；對了回登記編號，否則 None。"""
        ...


@dataclass(frozen=True)
class LeaseSources:
    """主視窗把租約要看的外部狀態接起來（``app.py``）。"""

    pairing: Callable[[], str | None]
    enrollment_of: Callable[[], str | None]
    allowed: Callable[[], bool]
    consume: Callable[[object], str | None]

    def pairing_fingerprint(self) -> str | None:
        """現在配對的指紋。"""
        return self.pairing()

    def enrollment(self) -> str | None:
        """小幫手驗證的登記編號。"""
        return self.enrollment_of()

    def may_lease(self) -> bool:
        """不是「被看見」，而且收到過掛載來源。"""
        return self.allowed()

    def consume_proof(self, proof: object) -> str | None:
        """核銷證明。"""
        return self.consume(proof)


class LeaseSignal(Protocol):
    """service（poll 執行緒）拿得到的窄介面：只能回報與結束，開不了租約。"""

    def report(self) -> tuple[str, int] | None:
        """（編號、剩下秒數）；沒有是 None。"""
        ...

    def end_if(self, reported_id: str, reason: str) -> bool:
        """編號相同才結束。"""
        ...

    def end_for_pairing_change(self) -> None:
        """配對的權杖或鑰匙換了。"""
        ...


@dataclass(frozen=True)
class LeaseRecord:
    """一個開著的租約。時間都是整數 epoch 秒。"""

    id: str
    start: int
    end: int
    pairing: str
    stepup: str
    seen: int


@dataclass(frozen=True)
class LeaseEvent:
    """要通知人的事：結束的原因，或快到期。"""

    kind: str
    lease_id: str


@dataclass(frozen=True)
class LeaseStatus:
    """給主視窗顯示的狀態。"""

    end: int
    remaining: int
    paused: bool


@dataclass(frozen=True)
class _Memory:
    version: int
    state: str
    lease: LeaseRecord | None = None
    reason: str = ""
    ended_at: int = 0
    mono_end: float = 0.0
    # 開著：`seen` 要寫；已結束：結束紀錄還沒寫進去
    unwritten: bool = False
    previous: _Memory | None = None


@dataclass(frozen=True)
class _Look:
    lease: LeaseRecord
    remaining: int
    paused: bool


class LeaseBook:
    """租約的唯一來源。Tk 執行緒開始、結束、tick；poll 執行緒回報與照 Touka 結束。"""

    def __init__(
        self,
        file: Path,
        context: LeaseContext,
        *,
        wall: Callable[[], float],
        mono: Callable[[], float],
    ) -> None:
        """``wall`` 是牆上時鐘（epoch 秒），``mono`` 是單調時鐘。"""
        self._file = file
        self._context = context
        self._wall = wall
        self._mono = mono
        self._state_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._memory = _Memory(0, _NONE)
        self._events: collections.deque[LeaseEvent] = collections.deque(maxlen=MAX_EVENTS)
        self._said_soon: str | None = None
        self._write_failed = False
        # 這一輪看過的最晚牆上時間：開著時往回調超過容許量就結束（不必等 seen 落盤）
        self._latest_wall = 0.0
        # 讀不到時人按了收回、正式檔又刪不掉：記住，等讀得到時把開著的那筆結束（不讓收回被丟掉）
        self._revoked_while_unknown: str | None = None

    # --- 讀檔 ---

    def load(self) -> None:
        """啟動時讀一次。只認正式檔；只剩寫到一半的暫存檔就是沒有租約，並刪掉它。

        讀不到（被鎖住、沒有權限）時記成「不知道」，``tick`` 會重讀。
        """
        with self._write_lock:
            self._load_locked()
        self.tick()

    def _load_locked(self) -> None:
        try:
            text = read_official_text(self._file)
        except FileNotFoundError:
            with contextlib.suppress(OSError):
                discard_leftovers(self._file)
            self._set_loaded(None)
            self._revoked_while_unknown = None
            return
        except UnicodeDecodeError:
            self._set_loaded(None)
            self._revoked_while_unknown = None
            return
        except OSError:
            with self._state_lock:
                self._memory = _Memory(self._memory.version + 1, _UNKNOWN)
            return
        revoked, self._revoked_while_unknown = self._revoked_while_unknown, None
        self._set_loaded(_parse_open(text), revoked=revoked)

    def _set_loaded(self, record: LeaseRecord | None, *, revoked: str | None = None) -> None:
        """``revoked``：讀不到時人按過收回，開著的那筆在同一段鎖裡直接結束，一刻也不回報。"""
        with self._state_lock:
            version = self._memory.version + 1
            if record is None:
                self._memory = _Memory(version, _NONE)
                return
            # 時間被往回校正（容許範圍內）時，現在至少是檔案記下的最晚時間：從那裡算剩下的
            # （不會超過一天：讀檔時已確認 end - start 不超過一天）
            latest = max(self._wall(), record.start, record.seen)
            mono_end = self._mono() + (record.end - latest)
            self._memory = _Memory(version, _OPEN, record, mono_end=mono_end)
            self._latest_wall = 0.0
            if revoked is not None:
                self._end_locked(revoked)

    def can_start(self) -> bool:
        """現在開得了租約嗎（給主視窗在核對驗證碼之前先問，免得白白用掉一組碼）。"""
        with self._state_lock:
            if self._memory.state == _UNKNOWN:
                return False
        return self._context.pairing_fingerprint() is not None and self._context.may_lease()

    # --- 開始與結束 ---

    def start_lease(self, proof: object) -> None:
        """驗證過才開，已經開著就換一個新編號重新開始 24 小時。寫檔成功才算開始。"""
        if not self.can_start():
            raise Refused("lease_unavailable")
        pairing = self._context.pairing_fingerprint()
        if pairing is None:
            raise Refused("lease_unavailable")
        enrollment = self._context.consume_proof(proof)
        if enrollment is None:
            raise Refused("lease_proof")
        now = int(self._wall())
        record = LeaseRecord(
            id=secrets.token_urlsafe(_ID_BYTES),
            start=now,
            end=now + MAX_LEASE_SECONDS,
            pairing=pairing,
            stepup=enrollment,
            seen=now,
        )
        with self._state_lock:
            previous = self._memory
            if previous.state == _UNKNOWN:
                raise Refused("lease_unavailable")
            self._memory = _Memory(
                previous.version + 1,
                _PENDING,
                record,
                mono_end=self._mono() + MAX_LEASE_SECONDS,
                previous=previous,
            )
        self._flush()
        # 別的執行緒可能先替這筆寫檔、寫失敗退回了：只看最後記憶體裡是不是這一筆開著
        with self._state_lock:
            memory = self._memory
            started = (
                memory.state == _OPEN and memory.lease is not None and memory.lease.id == record.id
            )
        if not started:
            raise Refused("lease_write")

    def end_if(self, reported_id: str, reason: str) -> bool:
        """Touka 要求結束：只結束編號相同的那一個。比對和標成結束在鎖裡一次做完。"""
        with self._state_lock:
            memory = self._memory
            ended = (
                memory.state == _OPEN
                and memory.lease is not None
                and memory.lease.id == reported_id
                and self._end_locked(reason)
            )
        self._flush()
        return ended

    def end_now(self, reason: str) -> None:
        """人按了收回、配對換了、驗證被移除或重設。租約檔讀不到時直接刪掉正式檔。"""
        with self._write_lock:
            with self._state_lock:
                unknown = self._memory.state == _UNKNOWN
            if unknown:
                try:
                    remove_official(self._file)
                except OSError:
                    self._revoked_while_unknown = reason
                    return
                with self._state_lock:
                    self._memory = _Memory(self._memory.version + 1, _NONE)
                self._revoked_while_unknown = None
                return
        with self._state_lock:
            self._end_locked(reason)
        self._flush()

    def end_for_pairing_change(self) -> None:
        """配對的權杖或鑰匙換了。"""
        self.end_now(REASON_PAIRING)

    # --- 回報與顯示 ---

    def report(self) -> tuple[str, int] | None:
        """給 poll：（編號、剩下秒數）；沒有、暫停或剛變成無效都是 None。"""
        look = self._look()
        self._flush()
        if look is None or look.paused:
            return None
        return look.lease.id, look.remaining

    def status(self) -> LeaseStatus | None:
        """給主視窗。"""
        look = self._look()
        self._flush()
        if look is None:
            return None
        return LeaseStatus(end=look.lease.end, remaining=look.remaining, paused=look.paused)

    def tick(self) -> None:
        """Tk 執行緒定時呼叫：重讀讀不到的檔、檢查有效、記看過的時間、重試沒寫進去的結束紀錄。"""
        with self._write_lock:
            with self._state_lock:
                unknown = self._memory.state == _UNKNOWN
            if unknown and self._revoked_while_unknown is not None:
                with contextlib.suppress(OSError):
                    remove_official(self._file)
            if unknown:
                self._load_locked()
        self._look()
        wall = int(self._wall())
        with self._state_lock:
            memory = self._memory
            record = memory.lease
            if (
                memory.state == _OPEN
                and record is not None
                and not memory.unwritten
                and wall - record.seen >= SEEN_EVERY_SECONDS
            ):
                self._memory = replace(
                    memory,
                    version=memory.version + 1,
                    lease=replace(record, seen=wall),
                    unwritten=True,
                )
        self._flush()

    def take_events(self) -> list[LeaseEvent]:
        """拿走要通知的事。"""
        with self._state_lock:
            events = list(self._events)
            self._events.clear()
        return events

    def unreadable(self) -> bool:
        """租約檔讀不到（不是不存在）：給主視窗挑說法。"""
        with self._state_lock:
            return self._memory.state == _UNKNOWN

    def write_problem(self) -> str | None:
        """結束紀錄寫不進去、或租約檔讀不到時，給人手動刪的檔案路徑。"""
        with self._state_lock:
            memory = self._memory
            failing = memory.state == _UNKNOWN or (
                self._write_failed and memory.state == _ENDED and memory.unwritten
            )
        return str(self._file) if failing else None

    # --- 內部 ---

    def _look(self) -> _Look | None:
        with self._state_lock:
            memory = self._memory
            record = memory.lease
            if memory.state != _OPEN or record is None:
                return None
            reason, paused, remaining = self._check(memory, record)
            if reason is not None:
                self._end_locked(reason)
                return None
            if remaining <= ENDING_SOON_SECONDS and self._said_soon != record.id:
                self._said_soon = record.id
                self._events.append(LeaseEvent(EVENT_ENDING_SOON, record.id))
            return _Look(record, remaining, paused)

    def _check(self, memory: _Memory, record: LeaseRecord) -> tuple[str | None, bool, int]:
        """（結束的原因、要不要暫停、剩下秒數）。"""
        wall, mono = self._wall(), self._mono()
        latest = max(record.start, record.seen, self._latest_wall)
        if wall < latest - CLOCK_TOLERANCE_SECONDS:
            return REASON_CLOCK, False, 0
        self._latest_wall = max(self._latest_wall, wall)
        remaining = min(record.end - wall, memory.mono_end - mono)
        if remaining <= 0:
            return REASON_EXPIRED, False, 0
        if self._context.pairing_fingerprint() != record.pairing:
            return REASON_PAIRING, False, 0
        try:
            if self._context.enrollment() != record.stepup:
                return REASON_STEP_UP, False, 0
        except EnrollmentUnknown:
            return None, True, max(1, int(remaining))
        return None, not self._context.may_lease(), max(1, int(remaining))

    def _end_locked(self, reason: str) -> bool:
        memory = self._memory
        record = memory.lease
        if memory.state not in (_OPEN, _PENDING) or record is None:
            return False
        self._memory = _Memory(
            memory.version + 1,
            _ENDED,
            record,
            reason=reason,
            ended_at=int(self._wall()),
            unwritten=True,
        )
        self._events.append(LeaseEvent(reason, record.id))
        return True

    def _flush(self) -> bool:
        """把記憶體裡最新的那一份寫進去。回傳最新的狀態是否已經在檔案裡。"""
        with self._write_lock:
            while True:
                with self._state_lock:
                    memory = self._memory
                text = _text_for(memory)
                if text is None:
                    return True
                try:
                    durable_write_text(self._file, text)
                except OSError:
                    return self._write_failed_for(memory)
                with self._state_lock:
                    if self._memory.version == memory.version:
                        if memory.state == _PENDING:
                            # 新的租約寫進去了才從現在算：之前看過的較晚時間不算進來。
                            # 寫失敗退回舊租約時，舊租約看過的時間照舊留著
                            self._latest_wall = 0.0
                        self._memory = _written(memory)
                        self._write_failed = False
                        return True

    def _write_failed_for(self, memory: _Memory) -> bool:
        """拿著寫檔鎖呼叫。開始寫不進去就退回；結束寫不進去就改成刪掉正式檔。"""
        reverted = False
        with self._state_lock:
            current = self._memory
            if memory.state == _PENDING and current.version == memory.version:
                previous = memory.previous or _Memory(0, _NONE)
                self._memory = replace(previous, version=memory.version + 1)
                reverted = True
            ending = current.state == _ENDED and current.version == memory.version
        if reverted:
            with contextlib.suppress(OSError):
                discard_leftovers(self._file)
            return False
        if not ending:
            return False
        # 寫失敗時舊的「開著」紀錄被放回正式檔：重開會復活，所以刪掉它（不在就是沒有租約）
        try:
            remove_official(self._file)
        except OSError:
            with self._state_lock:
                self._write_failed = True
            return False
        with self._state_lock:
            if self._memory.version == memory.version:
                self._memory = _written(memory)
                self._write_failed = False
                return True
        return False


def _written(memory: _Memory) -> _Memory:
    state = _OPEN if memory.state == _PENDING else memory.state
    return replace(memory, state=state, unwritten=False, previous=None)


def _text_for(memory: _Memory) -> str | None:
    record = memory.lease
    if record is None:
        return None
    if memory.state == _PENDING or (memory.state == _OPEN and memory.unwritten):
        payload: dict[str, object] = {
            "v": _FORMAT,
            "id": record.id,
            "start": record.start,
            "end": record.end,
            "pairing": record.pairing,
            "stepup": record.stepup,
            "seen": record.seen,
        }
    elif memory.state == _ENDED and memory.unwritten:
        payload = {
            "v": _FORMAT,
            "ended": True,
            "id": record.id,
            "at": memory.ended_at,
            "reason": memory.reason,
        }
    else:
        return None
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _parse_open(text: str) -> LeaseRecord | None:
    """開著的紀錄；格式不對、結束紀錄、讀不懂都是 None。"""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != _OPEN_FIELDS or not _is_int(data["v"]):
        return None
    numbers = (data["start"], data["end"], data["seen"])
    texts = (data["pairing"], data["stepup"])
    if data["v"] != _FORMAT or not all(_is_int(n) for n in numbers):
        return None
    if not all(_is_text(t) for t in texts) or not _is_id(data["id"]):
        return None
    if not all(0 <= n <= _MAX_EPOCH for n in numbers):
        return None
    if not 0 < data["end"] - data["start"] <= MAX_LEASE_SECONDS:
        return None
    return LeaseRecord(
        id=data["id"],
        start=data["start"],
        end=data["end"],
        pairing=data["pairing"],
        stepup=data["stepup"],
        seen=data["seen"],
    )


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_TEXT


def _is_id(value: object) -> bool:
    return isinstance(value, str) and NONCE.fullmatch(value) is not None
