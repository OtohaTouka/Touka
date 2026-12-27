"""自動想起的索引（ADR-0385）：一個靈魂、一個人一份，不落地.

``aiosqlite.connect("")`` 是 SQLite 的暫存庫：小的在記憶體、大的寫系統暫存、關掉就消失，所以不進
備份、重開就重建。收哪些由 ``recall_talks.read_talk`` 決定；放出去之前會再核對一次，索引舊了只會
少想起，不會放錯。連線的執行緒不是背景的：沒關掉，程式就結束不了，關機一定要 ``close``。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final

import aiosqlite

from src.services import destructive_ops
from src.services.recall_talks import HIM, read_talk, recallable_sessions, viewer_of
from src.utils import recall_select

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable

    from src.models.identity import AgentIdentity
    from src.services.recall_talks import Line, Moved, Viewer

logger = logging.getLogger(__name__)

PIECE_CHARS: Final = 800  # 太長的切成這麼多字一塊：一整塊長文細看一次要 1 秒，切開後最慢 0.1 秒
PIECE_OVERLAP: Final = 80  # 塊和塊重疊這麼多字，剛好切在中間的那句也找得到
WRITE_BATCH: Final = 200  # 一批寫這麼多塊，批和批之間別人查得到
ANY_TIME: Final = (0, 2**63 - 1)

_SCHEMA: Final = (
    "PRAGMA cache_size = -8000",  # 記憶體最多 8 MB，其餘寫系統暫存
    "CREATE TABLE piece (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, moved INTEGER NOT NULL, "
    "node_id TEXT NOT NULL, at INTEGER NOT NULL, who TEXT NOT NULL, "
    "recalled INTEGER NOT NULL, body TEXT NOT NULL)",
    "CREATE INDEX piece_of_session ON piece (session_id, moved)",
    "CREATE INDEX piece_at ON piece (at)",
    "CREATE VIRTUAL TABLE words USING fts5(body, content='', contentless_delete=1, "
    "tokenize=\"unicode61 remove_diacritics 0 tokenchars '/_'\")",
    "CREATE VIRTUAL TABLE vocab USING fts5vocab(words, 'row')",
)
_KEPT = (
    "SELECT id, moved, node_id, at, who, recalled, body FROM piece "
    "WHERE session_id = ? AND moved <= ?"
)
_ADD = "INSERT INTO piece VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
_ADD_WORDS = "INSERT INTO words (rowid, body) VALUES (?, ?)"
_DROP = "DELETE FROM piece WHERE id IN (SELECT value FROM json_each(?))"
_DROP_WORDS = "DELETE FROM words WHERE rowid IN (SELECT value FROM json_each(?))"
_TOTAL = "SELECT COUNT(*) FROM piece"
_SEEN = "SELECT term, doc FROM vocab WHERE term IN (SELECT value FROM json_each(?))"
_POOL = (
    "SELECT p.session_id, p.node_id, p.at, p.who, p.body, p.recalled FROM words "
    "JOIN piece p ON p.id = words.rowid WHERE words MATCH ? AND p.node_id != ? "
    "AND p.at BETWEEN ? AND ? ORDER BY bm25(words) LIMIT ?"
)
# 那段時間的每段對話：（對話, 幾則, 第一則, 最後一則）；有那些字的先，再來是話多的
_TALKS_THEN = (
    "SELECT session_id, COUNT(DISTINCT node_id), MIN(at), MAX(at) FROM piece "
    "WHERE at BETWEEN ? AND ? AND node_id != ? GROUP BY session_id ORDER BY "
    "MAX(EXISTS (SELECT 1 FROM json_each(?) WHERE instr(lower(body), value))) DESC, 2 DESC, 4 DESC"
)
# 這幾段裡這幾種人說的，有那些字的、沒有的各照時間平均取最多幾句；一則有好幾塊的只取一塊
_SOME_THEN = (
    "SELECT p.session_id, p.node_id, p.at, p.who, p.body, s.has FROM ("
    "SELECT id, has, ROW_NUMBER() OVER (PARTITION BY has ORDER BY at, id) AS n, "
    "COUNT(*) OVER (PARTITION BY has) AS many FROM (SELECT id, at, "
    "MAX(EXISTS (SELECT 1 FROM json_each(?) WHERE instr(lower(body), value))) AS has "
    "FROM piece WHERE at BETWEEN ? AND ? AND node_id != ? "
    "AND session_id IN (SELECT value FROM json_each(?)) "
    "AND who IN (SELECT value FROM json_each(?)) GROUP BY session_id, node_id, who)) AS s "
    "JOIN piece AS p ON p.id = s.id WHERE (s.n - 1) % (s.many / ? + 1) = 0 ORDER BY p.at, p.id"
)
_OFTEN = (
    "SELECT p.session_id, COUNT(DISTINCT p.node_id), MIN(NULLIF(p.at, 0)), MAX(NULLIF(p.at, 0)) "
    "FROM words JOIN piece p ON p.id = words.rowid WHERE words MATCH ? AND p.node_id != ? "
    "GROUP BY p.session_id"
)


async def _open() -> aiosqlite.Connection:
    """開一個空的索引；做不到往外丟，不留連線."""
    db = await aiosqlite.connect("")
    try:
        for statement in _SCHEMA:
            await db.execute(statement)
    except BaseException:
        await db.close()
        raise
    return db


async def usable() -> bool:
    """這台現在建得了索引嗎：當場試一次空的，不記著，所以不會停在舊的答案；原因記在 log."""
    try:
        await (await _open()).close()
    except Exception:
        logger.warning("Recall cannot build its index on this computer", exc_info=True)
        return False
    return True


def _pieces(lines: Iterable[Line]) -> dict[tuple[Any, ...], None]:
    """要有的每一塊，照先後；一模一樣的只算一塊."""
    return {
        (int(line.moved), line.node_id, line.at, line.who, int(line.recalled),
         line.text[start : start + PIECE_CHARS + PIECE_OVERLAP]): None
        for line in lines
        for start in range(0, len(line.text), PIECE_CHARS)
    }


def _tokenized(batch: list[tuple[int, tuple[Any, ...]]]) -> list[tuple[int, str]]:
    # piece＝(moved, node_id, at, who, recalled, body)
    return [(key, recall_select.tokens(piece[-1], piece[3] == HIM)) for key, piece in batch]


class RecallIndex:
    """一個靈魂、一個人的索引."""

    def __init__(self, soul: AgentIdentity, person: str, since: int) -> None:
        """``since``：開始建時的代數；之後刪除、重置過就整份作廢."""
        self.soul, self.person, self._since = soul, person, since
        self.ready = False  # 每一段都看過一遍了
        self._db: aiosqlite.Connection | None = None
        self._closed = False  # 還沒連上就被關掉的，連上後要自己關
        self._writing = asyncio.Lock()
        self._last = 0  # 最後用掉的編號
        self._moved: dict[str, Moved] = {}  # 每段對話剪掉的部分算到哪；沒變就不重讀
        self._unread: set[str] = set()  # 讀不到的對話
        self._rereading = 0  # 還有幾次重讀沒做完，排隊的也算

    @property
    def stale(self) -> bool:
        """開始建之後，這個靈魂被刪除、重置或清除過."""
        return destructive_ops.disturbed(self.soul, self._since)

    @property
    def complete(self) -> bool:
        """每一段都讀到了，也沒有改過還沒讀完的：這時才能說「以前沒說過」「提過幾次」."""
        return self.ready and not self._unread and not self._rereading

    def moved_of(self, session_id: str) -> Moved | None:
        """這段對話剪掉的部分上次算到哪."""
        return self._moved.get(session_id)

    async def build(self) -> None:
        """讀他和這個靈魂的每一段對話，最近的先；列不出對話、暫存庫出錯都往外丟."""
        db = await _open()
        if self._closed:
            await db.close()
            return
        self._db = db
        viewer = await viewer_of(self.soul, self.person)
        for session_id in await recallable_sessions(viewer):
            await self.refresh(session_id, viewer)
        self.ready = True

    async def close(self) -> None:
        """等寫到一半的寫完再關，什麼都不留."""
        self._closed = True
        async with self._writing:
            db, self._db = self._db, None
        if db is not None:
            await db.close()

    async def refresh(self, session_id: str, viewer: Viewer | None = None) -> None:
        """重讀一段對話，只寫有變的；不能放給他的整段拿掉.

        讀不到的先留著舊的、記 log；暫存庫出錯（滿了）往外丟，那一份就不能再用。
        """
        self._rereading += 1  # 往外丟的那一份不會再用，不用減回來
        async with self._writing:
            await self._reread(session_id, viewer)
        self._rereading -= 1

    async def _reread(self, session_id: str, viewer: Viewer | None) -> None:
        if self._db is None or self.stale:
            return
        known = self._moved.get(session_id)
        try:
            viewer = viewer or await viewer_of(self.soul, self.person)
            talk = await read_talk(viewer, session_id, known=known)
        except Exception:
            self._unread.add(session_id)
            logger.exception("Recall could not read conversation %s", session_id)
            return
        self._unread.discard(session_id)
        same = talk is not None and talk.moved is known
        wanted = await asyncio.to_thread(_pieces, talk.lines if talk else ())
        # 剪掉的那部分沒變就沒有重讀（``lines`` 裡沒有它），只比還在對話裡的
        rows = await self._db.execute_fetchall(_KEPT, (session_id, 0 if same else 1))
        kept = {tuple(row[1:]): row[0] for row in rows}
        gone = json.dumps([key for piece, key in kept.items() if piece not in wanted])
        await self._db.execute(_DROP_WORDS, (gone,))
        await self._db.execute(_DROP, (gone,))
        await self._add(session_id, [piece for piece in wanted if piece not in kept])
        self._moved.pop(session_id, None)
        if talk is not None:
            self._moved[session_id] = talk.moved

    async def _add(self, session_id: str, fresh: list[tuple[Any, ...]]) -> None:
        numbered = list(enumerate(fresh, self._last + 1))
        self._last += len(numbered)
        for start in range(0, len(numbered), WRITE_BATCH):
            batch = numbered[start : start + WRITE_BATCH]
            words = await asyncio.to_thread(_tokenized, batch)
            await self._db.executemany(_ADD, [(key, session_id, *piece) for key, piece in batch])
            await self._db.executemany(_ADD_WORDS, words)
        await self._db.commit()

    async def look(
        self, ask: recall_select.Ask, shown: Callable[[str], bool], now: str = "",
        first: Collection[str] = (), during: tuple[int, int] = ANY_TIME,
    ) -> tuple[recall_select.Found, bool]:
        """查每個詞出現在幾塊、取候選，挑選在工作執行緒裡做；還在建就用已經建好的部分.

        ``now`` 是他正在說的這一則：送來之前就存了，不算「以前」。``during``：只找這段時間，有對到時
        再加別天說過的限制（過敏、答應過）。另外回「一則都沒對到」：對到、只是和他這句或這次的內容
        一樣而不放的不算，不然靈魂會跟他說「你沒說過」；開始找時還沒讀完的也不算，途中讀完的看不到。
        """
        if self._db is None:
            return recall_select.Found(), False
        complete = self.complete
        asked = json.dumps([*{word for _, word in ask.words}])
        seen = dict(await self._db.execute_fetchall(_SEEN, (asked,)))
        total = next(iter(await self._db.execute_fetchall(_TOTAL)))[0]
        weights = recall_select.weigh(ask, seen, total)
        if weights is None:
            return recall_select.Found(), complete
        queries = recall_select.match_queries(weights)
        pool = await self._pool(queries, now, during)
        found = await asyncio.to_thread(recall_select.choose, ask, weights, pool, shown)
        most = recall_select.PASSAGES if ask.asking else recall_select.LINES
        if first:  # 這幾段（同一個專案）的先占一半的位子，其他照原本的名次
            near = [one for one in pool if one.key[0] in first]
            here = await asyncio.to_thread(recall_select.choose, ask, weights, near, shown)
            hits: dict[tuple[str, str], recall_select.Hit] = {}
            for hit in (*here.hits[: most // 2], *found.hits):
                hits.setdefault(hit.piece.key, hit)
            found = replace(found, hits=tuple(hits.values())[:most])
        if found.hits and during != ANY_TIME:  # 別天的限制：最好的在最前面，其他的有空位才放
            limits = await self._pool(queries[1:], now, (0, during[0] - 1))
            limits += await self._pool(queries[1:], now, (during[1] + 1, ANY_TIME[1]))
            told = {hit.piece.text for hit in found.hits if hit.piece.by_him}  # 同一句不放第二次
            kept = await asyncio.to_thread(
                recall_select.choose, ask, weights, limits,
                lambda text: text in told or shown(text), limits=True,
            )
            day = sorted(found.hits, key=lambda hit: not hit.rule)  # 滿了先讓出不像限制的
            found = replace(found, hits=(*kept.hits[:1], *day, *kept.hits[1:])[:most])
        if found.hits or not (ask.asking and complete):
            return found, False
        anyway = replace(ask, query=""), weights, pool, lambda _text: False
        return found, not (await asyncio.to_thread(recall_select.choose, *anyway)).hits

    async def _pool(
        self, queries: Iterable[tuple[str, int]], now: str, during: tuple[int, int]
    ) -> list[recall_select.Piece]:
        return [
            recall_select.Piece(
                (row[0], row[1]), row[2], row[3] == HIM, row[4], bool(row[5]), row[3])
            for query, most in queries
            for row in await self._db.execute_fetchall(_POOL, (query, now, *during, most))
        ]

    async def talks_then(
        self, during: tuple[int, int], words: Collection[str], now: str = ""
    ) -> list[tuple[str, int, int, int]]:
        """那段時間的每段對話：（對話, 幾則, 第一則, 最後一則）；有 ``words`` 的先，再來是話多的."""
        if self._db is None:
            return []
        rows = await self._db.execute_fetchall(_TALKS_THEN, (*during, now, json.dumps([*words])))
        return [tuple(row) for row in rows]

    async def some_then(
        self, during: tuple[int, int], words: Collection[str], now: str,
        sessions: Collection[str], who: Collection[str], most: int,
    ) -> list[tuple[Any, ...]]:
        """這幾段裡這幾種人說的幾句，照先後：（對話, 哪一則, 時間, 誰說的, 內容, 有沒有那些字）."""
        if self._db is None:
            return []
        listed = json.dumps([*words]), *during, now, json.dumps([*sessions]), json.dumps([*who])
        rows = await self._db.execute_fetchall(_SOME_THEN, (*listed, most))
        return [tuple(row) for row in rows]

    async def often(
        self, word: str, now: str = ""
    ) -> list[tuple[str, int, int | None, int | None]]:
        """提到這個詞的每段對話：（對話, 幾則, 最早, 最近）；時間不明的不算進最早最近.

        沒有全部讀完的時候數字不對，回空的。
        """
        if self._db is None or not self.complete:
            return []
        rows = await self._db.execute_fetchall(_OFTEN, (f'"{word}"', now))
        return [tuple(row) for row in rows]
