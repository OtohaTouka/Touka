"""讀一份之後會再寫回去的設定（ADR-0361）.

讀不出來時不能當成空的：接著整份寫回，原本的金鑰與設定就沒了。三種結果要分清楚——

- 沒有檔：當成空的。看不到時隔一下再看才信；看到之後一直讀不到的算暫時讀不到。
- 內容壞了（不是 JSON、最外層不是物件、主要的欄位形狀不對）：``CONFIG_UNREADABLE``，要人修。
- 暫時讀不到（沒有權限、被占用）：``PERSISTENCE_ERROR``，檔案可能好好的，稍後再試。

形狀檢查只擋「現在就會出錯」或「存檔會蓋掉資料」的情況；讀得進來的照樣要讀得進來。錯誤只說
哪個檔、哪個位置，不帶檔案內容（裡面有金鑰）。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.core.exceptions import ErrorCode, ToukaException
from src.services.resource_manager import resource_manager
from src.utils.atomic_file import read_again, really_missing

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pydantic import ValidationError

logger = logging.getLogger(__name__)

TOP_LEVEL = "top level"
"""最外層就不對時的位置。"""
MAX_PAGE_DEPTH = 64
"""設定頁送得出去的最大巢狀層數；真的設定只有幾層。"""
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")  # 半個字元：轉不成 UTF-8，回應送不出去


class BadShapeError(ValueError):
    """主要欄位的形狀不對；``where`` 是位置（例如 ``connections[1].url``），不帶內容."""

    def __init__(self, where: str) -> None:
        super().__init__(where)
        self.where = where


def place(parts: Sequence[str | int]) -> str:
    """位置的寫法：``("connections", 1, "url")`` → ``connections[1].url``."""
    text = ""
    for part in parts:
        text += f"[{part}]" if isinstance(part, int) else f".{part}"
    return text.removeprefix(".")


def first_problem(error: ValidationError) -> tuple[str, str]:
    """第一個錯誤的位置與類型；``msg``、``input`` 會帶原值，不能拿來顯示或記錄."""
    found = error.errors(include_url=False, include_context=False, include_input=False)[0]
    return place(found["loc"]), found["type"]


def _label(path: Path | str) -> str:
    """紀錄裡怎麼稱呼一個檔：帶上一層資料夾，才看得出是哪一個靈魂或模型的 ``config.json``."""
    return "/".join(Path(path).parts[-2:])


def unreadable(path: Path | str, where: str) -> ToukaException:
    """固定的「這個檔的內容讀不懂」錯誤."""
    logger.warning("AUDIT: %s cannot be understood (%s)", _label(path), where)
    return ToukaException(ErrorCode.CONFIG_UNREADABLE, file=Path(path).name, where=where)


def read_for_update(
    path: Path | str, check: Callable[[dict[str, Any]], object] | None = None
) -> dict[str, Any]:
    """讀出整份設定；``check`` 看主要欄位的形狀，不對就丟 ``BadShapeError``."""
    try:
        if really_missing(Path(path), resource_manager.exists):
            return {}
        text = read_again(resource_manager.read_file_text, path)
    except UnicodeDecodeError:
        raise unreadable(path, TOP_LEVEL) from None
    except OSError as exc:
        logger.warning("AUDIT: %s exists but cannot be read; leaving it alone", _label(path))
        raise ToukaException(ErrorCode.PERSISTENCE_ERROR) from exc
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise unreadable(path, f"line {exc.lineno}, column {exc.colno}") from None
    except (ValueError, RecursionError):
        raise unreadable(path, TOP_LEVEL) from None
    if not isinstance(document, dict):
        raise unreadable(path, TOP_LEVEL)
    if check is not None:
        try:
            check(document)
        except BadShapeError as exc:
            raise unreadable(path, exc.where) from None
    return document


def set_aside(path: Path | str) -> None:
    """要重建之前，先把壞掉的檔留成 ``<檔名>.bak``."""
    broken = Path(path)
    resource_manager.copy_file(broken, broken.with_name(f"{broken.name}.bak"))


def read_or_start_over(path: Path | str) -> dict[str, Any]:
    """給壞了也要能繼續用的檔：內容讀不懂時先留 ``.bak`` 再從空的開始；暫時讀不到照樣丟例外."""
    try:
        return read_for_update(path)
    except ToukaException as exc:
        if exc.code is not ErrorCode.CONFIG_UNREADABLE:
            raise
        set_aside(path)
        return {}


def read_for_page(path: Path | str) -> tuple[dict[str, Any], str | None]:
    """設定頁用：內容，和讀不出來的原因（靈魂與自訂模型共用）.

    ``broken``：內容壞了，頁面提醒後存檔就重建。``locked``：暫時打不開，檔案可能好好的，不給存。
    """
    try:
        document = read_for_update(path)
    except ToukaException as exc:
        return {}, "broken" if exc.code is ErrorCode.CONFIG_UNREADABLE else "locked"
    if _too_deep(document) or _LONE_SURROGATE.search(json.dumps(document, ensure_ascii=False)):
        logger.warning("AUDIT: %s cannot be sent to the page", _label(path))
        return {}, "broken"
    return document, None


def _too_deep(document: dict[str, Any]) -> bool:
    """巢狀深到回應轉不成 JSON：一份太深，整份清單都會送不出去."""
    level: list[Any] = [document]
    for _ in range(MAX_PAGE_DEPTH):
        inner = (item.values() if isinstance(item, dict) else item for item in level)
        level = [child for items in inner for child in items if isinstance(child, dict | list)]
        if not level:
            return False
    return True


def require_any_key(document: dict[str, Any], keys: Sequence[str]) -> None:
    """有內容卻沒有任何一個主要欄位（多半是打錯字）：照空的存回去會蓋掉它."""
    if document and not any(key in document for key in keys):
        raise BadShapeError(keys[0])


def mcp_servers(document: dict[str, Any]) -> dict[str, Any]:
    """``mcpServers`` 的條目；不是物件就丟 ``BadShapeError``。個別條目寫錯不在這裡擋."""
    servers = document.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise BadShapeError("mcpServers")
    return servers
