"""一段家對話的一生：聊、改寫、重新產生、插在中間、剪、換家、換回來（ADR-0302 修訂）.

樹照畫面與後端接節點的方式長；剪裁與換家跑真的程式，存進 ``directory`` 裡真的舊對話庫。``cut`` 是
測試自己另外記的「剪掉過的主幹」（由舊到新），不從樹或資料庫推回來：拿它當正確答案。
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, create_autospec, patch

from memory_server.services import legacy_store
from memory_server.services.legacy_sync import LegacySyncService
from memory_server.services.manager import MemoryManager
from src.models.session_persistence import SavedResult, UnknownResult
from src.models.sliding_window import SlidingWindowConfig
from src.services import earlier_messages, home_handover
from src.services import sliding_window_service as sliding
from src.services.sliding_window_service import SlidingWindowService
from src.utils.async_db import SessionSnapshot
from src.utils.history_manager import TreeMessageManager

from tests.support.session_scope import A

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

HOME = "home"
INTERJECTED = {
    "interjections": [{"id": "i", "text": "wait for me", "status": "delivered", "step": 1}]
}


def real_legacy_service(directory: Path, monkeypatch: pytest.MonkeyPatch) -> LegacySyncService:
    """剪裁、換家與讀較早的訊息都用真的歸檔服務；舊對話庫在 ``directory``，不碰沙盒共用的那份."""
    memory = create_autospec(MemoryManager, instance=True)
    memory.get_legacy_dir.return_value = directory
    service = LegacySyncService(memory)
    manager = MagicMock()
    manager.get_legacy_sync_service.return_value = service
    for module in (sliding, home_handover, earlier_messages):
        monkeypatch.setattr(module, "get_manager", lambda: manager)
    return service


def _text_only(session_id: str, title: str, messages: list[dict], identity: Any) -> list[dict]:
    """PR 393 之前剪裁存的樣子：只有文字，不記上一則."""
    kept = [{key: m.get(key) for key in ("id", "role", "content", "timestamp")} for m in messages]
    return [{"id": session_id, "title": title, "agent_id": identity.agent_id, "messages": kept}]


class _Saved:
    """剪裁讀與寫的那份對話存檔；``saved`` 是 False 時存回去的結果不明（存了舊對話、沒剪成）."""

    def __init__(self, talk: HomeTalk, saved: bool) -> None:
        self._talk, self._saved = talk, saved

    async def read_persistence_snapshot(self, _session_id: str, _identity: Any) -> SessionSnapshot:
        return SessionSnapshot(self._talk.session(), "before")

    def require_scope(self, *_: Any) -> None:
        """這段對話就是這個靈魂的."""

    async def conditional_save_session(self, _sid, _revision, changes, _identity, **_: Any) -> Any:
        if not self._saved:
            return UnknownResult(status="unknown", error_code=1302)
        self._talk.tree = changes.messages
        return SavedResult(status="saved", representation="full", revision="after")


class HomeTalk:
    """一段家對話；``line`` 是現在這條主線的編號，``cut`` 是剪掉過的主幹，都由舊到新."""

    def __init__(self, service: LegacySyncService) -> None:
        self.legacy = service
        self.store = service.get_store(A)
        self.tree = TreeMessageManager.create_empty_tree()
        self.line: list[str] = []
        self.cut: list[str] = []
        self.stored: set[str] = set()  # 曾經存進舊對話庫的
        # 有個地方只能猜，會多出幾則沒走的分支：剪掉的最後一則早就存過、或是晚到與重新產生的回覆；
        # 或是先存過主線，換家才存到重新產生之前的那則（看起來和晚到的一樣）
        self.guessed = False
        self._second: set[str] = set()  # 晚到與重新產生的回覆
        self._again = False

    def session(self) -> dict[str, Any]:
        return {"id": HOME, "title": "t", "messages": self.tree, "is_home": 1,
                "home_for_agent": A.agent_id, "agent_id": A.agent_id}

    # --- 聊 ---

    def _ask(self, name: str, above: str | None) -> None:
        nodes = self.tree["messages"]
        nodes[name] = {"id": name, "role": "user", "content": f"question {name} from me",
                       "parentId": above, "childrenIds": [], "timestamp": 1_778_601_600_000}
        if above is not None:
            nodes[above].setdefault("childrenIds", []).append(name)
        self.tree["currentId"] = name

    def ask(self, name: str) -> None:
        self._ask(name, self.line[-1] if self.line else None)
        self.line.append(name)

    def answer(self, name: str, **fields: Any) -> None:
        TreeMessageManager.append_node(
            self.tree, "assistant", f"answer {name} from her",
            parent_id=self.line[-1], node_id=name,
        )
        self.tree["messages"][name].update(fields)
        self.line.append(name)

    def say(self, *names: str) -> None:
        """一問一答輪流；接在對方的後面."""
        for name in names:
            last = self.tree["messages"][self.line[-1]]["role"] if self.line else "assistant"
            (self.answer if last == "user" else self.ask)(name)

    def rewrite(self, old: str, name: str) -> None:
        """改寫使用者的某一則：從它的上一則另開一條，後面的都不在主線上了."""
        self._ask(name, self.tree["messages"][old]["parentId"])
        self.line = [*self.line[: self.line.index(old)], name]

    def regenerate(self, old: str, name: str) -> None:
        """同一個問題重新產生回覆：原本那則和後面的都不在主線上了."""
        self.line = self.line[: self.line.index(old)]
        self.answer(name)
        self._second.add(name)
        self._again = True

    def slip_in(self, name: str, question: str, **fields: Any) -> None:
        """這一則的回覆晚到，後面已經有訊息：照後端的做法插在中間（ADR-0372）."""
        at, current = self.line.index(question) + 1, self.tree["currentId"]
        TreeMessageManager.append_node(
            self.tree, "assistant", f"late answer {name}", parent_id=question, node_id=name
        )
        TreeMessageManager.move_before(self.tree, name, self.line[at])
        self.tree["currentId"] = current
        self.tree["messages"][name].update(fields)
        self.line.insert(at, name)
        self._second.add(name)

    def retouch(self, name: str, content: str) -> None:
        """原地改內容，編號不變."""
        self.tree["messages"][name]["content"] = content

    # --- 剪、換家 ---

    async def trim(self, keep: int = 1, *, saved: bool = True, text_only: bool = False) -> bool:
        """剪到剩 ``keep`` 輪；``saved=False`` 是存進舊對話庫了、但那次沒剪成."""
        config = SlidingWindowConfig(enabled=True, target_floor_pct=0, min_keep_pairs=keep)
        service, before = SlidingWindowService(), list(self.line)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(service, "load_config", return_value=config))
            stack.enter_context(patch.object(sliding, "session_service", _Saved(self, saved)))
            stack.enter_context(patch.object(sliding, "get_home_window", return_value=10))
            if text_only:
                stack.enter_context(
                    patch.object(service, "_format_legacy_export", side_effect=_text_only)
                )
            known = self._rows()
            trimmed = await service._check_and_trim_inner(A, HOME)
        added = self._rows() - known
        self.stored |= added & set(before)
        if trimmed:
            kept = len(TreeMessageManager.get_linear_path(self.tree))
            self.cut += before[:-kept]
            self.line = before[-kept:]
            self.guessed |= self.cut[-1] not in added or self.cut[-1] in self._second
        return trimmed

    async def hand_over(self) -> None:
        """換家：整棵樹存進舊對話庫（含沒走的分支），對話本身不動."""
        run = SimpleNamespace(identity=A, disturbed=lambda: False)
        await home_handover._archive_old_home(run, 1, self.session())
        self.stored |= set(self.tree["messages"])
        self.guessed |= self._again

    def import_messages(self, messages: list[dict[str, Any]], session_id: str = HOME) -> None:
        """使用者自己匯入的，或別段對話存的."""
        self.legacy.archive_payload(A, [{"id": session_id, "messages": messages}], "f.json")

    # --- 看 ---

    def _rows(self) -> set[str]:
        if not self.store._db_exists():
            return set()
        with contextlib.closing(legacy_store.sqlite3.connect(self.store.db_path)) as conn:
            rows = conn.execute("SELECT id FROM messages WHERE session_id = ?", (HOME,))
            return {row_id for (row_id,) in rows}

    def trunk(self) -> list[str]:
        """畫面往上滑會看到的列編號，由新到舊."""
        return earlier_messages.trimmed_trunk(
            self.store.session_links(HOME), list(self.tree["messages"])
        )
