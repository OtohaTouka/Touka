"""一個代理人編號在舊資料裡的兩種寫法（ADR-0326）.

依編號存放的資料（對話列、心跳排程、身分設定）可能用編號逐字，也可能用升級前的
``ToukaSoul`` + 編號。這裡固定回兩個值：對話資料庫的 SQL 寫死 ``IN (?, ?)``（禁令 24），
DebugAgent 沒有前綴寫法，就回兩次自己。

只比對逐字：只差大小寫的是另一個代理人（ADR-0303、ADR-0325）。
"""

from collections.abc import Iterable

LEGACY_SOUL_PREFIX = "ToukaSoul"
_NO_PREFIX_IDS = frozenset({"DebugAgent"})


def legacy_spellings(agent_id: str) -> tuple[str, str]:
    """回 ``(編號, ToukaSoul+編號)``；DebugAgent 回 ``(DebugAgent, DebugAgent)``."""
    if agent_id in _NO_PREFIX_IDS:
        return agent_id, agent_id
    return agent_id, f"{LEGACY_SOUL_PREFIX}{agent_id}"


def is_same_agent(one: str, other: str) -> bool:
    """兩個編號是不是同一個代理人；任一邊可以是帶前綴的舊寫法."""
    return not set(legacy_spellings(one)).isdisjoint(legacy_spellings(other))


def owns(owned_agents: Iterable[str], agent_id: str) -> bool:
    """名冊上（``owned_agents``）有沒有這個代理人；名冊可能還是舊寫法."""
    return any(is_same_agent(one, agent_id) for one in owned_agents)
