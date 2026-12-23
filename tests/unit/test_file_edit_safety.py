"""改檔更可靠（ADR-0363）：唯一、全部替換、換行與編碼、同時改、被別人改過、復原.

全部經檔案動詞走真的引擎：``project`` 是直接 I/O（專案），``personal`` 是經 ``ResourceManager``
的區內方法（個人空間）。檔案都在 pytest 的 ``tmp_path``，不碰 ``data/``。斷言比的是位元組：
換行在 Windows 和 Linux 上的行為不同，只比文字看不出來。
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import tracemalloc
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.services import personal_catalog as pc
from memory_server.tools import core_file_ops as cfo
from memory_server.tools import file_journal
from memory_server.tools.file_text import line_window
from memory_server.utils import no_follow
from memory_server.utils.zone_paths import Anchor, agent_root
from src.models.identity import AgentIdentity
from src.services import tool_errors
from src.tools import file_verbs
from src.tools import project_tools as pt

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator
    from pathlib import Path

AGENT = "EditAgent"
IDENTITY = AgentIdentity.for_role(agent_id=AGENT, role="Owner")
BIG5 = "設定檔\n內容\n".encode("big5")


class _Manager:
    """只提供個人空間根目錄的假 MemoryManager（vault 分發器只用到這個方法）。"""

    def get_personal_drive_dir(self, identity: Any, resource_proxy: Any = None) -> Any:
        _ = identity, resource_proxy
        return agent_root(Anchor.PERSONAL_DRIVE, AGENT)


@dataclass
class Files:
    """一個範圍：檔案動詞和它背後的真資料夾。"""

    scope: str
    root: Path

    def put(self, name: str, raw: bytes) -> None:
        """繞過檔案動詞寫入（終端、編輯器、別的程式）。"""
        self.root.joinpath(name).write_bytes(raw)

    def raw(self, name: str) -> bytes:
        return self.root.joinpath(name).read_bytes()

    async def __call__(self, verb: str, path: str, *, chat: str = "chat-1", **args: Any) -> str:
        handler = getattr(file_verbs, f"verb_{verb}")
        return await handler(
            scope=self.scope, path=path,
            session_id=chat, project_id="p1", manager=_Manager(),
            **{"identity": IDENTITY, "agent_id": AGENT, **args},
        )


@pytest.fixture(params=["project", "personal"])
def files(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Files:
    file_verbs.reset_undo_for_test()
    if request.param == "personal":
        root = request.getfixturevalue("zone_data_root") / "personal_drive" / AGENT
    else:
        root = tmp_path.resolve() / "project"

        async def _root(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(root=str(root), agent=True, reason=None)

        async def _no_event(*_args: Any, **_kwargs: Any) -> None:
            await asyncio.sleep(0)  # 真的審計要寫資料庫：這裡會讓出控制權

        monkeypatch.setattr(pt, "check_project_root", _root)
        monkeypatch.setattr(pt, "add_project_event", _no_event)
    root.mkdir(parents=True)
    return Files(request.param, root)


def _error(result: str, kind: str = tool_errors.VALIDATION_ERROR) -> str:
    assert tool_errors.is_tool_error(result), result
    body = json.loads(result)
    assert body["error_class"] == kind, result
    return body["message"]


def _ok(result: str) -> dict[str, Any]:
    assert tool_errors.is_tool_success(result), result
    return json.loads(result)


# --- 唯一與全部替換 ---------------------------------------------------------


async def test_edit_refuses_text_that_appears_more_than_once(files: Files) -> None:
    files.put("a.py", b"a = 1\nx = 1\nb = 1\nx = 1\n")
    message = _error(await files("edit", "a.py", old_str="x = 1", new_str="x = 2"))
    assert "2 times" in message
    assert "lines 2, 4" in message
    assert files.raw("a.py") == b"a = 1\nx = 1\nb = 1\nx = 1\n"
    _error(await files("undo", "a.py"), tool_errors.RESOURCE_NOT_FOUND)  # 沒改成就沒有東西可復原


async def test_edit_lists_only_the_first_ten_lines(files: Files) -> None:
    files.put("a.py", b"x\n" * 12)
    message = _error(await files("edit", "a.py", old_str="x", new_str="y"))
    assert "12 times" in message
    assert "lines 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, ..." in message


async def test_overlapping_matches_are_ambiguous(files: Files) -> None:
    """``aaa`` 裡的 ``aa`` 有兩種放法，``str.count`` 只數到一次。"""
    files.put("a.txt", b"aaa")
    assert "2 times" in _error(await files("edit", "a.txt", old_str="aa", new_str="b"))
    assert files.raw("a.txt") == b"aaa"
    files.put("a.txt", b"a" * 12)
    message = _error(await files("edit", "a.txt", old_str="aa", new_str="b"))
    assert "1, ..." in message  # 前十個之後還有


async def test_edit_needs_text(files: Files) -> None:
    files.put("a.txt", b"one 1\n")
    for old, new in ((1, "x"), ("one", None), ("one", 2)):
        _error(await files("edit", "a.txt", old_str=old, new_str=new))
    assert files.raw("a.txt") == b"one 1\n"


@pytest.mark.parametrize("flag", [True, "true"])
async def test_replace_all_changes_every_match(files: Files, flag: Any) -> None:
    files.put("a.py", b"x = 1\ny = x\nprint(x)\n")
    done = _ok(await files("edit", "a.py", old_str="x", new_str="total", replace_all=flag))
    assert files.raw("a.py") == b"total = 1\ny = total\nprint(total)\n"
    assert done["message"] == "Edited a.py (3 places)"
    assert done["preview"].splitlines() == [">1| total = 1", " 2| y = total", " 3| print(total)"]
    await files("undo", "a.py")
    assert files.raw("a.py") == b"x = 1\ny = x\nprint(x)\n"


async def test_replace_all_still_reports_text_that_is_missing(files: Files) -> None:
    files.put("a.py", b"x = 1\n")
    result = await files("edit", "a.py", old_str="nope", new_str="y", replace_all=True)
    assert "not found" in result
    assert files.raw("a.py") == b"x = 1\n"


@pytest.mark.parametrize(("old", "new"), [("", "y"), ("x", "x")])
async def test_edit_refuses_a_change_that_means_nothing(files: Files, old: str, new: str) -> None:
    files.put("a.py", b"x = 1\n")
    for everywhere in (False, True):
        _error(await files("edit", "a.py", old_str=old, new_str=new, replace_all=everywhere))
        assert files.raw("a.py") == b"x = 1\n"


# --- 換行 -------------------------------------------------------------------


async def test_edit_keeps_windows_line_endings(files: Files) -> None:
    original = b"one\r\ntwo\r\nthree\r\n"
    files.put("a.txt", original)
    _ok(await files("edit", "a.txt", old_str="one\ntwo", new_str="1\n2\n2.5"))
    assert files.raw("a.txt") == b"1\r\n2\r\n2.5\r\nthree\r\n"
    await files("undo", "a.txt")
    assert files.raw("a.txt") == original


async def test_unix_line_endings_stay_unix(files: Files) -> None:
    """Windows 上的文字模式會把 LF 寫成 CRLF；每一種寫入都不能這樣。"""
    files.put("a.txt", b"one\ntwo\n")
    _ok(await files("edit", "a.txt", old_str="one", new_str="1"))
    assert files.raw("a.txt") == b"1\ntwo\n"
    _ok(await files("insert", "a.txt", line=2, text="1.5"))
    assert files.raw("a.txt") == b"1\n1.5\ntwo\n"
    assert "Success" in await files("write", "a.txt", content="three\n", mode="append")
    assert files.raw("a.txt") == b"1\n1.5\ntwo\nthree\n"
    assert "Success" in await files("write", "new.txt", content="a\nb\n")
    assert files.raw("new.txt") == b"a\nb\n"


async def test_insert_follows_the_files_line_endings(files: Files) -> None:
    files.put("a.txt", b"one\r\ntwo\r\n")
    _ok(await files("insert", "a.txt", line=2, text="x\ny"))
    assert files.raw("a.txt") == b"one\r\nx\r\ny\r\ntwo\r\n"
    await files("undo", "a.txt")
    assert files.raw("a.txt") == b"one\r\ntwo\r\n"


async def test_insert_after_a_last_line_without_a_newline(files: Files) -> None:
    """檔尾沒有換行時，插在後面的文字不能黏在最後一行上。"""
    files.put("a.txt", b"one")
    done = _ok(await files("insert", "a.txt", line=9, text="two"))
    assert done["message"] == "Inserted text at line 2 of a.txt"
    assert done["preview"].splitlines() == [" 1| one", ">2| two"]
    assert files.raw("a.txt") == b"one\ntwo\n"


async def test_overwrite_and_append_keep_windows_line_endings(files: Files) -> None:
    files.put("a.txt", b"one\r\ntwo\r\n")
    assert "Success" in await files("write", "a.txt", content="1\n2\n")
    assert files.raw("a.txt") == b"1\r\n2\r\n"
    assert "Success" in await files("write", "a.txt", content="3\n", mode="append")
    assert files.raw("a.txt") == b"1\r\n2\r\n3\r\n"
    # 自己就帶 CRLF 的內容不能變成 \r\r\n
    assert "Success" in await files("write", "a.txt", content="1\r\n2\r\n")
    assert files.raw("a.txt") == b"1\r\n2\r\n"


async def test_mixed_line_endings_are_left_alone(files: Files) -> None:
    files.put("a.txt", b"one\r\ntwo\nthree\r\n")
    result = await files("edit", "a.txt", old_str="one\ntwo", new_str="x")
    assert "mixes line endings" in result  # 讀到的看起來一樣，卻對不上：說原因
    assert files.raw("a.txt") == b"one\r\ntwo\nthree\r\n"
    _ok(await files("edit", "a.txt", old_str="two", new_str="2"))
    assert files.raw("a.txt") == b"one\r\n2\nthree\r\n"


# --- 編碼 -------------------------------------------------------------------


async def test_byte_order_mark_is_kept_and_not_shown(files: Files) -> None:
    files.put("a.txt", b"\xef\xbb\xbfone\ntwo\n")
    assert "\ufeff" not in await files("read", "a.txt")
    _ok(await files("edit", "a.txt", old_str="one", new_str="1"))
    assert files.raw("a.txt") == b"\xef\xbb\xbf1\ntwo\n"
    _ok(await files("insert", "a.txt", line=1, text="0"))
    assert files.raw("a.txt") == b"\xef\xbb\xbf0\n1\ntwo\n"
    assert "Success" in await files("write", "a.txt", content="new\n")
    assert files.raw("a.txt") == b"\xef\xbb\xbfnew\n"
    assert "Success" in await files("write", "a.txt", content="\ufeffagain\n")
    assert files.raw("a.txt") == b"\xef\xbb\xbfagain\n"  # 給的內容自己帶了 BOM：不會變兩個


async def test_undo_gives_back_a_doubled_byte_order_mark(files: Files) -> None:
    raw = b"\xef\xbb\xbf\xef\xbb\xbfone\n"
    files.put("a.txt", raw)
    _ok(await files("insert", "a.txt", line=5, text="two"))
    assert "Success" in await files("undo", "a.txt")
    assert files.raw("a.txt") == raw


async def test_changing_only_the_line_endings_is_not_reported_as_done(files: Files) -> None:
    """檔案的換行一律保留：只想改換行時要說做不到，不能回成功。"""
    files.put("a.sh", b"one\r\ntwo\r\n")
    message = _error(await files("edit", "a.sh", old_str="one\r\n", new_str="one\n"))
    assert "CRLF" in message
    result = await files("write", "a.sh", content="one\ntwo\n")
    assert "CRLF" in result
    assert files.raw("a.sh") == b"one\r\ntwo\r\n"


async def test_text_that_cannot_be_saved_leaves_the_file_alone(files: Files) -> None:
    """JSON 的 ``\\ud83d`` 是半個字元、存不成 UTF-8：要在清空檔案之前就拒絕。"""
    files.put("a.txt", b"one\n")
    half = "\ud83d"
    for verb, args in (
        ("write", {"content": half}),
        ("write", {"content": half, "mode": "append"}),
        ("edit", {"old_str": "one", "new_str": half}),
        ("insert", {"line": 1, "text": half}),
    ):
        _error(await files(verb, "a.txt", **args))
        assert files.raw("a.txt") == b"one\n", verb
    _error(await files("write", "new.txt", content=half))
    assert not files.root.joinpath("new.txt").exists()


async def test_insert_needs_text(files: Files) -> None:
    files.put("a.txt", b"one\n")
    _error(await files("insert", "a.txt", line=1, text=None))
    assert files.raw("a.txt") == b"one\n"


async def test_other_encodings_can_be_read_but_not_edited(files: Files) -> None:
    files.put("a.txt", BIG5)
    shown = await files("read", "a.txt")
    assert shown.startswith("--- Read a.txt")
    assert "not valid UTF-8" in shown.splitlines()[0]
    for verb, args in (
        ("edit", {"old_str": "\n", "new_str": " ", "replace_all": True}),
        ("insert", {"line": 1, "text": "x"}),
        ("write", {"content": "x", "mode": "append"}),
    ):
        assert "not valid UTF-8" in _error(await files(verb, "a.txt", **args)), verb
        assert files.raw("a.txt") == BIG5, verb


async def test_binary_files_are_refused_instead_of_shown(files: Files) -> None:
    raw = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    files.put("a.png", raw)
    assert "binary" in _error(await files("read", "a.png"))
    assert "binary" in _error(await files("edit", "a.png", old_str="PNG", new_str="GIF"))
    assert files.raw("a.png") == raw


# --- 被別人改過 -------------------------------------------------------------


async def test_overwrite_is_refused_after_someone_else_changed_the_file(files: Files) -> None:
    files.put("a.py", b"v1\n")
    await files("read", "a.py")
    files.put("a.py", b"v2 from someone else\n")
    assert "changed since" in _error(await files("write", "a.py", content="mine\n"))
    assert files.raw("a.py") == b"v2 from someone else\n"
    await files("read", "./a.py")  # 同一個檔的另一種寫法
    assert "Success" in await files("write", "a.py", content="mine\n")
    assert files.raw("a.py") == b"mine\n"


async def test_another_conversation_counts_as_someone_else(files: Files) -> None:
    """雜湊照對話分開記：別段對話改過，不能算成這段對話看過。"""
    files.put("a.py", b"v1\n")
    await files("read", "a.py", chat="one")
    await files("read", "a.py", chat="two")
    _ok(await files("edit", "a.py", chat="two", old_str="v1", new_str="v2"))
    _error(await files("write", "a.py", chat="one", content="mine\n"))
    assert files.raw("a.py") == b"v2\n"


async def test_agents_without_a_conversation_do_not_share_a_journal(files: Files) -> None:
    """子代理沒有對話編號：各用自己的身分分開，不會把別人看過的當成自己看過。"""
    files.put("a.txt", b"one\n")
    await files("read", "a.txt", chat="", agent_id="sub-1")
    files.put("a.txt", b"two\n")
    await files("read", "a.txt", chat="", agent_id="sub-2")
    _error(await files("write", "a.txt", chat="", agent_id="sub-1", content="three\n"))
    _ok(await files("edit", "a.txt", chat="", agent_id="sub-2", old_str="two", new_str="2"))
    _error(
        await files("undo", "a.txt", chat="", agent_id="sub-1"), tool_errors.RESOURCE_NOT_FOUND
    )


async def test_editing_does_not_hide_a_change_it_never_saw(files: Files) -> None:
    """edit 照唯一性放行，但不能因此把別人改的部分當成已經看過。"""
    files.put("a.py", b"a = 1\nb = 1\n")
    await files("read", "a.py")
    files.put("a.py", b"a = 1\nb = 1\nc = 'new'\n")
    _ok(await files("edit", "a.py", old_str="a = 1", new_str="a = 2"))
    _error(await files("write", "a.py", content="a = 3\n"))
    assert b"c = 'new'" in files.raw("a.py")


async def test_own_changes_do_not_block_the_next_overwrite(files: Files) -> None:
    files.put("a.txt", b"one\ntwo\n")
    await files("read", "a.txt")
    _ok(await files("edit", "a.txt", old_str="one", new_str="1"))
    _ok(await files("insert", "a.txt", line=1, text="0"))
    assert "Success" in await files("undo", "a.txt")
    assert "Success" in await files("write", "a.txt", content="3\n", mode="append")
    assert "Success" in await files("write", "a.txt", content="done\n")
    assert files.raw("a.txt") == b"done\n"


async def test_a_file_never_read_can_be_overwritten(files: Files) -> None:
    files.put("a.txt", b"old\n")
    assert "Success" in await files("write", "a.txt", content="new\n")


async def test_deleted_and_recreated_file_starts_over(files: Files) -> None:
    files.put("a.txt", b"old\n")
    await files("read", "a.txt")
    assert "Success" in await files("delete", "a.txt")
    files.put("a.txt", b"generated\n")
    assert "Success" in await files("write", "a.txt", content="new\n")


# --- 復原 -------------------------------------------------------------------


async def test_undo_does_not_throw_away_later_changes(files: Files) -> None:
    files.put("a.txt", b"one\n")
    _ok(await files("edit", "a.txt", old_str="one", new_str="1"))
    files.put("a.txt", b"1\nadded by a command\n")
    assert "changed since" in _error(await files("undo", "a.txt"))
    assert files.raw("a.txt") == b"1\nadded by a command\n"


async def test_undo_does_not_hide_a_change_it_never_saw(files: Files) -> None:
    """復原回到的那一版裡有別人的改動：不能因此當成已經看過。"""
    files.put("a.py", b"a = 1\n")
    await files("read", "a.py")
    files.put("a.py", b"a = 1\nc = 'new'\n")
    _ok(await files("edit", "a.py", old_str="a = 1", new_str="a = 2"))
    assert "Success" in await files("undo", "a.py")
    _error(await files("write", "a.py", content="a = 3\n"))
    assert files.raw("a.py") == b"a = 1\nc = 'new'\n"


async def test_undo_is_per_conversation_and_per_file(files: Files) -> None:
    files.put("a.txt", b"one\n")
    _ok(await files("edit", "a.txt", chat="one", old_str="one", new_str="1"))
    _error(await files("undo", "a.txt", chat="two"), tool_errors.RESOURCE_NOT_FOUND)
    assert files.raw("a.txt") == b"1\n"
    assert "Success" in await files("undo", "./a.txt", chat="one")
    assert files.raw("a.txt") == b"one\n"
    _error(await files("undo", "a.txt", chat="one"), tool_errors.RESOURCE_NOT_FOUND)


async def test_undo_history_is_bounded(files: Files, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_journal, "MAX_UNDO_CHARS", 10)
    for name in ("a.txt", "b.txt"):
        files.put(name, b"1234567\n")
        _ok(await files("edit", name, old_str="1", new_str="x"))
    _error(await files("undo", "a.txt"), tool_errors.RESOURCE_NOT_FOUND)  # 擠掉最舊的
    assert "Success" in await files("undo", "b.txt")


async def test_a_huge_edit_does_not_push_out_the_others(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_journal, "MAX_UNDO_CHARS", 10)
    for name, raw in (("a.txt", b"1234567\n"), ("big.txt", b"1234567890\n")):
        files.put(name, raw)
        _ok(await files("edit", name, old_str="1", new_str="x"))
    refused = await files("undo", "big.txt")
    _error(refused, tool_errors.RESOURCE_NOT_FOUND)
    assert "too large" in refused
    assert "Success" in await files("undo", "a.txt")


# --- 同時改同一個檔 ---------------------------------------------------------


async def test_changes_in_the_same_reply_do_not_overwrite_each_other(files: Files) -> None:
    """同一則回覆的工具會同時跑：插入、替換都要留下來。"""
    files.put("a.txt", b"one\ntwo\n")
    await asyncio.gather(
        files("insert", "a.txt", line=1, text="zero"),
        files("insert", "a.txt", line=99, text="three"),
        files("edit", "a.txt", old_str="two", new_str="2"),
    )
    assert sorted(files.raw("a.txt").split()) == [b"2", b"one", b"three", b"zero"]


async def test_create_only_never_overwrites(files: Files) -> None:
    results = await asyncio.gather(
        *(files("write", "new.txt", content=f"{n}\n", mode="create_only") for n in range(3))
    )
    assert sum("Success" in r for r in results) == 1
    winner = next(n for n, result in enumerate(results) if "Success" in result)
    assert files.raw("new.txt") == f"{winner}\n".encode()
    files.put("a.png", b"\x89PNG\x00")
    _error(await files("write", "a.png", content="x", mode="create_only"))
    assert files.raw("a.png") == b"\x89PNG\x00"


# --- 邊界 -------------------------------------------------------------------


async def test_a_caller_cannot_hand_in_its_own_journal(files: Files) -> None:
    """帳本只由系統給：模型在參數裡塞同名的鍵不會有作用，也不會出錯。"""
    files.put("a.txt", b"one\n")
    await files("read", "a.txt")
    files.put("a.txt", b"two\n")
    _error(await files("write", "a.txt", content="mine\n", journal="x"))
    old_shim = await file_verbs._dispatch(
        files.scope, "write", {"path": "b.txt", "content": "x"},
        {"identity": IDENTITY, "project_id": "p1", "manager": _Manager(), "journal": "x"},
    )
    assert old_shim.startswith("Success")


@pytest.mark.parametrize("action", ["insert", "undo"])
@pytest.mark.parametrize("folder", [".touka", "missions"])
async def test_new_engine_actions_respect_system_folders(
    zone_data_root: Path, action: str, folder: str
) -> None:
    """引擎新增的 insert、undo 也是寫入：系統維護的資料夾照樣拒絕。"""
    target = zone_data_root / "personal_drive" / AGENT / folder / "a.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"{}")
    personal = Files("personal", target.parent.parent)
    result = await personal(action, f"{folder}/a.json", **(
        {"line": 1, "text": "x"} if action == "insert" else {}
    ))
    _error(result, tool_errors.PERMISSION_DENIED)
    assert target.read_bytes() == b"{}"
    assert {"insert", "undo"} <= pc._WRITE_ACTIONS


# --- 太大的檔案（2026-12-23） ------------------------------------------------

TOO_LARGE = {
    "read": {},
    "edit": {"old_str": "one", "new_str": "1"},
    "insert": {"line": 1, "text": "x"},
    "overwrite": {"content": "x", "mode": "overwrite"},
    "append": {"content": "x", "mode": "append"},
}


@pytest.mark.parametrize("action", TOO_LARGE)
async def test_files_over_the_size_limit_are_refused_and_left_alone(
    files: Files, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setattr(cfo, "MAX_READ_BYTES", 8)
    verb = "write" if "mode" in TOO_LARGE[action] else action
    files.put("a.txt", b"one 45\n8")  # 剛好等於上限
    result = await files(verb, "a.txt", **TOO_LARGE[action])
    assert not tool_errors.is_tool_error(result), result
    over = b"one 45\n89"
    files.put("b.txt", over)
    result = await files(verb, "b.txt", **TOO_LARGE[action])
    assert "too large" in _error(result)
    assert "command" in json.loads(result)["suggestion"]
    assert files.raw("b.txt") == over


async def test_undo_of_a_file_that_grew_too_large_is_refused(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    files.put("a.txt", b"one\n")
    _ok(await files("edit", "a.txt", old_str="one", new_str="two"))
    monkeypatch.setattr(cfo, "MAX_READ_BYTES", 3)
    assert "too large" in _error(await files("undo", "a.txt"))
    assert files.raw("a.txt") == b"two\n"
    monkeypatch.setattr(cfo, "MAX_READ_BYTES", 4)
    assert "Reverted" in await files("undo", "a.txt")
    assert files.raw("a.txt") == b"one\n"


async def test_a_huge_file_is_not_read_to_the_end(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """看它要了幾個位元組，不是讀完整個檔才發現太大."""
    monkeypatch.setattr(cfo, "MAX_READ_BYTES", 8)
    asked: list[int] = []
    read = cfo._read_bytes

    def spy(target: Any, proxy: Any, size: int = -1) -> bytes:
        asked.append(size)
        return read(target, proxy, size)

    monkeypatch.setattr(cfo, "_read_bytes", spy)
    files.put("a.txt", b"x" * 1000)
    for action, args in TOO_LARGE.items():
        _error(await files("write" if "mode" in args else action, "a.txt", **args))
    assert asked == [9] * len(TOO_LARGE)


async def test_a_small_file_does_not_ask_for_a_huge_buffer(files: Files) -> None:
    """緩衝區照檔案大小開，不照上限；改檔在事件迴圈上讀，每次開 50 MB 會讓大家都停一下."""
    files.put("a.txt", b"one\n")
    await files("read", "a.txt")  # 第一次會載入一些東西
    tracemalloc.start()
    try:
        assert "one" in await files("read", "a.txt")
        _ok(await files("edit", "a.txt", old_str="one", new_str="two"))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < cfo.MAX_READ_BYTES / 10


async def test_a_file_that_grows_while_it_is_opened_is_read_whole(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """問過大小之後檔案又變長：照樣讀到最後，也照樣不超過上限."""
    check = no_follow._require_regular
    path = files.root / "a.txt"

    def grown(fd: int, name: Any) -> Any:
        info = check(fd, name)
        with path.open("ab") as more:
            more.write(b"-more" * 10)
        return info

    monkeypatch.setattr(no_follow, "_require_regular", grown)
    for limit, size in ((-1, 54), (1000, 54), (54, 54), (20, 20), (4, 4), (5, 5), (0, 0)):
        files.put("a.txt", b"one\n")
        assert no_follow.read_bytes_no_follow(path, limit) == (b"one\n" + b"-more" * 10)[:size]


async def test_reading_does_not_block_other_requests(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    files.put("a.txt", b"one\n")
    threads: list[int] = []
    read = cfo._read_bytes

    def slow(*args: Any) -> bytes:
        threads.append(threading.get_ident())
        time.sleep(0.2)
        return read(*args)

    monkeypatch.setattr(cfo, "_read_bytes", slow)
    async with asyncio.timeout(5):
        reading = asyncio.create_task(files("read", "a.txt"))
        ticks = 0
        while not reading.done():
            await asyncio.sleep(0.01)
            ticks += 1
    assert "one" in reading.result()
    assert ticks > 5
    assert threads and threading.get_ident() not in threads


async def test_a_caller_cannot_ask_to_be_read_on_the_event_loop(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型給的參數會原樣傳到這裡：自己帶 ``in_place`` 也照樣在別的執行緒讀，大檔才不會卡住別人。"""
    files.put("a.txt", b"one\n")
    readers: list[int] = []
    shown = cfo._shown
    monkeypatch.setattr(
        cfo, "_shown", lambda *args: (readers.append(threading.get_ident()), shown(*args))[1]
    )
    for value in (True, "true", 1):
        assert "one" in await files("read", "a.txt", in_place=value)
    assert len(readers) == 3 and threading.get_ident() not in readers


async def test_a_change_made_while_reading_is_not_overwritten(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """讀到一半時別的程式改了檔：讀到的是舊版，下一次覆寫要先重讀."""
    files.put("a.txt", b"one\n")
    read = cfo._read_bytes
    reached, go_on = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def held(*args: Any) -> bytes:
        raw = read(*args)
        if threading.get_ident() != main:
            loop.call_soon_threadsafe(reached.set)
            assert go_on.wait(5)
        return raw

    main = threading.get_ident()
    monkeypatch.setattr(cfo, "_read_bytes", held)
    async with asyncio.timeout(5):
        reading = asyncio.create_task(files("read", "a.txt"))
        await reached.wait()
        files.put("a.txt", b"two\n")
        go_on.set()
        assert "one" in await reading
    assert "changed since" in _error(await files("write", "a.txt", content="x", mode="overwrite"))
    assert files.raw("a.txt") == b"two\n"


async def _change_after_reading(
    files: Files, monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[str]]
) -> None:
    """``a.txt`` 讀好了、還在另一個執行緒排版時，叫了 ``change``."""
    files.put("a.txt", b"one\n")
    window = cfo.line_window
    reached, go_on = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def held(*args: Any) -> Any:
        loop.call_soon_threadsafe(reached.set)
        assert go_on.wait(5)
        return window(*args)

    monkeypatch.setattr(cfo, "line_window", held)
    async with asyncio.timeout(5):
        reading = asyncio.create_task(files("read", "a.txt"))
        await reached.wait()
        changing = asyncio.create_task(change())
        await _turns()
        go_on.set()
        assert "one" in await reading
        assert not tool_errors.is_tool_error(await changing)


@pytest.mark.parametrize("change", ["edit", "append", "overwrite"])
async def test_a_change_after_the_file_was_read_stays_the_latest_seen(
    files: Files, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """帳本記的是改完的那一版：下一次覆寫不會被說成別人改的."""
    args = TOO_LARGE[change]
    verb = "write" if "mode" in args else change
    await _change_after_reading(files, monkeypatch, lambda: files(verb, "a.txt", **args))
    result = await files("write", "a.txt", content="x", mode="overwrite")
    assert result.startswith("Success"), result


async def test_several_own_changes_after_the_file_was_read_stay_the_latest_seen(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """改了又改、中間還復原過：全是這段對話自己改的，照樣不用重讀."""

    async def change() -> str:
        for number in range(3):
            await files("write", "a.txt", content=f"{number}\n", mode="append")
        _ok(await files("edit", "a.txt", old_str="one", new_str="two"))
        await files("undo", "a.txt")
        return await files("edit", "a.txt", old_str="one", new_str="three")

    await _change_after_reading(files, monkeypatch, change)
    assert files.raw("a.txt") == b"three\n0\n1\n2\n"
    result = await files("write", "a.txt", content="x", mode="overwrite")
    assert result.startswith("Success"), result


@pytest.mark.parametrize("change", ["edit", "append"])
async def test_an_own_change_on_top_of_somebody_elses_does_not_hide_it(
    files: Files, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """讀完之後別人先改、自己再改：這段對話沒看過別人那一行，覆寫會蓋掉它，要先重讀."""

    async def both() -> str:
        await files("write", "a.txt", chat="chat-2", content="theirs\n", mode="append")
        if change == "append":
            return await files("write", "a.txt", content="ours\n", mode="append")
        return await files("edit", "a.txt", old_str="one", new_str="ours")

    await _change_after_reading(files, monkeypatch, both)
    kept = files.raw("a.txt")
    assert b"theirs" in kept and b"ours" in kept
    assert "changed since" in _error(await files("write", "a.txt", content="x", mode="overwrite"))
    assert files.raw("a.txt") == kept


async def test_a_file_put_back_by_somebody_else_counts_once_it_is_read(files: Files) -> None:
    """別的程式把檔案改回這段對話改之前的樣子：重讀之後就能覆寫，不會一直說被改過."""
    files.put("a.txt", b"one\n")
    _ok(await files("edit", "a.txt", old_str="one", new_str="two"))
    files.put("a.txt", b"one\n")
    assert "changed since" in _error(await files("write", "a.txt", content="x", mode="overwrite"))
    assert "one" in await files("read", "a.txt")
    result = await files("write", "a.txt", content="x", mode="overwrite")
    assert result.startswith("Success"), result


async def test_reading_and_changing_together_counts_as_read_again(files: Files) -> None:
    """別人改過之後，同一則回覆裡先讀再改：看過最新的了，下一次覆寫不用再讀."""
    files.put("a.txt", b"one\n")
    await files("read", "a.txt")
    files.put("a.txt", b"one\ntheirs\n")
    shown, changed = await asyncio.gather(
        files("read", "a.txt"), files("edit", "a.txt", old_str="one", new_str="ours"))
    assert "theirs" in shown
    _ok(changed)
    result = await files("write", "a.txt", content="x", mode="overwrite")
    assert result.startswith("Success"), result


async def test_somebody_elses_change_after_the_file_was_read_still_counts(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """改的是另一段對話：這段對話看到的是舊的，覆寫前要重讀."""
    await _change_after_reading(files, monkeypatch, lambda: files(
        "edit", "a.txt", chat="chat-2", old_str="one", new_str="two"))
    assert "changed since" in _error(await files("write", "a.txt", content="x", mode="overwrite"))
    assert files.raw("a.txt") == b"two\n"


@pytest.fixture
def readers_busy() -> Iterator[threading.Event]:
    """別段對話正在讀大檔：讀的位子都占著，設了這個 event 才空出來."""
    free = threading.Event()
    taken = [cfo._READERS.submit(free.wait, 10) for _ in range(cfo.MAX_PARALLEL_READS)]
    yield free
    free.set()
    for slot in taken:
        slot.result(5)


async def _turns(times: int = 20) -> None:
    for _ in range(times):
        await asyncio.sleep(0.005)


CHANGES = {
    "overwrite": ("write", {"content": "new", "mode": "overwrite"}, b"new"),
    "append": ("write", {"content": "new", "mode": "append"}, b"one\nnew"),
    "edit": ("edit", {"old_str": "one", "new_str": "new"}, b"new\n"),
    "insert": ("insert", {"line": 1, "text": "new"}, b"new\none\n"),
    "undo": ("undo", {}, b"zero\n"),
    "delete": ("delete", {}, None),
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("chat", ["chat-1", "chat-2"])
async def test_a_change_waits_for_the_reads_asked_before_it(
    files: Files, readers_busy: threading.Event, change: str, chat: str
) -> None:
    """先讀再改同一個檔：讀的還在排隊時，改的要等，舊的內容才看得到；別的檔不用等."""
    files.put("a.txt", b"zero\n")
    files.put("b.txt", b"one\n")
    _ok(await files("edit", "a.txt", chat=chat, old_str="zero", new_str="one"))
    verb, args, after = CHANGES[change]
    async with asyncio.timeout(10):
        read = asyncio.create_task(files("read", "a.txt"))
        await _turns(1)
        changed = asyncio.create_task(files(verb, "a.txt", chat=chat, **args))
        await _turns(1)
        later = asyncio.create_task(files("read", "a.txt"))
        await _turns()
        assert not changed.done() and files.raw("a.txt") == b"one\n"
        assert (await files("write", "b.txt", content="x", mode="append")).startswith("Success")
        readers_busy.set()
        assert (await read).splitlines()[1:] == ["one"]
        assert not tool_errors.is_tool_error(await changed)
        if after is None:
            assert "File not found" in await later
            assert not files.root.joinpath("a.txt").exists()
        else:
            assert (await later).splitlines()[1:] == after.decode().splitlines()
            assert files.raw("a.txt") == after
    assert not cfo._QUEUES  # 沒有人在等的檔不留著


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere these are two files")
async def test_the_same_file_in_other_letter_case_waits_too(
    files: Files, readers_busy: threading.Event
) -> None:
    files.put("a.txt", b"one\n")
    read = asyncio.create_task(files("read", "a.txt"))
    await _turns(1)
    changed = asyncio.create_task(files("write", "A.TXT", content="new", mode="overwrite"))
    await _turns()
    assert files.raw("a.txt") == b"one\n"
    readers_busy.set()
    async with asyncio.timeout(5):
        assert "one" in await read and (await changed).startswith("Success")
    assert files.raw("a.txt") == b"new"


async def test_a_change_waits_for_a_read_in_progress(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """專案檔先清空再寫：正在讀的時候不能動它，否則讀到半份，或把讀好的舊內容丟掉."""
    files.put("a.txt", b"one\n")
    read = cfo._read_bytes
    main, reached, go_on = threading.get_ident(), asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def held(*args: Any) -> bytes:
        if threading.get_ident() != main:
            loop.call_soon_threadsafe(reached.set)
            assert go_on.wait(5)
        return read(*args)

    monkeypatch.setattr(cfo, "_read_bytes", held)
    async with asyncio.timeout(10):
        reading = asyncio.create_task(files("read", "a.txt"))
        await reached.wait()
        changing = asyncio.create_task(files("write", "a.txt", content="new", mode="overwrite"))
        await _turns()
        assert files.raw("a.txt") == b"one\n"
        go_on.set()
        assert (await reading).splitlines()[1:] == ["one"]
        assert (await changing).startswith("Success")
    assert files.raw("a.txt") == b"new"


async def test_a_stopped_read_does_not_hold_the_file(
    files: Files, readers_busy: threading.Event
) -> None:
    """按停止之後，後面要改的不會一直等."""
    files.put("a.txt", b"one\n")
    reading = asyncio.create_task(files("read", "a.txt"))
    await _turns(1)
    changing = asyncio.create_task(files("write", "a.txt", content="new", mode="overwrite"))
    await _turns()
    assert not changing.done()
    reading.cancel()
    async with asyncio.timeout(5):
        assert (await changing).startswith("Success")
    assert reading.cancelled() and files.raw("a.txt") == b"new"


@pytest.mark.parametrize("size", [3_000, 3_000_000])
async def test_a_file_written_after_a_delete_stays(files: Files, size: int) -> None:
    """同一則回覆裡讀、刪、再寫同一個檔：都說成功，寫的那份就要在（Windows 不讓刪開著的檔）."""
    for _ in range(5):
        files.put("a.txt", b"old line\n" * (size // 9))
        read, deleted, wrote = await asyncio.gather(
            files("read", "a.txt"), files("delete", "a.txt"),
            files("write", "a.txt", content="new", mode="overwrite"),
        )
        assert "old line" in read and "new" not in read
        assert deleted.startswith("Success") and wrote.startswith("Success")
        assert files.raw("a.txt") == b"new"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to delete an open file")
async def test_a_delete_that_fails_is_not_tried_again_later(files: Files) -> None:
    """別的程式開著檔案：刪除當場說失敗，不會過一會兒刪掉後來寫的那一份."""
    files.put("a.txt", b"one\n")
    handle = files.root.joinpath("a.txt").open("rb")
    asyncio.get_running_loop().call_later(0.12, handle.close)
    try:
        deleting = asyncio.create_task(files("delete", "a.txt"))
        await _turns(1)
        files.put("a.txt", b"new")
        assert (await deleting).startswith("Error")
        await asyncio.sleep(0.2)
    finally:
        handle.close()
    assert files.raw("a.txt") == b"new"


async def test_only_a_few_files_are_read_at_the_same_time(
    files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一則回覆可以一次讀很多檔；同時放在記憶體裡的要有上限，其他的排隊."""
    read = cfo._read_bytes
    lock, now, most = threading.Lock(), [0], [0]

    def counted(*args: Any) -> bytes:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.05)
        with lock:
            now[0] -= 1
        return read(*args)

    monkeypatch.setattr(cfo, "_read_bytes", counted)
    names = [f"{number}.txt" for number in range(8)]
    for name in names:
        files.put(name, name.encode())
    async with asyncio.timeout(10):
        results = await asyncio.gather(*(files("read", name) for name in names))
    assert all(name in result.splitlines()[1] for name, result in zip(names, results, strict=True))
    assert most[0] == cfo.MAX_PARALLEL_READS


LINE_TEXTS = [
    "", "a", "a\n", "\n", "\n\n", "a\nb", "a\nb\n", "a\n\nb\n\n",
    "a\vb\fc\x1cd\x1de\x1ef\x85g\u2028h\u2029i", "\u2029", "a\x1f\tb \xa0c\n",
]


@pytest.mark.parametrize("text", LINE_TEXTS)
def test_the_line_window_matches_splitlines(text: str) -> None:
    lines = text.splitlines(keepends=True)
    for start in range(len(lines) + 2):
        for stop in [None, *range(len(lines) + 3)]:
            assert line_window(text, start, stop) == ("".join(lines[start:stop]), len(lines))


def test_every_line_break_splitlines_knows_is_counted() -> None:
    """CR 在顯示之前已經換成 LF；其他的一個都不能少，行號才對得上."""
    breaks = [c for c in map(chr, range(0x110000)) if len(f"a{c}b".splitlines()) > 1 and c != "\r"]
    assert [c for c in breaks if line_window(f"a{c}b", 0, None)[1] != 2] == []
    assert len(breaks) >= 9


def test_counting_lines_does_not_multiply_the_memory() -> None:
    """很多短行的檔切成清單要十幾倍的記憶體."""
    text = "ab\n" * 300_000
    tracemalloc.start()
    try:
        assert line_window(text, 0, None) == (text, 300_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 3 * len(text)
