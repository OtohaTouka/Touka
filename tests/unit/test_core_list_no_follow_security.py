"""列檔案（``core_list``）沒有 proxy 時（專案工具）也不跟隨連結（ADR-0332）.

舊的備用寫法先問「是不是連結」，再用會跟隨連結的 ``is_dir``／``iterdir``：問完之後那一項被換成
連結，就會列出根外面的名稱。現在和經 proxy 的列法一樣，走訪本身不跟隨（lstat 判種類、開資料夾
不跟隨），代理人資料夾剪掉，排版也是同一份。全部在 pytest ``tmp_path`` 裡。
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.tools import core_file_ops as cfo
from memory_server.utils import no_follow
from memory_server.utils.no_follow import LINK_NOT_FOLLOWED, WalkEntry, WalkReport
from memory_server.utils.zone_paths import Anchor, agent_root
from src.services.resource_manager import resource_manager

if sys.platform == "win32":
    import _winapi

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def _make_dir_link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        _winapi.CreateJunction(str(target), str(link))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """專案根：``sub/notes.txt``、四層深的資料夾、隱藏名稱、指向根外面的連結 ``peek``."""
    base = tmp_path.resolve()
    root, outside = base / "project", base / "outside"
    (root / "sub" / "a" / "b" / "c").mkdir(parents=True)
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / ".git").mkdir()
    outside.mkdir()
    (root / "sub" / "notes.txt").write_text("inside\n", encoding="utf-8")
    (root / "sub" / "a" / "b" / "c" / "deep.txt").write_text("deep\n", encoding="utf-8")
    (outside / "guard.py").write_text("SECRET = 1\n", encoding="utf-8")
    _make_dir_link(root / "peek", outside)
    return root


async def test_a_link_the_check_missed_is_still_not_entered(project, monkeypatch):
    """「是不是連結」問完之後才換成連結（這裡讓問的結果一律是「不是」）：走訪本身照樣不進入."""
    monkeypatch.setattr(cfo, "is_link", lambda _path: False, raising=False)
    listing = await cfo.core_list("", str(project), max_depth=3)
    assert f"peek {LINK_NOT_FOLLOWED}" in listing
    assert "guard.py" not in listing
    assert "notes.txt" in listing


@pytest.mark.parametrize("depth", [1, 2, 4])
async def test_listing_without_a_proxy_is_the_same_as_through_the_proxy(project, depth):
    """兩條路同一種結果：同樣隱藏、同樣的深度上限與連結標示（只有第一行的標題不同）."""
    direct = await cfo.core_list("", str(project), max_depth=depth)
    proxied = await cfo.core_list(
        "", str(project), max_depth=depth, resource_proxy=resource_manager
    )
    assert direct.splitlines()[1:] == proxied.splitlines()[1:]
    assert "node_modules" not in direct and ".git" not in direct


# --- 列太多的時候（2026-12-23） ---------------------------------------------


@pytest.fixture(params=["direct", "proxy", "personal"])
def listing(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Path, Any]:
    """（資料夾, 列它的函式）：專案、字串路徑經 proxy、個人空間三條路."""
    if request.param == "personal":
        root = request.getfixturevalue("zone_data_root") / "personal_drive" / "ListAgent"
        place, proxy = agent_root(Anchor.PERSONAL_DRIVE, "ListAgent"), resource_manager
    else:
        root = tmp_path.resolve() / "many"
        place, proxy = str(root), resource_manager if request.param == "proxy" else None
    root.mkdir(parents=True)

    async def run(depth: int = 3) -> list[str]:
        return (await cfo.core_list("", place, max_depth=depth, resource_proxy=proxy)).splitlines()

    return root, run


async def test_a_long_listing_stops_and_says_so(listing, monkeypatch):
    root, run = listing
    monkeypatch.setattr(no_follow, "MAX_LIST_ENTRIES", 4)
    (root / "a").mkdir()
    (root / "a" / "1.txt").touch()
    (root / "top.txt").touch()
    (root / "z").mkdir()
    exact = await run()  # 剛好四項
    assert exact[1:] == ["├── a/", "│   └── 1.txt", "├── top.txt", "└── z/", "    └── (empty)"]
    (root / "z" / "2.txt").touch()
    (root / "z" / "3.txt").touch()
    # 停在 z 裡面：不能說它是空的，上面那一層後面可能也還有
    assert (await run())[1:] == [
        "├── a/", "│   └── 1.txt", "├── top.txt", "├── z/", "│   └── ...", "└── ...",
        no_follow.LIST_CUT_NOTE.format(limit=4),
    ]  # fmt: skip


async def test_every_level_above_the_cut_says_it_may_have_more(listing, monkeypatch):
    """第一個資料夾就用完名額：後面的 src/ 沒列到，不能看起來像沒有."""
    root, run = listing
    monkeypatch.setattr(no_follow, "MAX_LIST_ENTRIES", 5)
    (root / "assets" / "img").mkdir(parents=True)
    for number in range(9):
        (root / "assets" / "img" / f"{number}.png").touch()
    (root / "src").mkdir()
    (root / "zz.md").touch()
    assert (await run())[1:] == [
        "├── assets/", "│   ├── img/", "│   │   ├── 0.png", "│   │   ├── 1.png",
        "│   │   └── ...", "│   └── ...", "├── zz.md", "└── ...",
        no_follow.LIST_CUT_NOTE.format(limit=5),
    ]  # fmt: skip
    assert "depth" in no_follow.LIST_CUT_NOTE
    assert "├── src/" in await run(1)  # 照說明做就看得到


async def test_a_long_listing_does_not_walk_the_rest(listing, monkeypatch):
    root, run = listing
    for folder in range(20):
        (root / f"{folder:02}").mkdir()
        (root / f"{folder:02}" / "x.txt").touch()
    monkeypatch.setattr(no_follow, "MAX_LIST_ENTRIES", 3)
    opened: list[str] = []
    for tree in (no_follow._PathTree, no_follow._FdTree):
        real = tree.open_dir

        def spy(self: Any, holder: Any, name: str, *rest: Any, _real: Any = real) -> Any:
            opened.append(name)
            return _real(self, holder, name, *rest)

        monkeypatch.setattr(tree, "open_dir", spy)
    lines = await run()
    assert opened == ["00", "01"]
    assert lines[-1] == no_follow.LIST_CUT_NOTE.format(limit=3)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 不留資料夾的 fd")
async def test_a_stopped_listing_leaves_no_folder_open(listing, monkeypatch):
    root, run = listing
    (root / "a" / "b" / "c").mkdir(parents=True)
    monkeypatch.setattr(no_follow, "MAX_LIST_ENTRIES", 1)
    before = set(os.listdir("/proc/self/fd"))
    await run()
    assert len(set(os.listdir("/proc/self/fd")) - before) == 0


def test_the_walk_is_closed_as_soon_as_the_listing_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(no_follow, "MAX_LIST_ENTRIES", 1)
    closed: list[bool] = []

    def walk() -> Iterator[WalkEntry]:
        try:
            for name in "abc":
                yield WalkEntry((name,), "file", tmp_path.stat())
        finally:
            closed.append(True)

    kept = walk()  # 還有人拿著它，也要關掉
    no_follow.list_tree(kept, WalkReport(), frozenset(), 2)
    assert closed == [True]


async def test_listing_does_not_block_other_requests(listing, monkeypatch):
    root, run = listing
    (root / "a.txt").touch()
    threads: list[int] = []
    render = no_follow.render_tree

    def slow(*args: Any) -> list[str]:
        threads.append(threading.get_ident())
        time.sleep(0.2)
        return render(*args)

    monkeypatch.setattr(no_follow, "render_tree", slow)
    async with asyncio.timeout(5):
        task = asyncio.create_task(run())
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.01)
            ticks += 1
    assert ticks > 5 and threading.get_ident() not in threads
