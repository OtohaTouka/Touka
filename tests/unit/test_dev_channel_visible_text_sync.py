"""開發者通道設定頁的看不見字元規則要和後端、命令列小工具一致（ADR-0335 PR 2）.

前端是 TypeScript，沒辦法匯入；這裡讀 ``ToukaChat/src/lib/visible_text.ts`` 的原始碼比對。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from src.models.dev_channel import ANNOUNCEMENT_ALLOWED_SPACING
from src.utils.hidden_text import HIDDEN_CATEGORIES

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ToukaChat" / "src" / "lib" / "visible_text.ts"
SCRIPT = ROOT / "scripts" / "dev_channel.py"
_spec = importlib.util.spec_from_file_location("dev_channel_cli_for_sync", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


def _source() -> str:
    return FRONTEND.read_text(encoding="utf-8")


def _array(name: str) -> str:
    match = re.search(rf"^const {name} = \[(.*?)\] as const;", _source(), re.S | re.M)
    assert match, name
    return match.group(1)


def test_frontend_categories_match_the_server() -> None:
    assert set(re.findall(r"'(\w\w)'", _array("HIDDEN_CATEGORIES"))) == set(HIDDEN_CATEGORIES)


def test_frontend_variation_selectors_match_the_cli() -> None:
    pairs = re.findall(r"\[(0x[0-9a-f]+), (0x[0-9a-f]+)\]", _array("VARIATION_SELECTORS"))
    ranges = [range(int(start, 16), int(end, 16) + 1) for start, end in pairs]
    assert ranges == list(cli._VARIATION_SELECTORS)


def test_frontend_announcement_spacing_matches_the_server() -> None:
    match = re.search(r"export const ANNOUNCEMENT_KEEP = '(.*?)';", _source())
    assert match
    assert match.group(1).encode().decode("unicode_escape") == ANNOUNCEMENT_ALLOWED_SPACING
