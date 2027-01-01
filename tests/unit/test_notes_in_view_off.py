"""筆記沒有打開時，送給模型的每一個字都和沒有這個功能時一樣，也不讀記憶庫（ADR-0402）.

``fixtures/notes_in_view_off.json`` 是這個功能進來之前（31f05f6dd）跑出來的。別的改動真的要換這些字
時：刪掉那個檔、重跑一次就會重錄（那一次一定是紅的），差別在 PR 裡看得到。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from memory_server.factual import FactualStore
from memory_server.tools.schemas import MEMORY_TOOLS_SCHEMA_LIST
from src.main import app
from src.routers import heartbeat
from src.services import continuity_lines, continuity_service, recall_service

from tests.support import notes_in_view as ways
from tests.support.conversation_search import conversation_db as conversation_db
from tests.support.notes_in_view import DINNER, everything
from tests.support.recall import T0
from tests.support.recall import no_notes as no_notes
from tests.support.recall import recall_on as recall_on
from tests.support.recall_web import web as web
from tests.support.session_scope import A
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from tests.support.recall_web import Web

BEFORE: Final = Path(__file__).resolve().parents[1] / "fixtures" / "notes_in_view_off.json"
_STARTED: Final = re.compile(r"(Activity records start )[-\d]+ [:\d]+")  # 跑測試的那一刻
ALLERGY: Final = "他對蝦子過敏，吃了嘴唇會腫"
NOW: Final = T0 / 1000
WAYS: Final = (
    ways.page, ways.vscode, ways.api, ways.group_chat, ways.social_home, ways.social_channel,
    ways.wakes,
)


def _sent(web: Web) -> dict[str, Any]:
    last = web.sent[-1]
    tools = last.get("tools") or []
    kept = {
        "system": last.get("system"), "messages": last["messages"],
        "names": [one["name"] for one in tools],  # 別的工具的說明和筆記無關，不存
        "memory_tools": [one for one in tools if one["name"] == "memory_tools"],
    }
    return json.loads(_STARTED.sub(r"\1（開始的時間）", json.dumps(kept, ensure_ascii=False)))


@pytest.mark.parametrize("way", WAYS, ids=lambda one: one.__name__)
async def test_every_word_is_what_it_was_and_no_note_is_read(
    web: Web, no_notes: FactualStore, monkeypatch: pytest.MonkeyPatch, way: Any
) -> None:
    for content in (ALLERGY, "叫我阿哲，句子短一點"):
        no_notes.save_fact(A, content, origin="he_said")
    monkeypatch.setattr(recall_service, "recall_enabled", lambda: False)
    monkeypatch.setitem(app.state.context, "memory_tools_schema", MEMORY_TOOLS_SCHEMA_LIST)
    for module in (continuity_service, continuity_lines, heartbeat):
        monkeypatch.setattr(module, "get_current_epoch", lambda: NOW)
    await web.open("talk")
    reads = []
    monkeypatch.setattr(FactualStore, "query_facts", lambda *_a, **_k: reads.append(1) or [])
    await way(web)
    sent = _sent(web)
    assert DINNER in everything(sent)  # 真的送到了
    assert reads == []
    assert ALLERGY not in everything(sent)
    told = json.loads(BEFORE.read_text(encoding="utf-8")) if BEFORE.exists() else {}
    if way.__name__ not in told:
        told[way.__name__] = sent
        text = json.dumps(told, ensure_ascii=False, indent=1, sort_keys=True)
        BEFORE.write_text(text + "\n", encoding="utf-8", newline="\n")
        pytest.fail("the words from before were missing: recorded now, look at the diff")
    assert sent == told[way.__name__]
