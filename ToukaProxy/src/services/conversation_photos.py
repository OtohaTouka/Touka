"""把以前一則訊息的照片再交給模型看一次（ADR-0277 修訂、ADR-0363）.

照片是那一則自己存的 ``data:`` 網址；放進這次工具呼叫的收圖盒，張數、大小、看不到圖的模型都照
``tool_images``。工具結果、畫面事件與紀錄只有這裡回的一句話，不存照片。

只有他人在網頁這段對話裡的那一輪能看（``relaxable_turn``）：照片一送出去就收不回來，他當下要看得到
是哪一張。文字不受這個限制。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from memory_server.models.conversation_search import Section

from src.services.authorization_gateway import can_access_session
from src.services.parent_turn import on_web_stream
from src.services.tool_errors import PERMISSION_DENIED, VALIDATION_ERROR, build_tool_error
from src.utils.conversation_sections import PHOTO, masked
from src.utils.presence import relaxable_turn
from src.utils.time_utils import get_current_epoch
from src.utils.tool_record_marks import SPACE_RUN_RE
from src.utils.web_history import safe_file_name

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.services.tool_images import ToolImages

# 和網頁一次能附的一樣大；base64 後約 9.3 MB，各家單張的上限都放得下（Bedrock 5 MB 除外）
MAX_PHOTO_BYTES: Final = 7 * 1024 * 1024
# 一次回覆最多看幾張：換掉的那句會叫它再讀，照片一大、或歷史已經帶很多張時，較早看的會被換掉
# （``tool_images`` 的 12 MB 與合計張數），沒有這個數就會一直重讀。再看一次也算一張
MAX_LOOKS: Final = 12
_LOOKS: Final = "old_photo_looks"  # 這一輪看了幾張；只由這裡寫
GONE: Final = (
    "The conversation or message this photo was in is gone, or you can no longer look it up."
)
_NOT_HIS: Final = "This photo is in a conversation this person cannot open."
_NO_PHOTO: Final = "That message has no photo, or only its words were kept when it was put away."
_TOO_LARGE: Final = "The photo is too large to look at again; ask for a smaller one."
UNREADABLE: Final = "The photo could not be read right now; this does not mean there is none."


class PhotoNotShownError(Exception):
    """這一張沒有給模型看；內容是可以直接說的原因."""


@dataclass(frozen=True, slots=True)
class PhotoLook:
    """看一張照片：放進哪個收圖盒；``person`` 有給時，他也要打得開照片所在的那段對話."""

    box: ToolImages
    person: AgentIdentity | None = None

    def take(self, soul: AgentIdentity, node: dict[str, Any], owner: str | None) -> Section:
        """放進收圖盒；沒放進去的丟 ``PhotoNotShownError``。``owner``：照片所在那段對話的主人."""
        if self.person and not can_access_session(self.person, soul.agent_id, owner):
            raise PhotoNotShownError(_NOT_HIS)
        one = node.get("attachment")
        name, said = _shown(one if isinstance(one, dict) else {}, self.box)
        if not self.box.items:
            raise PhotoNotShownError(said)
        return Section(PHOTO, name, said)


def _shown(one: dict[str, Any], box: ToolImages) -> tuple[str, str]:
    """（檔名, 給模型看的一句）；收不收看 ``box`` 有沒有多一張."""
    if one.get("type") != "image":
        return "", _NO_PHOTO
    name = safe_file_name(masked(Section(PHOTO, str(one.get("name") or "photo"), "")).name)
    name = SPACE_RUN_RE.sub(" ", name)  # 會倒著顯示的、看起來像換行的字元
    head, _, data = str(one.get("url") or "").partition(",")
    if (len(data) - data[-2:].count("=")) * 3 // 4 > MAX_PHOTO_BYTES:
        return name, _TOO_LARGE
    try:
        said = box.take(name, base64.b64decode(data, validate=True), MAX_PHOTO_BYTES)
    except ValueError:
        said = None
    kind = safe_file_name(head.removeprefix("data:").partition(";")[0] or "unknown")
    return name, said or f"The photo is {kind}, or broken; only PNG, JPEG and WebP can be shown."


def refused_look(ctx: Any) -> str | None:
    """這一輪現在不能看照片時，給模型的錯誤；可以看回 None，並記一張."""
    if not relaxable_turn(ctx, get_current_epoch(), web_turn=on_web_stream(ctx)):
        return build_tool_error(
            PERMISSION_DENIED,
            "Earlier photos can only be looked at while the user is here in the web chat. "
            "The words of that message can still be read.",
            suggestion="Read the message without photo; look at the photo when the user is back.",
            reason="old_photo_needs_the_user_here",
        )
    looks = ctx.get(_LOOKS) or 0
    if looks >= MAX_LOOKS:
        return build_tool_error(
            VALIDATION_ERROR,
            f"One reply can look at {MAX_LOOKS} earlier photos at most.",
            suggestion="Say what you have seen so far; go on in the next reply.",
            reason="old_photo_limit",
        )
    ctx[_LOOKS] = looks + 1
    return None
