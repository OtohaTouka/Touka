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
from src.utils.tool_result_cap import MAX_TOOL_RESULT_CHARS

if TYPE_CHECKING:
    from pathlib import Path

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0\1\2\3" * 8).decode()
SOUL = AgentIdentity.for_role(agent_id="DocumentAgent", role="Owner")


def make_pdf(*pages: str) -> bytes:
    """手寫的最小 PDF：每頁一行字，空字串是沒有字的頁."""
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
            f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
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


async def _read(name: str, box: ToolImages | None = None, **extra: Any) -> str:
    return await file_verbs.verb_read(
        scope="project", path=name, session_id="chat-1", project_id="p1",
        identity=SOUL, agent_id=SOUL.agent_id, _tool_images=box, **extra,
    )  # fmt: skip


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
    writer, out = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf("secret")))), io.BytesIO()
    writer.encrypt("pw", algorithm="RC4-128")
    writer.write(out)
    (project / "locked.pdf").write_bytes(out.getvalue())
    assert "is encrypted" in await _read("locked.pdf")


async def test_a_file_that_is_too_large_is_not_parsed(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    spawn = AsyncMock()
    monkeypatch.setattr(document_text, "spawn_exec", spawn)
    monkeypatch.setattr(document_text, "MAX_DOCUMENT_BYTES", 10)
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
