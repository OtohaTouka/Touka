"""工具帶回的圖（ADR-0363 PR 3a）：收下、交給模型、太多時換成一句話.

- ``ToolImages``：一次工具呼叫的收圖盒。``read`` 讀到圖、MCP 工具回圖時放進來；模型看不到圖就
  不收，直接告訴它。
- ``SentImages``：這一輪回覆已經放進請求的圖。每次呼叫模型都會重送全部，所以有張數和大小的上限。

圖只在這一輪回覆裡；工具紀錄、畫面事件和下一輪只有文字。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src.services.avatar_service import detect_image
from src.services.project_images import MAX_PROJECT_IMAGE_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

# 請求裡的上限（大小是 base64 後）：各家最嚴的是 Gemini 整個請求 20 MB、DeepSeek 15 張起與
# Anthropic 超過 20 張時單張的像素上限變嚴
MAX_SENT_IMAGES = 14
MAX_SENT_BYTES = 12 * 1024 * 1024
MAX_REQUEST_IMAGES = 20  # 連歷史帶的一起算：Anthropic 超過就變嚴；至少留一張的位置給工具
# 超過就一次降到這裡，不是多一張丟一張：每改一次前面的訊息，快取就失效一次
KEEP_IMAGES = 8
KEEP_BYTES = 6 * 1024 * 1024
MAX_CALL_IMAGES = KEEP_IMAGES  # 一次工具呼叫：留位置給同一步的其他工具
# 廠商拒絕時，哪些錯誤可能是圖的問題（404：有的中繼站說「沒有看得到圖的模型」）
_IMAGE_REFUSALS = frozenset({"invalid_request", "model_not_found"})
_MAX_REFUSALS = 2  # 第一次可能只是那張圖壞掉；再被拒絕，這則回覆就不再給圖
OLD_IMAGE_NOTE = (
    "[This image was removed to make room: the images in this reply were too many or too large "
    "together, or the reply became too long overall. Read it again only if you still need it. Look "
    "at large images one at a time, and note what you see before the next one.]"
)
REFUSED_IMAGE_NOTE = (
    "[The image was removed: the model provider refused the request with images. "
    "If you need a file, save a smaller PNG copy and read that; for an earlier photo, ask for a "
    "smaller one.]"
)
NOT_AN_IMAGE = (
    "[The tool returned data that is not a PNG, JPEG or WebP image; it is not shown here.]"
)
_HEAD_CHARS = 64  # base64 的開頭：夠看是哪一種檔
_KB = 1024
_MB = 1024 * 1024


@dataclass(frozen=True)
class ToolImage:
    """一張要給模型看的圖：媒體類型與 base64 內容."""

    media_type: str
    data: str = field(repr=False)

    @property
    def url(self) -> str:
        """寫成 ``data:`` 網址（OpenAI 的兩種 API）."""
        return f"data:{self.media_type};base64,{self.data}"


def _decoded(data: str) -> bytes:
    """解開 base64；解不開回空的."""
    try:
        return base64.b64decode(data, validate=True)
    except ValueError:
        return b""


class ToolImages:
    """一次工具呼叫的收圖盒；``visible`` 是這個模型看不看得到圖."""

    def __init__(self, *, visible: bool) -> None:
        self.visible = visible
        self.items: list[ToolImage] = []

    def _refusal(self, name: str, size: int, limit: int | None = None) -> str | None:
        """不能收的原因；可以收回 None."""
        if not self.visible:
            return (
                f"the image '{name}' was not shown: the current model is not known to accept "
                "images, or its provider refused them."
            )
        if len(self.items) >= MAX_CALL_IMAGES:
            return (
                f"the image '{name}' was not shown: one tool call can show at most "
                f"{MAX_CALL_IMAGES} images. Ask for fewer at a time."
            )
        limit = limit or MAX_PROJECT_IMAGE_BYTES
        if size > limit:
            return (
                f"the image '{name}' was not shown: it is {size / _MB:.1f} MB, and at most "
                f"{limit // _MB} MB can be shown. Save a smaller copy and "
                "read that."
            )
        return None

    def take(self, name: str, raw: bytes, limit: int | None = None) -> str | None:
        """是 PNG、JPEG、WebP 就收下，回給模型看的一行；不是這三種回 None，呼叫端照原本的處理.

        ``limit``：單張最多多大；省略是專案圖片的上限。
        """
        found = detect_image(raw)
        if found is None:
            return None
        if refusal := self._refusal(name, len(raw), limit):
            return f"Error: {refusal}"
        self.items.append(ToolImage(found[1], base64.b64encode(raw).decode("ascii")))
        return (
            f"'{name}' is an image ({found[1]}, {len(raw) / _KB:.0f} KB). You can see it during "
            "this reply only; read it again later if you need it."
        )

    def take_encoded(self, data: str, name: str = "tool image") -> str:
        """MCP 工具、小幫手回的 base64；收不了的在括號裡說一聲，整份解開前先看種類、張數和大小.

        不用 ``Error`` 開頭：開頭是它會被當成工具失敗，但工具本身做成功了。
        """
        if detect_image(_decoded(data[:_HEAD_CHARS])) is None:
            return NOT_AN_IMAGE
        # 結尾的補位不是內容：剛好到上限的也收得下
        if refusal := self._refusal(name, len(data) * 3 // 4 - data[-2:].count("=")):
            return f"[{refusal}]"
        return self.take(name, _decoded(data)) or NOT_AN_IMAGE


@dataclass(frozen=True)
class SentImage:
    """放進請求的一張圖；``replace`` 把它換成一句話（各家寫法不同，由 adapter 給）."""

    size: int
    replace: Callable[[str], None]


class SentImages:
    """這一輪回覆放進請求的圖，舊的在前；``visible`` 是下一個收圖盒收不收."""

    def __init__(self, *, visible: bool, carried: int = 0) -> None:
        """``carried``：歷史已經帶了幾張；兩邊合計盡量不超過 ``MAX_REQUEST_IMAGES``."""
        self.visible = visible
        self._most = min(MAX_SENT_IMAGES, MAX_REQUEST_IMAGES - carried)
        self._refusals = 0
        self._sent: list[SentImage] = []  # 一律是最後放進去的那幾張（從前面拿掉或整批換掉）
        self._added = 0  # 這一輪總共放進去幾張

    def _over(self, count: int, size: int) -> bool:
        return len(self._sent) > count or sum(image.size for image in self._sent) > size

    def add(self, sent: Iterable[SentImage]) -> None:
        """記下新放進去的；超過上限就把較早的換成一句話，最新的一張一定留著.

        這一步剛放的模型還沒看過：放得下就留，不跟著較早的一起降到 ``KEEP_*``。
        """
        fresh = list(sent)
        self._added += len(fresh)
        self._sent += fresh
        if not self._over(self._most, MAX_SENT_BYTES):
            return
        # 這一步沒有圖也要留一張：歷史帶滿時，唯一的那張不能只看得到一次
        while len(self._sent) > max(len(fresh), 1) and self._over(
            min(KEEP_IMAGES, self._most), KEEP_BYTES
        ):
            self._sent.pop(0).replace(OLD_IMAGE_NOTE)
        while len(self._sent) > 1 and self._over(self._most, MAX_SENT_BYTES):
            self._sent.pop(0).replace(OLD_IMAGE_NOTE)

    def to_blame(self, error_type: str) -> bool:
        """廠商拒絕這一輪，會不會是圖的問題：圖壞掉、像素太大、模型其實看不到."""
        return bool(self._sent) and error_type in _IMAGE_REFUSALS

    def has_any(self) -> bool:
        """請求裡現在還有沒有圖."""
        return bool(self._sent)

    def forget_first(self, count: int) -> None:
        """這一輪放進去的前 ``count`` 張已經跟著較早的內容被換掉（ADR-0369）：從帳上拿掉，不再換."""
        del self._sent[:max(count - (self._added - len(self._sent)), 0)]

    def drop_all(self) -> None:
        """內容太長（ADR-0368）：全部換成一句話；是空間問題，不算拒絕，之後的工具照樣收圖."""
        sent, self._sent = self._sent, []
        for image in sent:
            image.replace(OLD_IMAGE_NOTE)

    def take_out(self) -> None:
        """廠商不收：全部換成一句話，請求可以再送一次；第二次起，這則回覆不再給圖."""
        sent, self._sent = self._sent, []
        for image in sent:
            image.replace(REFUSED_IMAGE_NOTE)
        self._refusals += 1
        self.visible = self.visible and self._refusals < _MAX_REFUSALS


def swap_for_text(block: dict[str, Any], kind: str = "text") -> Callable[[str], None]:
    """把請求裡的圖片區塊原地換成文字區塊."""

    def replace(note: str) -> None:
        block.clear()
        block.update({"type": kind, "text": note})

    return replace
