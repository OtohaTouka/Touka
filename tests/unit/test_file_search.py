"""搜尋（grep、find；ADR-0363）：規則式、前後文、範圍、翻頁，以及不能把服務卡住.

經檔案動詞走真的引擎，``project``（直接 I/O）和 ``personal``（經 ``ResourceManager``）各跑一次。
規則式由模型寫，可能寫出比對不完的樣式：要有時間上限，而且不能擋住其他請求。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.tools import core_file_ops as cfo
from memory_server.tools import file_search
from memory_server.utils.zone_paths import Anchor, agent_root
from src.models.identity import AgentIdentity
from src.services import tool_errors
from src.tools import file_verbs
from src.tools import project_tools as pt

from tests.support.zone_records import expect_zone_refusal

if TYPE_CHECKING:
    from pathlib import Path

AGENT = "SearchAgent"
IDENTITY = AgentIdentity.for_role(agent_id=AGENT, role="Owner")


class _Manager:
    """只提供個人空間根目錄的假 MemoryManager。"""

    def get_personal_drive_dir(self, identity: Any, resource_proxy: Any = None) -> Any:
        _ = identity, resource_proxy
        return agent_root(Anchor.PERSONAL_DRIVE, AGENT)


@dataclass
class Tree:
    """一個範圍的真資料夾，和對它搜尋。"""

    scope: str
    root: Path

    def put(self, rel: str, content: str | bytes) -> None:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)

    async def grep(self, query: str, **args: Any) -> str:
        return await file_verbs.verb_grep(
            scope=self.scope, query=query, **args,
            identity=IDENTITY, agent_id=AGENT, project_id="p1", manager=_Manager(),
        )

    async def find(self, pattern: str, **args: Any) -> str:
        return await file_verbs.verb_find(
            scope=self.scope, pattern=pattern, **args,
            identity=IDENTITY, agent_id=AGENT, project_id="p1", manager=_Manager(),
        )


@pytest.fixture(params=["project", "personal"])
def tree(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Tree:
    if request.param == "personal":
        root = request.getfixturevalue("zone_data_root") / "personal_drive" / AGENT
    else:
        root = tmp_path.resolve() / "project"

        async def _root(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(root=str(root), agent=True, reason=None)

        monkeypatch.setattr(pt, "check_project_root", _root)
    root.mkdir(parents=True)
    return Tree(request.param, root)


def _refused(result: str) -> str:
    assert tool_errors.is_tool_error(result), result
    body = json.loads(result)
    assert body["error_class"] == tool_errors.VALIDATION_ERROR, result
    return body["message"]


def _rows(result: str) -> list[str]:
    """命中與前後文那幾行（去掉開頭那一行與結尾的說明）。"""
    return [line for line in result.splitlines()[1:] if line[:1] not in {"", "("}]


# --- 比對 -------------------------------------------------------------------


async def test_query_is_plain_text_unless_regex_is_asked_for(tree: Tree) -> None:
    tree.put("a.py", "a.c\nabc\n")
    assert _rows(await tree.grep("a.c")) == ["a.py:1: a.c"]
    assert _rows(await tree.grep("a.c", regex=True)) == ["a.py:1: a.c", "a.py:2: abc"]
    assert _rows(await tree.grep(r"^ab+c$", regex="true")) == ["a.py:2: abc"]


async def test_case_is_ignored_by_default(tree: Tree) -> None:
    tree.put("a.py", "Total\ntotal\n")
    for regex in (False, True):
        assert len(_rows(await tree.grep("total", regex=regex))) == 2
        assert _rows(await tree.grep("total", regex=regex, case_sensitive=True)) == [
            "a.py:2: total"
        ]


async def test_windows_line_endings_do_not_hide_the_end_of_a_line(tree: Tree) -> None:
    tree.put("a.txt", b"one\r\ntwo\r\n")
    assert _rows(await tree.grep("one$", regex=True)) == ["a.txt:1: one"]


async def test_other_encodings_are_searched_and_binary_files_are_not(tree: Tree) -> None:
    tree.put("big5.txt", "設定\nneedle\n".encode("big5"))
    tree.put("data.bin", b"needle\x00\x01")
    assert _rows(await tree.grep("needle")) == ["big5.txt:2: needle"]


@pytest.mark.parametrize(
    ("pattern", "reason"),
    [
        ("(", "not a valid regular expression"),
        # 下面的大小照樣要拒絕，但沒擋住時只是慢一點。再大就會卡死、吃光記憶體（{316}{316}）、
        # 讓整個行程結束（{50000}）：編譯沒有時間上限，別放進測試
        ("(?:(?:a{50}){20}){10}", "too much"),
        ("(?R)?a", "recursion"),  # 會吃光記憶體
        ("(a(?1)?)", "recursion"),
        ("(?P<x>a(?&x)?)", "recursion"),
        # (?x) 允許 {} 裡夾空白與註解，次數就看不準了；(?f) 會把一個字元集合展開成很多份
        ("(?x)(?:a{3 0 0}){3 0 0}", "(?x)"),
        ("(?ix:(?:a{3#}\n00}){300})", "(?x)"),
        ("(?V1)a", "(?x)"),
        ("(?if:a)", "(?x)"),
        ("(?:ab|cd){8000}", "too much"),
        (f"(?:{'|'.join(['abcdefg'] * 92)}){{20}}{{20}}", "too much"),
        ("(" * 14 + "a" + ")+" * 14, "too much"),  # 每多一層 + 就多一倍
        ("(" * 9 + "a" + "){2}" * 9, "too much"),
        (r"(?:a{300}\{){300}", "too much"),
        ("a" * (file_search.MAX_PATTERN_CHARS + 1), "too long"),
    ],
)
async def test_patterns_that_cannot_run_safely_are_refused(
    tree: Tree, pattern: str, reason: str
) -> None:
    tree.put("a.txt", "aaa\n")
    started = time.monotonic()
    assert reason in _refused(await tree.grep(pattern, regex=True))
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    ("pattern", "line"),
    [
        (
            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
            "123e4567-e89b-12d3-a456-426614174000",
        ),
        (r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$", "2026-12-20T09:29:33.5Z"),
        (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "at 10.0.0.12 now"),
        (r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)", "export async function go()"),
        (r"sk-[A-Za-z0-9_-]{20,200}", "sk-abcdefghijklmnopqrstuvwxyz"),
        (r"^\d{20}\w{20}\d{20}$", "0" * 60),  # 各自重複，不是一層包一層
    ],
)
async def test_everyday_patterns_are_not_refused(tree: Tree, pattern: str, line: str) -> None:
    tree.put("a.txt", f"other\n{line}\n")
    assert _rows(await tree.grep(pattern, regex=True)) == [f"a.txt:2: {line}"]


async def test_patterns_are_compiled_off_the_main_thread_and_not_kept(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """編譯也要時間和記憶體：不擋住其他請求，用完就放掉。"""
    tree.put("a.txt", "needle\n")
    seen: list[tuple[bool, Any]] = []
    compile_pattern = file_search.regex.compile

    def spy(*args: Any, **kwargs: Any) -> Any:
        on_main = threading.current_thread() is threading.main_thread()
        seen.append((on_main, kwargs.get("cache_pattern")))
        return compile_pattern(*args, **kwargs)

    monkeypatch.setattr(file_search.regex, "compile", spy)
    assert _rows(await tree.grep("nee+dle", regex=True)) == ["a.txt:1: needle"]
    assert seen == [(False, False)]


async def test_escaped_lookalikes_are_not_mistaken_for_recursion(tree: Tree) -> None:
    tree.put("a.txt", "call(1)\nset{1000}{1000}\n")
    assert _rows(await tree.grep(r"call\(?1", regex=True)) == ["a.txt:1: call(1)"]
    assert _rows(await tree.grep(r"\{1000\}\{1000\}", regex=True)) == ["a.txt:2: set{1000}{1000}"]
    # 名稱裡有 x 的群組、一般的旗標、(?:x) 都不是 (?x)
    assert _rows(await tree.grep(r"(?i)(?P<x>CALL)(?:x)?", regex=True)) == ["a.txt:1: call(1)"]


async def test_empty_query_is_refused(tree: Tree) -> None:
    _refused(await tree.grep(""))


# --- 不能把服務卡住 ---------------------------------------------------------


async def test_a_pattern_that_never_finishes_only_costs_that_file(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_search, "FILE_SECONDS", 0.2)
    tree.put("slow.txt", "a" * 5000 + "!\n")
    tree.put("z.txt", "aaa\n")
    started = time.monotonic()
    result = await tree.grep(r"^(a|aa)+$", regex=True)
    assert time.monotonic() - started < 5
    assert _rows(result) == ["z.txt:1: aaa"]
    assert "slow.txt" in result.splitlines()[-1]


async def test_one_line_cannot_use_up_the_time_of_the_file(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """比對中的記憶體會一直長：一行能用的時間要比一個檔短。"""
    monkeypatch.setattr(file_search, "FILE_SECONDS", 30.0)
    tree.put("slow.txt", "a" * 5000 + "!\n")
    started = time.monotonic()
    assert "too slow" in await tree.grep(r"^(a|aa)+$", regex=True)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("verb", ["grep", "find"])
async def test_the_whole_search_has_a_time_limit(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    monkeypatch.setattr(file_search, "SEARCH_SECONDS", 0.0)
    tree.put("a.txt", "needle\n")
    result = await getattr(tree, verb)("needle" if verb == "grep" else "*")
    assert "Stopped after" in result
    assert "a.txt" not in result  # 真的停了，不是只說停了


async def test_searching_does_not_block_other_requests(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(5):
        tree.put(f"{n}.txt", "needle\n")
    threads: set[int] = set()
    original = cfo._read_bytes

    def slow_read(*args: Any, **kwargs: Any) -> bytes:
        threads.add(threading.get_ident())
        time.sleep(0.05)
        return original(*args, **kwargs)

    monkeypatch.setattr(cfo, "_read_bytes", slow_read)
    search = asyncio.create_task(tree.grep("needle"))
    ticks = 0
    while not search.done():
        await asyncio.sleep(0.01)
        ticks += 1
    assert len(_rows(search.result())) == 5
    assert ticks > 5
    assert threading.get_ident() not in threads


async def test_a_cancelled_search_stops_reading(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(60):
        tree.put(f"{n:02}.txt", "x\n")
    reads: list[float] = []
    original = cfo._read_bytes

    def slow_read(*args: Any, **kwargs: Any) -> bytes:
        reads.append(time.monotonic())
        time.sleep(0.02)
        return original(*args, **kwargs)

    monkeypatch.setattr(cfo, "_read_bytes", slow_read)
    search = asyncio.create_task(tree.grep("needle"))
    while not reads:
        await asyncio.sleep(0.005)
    search.cancel()
    with pytest.raises(asyncio.CancelledError):
        await search
    await asyncio.sleep(0.1)
    stopped_at = len(reads)
    await asyncio.sleep(0.2)
    assert len(reads) == stopped_at < 60


async def test_long_lines_are_only_matched_up_to_a_limit(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_search, "MAX_LINE_CHARS", 100)
    tree.put("min.js", "x" * 90 + "needle" + "x" * 200 + "needle2\n")
    assert len(_rows(await tree.grep("needle", regex=True))) == 1
    result = await tree.grep("needle2", regex=True)
    assert not _rows(result)
    assert "1 very long line" in result


async def test_files_over_the_size_limit_are_named_not_hidden(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_search, "MAX_FILE_BYTES", 10)
    tree.put("big.txt", "needle needle needle\n")
    tree.put("ok.txt", "needle\n")
    result = await tree.grep("needle")
    assert _rows(result) == ["ok.txt:1: needle"]
    assert "Skipped 1 file" in result


async def test_a_single_file_is_not_read_whole_just_to_know_its_size(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree.put("a.txt", "needle\n")
    sizes: list[int] = []
    read = cfo._read_bytes

    def spy(target: Any, proxy: Any, size: int = -1) -> bytes:
        sizes.append(size)
        return read(target, proxy, size)

    monkeypatch.setattr(cfo, "_read_bytes", spy)
    assert _rows(await tree.grep("needle", path="a.txt")) == ["a.txt:1: needle"]
    assert await tree.find("*", path="a.txt") == "Found 1 files:\n- a.txt (7 bytes)"
    assert sizes == [file_search.MAX_FILE_BYTES]


async def test_files_that_cannot_be_read_are_counted(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """權限不足、被別的程式占用：不能說成「沒有找到」。"""
    tree.put("busy.txt", "needle\n")
    tree.put("ok.txt", "needle\n")
    read = cfo._read_bytes

    def locked(target: Any, *args: Any) -> bytes:
        if target.name == "busy.txt":
            raise PermissionError
        return read(target, *args)

    monkeypatch.setattr(cfo, "_read_bytes", locked)
    result = await tree.grep("needle")
    assert _rows(result) == ["ok.txt:1: needle"]
    assert "Could not read 1 file" in result


# --- 前後文 -----------------------------------------------------------------


async def test_context_lines_are_merged_and_groups_are_separated(tree: Tree) -> None:
    tree.put("a.py", "".join(f"line{n}\n" for n in range(1, 13)))
    result = await tree.grep(r"line(3|4|10)$", regex=True, context=1)
    assert _rows(result) == [
        "a.py-2- line2", "a.py:3: line3", "a.py:4: line4", "a.py-5- line5",
        "--",
        "a.py-9- line9", "a.py:10: line10", "a.py-11- line11",
    ]


async def test_context_keeps_indentation(tree: Tree) -> None:
    tree.put("a.py", "def f():\n    return 1\n")
    result = await tree.grep("return", context=1)
    assert "a.py:2:     return 1" in result.splitlines()


# --- 範圍 -------------------------------------------------------------------


async def test_path_limits_the_search(tree: Tree) -> None:
    for rel in ("src/a.py", "src/deep/b.py", "docs/a.py"):
        tree.put(rel, "needle\n")
    assert _rows(await tree.grep("needle", path="src")) == [
        "src/a.py:1: needle", "src/deep/b.py:1: needle",
    ]
    assert _rows(await tree.grep("needle", path="docs/a.py")) == ["docs/a.py:1: needle"]
    assert _rows(await tree.grep("needle", path="./src/../docs")) == ["docs/a.py:1: needle"]
    found = await tree.find("*.py", path="src")
    assert "src/a.py" in found
    assert "docs/a.py" not in found


async def test_glob_limits_the_files(tree: Tree) -> None:
    for rel in ("a.py", "a.md", "src/b.py"):
        tree.put(rel, "needle\n")
    assert _rows(await tree.grep("needle", glob="*.py")) == ["a.py:1: needle", "src/b.py:1: needle"]
    assert _rows(await tree.grep("needle", glob="src/*.py")) == ["src/b.py:1: needle"]


@pytest.mark.parametrize("verb", ["grep", "find"])
async def test_path_cannot_reach_folders_the_search_skips(tree: Tree, verb: str) -> None:
    tree.put("node_modules/x/a.txt", "needle\n")
    tree.put(".git/config", "needle\n")
    for path in ("node_modules", "node_modules/x/a.txt", ".git", ".git/config", ".GIT/config"):
        assert "not searched" in _refused(await getattr(tree, verb)("needle", path=path)), path


@pytest.mark.parametrize("verb", ["grep", "find"])
async def test_path_cannot_leave_the_scope(tree: Tree, verb: str) -> None:
    (tree.root.parent / "outside").mkdir()
    (tree.root.parent / "outside" / "secret.txt").write_text("needle\n", encoding="utf-8")
    personal = tree.scope == "personal"
    wanted = "*.txt" if verb == "find" else "needle"
    with expect_zone_refusal("ZoneSegmentError") if personal else nullcontext():
        result = await getattr(tree, verb)(wanted, path="../outside")
    assert "secret" not in result
    assert result.startswith("Error") or tool_errors.is_tool_error(result)


async def test_path_can_name_a_folder_that_is_searched_by_default(tree: Tree) -> None:
    tree.put("Build/a.txt", "needle\n")
    assert _rows(await tree.grep("needle")) == ["Build/a.txt:1: needle"]
    assert _rows(await tree.grep("needle", path="Build")) == ["Build/a.txt:1: needle"]


async def test_errors_do_not_show_where_the_folder_is(tree: Tree) -> None:
    tree.put("a.txt", "needle\n")
    for path in ("x" * 300, "x" * 300 + "/a.txt"):
        for result in (await tree.grep("needle", path=path), await tree.find("*", path=path)):
            assert tree.root.name not in result
            assert str(tree.root.parent) not in result


async def test_a_link_to_itself_does_not_show_where_the_folder_is(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """指向自己的連結：Python 3.12 丟的是帶絕對路徑的 ``RuntimeError``。"""
    resolve = type(tree.root).resolve

    def looped(self: Any, strict: bool = False) -> Any:
        if self.name == "loop":
            msg = f"Symlink loop from {str(self)!r}"
            raise RuntimeError(msg)
        return resolve(self, strict)

    monkeypatch.setattr(type(tree.root), "resolve", looped)
    result = await tree.grep("needle", path="loop")
    assert result.startswith("Error") or tool_errors.is_tool_error(result)
    assert tree.root.name not in result


async def test_missing_path_is_said_plainly(tree: Tree) -> None:
    result = await tree.grep("needle", path="nope")
    assert json.loads(result)["error_class"] == tool_errors.RESOURCE_NOT_FOUND


async def test_personal_search_never_shows_the_system_folder(zone_data_root: Path) -> None:
    personal = Tree("personal", zone_data_root / "personal_drive" / AGENT)
    personal.put(".touka/catalog.json", "needle\n")
    personal.put("a.txt", "needle\n")
    assert _rows(await personal.grep("needle")) == ["a.txt:1: needle"]
    assert ".touka" not in await personal.find("*.json")
    for path in (".touka", ".TOUKA", ".Touka/catalog.json"):
        assert "not searched" in _refused(await personal.grep("needle", path=path))


# --- 上限與翻頁 -------------------------------------------------------------


async def test_pages_cover_every_match_exactly_once(tree: Tree) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        tree.put(name, "needle\n" * 7)
    everything = _rows(await tree.grep("needle", limit=200))
    assert len(everything) == 21
    paged: list[str] = []
    for offset in (0, 8, 16):
        page = await tree.grep("needle", limit=8, offset=offset)
        assert (f"offset={offset + 8}" in page) == (offset < 16)
        paged += _rows(page)
    assert paged == everything


async def test_a_page_stays_under_what_the_model_is_shown(tree: Tree) -> None:
    """超過給模型的上限會被砍中間，翻頁也拿不回來：快滿時先停，並說從哪裡接。"""
    tree.put("a.txt", ("needle " + "x" * 140 + "\n") * 200)
    tree.put("b.txt", ("needle " + "x" * 140 + "\n") * 200)
    for context in (0, 5):
        page = await tree.grep("needle", limit=200, context=context, glob="a.txt")
        rest = await tree.grep("needle", limit=200, context=context)
        assert len(page) < 36_000
        assert len(rest) < 36_000
        assert "offset=" in rest, context
        shown = sum(line.startswith(("a.txt:", "b.txt:")) for line in _rows(rest))
        assert f"offset={shown})" in rest, context
        assert shown < 200, context  # 是快滿了才停，不是筆數到了


async def test_pages_with_context_show_every_match_exactly_once(tree: Tree) -> None:
    """相鄰的命中分在兩頁時，另一頁的那幾行只能是前後文（``-``），不能再算一次命中。"""
    tree.put("a.txt", "".join(f"needle {n}\n" for n in range(1, 8)) + "end\n")
    whole = _rows(await tree.grep("needle", context=2))
    assert whole == [*(f"a.txt:{n}: needle {n}" for n in range(1, 8)), "a.txt-8- end"]
    first = _rows(await tree.grep("needle", context=2, limit=2))
    assert first == [
        "a.txt:1: needle 1", "a.txt:2: needle 2", "a.txt-3- needle 3", "a.txt-4- needle 4",
    ]
    second = _rows(await tree.grep("needle", context=2, limit=2, offset=2))
    assert second == [
        "a.txt-1- needle 1", "a.txt-2- needle 2", "a.txt:3: needle 3", "a.txt:4: needle 4",
        "a.txt-5- needle 5", "a.txt-6- needle 6",
    ]


async def test_find_pages_and_shows_sizes(tree: Tree) -> None:
    for n in range(5):
        tree.put(f"f{n}.txt", "x" * (n + 1))
    first = await tree.find("*.txt", limit=3)
    assert first.startswith("Found 3+ files")
    assert "- f0.txt (1 bytes)" in first
    assert "offset=3" in first
    rest = await tree.find("*.txt", limit=3, offset=3)
    assert "- f4.txt (5 bytes)" in rest
    assert "offset=" not in rest


@pytest.mark.parametrize(
    "args", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"context": 6}, {"limit": "many"}]
)
async def test_numbers_out_of_range_are_refused(tree: Tree, args: dict[str, Any]) -> None:
    tree.put("a.txt", "needle\n")
    assert next(iter(args)) in _refused(await tree.grep("needle", **args))


async def test_whole_number_text_is_accepted(tree: Tree) -> None:
    tree.put("a.txt", "needle\nneedle\n")
    assert len(_rows(await tree.grep("needle", limit="1"))) == 1


def test_a_single_file_is_looked_at_through_the_proxy_first(tmp_path: Path) -> None:
    """讀不到狀態的檔（Linux 的權限）由 proxy 先修好，不然單一個檔會被當成資料夾走訪."""
    (tmp_path / "a.txt").write_bytes(b"x")
    looked: list[str] = []
    proxy = SimpleNamespace(ensure_no_links=looked.append)
    area = cfo._SearchArea(str(tmp_path), "a.txt", frozenset(), proxy, False)
    assert area.is_file
    assert str(tmp_path.resolve() / "a.txt") in looked
