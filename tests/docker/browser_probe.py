"""開瀏覽器的那支程式：每做完一步就在目前的資料夾記一行，卡住或被殺掉時照樣知道停在哪.

``browser_check.py`` 把它和 ``page.html`` 複製進專案資料夾，用映像的 Python 執行。只匯入標準函式庫與
Playwright，不匯入專案程式。參數：第一個是要做什麼（``ACTIONS``），其餘原樣交給瀏覽器當旗標。

``progress.jsonl`` 每行一步：``step``、``at``（這個行程開始後幾秒，Python 開起來與匯入 Playwright 都
算在內）、``peak``（到那時為止，連瀏覽器在內整棵行程樹的記憶體、行程數與執行緒數各自的最大值），和那一步
自己的內容。做事時出的錯記成 ``error``；Playwright 自己開不起來或收尾時出的錯記成 ``driver_error``。
``peak.json`` 是同一份最大值，每看一次就更新：卡在某一步到被殺掉時，後來長到多大也看得到。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import sync_playwright

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page, Playwright

# Debian 的 /usr/bin/chromium-headless-shell 是外層小腳本，會多一個 shell 行程：直接開裡面的
CHROMIUM = "/usr/lib/chromium/chromium-headless-shell"
LAUNCH_MS = 30_000  # Playwright 預設等 180 秒，會先撞到檢查的上限，就拿不到它自己的錯誤
STEP_MS = 20_000
ERROR_ENDS = 10_000  # 錯誤太長時頭尾各留這麼多字：Playwright 的開頭有一大段是啟動瀏覽器的指令
WINDOW = {"width": 320, "height": 240}
WORDS = ("畫", "圖", " ")  # 兩個字與空白：畫成一樣就是沒有字型
SAMPLE_SECONDS = 0.2
PROC = Path("/proc")


class Tree(threading.Thread):
    """每 0.2 秒看一次自己開出來的整棵行程樹；看過的行程換了父行程也繼續算."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.peak = {"mb": 0, "processes": 0, "threads": 0, "container_threads": 0}
        self._ours = {os.getpid()}

    def run(self) -> None:
        while True:
            self.sample()
            time.sleep(SAMPLE_SECONDS)

    def sample(self) -> None:
        rows = {pid: row for pid in _pids() if (row := _status(pid)) is not None}
        while found := {
            pid for pid, row in rows.items()
            if pid not in self._ours and int(row["PPid"]) in self._ours
        }:
            self._ours |= found
        ours = {pid: rows[pid] for pid in self._ours if pid in rows}
        now = {
            "mb": sum(_kilobytes(pid, row) for pid, row in ours.items()) // 1024,
            "processes": len(ours),
            "threads": sum(int(row["Threads"]) for row in ours.values()),
            # 行程數的上限算整個容器的執行緒，別人留下的也算
            "container_threads": sum(int(row["Threads"]) for row in rows.values()),
        }
        self.peak = {name: max(self.peak[name], now[name]) for name in now}
        Path("peak.new").write_text(json.dumps(self.peak), encoding="utf-8")
        Path("peak.new").replace("peak.json")


def _pids() -> list[int]:
    return [int(one.name) for one in PROC.iterdir() if one.name.isdigit()] if PROC.is_dir() else []


def _status(pid: int) -> dict[str, str] | None:
    """``/proc/<pid>/status``；行程剛好結束了就是 None."""
    try:
        text = (PROC / str(pid) / "status").read_text("utf-8", "replace")
    except OSError:
        return None
    parts = (line.partition(":") for line in text.splitlines())
    row = {name: value.strip() for name, _, value in parts}
    return row if {"PPid", "Threads"} <= row.keys() else None


def _kilobytes(pid: int, row: dict[str, str]) -> int:
    """共用的部分均分（Pss），各行程加起來才不會重複算；讀不到就用 VmRSS（會偏高）."""
    try:
        text = (PROC / str(pid) / "smaps_rollup").read_text("utf-8", "replace")
    except OSError:
        text = ""
    pss = [line.split()[1] for line in text.splitlines() if line.startswith("Pss:")]
    return int(pss[0] if pss else row.get("VmRSS", "0 kB").split()[0])


TREE = Tree()


def seconds_alive() -> float | None:
    """這個行程已經開了幾秒：``/proc/self/stat`` 第 22 欄是開始的時刻；讀不到就是 None."""
    try:
        text = (PROC / "self" / "stat").read_text("utf-8", "replace")
    except OSError:
        return None
    started = int(text.rpartition(")")[2].split()[19])  # 名字裡可以有空白與括號，從它後面數
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    return round(now - started / os.sysconf("SC_CLK_TCK"), 2)


def note(step: str, **detail: object) -> None:
    entry = {"step": step, "at": seconds_alive(), "peak": TREE.peak, **detail}
    with Path("progress.jsonl").open("a", encoding="utf-8") as progress:
        progress.write(json.dumps(entry, ensure_ascii=False) + "\n")


def note_error(step: str, exc: Exception) -> None:
    text = str(exc)
    note(
        step, type=type(exc).__name__, error=text[:ERROR_ENDS],
        ending=text[ERROR_ENDS:][-ERROR_ENDS:], left_out=len(text[ERROR_ENDS:-ERROR_ENDS]),
    )


def use_page(page: Page) -> None:
    before = page.inner_text("#said")
    page.click("button")
    note("clicked", before=before, after=page.inner_text("#said"))
    page.screenshot(path="page.png")
    note("page_picture")
    for number, word in enumerate(WORDS):
        page.evaluate("word => say(word)", word)
        page.locator("#word").screenshot(path=f"word-{number}.png")
    note("words")


def draw_triangle(page: Page) -> None:
    note("webgl", **page.evaluate("triangle()"))


ACTIONS: dict[str, Callable[[Page], None]] = {
    "open": lambda page: None,
    "page": use_page,
    "webgl": draw_triangle,
}


def drive(playwright: Playwright, action: str, flags: list[str]) -> int:
    """開瀏覽器做完那件事；出錯就在這裡記下，不等 Playwright 收尾：它可能卡住，也可能自己又出錯."""
    try:
        browser = playwright.chromium.launch(
            executable_path=CHROMIUM, timeout=LAUNCH_MS, args=flags
        )
        note("launched", version=browser.version)
        page = browser.new_page(viewport=WINDOW)
        page.set_default_timeout(STEP_MS)
        page.goto("about:blank")
        page.screenshot(path="blank.png")
        note("first_picture")
        page.set_content(Path("page.html").read_text("utf-8"))
        note("title", title=page.title())
        ACTIONS[action](page)
        browser.close()
        note("closed")
    except Exception as exc:  # 什麼錯都要留下來：外面只看得到這個檔
        note_error("error", exc)
        return 1
    return 0


def main(action: str, flags: list[str]) -> int:
    TREE.start()
    try:
        with sync_playwright() as playwright:
            note("driver")
            code = drive(playwright, action, flags)
    except Exception as exc:
        note_error("driver_error", exc)
        return 1
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
