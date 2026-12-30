"""記下設定什麼時候變了（ADR-0397 第 1 步：使用者的電腦）.

所有來源都走 ``look``：輪到它才讀現在的樣子，和上次看到的比，不同才記。所以同一次改動只有一筆。

- 不能拖累原本的事：不丟例外、只寫一行日誌（不寫名稱）；小幫手的回報不等它，在 Touka 按的做之前、
  做完各最多等 1 秒。沒寫成就當沒看過，下次補，時間變成一段。
- 不知道就不比：小幫手離線、名單太舊、上網與租約說不出來，都不當成變了。
- 能不能做什麼的判斷不讀這裡。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from functools import lru_cache
from itertools import chain
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from src.models.environment import (
    NONE,
    ChangedBy,
    ChangeKind,
    EnvironmentChange,
    Told,
    is_value,
    shown_name,
)
from src.services.auth_service import AuthService
from src.services.local_bridge import get_local_bridge
from src.services.local_bridge_pairing import get_local_pairing_store
from src.services.local_folder_access import may_go_online
from src.services.local_folder_souls import folder_key, get_local_folder_souls
from src.services.project_workspaces import projects_using
from src.utils import environment_changes_db
from src.utils.async_db import guarded_db
from src.utils.environment_changes_db import Seen
from src.utils.task_utils import spawn_logged
from src.utils.time_utils import get_current_epoch_ms, get_monotonic_ms

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Collection, Mapping

    from src.models.local_bridge import LocalFolderList, LocalPairingRecord
    from src.services.local_bridge import HelperNow

logger = logging.getLogger(__name__)

WAIT_SECONDS: Final = 1.0  # 在 Touka 按了之後最多等這麼久
MARK_MS: Final = 60_000  # 按了之後這麼久以內的變動算是他改的
EXACT_MS: Final = 90_000  # 兩次比對相隔這麼久以內，發現的時間就算是準的
SAVE_EVERY_MS: Final = 600_000  # 沒有變也隔這麼久存一次比對的時間
MAX_UNLISTED: Final = 1_000  # 沒列出來的照舊記著，最多到這麼多項；再多的當成沒看過

_K = ChangeKind
_FOLDER_KINDS: Final = frozenset({_K.NETWORK, _K.FOLDER, _K.FOLDER_USABLE})
# 新開放的不是「上網被打開」或「又可以用了」：這兩種沒看過的只記著
_WATCHED: Final = _FOLDER_KINDS - {_K.FOLDER}
_MAY: Final = (NONE, "read", "write", "run")  # 愈後面能做的愈多
_LEASE: Final = {"active": "on", "paused": "paused", "none": NONE}  # 其他的是不知道
# 租約為什麼結束；其他原因都是沒有人按（到期、時間往回調、帳號或配對變了）
_ENDED_BY: Final = {"stopped": ChangedBy.HELPER, "touka": ChangedBy.USER}


class Now(NamedTuple):
    """一項現在的樣子."""

    value: str | None  # None：現在不知道，不比、照舊
    name: str = ""  # 資料夾的名稱；其他種類是認這一次用的編號，不存進變動
    by: ChangedBy | None = None  # 這一項自己知道是誰
    at_ms: int | None = None  # 這一項自己知道什麼時候
    gone_ms: int | None = None  # 換了編號、值一樣：中間沒有過，從這時開始


class _Mark(NamedTuple):
    by: ChangedBy
    told: Told | None
    until_ms: float


Items = dict[str, tuple[str, str]]  # 上次看到的：項目 → (值, 名稱)
Look = dict[str, Now]  # 項目（資料夾的指紋、「指紋 靈魂」，或空的）→ 現在
Looks = dict[ChangeKind, Look]
Place = tuple[ChangeKind, str]  # 哪一種、哪個人的
Found = tuple[str, str, str, Now]  # 項目、以前、變成、現在


def _split(item: str) -> tuple[str, str]:
    subject, _, soul = item.partition(" ")
    return subject, soul


def _items(seen: Mapping[Place, Seen], kind: ChangeKind, person: str) -> Items:
    return seen[kind, person].items if (kind, person) in seen else {}


def _folders(listed: LocalFolderList) -> Looks:
    if listed.state != "ok" or listed.folders is None:
        return {}
    folder, usable, network = Look(), Look(), Look()
    for one in listed.folders:
        key, name = folder_key(one.path), shown_name(one.name)
        folder[key] = Now("run" if one.executable else "write" if one.writable else "read", name)
        usable[key] = Now("yes" if one.usable and not listed.exposed else "no", name)
        if one.executable:  # 其他的沒有這一項：小幫手不回報它們能不能上網
            online = may_go_online(one)
            network[key] = Now(None if online is None else "on" if online else "off", name)
    return {_K.NETWORK: network, _K.FOLDER: folder, _K.FOLDER_USABLE: usable}


def _from_files(seen: Mapping[Place, Seen]) -> tuple[LocalPairingRecord | None, Looks]:
    """配對，和給了哪些靈魂、哪些靈魂別人也有."""
    pairing = get_local_pairing_store().current()
    owned = {one.id: one.owned_agents for one in AuthService().get_all_users()}
    if pairing is None or pairing.human_id not in owned:  # 帳號刪掉了就不再記他的
        return None, {}
    person = pairing.human_id
    picked = get_local_folder_souls().picked(person)
    if picked is None:
        return pairing, {}
    given = {f"{e.key} {s}": Now("yes", shown_name(e.name)) for e in picked for s in e.souls}
    mine = {_split(item)[1] for item in given | _items(seen, _K.GIVEN, person)}
    mine.update(owned.pop(person))
    shared = {f" {soul}": Now("yes") for soul in mine.intersection(chain(*owned.values()))}
    return pairing, {_K.GIVEN: given, _K.SHARED: shared}


def _helper(now: HelperNow, last_lease: str) -> Looks:
    looks = Looks()
    state = _LEASE.get(now.lease.state) if now.lease else None
    if now.lease and state:
        looks[_K.LEASE] = {"": Now(state, now.lease.id or "")}
        end = now.lease.last_end
        if state == NONE and end and end.id == last_lease:  # 不是的話，是更早那個租約的原因
            at_ms = now.lease_ends_ms if end.reason == "expired" else None
            by = _ENDED_BY.get(end.reason, ChangedBy.AUTO)
            looks[_K.LEASE] = {"": Now(state, by=by, at_ms=at_ms)}
    if now.online is not None:
        state, since = "on" if now.online else "off", str(now.since_ms)
        looks[_K.HELPER] = {"": Now(state, since, None, now.since_ms, now.gone_ms)}
    if now.version is not None and is_value(_K.HELPER_VERSION, now.version):
        looks[_K.HELPER_VERSION] = {"": Now(now.version)}
    return looks


def _compare(
    kind: ChangeKind, was: Seen | None, look: Look, *, partial: bool
) -> tuple[Items, list[Found]]:
    """記著的樣子，和變了的（第一次看到的不算）。``partial``：有沒列出來的，少掉、多出來的都不算."""
    old, items, found = was.items if was else Items(), Items(), list[Found]()
    for item in old | look:
        before, name = old.get(item, (NONE, ""))
        now = look.get(item, Now(None if partial else NONE, name))
        if now.value is None:
            items |= {item: old[item]} if item in old and len(items) < MAX_UNLISTED else {}
            continue
        if now.value != NONE:
            items[item] = (now.value, now.name)
        new = was is None or (before == NONE and (partial or kind in _WATCHED or was.partial))
        if new or not is_value(kind, now.value):  # 只記著
            continue
        if now.value != before:
            found.append((item, before, now.value, now))
        elif now.gone_ms is not None and now.name != name:
            found.append((item, before, "off", now._replace(at_ms=now.gone_ms)))
            found.append((item, "off", before, now))
    return items, found


def _who(kind: ChangeKind, before: str, value: str, mark: _Mark | None) -> ChangedBy:
    wider = kind is _K.FOLDER and _MAY.index(value) > _MAY.index(before)
    if wider or (kind in (_K.NETWORK, _K.LEASE) and value == "on" and before != "paused"):
        return ChangedBy.HELPER  # 只有在小幫手視窗按才會放寬、才會有租約
    if mark is not None and kind is not _K.FOLDER_USABLE:
        return mark.by
    if kind in (_K.HELPER, _K.HELPER_VERSION):
        return ChangedBy.AUTO
    return ChangedBy.TOUKA if kind is _K.SHARED else ChangedBy.UNKNOWN


class EnvironmentRecord:
    """讀、比、寫都在同一把鎖裡；上次看到的樣子放記憶體，沒有變就不碰資料庫."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._seen: dict[Place, Seen] = {}
        self._loaded = self._problem_noted = False
        self._waiting: asyncio.Task[Any] | None = None
        self._marks: dict[tuple[str, str], _Mark] = {}

    def look_soon(self) -> asyncio.Task[Any]:
        """在背景比一次。已經有一個在排就不再加：它輪到時才讀，看得到現在這個變動."""
        if self._waiting is None or self._waiting.done():
            self._waiting = spawn_logged(self._look(), name="environment-record")
        return self._waiting

    async def look(self) -> None:
        """比一次，最多等 1 秒；沒比完就讓它在背景做完."""
        await asyncio.wait({self.look_soon()}, timeout=WAIT_SECONDS)

    def mark(self, person: str, what: str, by: ChangedBy, told: Told | None = None) -> None:
        """登記有人正要改這個資料夾（或這一種）；要在動手之前叫，回報比結果先到才寫得對."""
        self._marks[person, what] = _Mark(by, told, get_monotonic_ms() + MARK_MS)

    async def mark_folder(self, person: str, key: str) -> None:
        """要請小幫手縮小之前：連給了誰一起記著。做完名單就清了，回報晚到時才查就查不到."""
        audience = spawn_logged(self._told(person, {key}, {}), name="environment-audience")
        done, _ = await asyncio.wait({audience}, timeout=WAIT_SECONDS)
        told = audience.result() if done and not audience.exception() else None
        self.mark(person, key, ChangedBy.USER, told)

    def unmark(self, person: str, what: str) -> None:
        """確定沒有做."""
        self._marks.pop((person, what), None)

    def read_again(self) -> None:
        """資料庫可能換過了（還原）。只設旗標：那一步在別的執行緒."""
        self._loaded = False

    @asynccontextmanager
    async def set_aside(self) -> AsyncIterator[None]:
        """刪掉一個靈魂、一個帳號的紀錄時用：比到一半的先寫完，刪完重讀；登記的帶著名字也不留."""
        async with self._lock:
            self._loaded = False
            self._marks.clear()
            yield

    async def forget_person(self, person: str) -> None:
        """帳號刪掉了."""
        async with self.set_aside(), guarded_db() as db:
            await environment_changes_db.forget_person(db, person)
            await db.commit()

    async def _look(self) -> None:
        async with self._lock:
            self._waiting = None  # 從這裡開始才變的，要再排一次
            try:
                await self._compare_with_now()
                self._problem_noted = False
            except Exception as exc:
                self._loaded = False  # 沒寫成就當沒看過，下次重讀
                if not self._problem_noted:  # 只寫是哪一種錯：訊息裡可能有名稱
                    logger.warning("Setting changes are not recorded (%s)", type(exc).__name__)
                self._problem_noted = True

    async def _compare_with_now(self) -> None:
        if not self._loaded:
            self._loaded = True  # 先設：讀的時候又說要重讀，下一次就再讀
            people = {one.id for one in await asyncio.to_thread(AuthService().get_all_users)}
            async with guarded_db() as db:
                self._seen = await environment_changes_db.start(db, people)
                await db.commit()
        looks, partial = await self._computer()
        now_ms, now = get_current_epoch_ms(), get_monotonic_ms()
        self._marks = {key: mark for key, mark in self._marks.items() if mark.until_ms > now}
        fresh, rows, read = dict[Place, Seen](), list[EnvironmentChange](), dict[str, Any]()
        for place, look in looks.items():
            was, unlisted = self._seen.get(place), partial and place[0] in _FOLDER_KINDS
            items, found = _compare(place[0], was, look, partial=unlisted)
            old = was or Seen({}, now_ms)
            at_ms = old.at_ms if None in {now.value for now in look.values()} else now_ms
            saved = old.items == items and now_ms - old.saved_ms < SAVE_EVERY_MS
            fresh[place] = Seen(items, at_ms, old.saved_ms if saved else 0, unlisted)  # 0：要存
            rows += [await self._row(place, one, old.at_ms, now_ms, read) for one in found]
        if due := {k: s._replace(saved_ms=now_ms) for k, s in fresh.items() if not s.saved_ms}:
            async with guarded_db() as db:
                await db.execute("BEGIN IMMEDIATE")
                await environment_changes_db.save(db, due, rows)
                await db.commit()
        self._seen |= fresh | due

    async def _computer(self) -> tuple[dict[Place, Look], bool]:
        """現在配對的人的全部，和有沒有沒列出來的資料夾；以前配對、現在不是的，只看配對."""
        pairing, mine = await asyncio.to_thread(_from_files, self._seen)
        bridge, latest = get_local_bridge(), get_local_pairing_store().generation()
        if not latest or (pairing and {pairing.generation, bridge.generation} - {None, latest}):
            return {}, False  # 配對檔不在或讀不到，或正在換配對：手上這份、通道有一個不是最新的
        looks = {(kind, who): Look() for kind, who in self._seen if kind is _K.PAIRING}
        if pairing is None or pairing.human_id is None:
            return looks, False
        person, listed = pairing.human_id, bridge.folder_list()
        last_lease = _items(self._seen, _K.LEASE, person).get("", ("", ""))[1]
        mine |= _folders(listed) | _helper(bridge.helper_now(), last_lease)
        mine[_K.PAIRING] = {"": Now("on")}
        return looks | {(kind, person): look for kind, look in mine.items()}, listed.omitted > 0

    async def _row(
        self, place: Place, one: Found, last_ms: int, now_ms: int, read: dict[str, Any]
    ) -> EnvironmentChange:
        (kind, person), (item, before, value, now) = place, one
        subject, soul = _split(item)
        mark = self._marks.get((person, subject)) or self._marks.get((person, kind))
        by = now.by or _who(kind, before, value, mark)
        exact = now.at_ms or (mark and mark.by is by) or 0 <= now_ms - last_ms <= EXACT_MS
        since_ms = min(now.at_ms or now_ms, now_ms)  # 時鐘往回調過時不寫未來的時間
        told = None
        if not soul:
            folders = _items(self._seen, _K.FOLDER, person).items()
            runs = {key for key, (may, _) in folders if may == "run"}  # 租約只和這些有關
            keys = {subject} if subject else runs if kind is _K.LEASE else None
            told = (mark and mark.told) or await self._told(person, keys, read)
        return EnvironmentChange(
            kind=kind,
            subject=subject,
            name=now.name if subject else "",
            person=person,
            soul=soul,
            told=told,
            before=before,
            value=value,
            by=by,
            since_ms=since_ms,
            after_ms=None if exact else min(last_ms, since_ms),
        )

    async def _told(self, person: str, keys: Collection[str] | None, read: dict[str, Any]) -> Told:
        """現在和上次看到給了誰；``None`` 是有任何資料夾的。讀不到就丟例外：這次不算，下次再比."""
        if person not in read:  # 同一次比只查一次：很多項一起變時不能一直佔著鎖
            picked = await asyncio.to_thread(get_local_folder_souls().picked, person)
            read[person] = picked, await projects_using(person)
        picked, projects = read[person]
        if picked is None or projects is None:
            raise LookupError
        pairs = [_split(item) for item in _items(self._seen, _K.GIVEN, person)]
        pairs += [(one.key, soul) for one in picked for soul in one.souls]
        wanted = {*projects, *(key for key, _ in pairs)} if keys is None else keys
        using = {one.id for key in wanted for one in projects.get(key, ())}
        souls = {soul for key, soul in pairs if key in wanted}
        return Told(souls=sorted(souls), projects=sorted(using))


@lru_cache(maxsize=1)
def get_environment_record() -> EnvironmentRecord:
    """整個 Touka 共用一個."""
    return EnvironmentRecord()
