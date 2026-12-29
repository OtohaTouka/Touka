"""技能目錄的兩份檔（範本與這台自己的），真的放進資料夾給產品讀（ADR-0074）."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING

from src.config import get_config_dir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

TEMPLATE = "skill_catalog.json.example"
LOCAL = "skill_catalog.json"


def put_catalogs(folder: Path, *, template: object = None, local: object = None) -> None:
    """清單就包成 ``{"catalog": …}``，字串原樣寫；沒給的不放。"""
    for name, content in ((TEMPLATE, template), (LOCAL, local)):
        if content is not None:
            text = content if isinstance(content, str) else json.dumps({"catalog": content})
            (folder / name).write_text(text, encoding="utf-8")


@contextmanager
def empty_config_catalogs() -> Iterator[Path]:
    """沙盒的設定資料夾整批測試共用：先收起裡面的目錄檔，用完放回原樣。"""
    folder = get_config_dir()
    paths = [folder / TEMPLATE, folder / LOCAL]
    before = {path: path.read_bytes() for path in paths if path.exists()}
    try:
        for path in paths:
            path.unlink(missing_ok=True)
        yield folder
    finally:
        for path in paths:
            path.unlink(missing_ok=True)
        for path, content in before.items():
            path.write_bytes(content)
