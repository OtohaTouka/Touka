"""改檔更可靠（ADR-0363）：唯一、全部替換、換行與編碼、同時改、被別人改過、復原.

全部經檔案動詞走真的引擎：``project`` 是直接 I/O（專案），``personal`` 是經 ``ResourceManager``
的區內方法（個人空間）。檔案都在 pytest 的 ``tmp_path``，不碰 ``data/``。斷言比的是位元組：
換行在 Windows 和 Linux 上的行為不同，只比文字看不出來。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.services import personal_catalog as pc
from memory_server.tools import file_journal
from memory_server.utils.zone_paths import Anchor, agent_root
from src.models.identity import AgentIdentity
from src.services import tool_errors
from src.tools import file_verbs
from src.tools import project_tools as pt

if TYPE_CHECKING:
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
