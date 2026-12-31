"""這個靈魂有沒有自己的 SNS 機器人在跑（ADR-0327）：``bot_service`` 載入時接上，工具清單問這裡.

單獨一個檔：機器人載入時會繞回工具清單那一層，兩邊不能互相載入。
"""

from collections.abc import Callable
from dataclasses import dataclass

from src.models.identity import AgentIdentity


@dataclass
class OwnBots:
    """還沒接上時當成有：照舊列出工具，用的時候再說."""

    has_bot: Callable[[AgentIdentity], bool] = lambda _identity: True


own_bots = OwnBots()
