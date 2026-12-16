"""``cite_owner_message``（ADR-0357）：請審查員看使用者在這段對話說過的一句話；本身不放行任何事."""

from __future__ import annotations

from typing import Any, Final

from src.services.owner_citation import CiteResult, cite_message
from src.services.tool_errors import (
    PERMISSION_DENIED,
    RESOURCE_NOT_FOUND,
    VALIDATION_ERROR,
    build_tool_error,
    build_tool_success,
)
from src.utils.owner_citation import MAX_CITATIONS_PER_TURN, MAX_CITE_ATTEMPTS_PER_TURN

# 結果 → (錯誤種類, 訊息, 建議)；訊息是英文、給模型看（tool_errors 慣例）
_REFUSALS: Final[dict[CiteResult, tuple[str, str, str]]] = {
    CiteResult.UNAVAILABLE: (
        PERMISSION_DENIED,
        "This cannot be used here: it only works while the project's owner chats on the web page "
        "about a project in the dedicated project space, and not after they spoke again during "
        "this turn.",
        "Do not retry. Just call the tool you need; the user decides if a card appears.",
    ),
    CiteResult.FULL: (
        VALIDATION_ERROR,
        f"{MAX_CITATIONS_PER_TURN} messages are already cited in this turn.",
        "Do not cite more; call the tool you need.",
    ),
    CiteResult.TOO_MANY_ATTEMPTS: (
        VALIDATION_ERROR,
        f"This turn already used {MAX_CITE_ATTEMPTS_PER_TURN} attempts.",
        "Do not retry; call the tool you need.",
    ),
    CiteResult.NOT_FOUND: (
        RESOURCE_NOT_FOUND,
        "No earlier message that counts contains that text.",
        "Copy the user's words exactly. These do not count: this turn's message, code blocks, "
        "quoted lines, messages with attachments or over 1,000 characters, words that were "
        "already noted as a permission, and anything older than the last withdrawal or than the "
        "last time the user spoke during a turn (a note, an answer, a rejected card), or than a "
        "later message that was removed or edited. Then the user has to say it again.",
    ),
    CiteResult.AMBIGUOUS: (
        VALIDATION_ERROR,
        "More than one message contains that text.",
        "Copy a longer part of the message you mean.",
    ),
}


async def cite_owner_message(quote: str = "", **kwargs: Any) -> str:
    """找到剛好一則就記進這一輪，之後送審的動作會一起給審查員看."""
    result = await cite_message(kwargs.get("_ctx") or {}, kwargs.get("session_id"), quote)
    if result is CiteResult.FOUND:
        return build_tool_success(
            "Found. The reviewer will see that message with the actions reviewed later in this "
            "turn. It decides on its own; this approves nothing."
        )
    error_class, message, suggestion = _REFUSALS[result]
    return build_tool_error(error_class, message, suggestion=suggestion, reason=result.value)
