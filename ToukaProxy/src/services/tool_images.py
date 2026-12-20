"""工具帶回的圖（ADR-0363 PR 3a）：收下、交給模型、太多時換成一句話.

- ``ToolImages``：一次工具呼叫的收圖盒。``read`` 讀到圖、MCP 工具回圖時放進來；模型看不到圖就
  不收，直接告訴它。
- ``SentImages``：這一輪回覆已經放進請求的圖。每次呼叫模型都會重送全部，所以有張數和大小的上限。

圖只在這一輪回覆裡；工具紀錄、畫面事件和下一輪只有文字。
"""

from __future__ import annotations

import base64
import binascii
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
# 超過就一次降到這裡，不是多一張丟一張：每改一次前面的訊息，快取就失效一次
KEEP_IMAGES = 8
KEEP_BYTES = 6 * 1024 * 1024
MAX_CALL_IMAGES = KEEP_IMAGES  # 一次工具呼叫：再多，較早的也會馬上被換掉
# 廠商拒絕時，哪些錯誤可能是圖的問題（404：有的中繼站說「沒有看得到圖的模型」）
_IMAGE_REFUSALS = frozenset({"invalid_request", "model_not_found"})
_MAX_REFUSALS = 2  # 第一次可能只是那張圖壞掉；再被拒絕，這則回覆就不再給圖
OLD_IMAGE_NOTE = "[An earlier image was removed to save space. Read it again if you need it.]"
REFUSED_IMAGE_NOTE = (
    "[The image was removed: the model provider refused the request with images. "
    "If you need it, save a smaller PNG copy and read that.]"
)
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


class ToolImages:
    """一次工具呼叫的收圖盒；``visible`` 是這個模型看不看得到圖."""

    def __init__(self, *, visible: bool) -> None:
        self.visible = visible
        self.items: list[ToolImage] = []

    def _refusal(self, name: str, size: int) -> str | None:
        """不能收的原因；可以收回 None."""
        if not self.visible:
            return (
                f"Error: the image '{name}' was not shown: the current model is not known to "
                "accept images, or its provider refused them."
            )
        if len(self.items) >= MAX_CALL_IMAGES:
            return (
                f"Error: the image '{name}' was not shown: one tool call can show at most "
                f"{MAX_CALL_IMAGES} images. Ask for fewer at a time."
            )
        if size > MAX_PROJECT_IMAGE_BYTES:
            return (
                f"Error: '{name}' is {size / _MB:.1f} MB. Images up to "
                f"{MAX_PROJECT_IMAGE_BYTES // _MB} MB can be shown: save a smaller copy and "
                "read that."
            )
        return None

    def take(self, name: str, raw: bytes) -> str | None:
        """是 PNG、JPEG、WebP 就收下，回給模型看的一行；不是這三種回 None，呼叫端照原本的處理."""
        found = detect_image(raw)
        if found is None:
            return None
        if refusal := self._refusal(name, len(raw)):
            return refusal
        self.items.append(ToolImage(found[1], base64.b64encode(raw).decode("ascii")))
        return (
            f"'{name}' is an image ({found[1]}, {len(raw) / _KB:.0f} KB). You can see it during "
            "this reply only; read it again later if you need it."
        )

    def take_encoded(self, data: str) -> str:
        """MCP 工具回的圖（base64）；收不了的說一聲。大小和張數先看，不白解開."""
        name = "tool image"
        if refusal := self._refusal(name, len(data) * 3 // 4):
            return refusal
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        return self.take(name, raw) or (
            "Error: the tool returned data that is not a PNG, JPEG or WebP image; it is not shown."
        )


@dataclass(frozen=True)
class SentImage:
    """放進請求的一張圖；``replace`` 把它換成一句話（各家寫法不同，由 adapter 給）."""

    size: int
    replace: Callable[[str], None]


class SentImages:
    """這一輪回覆放進請求的圖，舊的在前；``visible`` 是下一個收圖盒收不收."""

    def __init__(self, *, visible: bool) -> None:
        self.visible = visible
        self._refusals = 0
        self._sent: list[SentImage] = []

    def _over(self, count: int, size: int) -> bool:
        return len(self._sent) > count or sum(image.size for image in self._sent) > size

    def add(self, sent: Iterable[SentImage]) -> None:
        """記下新放進去的；超過上限就把較早的換成一句話，最新的一張一定留著."""
        self._sent += sent
        if self._over(MAX_SENT_IMAGES, MAX_SENT_BYTES):
            while len(self._sent) > 1 and self._over(KEEP_IMAGES, KEEP_BYTES):
                self._sent.pop(0).replace(OLD_IMAGE_NOTE)

    def refused(self, error_type: str) -> bool:
        """廠商拒絕了這一輪：可能是圖的問題就全部換成一句話、回 True，請求可以再送一次.

        圖壞掉、像素太大、模型其實看不到都算；沒有圖，或是帳號、忙碌這類問題，回 False。
        """
        if not self._sent or error_type not in _IMAGE_REFUSALS:
            return False
        sent, self._sent = self._sent, []
        for image in sent:
            image.replace(REFUSED_IMAGE_NOTE)
        self._refusals += 1
        self.visible = self._refusals < _MAX_REFUSALS
        return True


def swap_for_text(block: dict[str, Any], kind: str = "text") -> Callable[[str], None]:
    """把請求裡的圖片區塊原地換成文字區塊."""

    def replace(note: str) -> None:
        block.clear()
        block.update({"type": kind, "text": note})

    return replace
