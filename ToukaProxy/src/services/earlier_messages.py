"""家對話剪掉的部分，往上滑還看得到（ADR-0302 修訂）：從舊對話庫挑出主幹、組成一頁.

舊對話庫只新增。同一段對話在裡面可能有：剪了好幾次的、以前只存文字的、存了但那次沒剪成的、換家時
整棵樹存過的（含沒走的分支）、內容不同而另存的版本。``trimmed_trunk`` 挑出「剪掉的那條主幹」：
定不下來時寧可多一則，不可漏（分不出來的見它的說明）。``read_page`` 的結果只給人看，不可以
拿去送給模型；挑哪幾則（``read_trims``、``read_trunk``）自動想起與查對話的前後文也用。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from memory_server.models.conversation_search import base_message_id
from memory_server.tools import get_manager

from src.models.earlier_messages import EarlierMessage, EarlierMessagesResponse
from src.services.agent_service import agent_service
from src.services.identity_service import identity_service
from src.utils.async_db import archive_start, get_async_db
from src.utils.interjection_notes import without_notes
from src.utils.soul_prelude_db import list_trim_cuts

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from memory_server.services.legacy_store import LegacyStore

    from src.models.identity import AgentIdentity

PAGE_MAX_MESSAGES: Final = 30
PAGE_MAX_BYTES: Final = 2_000_000  # 一則圖片可以有好幾 MB：到了就停，剩下的下一頁再拿
# 只有存檔時才有意義的欄位；childrenIds 是匯入的檔案帶來的，指的是當時的樹
_ARCHIVE_ONLY = frozenset({"archived_whole", "archived_cut", "version_of", "childrenIds"})


class _Stored:
    """一段對話存過的每一則：各版算同一則，位置看第一次寫入，內容與上一則看最後一版."""

    def __init__(self, links: list[tuple[str, str | None, str]]) -> None:
        self.row: dict[str, str] = {}  # 最後一版的列編號；先後照第一次寫入
        self._first: dict[str, int] = {}
        self._above: dict[str, tuple[str, int]] = {}  # 上一則，和記下它的是第幾列
        self.replies: set[str] = set()
        for place, (row_id, above, role) in enumerate(links):
            name = base_message_id(row_id)
            self.row[name] = row_id
            self._first.setdefault(name, place)
            if above and above != name:  # 剪裁留下的第一則是空的：不蓋掉以前記下的
                self._above[name] = (above, place)
            if role == "assistant":
                self.replies.add(name)
        self._below: dict[str, list[str]] = {}
        for name in self.row:
            if (above := self.above(name)) is not None:
                self._below.setdefault(above, []).append(name)

    def above(self, name: str) -> str | None:
        """這一則記下的上一則；沒記、或它沒存過是 None."""
        above = self._above.get(name, ("", 0))[0]
        return above if above in self.row else None

    def step_back(self, name: str, settled: set[str]) -> str | None:
        """對話裡這一則的前一則；接不下去是 None.

        晚到的回覆會插進已經存過的兩則中間（ADR-0372），存過的那則不改、還指著原來的上一則。
        所以：和它同一個上一則、但比「記下這件事的那一列」更晚才存的回覆，排在這兩則中間。
        """
        above = self.above(name)
        if above is None or above in settled:
            return None
        since = self._above[name][1]
        between = (
            other
            for other in self._below[above]
            if other in self.replies and self._first[other] > since and other not in settled
        )
        return next(between, above)

    def slipped_in(self, name: str, settled: set[str]) -> bool:
        """對話裡排在它後面的反而更早存：它是後來插在中間的，不能從它開始往回走."""
        first, above = self._first[name], self.above(name)
        beside = self._below[above] if above is not None and name in self.replies else []
        return any(
            self._first[other] < first and other not in settled
            for other in self._below.get(name, [])
        ) or any(self._above[other][1] < first and other not in settled for other in beside)


def _seams(stored: _Stored, settled: set[str], cuts: dict[str, None]) -> Iterator[str]:
    """照上一則接不下去時（每一批的交界、只有文字的）從哪一則繼續：寫入先後由新到舊.

    ``cuts``（每次剪到的最後一則，由新到舊）和它們往上接得到的都確定是主幹：輪到主幹上的，照先後從還沒
    走過的剪點接。接在已經挑過、還在對話裡、或主幹中間的訊息底下的，是沒走的分支：跳過；接在剪點底下
    的可能是以前由網頁切走的，留著。回覆往回走只看它自己記的上一則：剪點後面一定是使用者那則，不可以把
    沒選的回覆算到剪點底下。後來插在中間的先跳過，從它後面那些（比它早存，等一下就輪到）往回走時會經過它。
    """
    trunk: set[str] = set()
    at: str | None
    for at in cuts:
        while at is not None and at not in trunk:
            trunk.add(at)
            at = stored.step_back(at, settled)
    for name in reversed(stored.row):
        slipped_in = stored.slipped_in(name, settled)
        path: dict[str, None] = {}
        at = name
        while at is not None and at not in settled and at not in trunk and at not in path:
            path[at] = None
            at = stored.above(at) if at in stored.replies else stored.step_back(at, set())
        beside = bool(path) and at in trunk and at not in cuts  # 從主幹中間分出去的
        if at in trunk and not beside and not slipped_in:
            for cut in cuts:
                if at in settled or (path and cut == at):
                    break
                if cut not in settled:
                    yield cut
        if at in settled or beside:
            settled.update(path)
        elif not slipped_in:
            yield name


def trimmed_trunk(
    links: list[tuple[str, str | None, str]], in_tree: Collection[str], cuts: Iterable[str]
) -> list[str]:
    """剪掉的主幹（列編號），由新到舊.

    ``links`` 是存過的 ``(列編號, 上一則, 角色)``，照寫入先後；``in_tree`` 是對話存檔裡的編號，
    照存檔的先後；``cuts`` 是每次剪到的最後一則，由新到舊。對話裡第一則以前也存過的，直接從它記下的
    上一則開始。每走一則就記下，不會繞圈。

    已知會挑錯的，都要沒走的那一條也存過（例如換過家；全部見 ADR-0302 的已知限制）：

    - 會少：又切回較早的那條，而那一批沒有 ``cuts``（ADR-0305 之前剪的、以前由網頁切的），或只存了
      文字（沒記上一則，知道剪到哪也接不回前面）。走過的可能少掉幾則、換成另一條的。
    - 只會多：重新產生後又切回原來的回覆，沒選的那則和晚到的分不出來；改寫了整段第一則，舊的那條
      看起來像更早的一批。
    """
    stored = _Stored(links)
    settled = set(in_tree)
    known = dict.fromkeys(cut for cut in cuts if cut in stored.row and cut not in settled)
    seams = _seams(stored, settled, known)
    at = next(filter(None, (stored.step_back(name, settled) for name in in_tree)), None)
    at = at or next(seams, None)
    picked = []
    while at is not None:
        settled.add(at)
        picked.append(stored.row[at])
        at = stored.step_back(at, settled) or next(seams, None)
    return picked


class Trims(NamedTuple):
    """這段對話剪過什麼：舊對話庫裡哪一列之後的才是它的，和每次剪到的最後一則（由新到舊）."""

    start: int
    cuts: list[str]


async def read_trims(session_id: str) -> Trims:
    """對話要先讀好才讀這個：剛好在剪的時候最多重複、不會漏，剛刪掉重建的也不會看到以前的."""
    async with get_async_db() as db:
        start = await archive_start(db, session_id)
        return Trims(start, await list_trim_cuts(db, session_id))


def read_trunk(
    store: LegacyStore, session_id: str, in_tree: Collection[str], trims: Trims
) -> tuple[list[str], dict[str, str]]:
    """剪掉的主幹（由新到舊），和這段對話存過的每一列是誰說的；同一個編號以前那段的不算（ADR-0385）."""
    links = store.session_links(session_id, trims.start)
    return trimmed_trunk(links, in_tree, trims.cuts), {row_id: role for row_id, _, role in links}


def _message(row: dict[str, Any]) -> EarlierMessage:
    """一列還原成對話節點的樣子；換家存的內容已經併過插話，拿掉才不會在畫面上出現兩次."""
    extra = row.pop("metadata")
    kept = {key: value for key, value in extra.items() if key not in _ARCHIVE_ONLY}
    node = {**kept, **row, "id": base_message_id(row["id"])}
    whole = extra.get("archived_whole") is True
    return EarlierMessage(node=without_notes(node), whole=whole)


def _archive_soul(session: dict[str, Any]) -> AgentIdentity | None:
    """這段對話剪下的存在哪個靈魂的舊對話庫（和剪裁、換家同一個身分）；沒有綁靈魂是 None."""
    home_of = session.get("home_for_agent") if session.get("is_home") else None
    bound = home_of or session.get("agent_id")
    passport = agent_service.identify_agent(bound) if bound else None
    if not passport or not passport.get("is_toukasoul"):
        return None
    return identity_service.get_identity(passport["agent_id"])


def _read(
    soul: AgentIdentity, session: dict[str, Any], trims: Trims, before: str | None, limit: int
) -> EarlierMessagesResponse:
    store = get_manager().get_legacy_sync_service().get_store(soul)
    in_tree = list(session["messages"].get("messages", {}))
    trunk, _ = read_trunk(store, session["id"], in_tree, trims)
    names = [base_message_id(row_id) for row_id in trunk]
    # 畫面最上面那則還在對話裡（或畫面比存檔舊、認不得）：從剪掉的最新一則開始，寧可重複不可漏
    start = names.index(before) + 1 if before in names else 0
    wanted = trunk[start : start + limit]
    rows = store.read_whole(wanted, PAGE_MAX_BYTES) if wanted else []
    return EarlierMessagesResponse(
        messages=[_message(row) for row in reversed(rows)], more=start + len(rows) < len(trunk)
    )


async def read_page(
    session: dict[str, Any], before: str | None, limit: int
) -> EarlierMessagesResponse:
    """``before`` 之前的一頁；讀不到往上拋，不當成沒有.

    ``session`` 要先讀好才呼叫：剛好在剪的時候（先存進舊對話庫、再剪對話）最多重複，不會漏。
    """
    soul = _archive_soul(session)
    if soul is None:
        return EarlierMessagesResponse(messages=[], more=False)
    trims = await read_trims(session["id"])
    return await asyncio.to_thread(_read, soul, session, trims, before, limit)
