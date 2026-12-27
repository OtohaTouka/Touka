"""``read`` 讀 PDF 與 notebook（ADR-0363 PR 3b）：抽字、翻頁、壞檔與存心做的檔.

全部 sandbox：檔案在 ``tmp_path``；PDF 由測試自己組，抽字真的開一個行程。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from pypdf import PdfReader, PdfWriter
from src.models.identity import AgentIdentity
from src.services import document_text
from src.services.tool_images import ToolImages
from src.tools import file_verbs
from src.tools import project_tools as pt
from src.utils import document_child
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS

if TYPE_CHECKING:
    from pathlib import Path

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0\1\2\3" * 8).decode()
SOUL = AgentIdentity.for_role(agent_id="DocumentAgent", role="Owner")


BROKEN = "broken"


def make_pdf(*pages: str) -> bytes:
    """手寫的最小 PDF：每頁一行字，空字串是沒有字的頁，``BROKEN`` 是解不開的頁."""
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(len(pages)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for n, text in enumerate(pages):
        body = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET" if text else ""
        objects += [
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * n} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>",
            f"<< /Length {len(body)} {'/Filter /Odd ' if text == BROKEN else ''}>>\n"
            f"stream\n{body}\nendstream",
        ]
    out, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{content}\nendobj\n".encode()
    table = "".join(f"{at:010d} 00000 n \n" for at in offsets)
    size = len(objects) + 1
    return out + (
        f"xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n"
    ).encode()


def make_notebook(*cells: dict[str, Any]) -> bytes:
    return json.dumps({"cells": list(cells), "nbformat": 4, "metadata": {}}).encode()


CODE = {
    "cell_type": "code",
    "source": ["x = 1\n", "x"],
    "outputs": [
        {"output_type": "stream", "name": "stdout", "text": ["hello\n"]},
        {"output_type": "execute_result", "data": {"text/plain": "1", "image/png": PNG + "\n"}},
        {"output_type": "error", "ename": "E", "traceback": ["\x1b[31mBoom\x1b[0m", "line 2"]},
    ],
}


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "project"
    root.mkdir()
    found = SimpleNamespace(root=str(root), agent=True, reason=None)
    monkeypatch.setattr(pt, "check_project_root", AsyncMock(return_value=found))
    return root


async def _call(verb: Any, name: str, **extra: Any) -> str:
    return await verb(
        scope="project", path=name, session_id="chat-1", project_id="p1",
        identity=SOUL, agent_id=SOUL.agent_id, **extra,
    )  # fmt: skip


async def _read(name: str, box: ToolImages | None = None, **extra: Any) -> str:
    return await _call(file_verbs.verb_read, name, _tool_images=box, **extra)


def _locked(user_password: str) -> bytes:
    writer, out = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf("secret")))), io.BytesIO()
    writer.encrypt(user_password, "owner", algorithm="RC4-128")
    writer.write(out)
    return out.getvalue()


# --- PDF --------------------------------------------------------------------


async def test_a_pdf_is_read_as_text_page_by_page(project: Path):
    (project / "a.pdf").write_bytes(make_pdf("first page", "", "third page"))
    shown = await _read("a.pdf")
    assert "pages 1 to 3 of 3" in shown
    assert "[Page 1]\nfirst page" in shown
    assert "[Page 2]\n(no text: it may be a picture or a scan)" in shown
    assert "[Page 3]\nthird page" in shown
    assert "Read again" not in shown


async def test_only_the_pages_asked_for(project: Path):
    (project / "a.pdf").write_bytes(make_pdf("first", "second", "third"))
    shown = await _read("a.pdf", pages="2")
    assert "second" in shown
    assert "first" not in shown
    assert "third" not in shown
    assert 'pages="3-3"' in shown
    assert "page 9 does not exist" in await _read("a.pdf", pages="9-10")


async def test_at_most_twenty_pages_at_a_time(project: Path):
    (project / "a.pdf").write_bytes(make_pdf(*(f"p{n}" for n in range(1, 26))))
    for asked in (None, "1-25"):
        shown = await _read("a.pdf", pages=asked)
        assert "pages 1 to 20 of 25" in shown
        assert 'pages="21-25"' in shown


async def test_long_pages_stop_before_the_result_is_cut_in_the_middle(project: Path):
    """超過給模型的上限會被砍掉中間，接著看也拿不回來."""
    (project / "a.pdf").write_bytes(make_pdf(*(["x" * 15_000] * 4)))
    shown = await _read("a.pdf")
    assert "pages 1 to 2 of 4" in shown
    assert len(shown) < MAX_TOOL_RESULT_CHARS


@pytest.mark.parametrize("pages", ["0", "5-2", "a", "1,3", "-3", "1-2-3", [1, 2]])
async def test_a_bad_range_says_how_to_write_it(project: Path, pages: object):
    (project / "a.pdf").write_bytes(make_pdf("one"))
    assert await _read("a.pdf", pages=pages) == document_text.BAD_RANGE


async def test_damaged_and_encrypted_files_say_so(project: Path):
    (project / "bad.pdf").write_bytes(b"%PDF-1.4 nothing here")
    assert "could not be read as a PDF" in await _read("bad.pdf")
    (project / "locked.pdf").write_bytes(_locked("pw"))
    assert "is encrypted" in await _read("locked.pdf")


async def test_a_pdf_that_only_forbids_printing_can_be_read(project: Path):
    (project / "a.pdf").write_bytes(_locked(""))
    assert "[Page 1]\nsecret" in await _read("a.pdf")


async def test_one_broken_page_does_not_hide_the_others(project: Path):
    (project / "a.pdf").write_bytes(make_pdf("first", BROKEN, "third"))
    shown = await _read("a.pdf")
    assert "[Page 1]\nfirst\n[Page 2]\n(this page could not be read)\n[Page 3]\nthird" in shown


async def test_a_page_that_is_too_long_says_so(project: Path):
    (project / "a.pdf").write_bytes(make_pdf("x" * 50_000, "second"))
    shown = await _read("a.pdf")
    assert "Only the first 36000 of 50000 characters of this page are shown" in shown
    assert 'pages="2-2"' in shown
    assert len(shown) < MAX_TOOL_RESULT_CHARS


async def test_control_characters_are_left_out(project: Path):
    (project / "a.pdf").write_bytes(make_pdf("a\\000b\\033[31mc"))
    assert "[Page 1]\nabc" in await _read("a.pdf")


@pytest.mark.parametrize("name", ["notes.md", "upload.py", "a.ipynb"])
async def test_a_text_file_that_mentions_pdf_is_still_text(project: Path, name: str):
    (project / name).write_text("a PDF starts with %PDF-1.7\n", encoding="utf-8")
    assert "starts with %PDF-1.7" in await _read(name)


async def test_junk_before_the_header_of_a_pdf_is_allowed(project: Path):
    (project / "a.PDF").write_bytes(b"\r\n" + make_pdf("first"))
    assert "[Page 1]\nfirst" in await _read("a.PDF")


async def test_a_pdf_in_the_personal_space(zone_data_root: Path):
    folder = zone_data_root / "personal_drive" / SOUL.agent_id
    folder.mkdir(parents=True)
    (folder / "a.pdf").write_bytes(make_pdf("first"))
    shown = await file_verbs.verb_read(
        scope="personal", path="a.pdf", identity=SOUL, agent_id=SOUL.agent_id
    )
    assert "[Page 1]\nfirst" in shown


async def test_only_two_at_the_same_time(monkeypatch: pytest.MonkeyPatch):
    running: list[int] = []
    most: list[int] = []

    async def extract(*_args: object) -> dict[str, Any]:
        running.append(1)
        most.append(len(running))
        await asyncio.sleep(0.01)
        running.pop()
        return {"total": 1, "texts": [["one", 3]]}

    monkeypatch.setattr(document_text, "_extract", extract)
    # 排過隊的 Semaphore 會綁在那個事件迴圈上：用自己的，不影響別的測試
    slots = asyncio.Semaphore(document_text._SLOTS._value)
    monkeypatch.setattr(document_text, "_SLOTS", slots)
    # 直接叫抽字：經檔案工具讀同一個檔會一個一個來，就看不出這裡的上限
    raw = make_pdf("one")
    await asyncio.gather(*(document_text.pdf_pages("a.pdf", raw, None) for _ in range(6)))
    assert max(most) == 2


@pytest.mark.parametrize(("busy", "from_web"), [("_SLOTS", True), ("_WEB_SLOTS", False)])
async def test_web_and_local_files_do_not_wait_for_each_other(
    monkeypatch: pytest.MonkeyPatch, busy: str, from_web: bool
):
    async def extract(*_args: object) -> dict[str, Any]:
        return {"total": 1, "texts": [["one", 3]]}

    monkeypatch.setattr(document_text, "_extract", extract)
    monkeypatch.setattr(document_text, busy, asyncio.Semaphore(0))  # 那一邊全部占滿
    reading = document_text.pdf_pages("a.pdf", make_pdf("one"), None, from_web=from_web)
    assert "one" in await asyncio.wait_for(reading, 5)


def test_the_process_limits_itself_and_outlives_the_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """太慢的由呼叫端說太慢：CPU 上限先到的話，會被說成檔案壞了."""
    limits: dict[str, tuple[int, int]] = {}
    system = SimpleNamespace(RLIMIT_AS="memory", RLIMIT_CPU="cpu", setrlimit=limits.__setitem__)
    monkeypatch.setattr(document_child, "resource", system)
    monkeypatch.setattr(document_child.sys, "argv", ["child", "pdf", "1", "1", "100"])
    source = SimpleNamespace(buffer=io.BytesIO(make_pdf("one")))
    monkeypatch.setattr(document_child.sys, "stdin", source)
    document_child.main()
    assert json.loads(capsys.readouterr().out) == {"total": 1, "texts": [["one", 3]]}
    assert limits["memory"] == (1024**3, 1024**3)
    assert limits["cpu"][0] > document_text.PDF_SECONDS


async def test_a_file_that_is_too_large_is_not_parsed(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    spawn = AsyncMock()
    monkeypatch.setattr(document_text, "spawn_exec", spawn)
    monkeypatch.setattr(document_text, "MAX_PDF_BYTES", 10)
    (project / "a.pdf").write_bytes(make_pdf("one"))
    assert "is larger than" in await _read("a.pdf")
    spawn.assert_not_called()


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Any]:
    """抽字的行程卡住不結束；回傳開過的行程."""
    child = tmp_path / "stuck.py"
    child.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    started: list[Any] = []
    real = document_text.spawn_exec

    async def spawn(*args: Any, **kwargs: Any) -> Any:
        started.append(await real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(document_text, "_CHILD", child)
    monkeypatch.setattr(document_text, "spawn_exec", spawn)
    return started


async def test_a_file_that_takes_forever_is_given_up(
    project: Path, monkeypatch: pytest.MonkeyPatch, stuck: list[Any]
):
    monkeypatch.setattr(document_text, "PDF_SECONDS", 0.5)
    (project / "a.pdf").write_bytes(make_pdf("one"))
    assert "Try fewer pages" in await _read("a.pdf")
    assert stuck[0].returncode is not None


async def test_stopping_the_read_ends_the_process(project: Path, stuck: list[Any]):
    (project / "a.pdf").write_bytes(make_pdf("one"))
    reading = asyncio.create_task(_read("a.pdf"))
    async with asyncio.timeout(10):
        while not stuck:
            await asyncio.sleep(0.01)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
    assert stuck[0].returncode is not None


# --- notebook ---------------------------------------------------------------


async def test_a_notebook_is_shown_cell_by_cell_with_its_pictures(project: Path):
    markdown = {"cell_type": "markdown", "source": "# Title"}
    (project / "a.ipynb").write_bytes(make_notebook(markdown, CODE))
    box = ToolImages(visible=True)
    shown = await _read("a.ipynb", box)
    assert "cells 1 to 2 of 2" in shown
    assert "[Cell 1, markdown]\n# Title" in shown
    assert "[Cell 2, code]\nx = 1\nx\n[Output]\nhello" in shown
    assert "Boom\nline 2" in shown
    assert "\x1b" not in shown
    assert PNG not in shown
    assert [image.data for image in box.items] == [PNG]
    assert "[image not shown]" in await _read("a.ipynb")


async def test_a_long_notebook_says_where_to_go_on(project: Path):
    cells = [{"cell_type": "markdown", "source": f"c{n}" + "x" * 15_000} for n in range(1, 5)]
    (project / "a.ipynb").write_bytes(make_notebook(*cells))
    shown = await _read("a.ipynb")
    assert "cells 1 to 2 of 4" in shown
    assert 'pages="3-4"' in shown
    assert "c3x" in await _read("a.ipynb", pages="3")
    assert "cell 9 does not exist" in await _read("a.ipynb", pages="9")


async def test_pictures_of_a_cell_that_is_not_shown_are_not_sent(project: Path):
    long = {"cell_type": "markdown", "source": "x" * 35_990}
    (project / "a.ipynb").write_bytes(make_notebook(long, CODE))
    box = ToolImages(visible=True)
    assert "cells 1 to 1 of 2" in await _read("a.ipynb", box)
    assert box.items == []


async def test_a_cell_that_is_too_long_says_so(project: Path):
    (project / "a.ipynb").write_bytes(
        make_notebook({"cell_type": "code", "source": "x" * 50_000})
    )
    shown = await _read("a.ipynb")
    assert "characters of this cell are shown. view_range shows the file itself.)" in shown
    assert len(shown) < MAX_TOOL_RESULT_CHARS


async def test_many_small_cells_stay_under_the_limit(project: Path):
    (project / "a.ipynb").write_bytes(make_notebook(*[{"cell_type": "code", "source": ""}] * 3_000))
    assert len(await _read("a.ipynb")) < MAX_TOOL_RESULT_CHARS


async def test_outputs_that_cannot_be_shown_are_mentioned(project: Path):
    cell = {
        "cell_type": "code", "source": "", "outputs": [
            {"output_type": "error", "ename": "KeyError", "evalue": "x", "traceback": []},
            {"output_type": "display_data", "data": {"text/html": "<b>hi</b>"}},
        ],
    }  # fmt: skip
    (project / "a.ipynb").write_bytes(make_notebook(cell))
    shown = await _read("a.ipynb")
    assert "KeyError: x" in shown
    assert "[output not shown: text/html]" in shown


async def test_an_empty_notebook_is_not_a_failure(project: Path):
    (project / "a.ipynb").write_bytes(make_notebook())
    shown = await _read("a.ipynb")
    assert "without cells" in shown
    assert not shown.startswith("Error")


async def test_a_notebook_that_is_too_large_is_not_parsed(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(document_text, "MAX_NOTEBOOK_BYTES", 10)
    (project / "a.ipynb").write_bytes(make_notebook(CODE))
    assert "too large to show cell by cell" in await _read("a.ipynb")
    assert "x = 1" in await _read("a.ipynb", view_range=[1, 5])


async def test_reading_a_notebook_counts_as_having_seen_it(project: Path):
    """寫好、被指令改過、讀一次就能再寫；只用格子讀過、之後被改的不覆寫."""
    path = project / "a.ipynb"
    await _call(file_verbs.verb_write, "a.ipynb", content=make_notebook().decode())
    path.write_bytes(make_notebook(CODE))
    assert "was changed since" in await _call(file_verbs.verb_write, "a.ipynb", content="{}")
    await _read("a.ipynb", pages="nonsense")
    assert "was changed since" in await _call(file_verbs.verb_write, "a.ipynb", content="{}")
    await _read("a.ipynb")
    path.write_bytes(make_notebook(CODE, CODE))
    assert "was changed since" in await _call(file_verbs.verb_write, "a.ipynb", content="{}")
    await _read("a.ipynb")
    await _call(file_verbs.verb_write, "a.ipynb", content="{}")
    assert path.read_bytes() == b"{}"


async def test_a_huge_output_does_not_hide_the_rest(project: Path):
    noisy = {"cell_type": "code", "source": "", "outputs": [{"text": "y" * 50_000}]}
    (project / "a.ipynb").write_bytes(make_notebook(noisy, CODE))
    shown = await _read("a.ipynb")
    assert "the rest of this output is not shown" in shown
    assert "x = 1" in shown


async def test_with_line_numbers_a_notebook_is_the_file_itself(project: Path):
    """要改 notebook 得先看到檔案裡真正的字."""
    raw = make_notebook(CODE)
    (project / "a.ipynb").write_bytes(raw)
    assert raw.decode() in await _read("a.ipynb", view_range=[1, 5])


@pytest.mark.parametrize(
    "raw",
    [b"not json", b"[]", b'{"cells": 3}', b'{"cells": [1]}', b"{}", b"[" * 100_000],
    ids=["text", "list", "number", "odd-cell", "empty", "deep"],
)
async def test_a_broken_notebook_is_read_as_plain_text(project: Path, raw: bytes):
    (project / "a.ipynb").write_bytes(raw)
    assert raw.decode() in await _read("a.ipynb")


async def test_odd_values_inside_a_notebook_do_not_break_the_read(project: Path):
    odd = {
        "cell_type": None, "source": 5,
        "outputs": [1, {"data": 7}, {"output_type": "error", "traceback": [1]}, {"text": "\ud800"}],
    }  # fmt: skip
    (project / "a.ipynb").write_bytes(make_notebook(odd))
    shown = await _read("a.ipynb")
    assert "cells 1 to 1 of 1" in shown
    shown.encode("utf-8")  # 半個代理字元會讓之後存檔、送出都失敗
