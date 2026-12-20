"""使用者檔改了之後，誰失去了什麼（ADR-0363 第 2 節；純函式，禁令 18）.

``AuthService._atomic_users_write`` 是改 ``users.json`` 的唯一入口，在那裡比對前後兩份：帳號刪除、
停權、登出所有地方（含偵測到登入卡重用）、改密碼，以及靈魂不再屬於某個人。失去的那一方開的指令要停。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from src.models.identity import AgentIdentity
from src.services.running_commands import soul_scope, user_scope

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.models.user import User


class UserAccess(NamedTuple):
    """一個帳號裡和「能不能繼續用」有關的欄位."""

    active: bool
    revoked_at: int | None
    password_changed_at: int | None
    souls: frozenset[str]


def access_snapshot(users: Iterable[User]) -> dict[str, UserAccess]:
    """改之前與改之後各取一份（清單會就地修改，所以要先抄下來）."""
    return {
        user.id: UserAccess(
            user.is_active, user.tokens_revoked_at, user.password_changed_at,
            frozenset(user.owned_agents),
        )
        for user in users
    }


def lost_access(before: dict[str, UserAccess], after: dict[str, UserAccess]) -> set[str]:
    """失去存取的範圍；新增帳號、第一次有主人、改個人資料都不算."""
    scopes: set[str] = set()
    for user_id, old in before.items():
        new = after.get(user_id)
        if new is None or new[:3] != old[:3]:
            scopes.add(user_scope(user_id))
        for soul in old.souls - (new.souls if new else frozenset()):
            scopes.add(soul_scope(AgentIdentity(agent_id=soul)))
    return scopes
