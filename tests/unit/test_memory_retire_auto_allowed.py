"""ADR-0350：記憶的封存（forget）與整理重複（manage_dups）改成 safe。

Auto（含沒人在場的心跳）直接放行、不交審查員；Manual 照舊每次要人按；看不懂的動作照舊 dangerous。
純函式測試：完整求值只用受版控的 ``.example``；``auth_policies.json`` 開發時就是掛進容器的設定，
只讀這兩個分類，失敗時也只印這兩個值。不碰 singleton、不寫磁碟。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig

_CONFIG_DIR = Path(__file__).resolve().parents[2] / "ToukaProxy" / "config"
_EXAMPLE = _CONFIG_DIR / "auth_policies.json.example"
_TRACKED = _CONFIG_DIR / "auth_policies.json"
_ACTOR = AgentIdentity.for_role(agent_id="MemoryProbe", role="Owner", is_human=False)


def _effect(level: str, tool_action: str, *, human: bool) -> str:
    config = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
    context = PolicyContext(
        actor=_ACTOR,
        resource="memory_tools",
        action="tool_call",
        environment={
            "auth_level": level,
            "tool_action": tool_action,
            "human_present": human,
            "isolation": "landlock",
        },
    )
    return config.evaluate(context).effect


@pytest.mark.parametrize(
    ("level", "tool_action", "human", "expected"),
    [
        ("Auto", "forget", True, "ALLOW"),
        ("Auto", "manage_dups", True, "ALLOW"),
        ("Auto", "forget", False, "ALLOW"),  # 心跳：沒人在場也直接放行
        ("Auto", "manage_dups", False, "ALLOW"),
        ("Auto", "save", True, "ALLOW"),  # 本來就 safe
        ("Auto", "query", False, "ALLOW"),  # 本來就 read_only
        ("Manual", "forget", True, "CONFIRM"),  # Manual 照舊每次要人按
        ("Manual", "manage_dups", True, "CONFIRM"),
        ("YOLO", "forget", False, "ALLOW"),
        ("Auto", "drop_everything", True, "REVIEW"),  # 看不懂的動作照舊 dangerous
    ],
)
def test_retiring_memories_follows_the_mode(
    level: str, tool_action: str, human: bool, expected: str
) -> None:
    assert _effect(level, tool_action, human=human) == expected


@pytest.mark.parametrize("policy_file", [_EXAMPLE, _TRACKED], ids=["example", "tracked"])
def test_retiring_actions_are_safe_not_read_only(policy_file: Path) -> None:
    """safe 只在 Auto／YOLO 免審；read_only 會連 Manual 都免審，不能降到那裡。"""
    actions = json.loads(policy_file.read_text(encoding="utf-8"))["tool_risk"]["tools"][
        "memory_tools"
    ]["actions"]
    retire = (actions.get("forget"), actions.get("manage_dups"))
    assert retire == ("safe", "safe"), f"memory_tools forget/manage_dups are {retire}"
