"""網頁這一輪要送給模型的歷史：從存檔組（ADR-0386）；網頁只送這一則.

和前端 ``ToukaChat/src/lib/chat/buildApiMessage.ts`` 的 ``buildApiHistory``（無痕還在用）逐字相同，
``ToukaChat/src/lib/chat/__tests__/webHistory.golden.json`` 鎖住兩邊。只有一處不同：圖片很多時，
較早的在這裡換成一句話。純函式（禁令 18），不改傳入的節點。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import conversation_ref

from .tool_record_marks import neutralize_record_markers
from .tool_records import annotate_history

if TYPE_CHECKING:
    from collections.abc import Sequence

# 一次請求裡歷史的圖最多多大（base64 後）、幾張；超過就一次換到剩 KEEP 以下，不是多一張換一張：
# 每改一次前面的訊息，提示快取就失效一次（和 ``tool_images`` 同一個道理）。以前整個請求只有
# 10 MB，照片合計超過就整段送不出去：以前送得出去的，不會因為大小少附。
# 最嚴的是 Gemini 整個請求 20 MB（文字也算在內）、Anthropic 超過 20 張時單張的尺寸變嚴
# （2026-12-28 查，各家的數字在 ADR-0386）
MAX_IMAGES_CHARS: Final = 15 * 1024 * 1024
KEEP_IMAGES_CHARS: Final = 10 * 1024 * 1024
MAX_IMAGES: Final = 20
KEEP_IMAGES: Final = MAX_IMAGES * 7 // 10
# 開頭是 ``user_intent.ATTACHMENT_MARKERS`` 的那一種：系統加的字，不算他說的話。編號照存著的那則
# 算，每一輪都一樣，不會打掉快取；沒有記憶工具的（群聊、一般模型、沒勾的靈魂）照後半句
IMAGE_LEFT_OUT: Final = (
    "\n\n[Attached file: a photo, no longer sent because newer photos took its place. "
    'You cannot see it now. If you have memory_tools: memory_tools(action="conversations", '
    'message_ref="{ref}", photo=true) shows it again while the user is here. '
    "Otherwise ask for it again if you need it.]\n"
)
_MAX_NAME_CHARS: Final = 128
_NAME_UNSAFE = re.compile(r"[\r\n\[\]]")


def first_sent_image(sizes: Sequence[int]) -> int:
    """第幾張起照附，前面的換成一句話；最新的一張一定附.

    每次從頭重算、只看大小：同一串永遠是同一個位置，後面多一張只有超過時才往前跳，兩次跳之間
    前面一字不差。
    """
    first = total = 0
    for index, size in enumerate(sizes):
        total += size
        if total <= MAX_IMAGES_CHARS and index - first < MAX_IMAGES:
            continue
        while first < index and (
            total > KEEP_IMAGES_CHARS or index - first >= KEEP_IMAGES
        ):
            total -= sizes[first]
            first += 1
    return first


def _image_url(node: dict[str, Any]) -> str | None:
    attachment = node.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "image":
        return None
    return str(attachment.get("url") or "")


def safe_file_name(name: object) -> str:
    """附件的檔名是別人取的：換行、方括號、假的紀錄標記換掉，太長的截短."""
    return _NAME_UNSAFE.sub("_", neutralize_record_markers(str(name)))[:_MAX_NAME_CHARS]


def _file_part(attachment: Any) -> str:
    """文字檔整份、存進個人空間的檔一行提示；其他是空字串."""
    if not isinstance(attachment, dict):
        return ""
    safe = safe_file_name(attachment.get("name") or "file")
    kind, text, relpath = (attachment.get(key) for key in ("type", "text", "relpath"))
    if kind == "text" and text:
        body = neutralize_record_markers(str(text))
        return f"\n\n[Attached file: {safe}]\n{body}\n[End of file: {safe}]\n"
    if kind == "file_ref" and relpath:
        return (
            f"\n\n[Uploaded file: {safe} (saved at: {relpath} in your own vault). "
            "Plain-text files, PDFs and images can be read with the read tool "
            '(scope "personal").]\n'
        )
    return ""


def web_history(
    path: Sequence[dict[str, Any]], said: str, *, tool_records: bool, session_id: str,
    soul: str = "",
) -> list[dict[str, str]]:
    """``path`` 是存下的主線，最後一則是他這一則；``said`` 是這一則要送的字（含 ``@檔案`` 的內容）.

    群聊自己的歷史不帶工具紀錄（ADR-0319 決定 6）。``soul``：這一輪回答的，見 ``annotate_node``。
    """
    nodes = [*path[:-1], {**path[-1], "content": said}]
    urls = [_image_url(node) for node in nodes]
    waiting = first_sent_image([len(url) for url in urls if url is not None])
    history = []
    for node, url, kept in zip(
        annotate_history(nodes, tool_records=tool_records, named_for=soul), urls, path, strict=True
    ):
        content = node.get("content") or ""
        if url is None:
            content += _file_part(node.get("attachment"))
        elif waiting > 0:
            waiting -= 1
            ref = conversation_ref(session_id, kept["id"], kept["role"], kept.get("content") or "")
            content += IMAGE_LEFT_OUT.format(ref=ref)
        else:  # 圖片那則是 JSON 字串，轉接層再解開（``content_normalize``）
            parts = [
                {"type": "text", "text": content},
                {"type": "image_url", "image_url": {"url": url}},
            ]
            content = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
        history.append({"role": node["role"], "content": content})
    return history
