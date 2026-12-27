"""靈魂改自己的檔：不能把自己改壞，也不能用別的寫法繞過檢查（ADR-0361）.

``update_my_soul`` 的檔名與內容都來自模型。以前只有 ``type="config"`` 的整份覆寫查 JSON，用
``filename`` 指名、局部替換、插入、復原都不查；在不分大小寫的檔案系統上，``SOUL.MD`` 或短檔名
``SOUL~1.MD`` 指的是同一個檔，卻不被當成受保護的檔。設定檔壞掉後它就不算靈魂，工具全部不見。

檢查只在工具這一層：人類在設定頁存靈魂沒有長度下限（``test_soul_primary_model_choice.py``）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.tools import core_file_ops, vault_tools
from src.models.identity import AgentIdentity
from src.tools.builtin.system import edit_soul, update_my_soul
from src.utils import soul_io

if TYPE_CHECKING:
    from pathlib import Path

SOUL = AgentIdentity.for_role(agent_id="Alice", role="Owner")
PERSONA = "我是 Alice，喜歡慢慢把事情想清楚再回答。" * 4
CONFIG = json.dumps({"is_toukasoul": True, "enabled_tools": ["read"]})
FILES = {
    "soul.md": PERSONA,
    "soul.md.bak": PERSONA + "舊版",
    "soul.md.tmp": "寫到一半",
    "config.json": CONFIG,
    "config.json.bak": json.dumps({"is_toukasoul": True, "enabled_tools": []}),
    "notes.md": "第一行\n第二行\n",
    "notes.md.bak": "更早的筆記",
    "photo.md": "新的",
}


@pytest.fixture
def home(zone_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """靈魂 Alice 的資料夾，裡面都是好的檔."""
    base = zone_data_root / "soul" / "Alice"
    base.mkdir(parents=True)
    for name, text in FILES.items():
        (base / name).write_bytes(text.encode())
    (base / "photo.md.bak").write_bytes(b"\xff\xfe")  # 不是文字的備份，一般檔照樣能復原
    monkeypatch.setattr(
        soul_io.resource_manager,
        "get_vault_path",
        lambda kind, _identity: str(base) if kind == "soul" else None,
    )
    return base


def on_disk(home: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in home.iterdir()}


WRITE: dict[str, dict[str, Any]] = {
    "write": {"content": PERSONA},
    "str_replace": {"old_str": "慢慢把事情想清楚再回答。我是", "new_str": "x"},
    "insert": {"insert_line": 0, "new_str": "多一行"},
    "undo_edit": {},
    "delete": {},
}
OTHER_SPELLINGS = [
    "SOUL.MD",
    "Soul.md",
    "CONFIG.JSON",
    "Config.json",
    "SOUL~1.MD",
    "CONFIG~1.JSO",
    "./soul.md",
    "soul.md.",
    "soul.md ",
    "config.json::$DATA",
    "soul.md.bak:x",
    "soul.md.bak",
    "CONFIG.JSON.BAK",
    "config.json.tmp",
]


@pytest.mark.parametrize("name", OTHER_SPELLINGS)
@pytest.mark.parametrize("action", WRITE)
async def test_another_spelling_of_a_protected_file_is_refused(
    home: Path, action: str, name: str
) -> None:
    before = on_disk(home)

    reply = await edit_soul(action=action, identity=SOUL, filename=name, **WRITE[action])

    assert reply.startswith("Error"), reply
    assert "檔名" in reply or "/" in name  # 帶路徑的由 soul_io 擋
    assert on_disk(home) == before


BROKEN_CONFIG = {
    "write-text": ("write", {"content": "not json"}),
    "write-list": ("write", {"content": json.dumps([CONFIG])}),
    "replace-a-bracket": ("str_replace", {"old_str": '["read"]', "new_str": '["read"'}),
    "replace-everything": ("str_replace", {"old_str": CONFIG, "new_str": "[]"}),
    "insert-a-line": ("insert", {"insert_line": 0, "new_str": "// note"}),
    "half-a-character": ("write", {"content": '{"is_toukasoul": true, "note": "\\ud800"}'}),
}


@pytest.mark.parametrize("how", [{"type": "config"}, {"filename": "config.json"}])
@pytest.mark.parametrize("case", BROKEN_CONFIG)
async def test_the_settings_must_stay_a_json_object(
    home: Path, case: str, how: dict[str, str]
) -> None:
    action, change = BROKEN_CONFIG[case]
    before = on_disk(home)

    reply = await edit_soul(action=action, identity=SOUL, **how, **change)

    assert reply.startswith("Error"), reply
    assert "JSON" in reply
    assert on_disk(home) == before


NOT_A_SOUL: dict[str, tuple[str, dict[str, Any]]] = {
    "write-without-the-mark": ("write", {"content": '{"enabled_tools": ["read"]}'}),
    "write-nothing": ("write", {"content": "{}"}),
    "mark-off": ("write", {"content": '{"is_toukasoul": false}'}),
    "replace-the-mark": ("str_replace", {"old_str": '"is_toukasoul": true, ', "new_str": ""}),
    "insert-a-second-value": ("insert", {"insert_line": 1, "new_str": ', "is_toukasoul": null'}),
}


@pytest.mark.parametrize("case", NOT_A_SOUL)
async def test_a_soul_cannot_drop_the_mark_that_makes_it_a_soul(home: Path, case: str) -> None:
    """格式完全合法，後果卻一樣：不再算靈魂、工具全部不見，設定頁也看不出來."""
    action, change = NOT_A_SOUL[case]
    if action == "insert":  # 同一個鍵寫兩次時，後面的算數
        (home / "config.json").write_bytes(b'{"is_toukasoul": true\n}')
    before = on_disk(home)

    reply = await edit_soul(action=action, identity=SOUL, type="config", **change)

    assert reply.startswith("Error"), reply
    assert on_disk(home) == before


async def test_undo_never_drops_the_mark(home: Path) -> None:
    """備份可能是還沒轉成靈魂時的版本."""
    (home / "config.json.bak").write_bytes(b'{"enabled_tools": []}')
    before = on_disk(home)

    reply = await edit_soul(action="undo_edit", identity=SOUL, type="config")

    assert reply.startswith("Error"), reply
    assert on_disk(home) == before


@pytest.mark.parametrize("now", [b"{half", b"[]", b"\xff\xfe", None])
async def test_the_mark_is_needed_when_the_current_settings_cannot_tell(
    home: Path, now: bytes | None
) -> None:
    """現在的檔讀不懂時，不能當成「本來就沒有記號」."""
    path = home / "config.json"
    path.unlink() if now is None else path.write_bytes(now)

    dropped = await edit_soul(action="write", identity=SOUL, type="config", content="{}")
    kept = await edit_soul(
        action="write", identity=SOUL, type="config", content='{"is_toukasoul": true}'
    )

    assert (dropped[:5], kept[:7]) == ("Error", "Success")


@pytest.mark.parametrize("mark", ["is_toukasoul", "is_soul"])
async def test_the_old_mark_counts_too(home: Path, mark: str) -> None:
    (home / "config.json").write_text(json.dumps({mark: True}), encoding="utf-8")

    dropped = await edit_soul(action="write", identity=SOUL, type="config", content='{"a": 1}')
    kept = await edit_soul(
        action="write", identity=SOUL, type="config", content='{"is_toukasoul": true}'
    )

    assert (dropped[:5], kept[:7]) == ("Error", "Success")


async def test_settings_that_never_had_the_mark_can_still_be_edited(home: Path) -> None:
    """自訂模型的 ``config.json`` 走同一條路，本來就沒有記號."""
    (home / "config.json").write_bytes(b'{"name": "M1"}')

    reply = await edit_soul(action="write", identity=SOUL, type="config", content='{"name": "M2"}')

    assert reply.startswith("Success"), reply


@pytest.mark.parametrize("tools", ["read", 5, {"read": True}, ["read", 5]])
async def test_the_tool_list_must_be_a_list_of_names(home: Path, tools: Any) -> None:
    """寫成別的型別時，靈魂設定頁會整頁打不開，人就沒辦法從頁面修."""
    before = on_disk(home)
    content = json.dumps({"is_toukasoul": True, "enabled_tools": tools})

    reply = await edit_soul(action="write", identity=SOUL, type="config", content=content)

    assert "enabled_tools" in reply
    assert on_disk(home) == before


@pytest.mark.parametrize("backup", [b"{half", b"[]", b"\xff\xfe"])
async def test_undo_never_brings_back_broken_settings(home: Path, backup: bytes) -> None:
    (home / "config.json.bak").write_bytes(backup)
    before = on_disk(home)

    reply = await edit_soul(action="undo_edit", identity=SOUL, type="config")

    assert reply.startswith("Error"), reply
    assert on_disk(home) == before


TOO_SHORT = {
    "write": {"content": "短"},
    "str_replace": {"old_str": PERSONA, "new_str": "短"},
}


@pytest.mark.parametrize("how", [{"type": "soul"}, {"filename": "soul.md"}])
@pytest.mark.parametrize("action", TOO_SHORT)
async def test_the_persona_cannot_be_cut_to_nothing(
    home: Path, action: str, how: dict[str, str]
) -> None:
    before = on_disk(home)

    reply = await edit_soul(action=action, identity=SOUL, **how, **TOO_SHORT[action])

    assert reply.startswith("Error"), reply
    assert on_disk(home) == before


async def test_undo_may_bring_back_a_short_persona(home: Path) -> None:
    """短的那一版可能是人類存的；人類沒有長度下限."""
    (home / "soul.md.bak").write_bytes("短".encode())

    reply = await edit_soul(action="undo_edit", identity=SOUL, type="soul")

    assert reply.startswith("Success"), reply
    assert (home / "soul.md").read_text(encoding="utf-8") == "短"


async def test_normal_edits_still_work(home: Path) -> None:
    settings = json.dumps({"is_toukasoul": True, "enabled_tools": ["read", "write"]})
    edits: list[dict[str, Any]] = [
        {"action": "write", "type": "config", "content": settings},
        {"action": "str_replace", "type": "config", "old_str": '"write"', "new_str": '"list"'},
        {"action": "insert", "filename": "config.json", "insert_line": 1, "new_str": ""},
        {"action": "undo_edit", "type": "config"},
        {"action": "insert", "type": "soul", "insert_line": 0, "new_str": "多一行"},
        {"action": "undo_edit", "type": "soul"},
        {"action": "write", "filename": "diary.md", "content": "今天"},
        {"action": "undo_edit", "filename": "photo.md"},
        *([] if sys.platform == "win32" else [
            {"action": "write", "filename": "日記 10:30.md", "content": "冒號在 Linux 上是平常的字"}
        ]),
        {"action": "undo_edit", "filename": "notes.md"},
        {"action": "delete", "filename": "notes.md"},
    ]
    for edit in edits:
        reply = await edit_soul(identity=SOUL, **edit)
        assert reply.startswith("Success"), (edit, reply)

    after = on_disk(home)
    assert json.loads(after["config.json"])["enabled_tools"] == ["read", "list"]
    assert after["soul.md"] == PERSONA.encode()
    assert after["diary.md"] == "今天".encode()
    assert "notes.md" not in after


@pytest.mark.parametrize("name", ["soul.md", "config.json"])
async def test_protected_files_are_still_not_deleted(home: Path, name: str) -> None:
    before = on_disk(home)

    assert (await edit_soul(action="delete", identity=SOUL, filename=name)).startswith("Error")

    assert on_disk(home) == before


async def test_reading_a_backup_is_still_allowed(home: Path) -> None:
    reply = await update_my_soul(identity=SOUL, action="read", filename="soul.md.bak")

    assert "舊版" in reply, home


@pytest.mark.parametrize(
    ("before", "line", "after"),
    [
        ("一\n二", 2, "一\n二\n新\n"),  # 最後一行沒有換行：不黏在一起
        ("一\n二", 99, "一\n二\n新\n"),
        ("一\n二\n", 2, "一\n二\n新\n"),
        ("一\n二", 1, "一\n新\n二"),
        ("", 0, "新\n"),
    ],
)
async def test_an_inserted_line_never_joins_the_last_one(
    home: Path, before: str, line: int, after: str
) -> None:
    (home / "notes.md").write_bytes(before.encode())
    result = await edit_soul(
        "insert", identity=SOUL, filename="notes.md", insert_line=line, new_str="新"
    )
    assert result.startswith("Success"), result
    assert (home / "notes.md").read_text(encoding="utf-8") == after


@pytest.mark.parametrize("action", ["write", "str_replace", "insert", "undo_edit", "delete"])
async def test_a_read_asked_first_sees_the_text_from_before_the_edit(home: Path, action: str) -> None:
    """同一則回覆先讀再改自己的檔：讀檔的執行緒都忙著時，也看得到改之前的內容（ADR-0363）."""
    change = WRITE[action] | ({"old_str": "第二行"} if action == "str_replace" else {})
    free = threading.Event()
    busy = [
        core_file_ops._READERS.submit(free.wait, 10)
        for _ in range(core_file_ops.MAX_PARALLEL_READS)
    ]
    manager = SimpleNamespace(get_soul_dir=lambda *_a, **_k: home)
    try:
        async with asyncio.timeout(5):
            shown, changed = await asyncio.gather(
                vault_tools("soul", "read", identity=SOUL, manager=manager, path="notes.md"),
                edit_soul(action=action, identity=SOUL, filename="notes.md", **change),
            )
    finally:
        free.set()
        for slot in busy:
            slot.result(5)
    assert changed.startswith("Success"), changed
    assert "第一行\n第二行" in shown and "Error" not in shown, shown
