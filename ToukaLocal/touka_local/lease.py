"""租約（ADR-0353 PR 3c-1、3c-2）：只有租約開著時，才讓靈魂在電腦上跑程式.

- 只有人在電腦前按過同意才開得了，一次 7 天。有兩條路：系統匣的「開始租約」和它的確認框；或
  Touka 送來的「開放資料夾」視窗順便問（``lease_offer.py``，ADR-0398）。畫出來之前先拿一張
  ``StartTicket`` 記下當時的狀況，開始時有任何一樣不同、或等太久，就不開。順便開的絕不換掉
  開著的租約。
- 變成無效就是終點：到期、時鐘撥回、配對換了、Touka 帳號變了或不能用，都寫結束紀錄，之後不會復活。
- 「被看見」、還沒收到掛載位置、暫時不知道帳號現在的狀況：只暫停回報，不結束。
- 結束先改記憶體（從這一刻起不回報），再寫結束紀錄；寫不進去就改成刪掉正式檔，刪不掉每個 tick 重試。
- 租約檔讀不到（不是不存在），或看不懂又刪不掉時當成「不知道」：不回報、不准開，每個 tick 重試；
  人按收回就刪掉正式檔。看不懂的檔不留著：換回看得懂的版本時，收回過的租約才不會復活。
  在安全版號不同的小幫手開的租約也算看不懂（ADR-0358）。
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

from touka_local import SECURITY_LEVEL
from touka_local.errors import Refused
from touka_local.fsops import (
    discard_leftovers,
    durable_write_text,
    previous_path,
    read_official_text,
    remove_official,
    temporary_path,
)
from touka_local.protocol import ACCOUNT_MARK, MAX_LEASE_SECONDS, NONCE
from touka_local.run_until import RunCell

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

LEASE_FILE: Final = "lease.json"
# 4：確認框寫明擋不住什麼之前開的都不算（ADR-0353 PR 4c-1）
_FORMAT: Final = 4
_ID_BYTES: Final = 16
# 開著時每隔這麼久記一次看過的最晚牆上時間，小幫手重開時拿它檢查時鐘有沒有被撥回
SEEN_EVERY_SECONDS: Final = 10 * 60
# 時間同步的小幅校正不算撥回
CLOCK_TOLERANCE_SECONDS: Final = 120
ENDING_SOON_SECONDS: Final = 24 * 60 * 60
# 確認框開著超過這麼久，按確定也不開
START_TICKET_SECONDS: Final = 120
# 順便開的：畫出來到按同意，和同意到資料夾開放好（建資料夾、放 Python、檢查），各最多這麼久
OFFER_READ_SECONDS: Final = 300.0
OFFER_WORK_SECONDS: Final = 600.0
MAX_EVENTS: Final = 16
_MAX_TEXT: Final = 128
# 讀得懂的時間上限（epoch 秒，約 5138 年）：再大的數字算讀不懂，避免算時間時溢位
_MAX_EPOCH: Final = 10**11

REASON_STOPPED: Final = "stopped"
REASON_TOUKA: Final = "touka"
REASON_PAIRING: Final = "pairing"
REASON_EXPIRED: Final = "expired"
REASON_CLOCK: Final = "clock"
REASON_ACCOUNT: Final = "account"
EVENT_ENDING_SOON: Final = "ending_soon"

# 為什麼現在開不了、或開著卻暫停（``view.py`` 的 refusal_text 有各自的說法）
LEASE_UNPAIRED: Final = "lease_unpaired"
LEASE_EXPOSED: Final = "lease_exposed"
LEASE_NO_CONTACT: Final = "lease_no_contact"
LEASE_TOUKA_OLD: Final = "lease_touka_old"
LEASE_ACCOUNT_UNREAD: Final = "lease_account_unread"
LEASE_ACCOUNT_BLOCKED: Final = "lease_account_blocked"
LEASE_UNREADABLE: Final = "lease_unreadable"
_LEASE_CHANGED: Final = "lease_changed"
_LEASE_LATE: Final = "lease_late"
_LEASE_WRITE: Final = "lease_write"

_OPEN_FIELDS: Final = frozenset(
    {"v", "id", "start", "end", "pairing", "account", "seen", "security"}
)
_NONE: Final = "none"
_PENDING: Final = "pending"
_OPEN: Final = "open"
_ENDED: Final = "ended"
# 租約檔讀不到，或看不懂又刪不掉：不知道有沒有開著的租約
_UNKNOWN: Final = "unknown"


class AccountUnknown(Exception):
    """暫時不知道配對的 Touka 帳號現在怎麼樣：租約只暫停。``code`` 是原因。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LeaseContext(Protocol):
    """租約要看的外部狀態。"""

    def pairing_fingerprint(self) -> str | None:
        """現在配對的指紋（權杖加鑰匙）；沒有配對是 None。"""
        ...

    def account(self) -> str | None:
        """Touka 最近送來的帳號標記；帳號不能用是 None，暫時不知道丟 ``AccountUnknown``。"""
        ...

    def helper_problem(self) -> str | None:
        """小幫手自己現在能不能有租約：被看見、還沒收到掛載位置時回原因代碼。"""
        ...


@dataclass(frozen=True)
class LeaseSources:
    """主視窗把租約要看的外部狀態接起來（``app.py``）。"""

    pairing: Callable[[], str | None]
    account_of: Callable[[], str | None]
    problem: Callable[[], str | None]

    def pairing_fingerprint(self) -> str | None:
        """現在配對的指紋。"""
        return self.pairing()

    def account(self) -> str | None:
        """Touka 最近送來的帳號標記。"""
        return self.account_of()

    def helper_problem(self) -> str | None:
        """被看見、還沒收到掛載位置。"""
        return self.problem()


@dataclass(frozen=True)
class StartTicket:
    """跳確認框之前的狀況。按確定時要和那時一模一樣才開，寫進租約的也是這裡記下的。"""

    pairing: str
    account: str
    lease_id: str | None
    stops: int
    # 結束過幾次：等的時候開了又結束的，編號看不出來
    ends: int
    at: float
    # 在 Touka 送來的視窗按同意的時間；系統匣那條路沒有
    agreed: float | None = None


class LeaseSignal(Protocol):
    """service（poll 執行緒）拿得到的窄介面：只能看、回報與結束，開不了租約。"""

    def current(self) -> tuple[str, str] | None:
        """開著的租約的（編號、帳號標記）；沒有是 None。只看記憶體，不寫檔。"""
        ...

    def report(self) -> tuple[str, int] | None:
        """（編號、剩下秒數）；沒有是 None。"""
        ...

    def recheck(self) -> None:
        """剛收到新的帳號標記：不再有效就馬上結束。"""
        ...

    def end_if(self, reported_id: str, reason: str) -> bool:
        """編號相同才結束。"""
        ...

    def end_for_pairing_change(self) -> None:
        """配對的權杖或鑰匙換了。"""
        ...

    def tell(self, pairing: str) -> LeaseTold:
        """這個配對的租約現在怎麼樣。"""
        ...


@dataclass(frozen=True)
class LeaseRecord:
    """一個開著的租約。時間都是整數 epoch 秒。"""

    id: str
    start: int
    end: int
    pairing: str
    account: str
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
    # 暫停的原因代碼，可能同時有兩個；沒有暫停是空的
    paused: tuple[str, ...]


@dataclass(frozen=True)
class LeaseTold:
    """告訴 Touka 的（ADR-0353 PR 7a）。編號與剩下的秒數只有開著（含暫停中）時才有。"""

    # active、paused、none、unreadable（租約檔讀不到）、unsaved（結束了，紀錄還沒寫進去）
    state: str
    id: str | None = None
    remaining: int | None = None
    paused: tuple[str, ...] = ()
    # 這次啟動之後，上一個結束的（編號、原因）
    last_end: tuple[str, str] | None = None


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
    paused: tuple[str, ...]


class LeaseBook:
    """租約的唯一來源。Tk 執行緒開始、結束、tick；poll 執行緒回報與照 Touka 結束。"""

    def __init__(
        self,
        file: Path,
        context: LeaseContext,
        *,
        wall: Callable[[], float],
        mono: Callable[[], float],
        until: RunCell | None = None,
    ) -> None:
        """``wall`` 是牆上時鐘（epoch 秒），``mono`` 是單調時鐘。

        ``until`` 是「可以跑到什麼時候」裡租約的那一格：租約變了就跟著變（PR 4c-1）。
        """
        self._until = until if until is not None else RunCell(mono, wall)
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
        # 上一個結束的（編號、原因、配對）：之後再按收回時，記憶體裡那一筆會被清掉
        self._last_end: tuple[str, str, str] | None = None
        # 收回過幾次（沒有租約時按的也算）：確認框開著時按過停止，再按確定也不開
        self._stops = 0
        # 結束過幾個（任何原因）；被新的換掉的不算
        self._ends = 0

    def _remember(self, memory: _Memory) -> None:
        """換掉記憶體裡的那一份。拿著狀態鎖呼叫；可以跑到什麼時候在同一步跟著變，不等寫檔。"""
        self._memory = memory
        if memory.state == _OPEN and memory.lease is not None:
            left = min(memory.lease.end - self._wall(), memory.mono_end - self._mono())
            self._until.allow_for(left)
        else:
            self._until.stop()

    # --- 讀檔 ---

    def load(self) -> None:
        """啟動時讀一次。只認正式檔；只剩寫到一半的暫存檔就是沒有租約，並刪掉它。

        結束紀錄留著就好；看不懂的（別的版本、壞檔）刪掉。讀不到或刪不掉時記成
        「不知道」，``tick`` 會重試。
        """
        with self._write_lock:
            self._load_locked()
        self.tick()

    def _load_locked(self) -> None:
        try:
            text = read_official_text(self._file)
        except FileNotFoundError:
            try:
                # 留著的話，下一次寫檔會把它改名成正式檔
                discard_leftovers(self._file)
            except OSError:
                self._set_unknown()
                return
            self._set_loaded(None)
            self._revoked_while_unknown = None
            return
        except UnicodeDecodeError:
            text = ""
        except OSError:
            self._set_unknown()
            return
        record = _parse_open(text)
        if record is None and not _says_ended(text):
            try:
                remove_official(self._file)
            except OSError:
                self._set_unknown()
                return
        revoked, self._revoked_while_unknown = self._revoked_while_unknown, None
        self._set_loaded(record, revoked=revoked)

    def _set_unknown(self) -> None:
        with self._state_lock:
            self._remember(_Memory(self._memory.version + 1, _UNKNOWN))

    def _set_loaded(self, record: LeaseRecord | None, *, revoked: str | None = None) -> None:
        """``revoked``：讀不到時人按過收回，開著的那筆在同一段鎖裡直接結束，一刻也不回報。"""
        with self._state_lock:
            version = self._memory.version + 1
            if record is None:
                self._remember(_Memory(version, _NONE))
                return
            # 時間被往回校正（容許範圍內）時，現在至少是檔案記下的最晚時間：從那裡算剩下的
            # （不會超過上限：讀檔時已確認 end - start 不超過 ``MAX_LEASE_SECONDS``）
            latest = max(self._wall(), record.start, record.seen)
            mono_end = self._mono() + (record.end - latest)
            self._remember(_Memory(version, _OPEN, record, mono_end=mono_end))
            self._latest_wall = 0.0
            if revoked is not None:
                self._end_locked(revoked)

    # --- 開始與結束 ---

    def prepare(self) -> StartTicket:
        """跳確認框之前：現在開得了就記下狀況，開不了就丟 ``Refused`` 說原因。"""
        self.recheck()
        with self._state_lock:
            if self._memory.state == _UNKNOWN:
                raise Refused(LEASE_UNREADABLE)
            stops, ends, lease_id = self._stops, self._ends, self._open_id()
        pairing = self._context.pairing_fingerprint()
        if pairing is None:
            raise Refused(LEASE_UNPAIRED)
        problem = self._context.helper_problem()
        if problem is not None:
            raise Refused(problem)
        try:
            account = self._context.account()
        except AccountUnknown as exc:
            raise Refused(exc.code) from exc
        if account is None:
            raise Refused(LEASE_ACCOUNT_BLOCKED)
        return StartTicket(pairing, account, lease_id, stops, ends, self._mono())

    def mark_agreed(self, ticket: StartTicket) -> StartTicket:
        """人在 Touka 送來的視窗按了同意：記下時間。畫出來的時間不動。"""
        return replace(ticket, agreed=self._mono())

    def still_good(self, ticket: StartTicket) -> bool:
        """這張票還開得成嗎。只看記憶體裡變了就不會變回來的那幾樣：說過不行就一直不行。

        配對、帳號這些會變來變去的不看；真的開始時 ``start_lease`` 全部再比一次。
        """
        with self._state_lock:
            return not self._changed_since(ticket) and not _is_late(ticket, self._mono())

    def _changed_since(self, ticket: StartTicket) -> bool:
        """拿票之後有沒有收回過、結束過、開過。拿著狀態鎖呼叫。"""
        now = (self._stops, self._ends, self._open_id())
        return now != (ticket.stops, ticket.ends, ticket.lease_id)

    def start_lease(self, ticket: StartTicket) -> None:
        """人按了確定或同意。寫檔成功才算開始。

        系統匣那條路：已經開著就換一個新編號，重新算 7 天。順便開的不換：換掉會停掉正在跑的程式。
        """
        fresh = self.prepare()
        if _is_late(ticket, fresh.at):
            raise Refused(_LEASE_LATE)
        if ticket.agreed is not None and ticket.lease_id is not None:
            raise Refused(_LEASE_CHANGED)
        if replace(fresh, at=ticket.at, agreed=ticket.agreed) != ticket:
            raise Refused(_LEASE_CHANGED)
        now = int(self._wall())
        record = LeaseRecord(
            id=secrets.token_urlsafe(_ID_BYTES),
            start=now,
            end=now + MAX_LEASE_SECONDS,
            pairing=ticket.pairing,
            account=ticket.account,
            seen=now,
        )
        with self._state_lock:
            previous = self._memory
            # 剛才檢查完到這裡之間，也可能按了停止、或 Touka 結束了租約
            if self._changed_since(ticket):
                raise Refused(_LEASE_CHANGED)
            self._remember(
                _Memory(
                    previous.version + 1,
                    _PENDING,
                    record,
                    mono_end=self._mono() + MAX_LEASE_SECONDS,
                    previous=previous,
                )
            )
        self._flush()
        # 別的執行緒可能先替這筆寫檔、寫失敗退回了：只看最後記憶體裡是不是這一筆開著
        with self._state_lock:
            memory = self._memory
            started = (
                memory.state == _OPEN and memory.lease is not None and memory.lease.id == record.id
            )
        if not started:
            raise Refused(_LEASE_WRITE)

    def _open_id(self) -> str | None:
        """開著的租約的編號。拿著狀態鎖呼叫。"""
        memory = self._memory
        return memory.lease.id if memory.state == _OPEN and memory.lease is not None else None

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
        """人按了收回、配對換了。沒有開著的、或租約檔讀不到時，也把檔案刪掉：重開就不會出現。"""
        with self._state_lock:
            self._stops += 1
            ended = self._end_locked(reason)
        # 記憶體先改，才等寫檔的鎖：磁碟很慢、別人正寫到一半時也馬上停
        if ended:
            self._flush()
            return
        with self._write_lock:
            self._remove_locked(reason)

    def _remove_locked(self, reason: str) -> None:
        """拿著寫檔鎖呼叫。刪掉正式檔與殘留；刪不掉就當成不知道、記住要結束，``tick`` 會重試。"""
        try:
            remove_official(self._file)
        except OSError:
            self._revoked_while_unknown = reason
            self._set_unknown()
            return
        self._revoked_while_unknown = None
        with self._state_lock:
            self._remember(_Memory(self._memory.version + 1, _NONE))

    def end_for_pairing_change(self) -> None:
        """配對的權杖或鑰匙換了。"""
        self.end_now(REASON_PAIRING)

    # --- 回報與顯示 ---

    def report(self) -> tuple[str, int] | None:
        """給 poll：（編號、剩下秒數）；沒有、暫停或剛變成無效都是 None。"""
        look = self._look()
        self._flush(wait=False)
        if look is None or look.paused:
            return None
        return look.lease.id, look.remaining

    def current(self) -> tuple[str, str] | None:
        """開著的租約的（編號、帳號標記）。

        只看記憶體、不寫檔：能不能跑看 ``RunUntil``，不在這裡判斷暫停與到期。
        """
        with self._state_lock:
            record = self._memory.lease if self._memory.state == _OPEN else None
        return None if record is None else (record.id, record.account)

    def recheck(self) -> None:
        """剛收到新的帳號標記：不再有效就馬上結束。不等別人寫檔：同一個回覆後面還有要處理的。"""
        self._look()
        self._flush(wait=False)

    def status(self) -> LeaseStatus | None:
        """給主視窗。"""
        look = self._look()
        self._flush(wait=False)
        if look is None:
            return None
        return LeaseStatus(end=look.lease.end, remaining=look.remaining, paused=look.paused)

    def tell(self, pairing: str) -> LeaseTold:
        """給 Touka 看的；別的配對的租約不說。不影響能不能跑，那個照舊看 ``report``。"""
        look = self._look()
        self._flush(wait=False)
        with self._state_lock:
            memory, end = self._memory, self._last_end
            if memory.state == _PENDING and memory.previous is not None:
                # 新的還沒寫好：照原來那一個說。說成沒有的話，Touka 會多記一次結束（ADR-0397）
                memory = memory.previous
                look = self._look_at(memory)
        last = end[:2] if end is not None and end[2] == pairing else None
        if memory.state == _UNKNOWN:
            return LeaseTold("unreadable", last_end=last)
        if memory.lease is None or memory.lease.pairing != pairing:
            return LeaseTold("none", last_end=last)
        if memory.state == _ENDED and memory.unwritten:
            return LeaseTold("unsaved", last_end=last)
        if look is None or memory.state != _OPEN or memory.lease.id != look.lease.id:
            return LeaseTold("none", last_end=last)
        state = "paused" if look.paused else "active"
        return LeaseTold(state, look.lease.id, look.remaining, look.paused, last)

    def tick(self) -> None:
        """Tk 執行緒定時呼叫：重讀讀不到的檔、檢查有效、記看過的時間、重試沒寫進去的結束紀錄。"""
        # 別人正寫到一半就下一輪再來：主視窗停住的話，人按不到停止（PR 4c-2）
        if self._write_lock.acquire(blocking=False):
            try:
                self._reread_unknown()
            finally:
                self._write_lock.release()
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
                self._remember(
                    replace(
                        memory,
                        version=memory.version + 1,
                        lease=replace(record, seen=wall),
                        unwritten=True,
                    )
                )
        self._flush(wait=False)

    def _reread_unknown(self) -> None:
        """拿著寫檔鎖呼叫：讀不到的檔再讀一次。"""
        with self._state_lock:
            unknown = self._memory.state == _UNKNOWN
        if unknown and self._revoked_while_unknown is not None:
            with contextlib.suppress(OSError):
                remove_official(self._file)
        if unknown:
            self._load_locked()

    def take_events(self) -> list[LeaseEvent]:
        """拿走要通知的事。"""
        with self._state_lock:
            events = list(self._events)
            self._events.clear()
        return events

    def unreadable(self) -> bool:
        """租約檔讀不到，或看不懂又刪不掉：給主視窗挑說法。"""
        with self._state_lock:
            return self._memory.state == _UNKNOWN

    def write_problem(self) -> str | None:
        """結束紀錄寫不進去、或租約檔讀不到時，給人手動刪的檔案路徑：真的還在的那一個。"""
        with self._state_lock:
            memory = self._memory
            failing = memory.state == _UNKNOWN or (
                memory.state == _ENDED
                and memory.unwritten
                # 有人正在寫：可能就卡在那裡，這時結束小幫手也要先提醒
                and (self._write_failed or self._write_lock.locked())
            )
        if not failing:
            return None
        files = (self._file, temporary_path(self._file), previous_path(self._file))
        return str(next((file for file in files if file.exists()), self._file))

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

    def _look_at(self, memory: _Memory) -> _Look | None:
        """只看，不結束也不通知。拿著狀態鎖呼叫。"""
        record = memory.lease
        if memory.state != _OPEN or record is None:
            return None
        reason, paused, remaining = self._check(memory, record)
        return None if reason is not None else _Look(record, remaining, paused)

    def _check(
        self, memory: _Memory, record: LeaseRecord
    ) -> tuple[str | None, tuple[str, ...], int]:
        """（結束的原因、暫停的原因、剩下秒數）。暫停的原因分開給，不讓一個蓋掉另一個。"""
        wall, mono = self._wall(), self._mono()
        latest = max(record.start, record.seen, self._latest_wall)
        if wall < latest - CLOCK_TOLERANCE_SECONDS:
            return REASON_CLOCK, (), 0
        self._latest_wall = max(self._latest_wall, wall)
        remaining = min(record.end - wall, memory.mono_end - mono)
        if remaining <= 0:
            return REASON_EXPIRED, (), 0
        if self._context.pairing_fingerprint() != record.pairing:
            return REASON_PAIRING, (), 0
        unknown = None
        try:
            if self._context.account() != record.account:
                return REASON_ACCOUNT, (), 0
        except AccountUnknown as exc:
            unknown = exc.code
        paused = tuple(why for why in (self._context.helper_problem(), unknown) if why is not None)
        return None, paused, max(1, int(remaining))

    def _end_locked(self, reason: str) -> bool:
        memory = self._memory
        record = memory.lease
        if memory.state not in (_OPEN, _PENDING) or record is None:
            return False
        self._ends += 1
        self._remember(
            _Memory(
                memory.version + 1,
                _ENDED,
                record,
                reason=reason,
                ended_at=int(self._wall()),
                unwritten=True,
            )
        )
        self._events.append(LeaseEvent(reason, record.id))
        self._last_end = (record.id, reason, record.pairing)
        return True

    def _flush(self, *, wait: bool = True) -> bool:
        """把記憶體裡最新的那一份寫進去。回傳最新的狀態是否已經在檔案裡。

        ``wait`` 是 False 時，別人正在寫就算了：固定會再來的（主視窗每一輪、每次輪詢）用這個。
        """
        if not self._write_lock.acquire(blocking=wait):
            return False
        try:
            return self._write_latest()
        finally:
            self._write_lock.release()

    def _write_latest(self) -> bool:
        """拿著寫檔鎖呼叫。"""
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
                    self._remember(_written(memory))
                    self._write_failed = False
                    return True

    def _write_failed_for(self, memory: _Memory) -> bool:
        """拿著寫檔鎖呼叫。開始寫不進去就退回；結束寫不進去就改成刪掉正式檔。"""
        reverted: _Memory | None = None
        with self._state_lock:
            current = self._memory
            if memory.state == _PENDING and current.version == memory.version:
                reverted = memory.previous or _Memory(0, _NONE)
                # 舊的那一筆可能沒放回正式檔，下一輪再寫一次
                again = reverted.unwritten or reverted.state == _OPEN
                self._remember(replace(reverted, version=memory.version + 1, unwritten=again))
            ending = current.state == _ENDED and current.version == memory.version
        if reverted is not None:
            if reverted.state == _OPEN:
                # 殘留的是沒開成的那一筆；留著也沒關係，下一輪會寫回舊的
                with contextlib.suppress(OSError):
                    discard_leftovers(self._file)
            else:
                # 沒開成的那一筆不能留在檔案裡，重開會自己開起來
                self._remove_locked(REASON_STOPPED)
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
                self._remember(_written(memory))
                self._write_failed = False
                return True
        return False


def _is_late(ticket: StartTicket, now: float) -> bool:
    """等太久了嗎。順便開的分兩段算：看視窗，和同意之後做事。"""
    if ticket.agreed is None:
        return now - ticket.at > START_TICKET_SECONDS
    read, worked = ticket.agreed - ticket.at, now - ticket.agreed
    return read > OFFER_READ_SECONDS or worked > OFFER_WORK_SECONDS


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
            "account": record.account,
            "seen": record.seen,
            "security": SECURITY_LEVEL,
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
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != _OPEN_FIELDS or not _is_int(data["v"]):
        return None
    # 安全版號「不同」就不認，不是「比較大」：在舊版開、更新、再換回舊版時也要結束（ADR-0358）
    if not _is_int(data["security"]) or data["security"] != SECURITY_LEVEL:
        return None
    numbers = (data["start"], data["end"], data["seen"])
    if data["v"] != _FORMAT or not all(_is_int(n) for n in numbers):
        return None
    if not _is_text(data["pairing"]) or not _is_id(data["id"]) or not _is_mark(data["account"]):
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
        account=data["account"],
        seen=data["seen"],
    )


def _says_ended(text: str) -> bool:
    """結束紀錄，不管是哪一版寫的：沒有東西會復活，不用刪。"""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("ended") is True


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_TEXT


def _is_id(value: object) -> bool:
    return isinstance(value, str) and NONCE.fullmatch(value) is not None


def _is_mark(value: object) -> bool:
    return isinstance(value, str) and ACCOUNT_MARK.fullmatch(value) is not None
