"""這個靈魂有沒有自己的 SNS 機器人在跑（ADR-0327）：工具清單問這裡，``bot_service`` 啟動時接上.

單獨一個檔：機器人載入時會繞回工具清單那一層，兩邊不能互相載入。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from src.models.identity import AgentIdentity


class OwnBots:
    """還沒接上時當成有：照舊列出工具，用的時候再說."""

    def __init__(self) -> None:
        self._ask: Callable[[AgentIdentity], bool] | None = None

    def bind(self, ask: Callable[[AgentIdentity], bool]) -> None:
        """接上真的在管機器人的那一個."""
        self._ask = ask

    def has_bot(self, identity: AgentIdentity) -> bool:
        """有沒有自己的機器人在跑（哪個平台都算）."""
        return self._ask is None or self._ask(identity)


own_bots = OwnBots()
