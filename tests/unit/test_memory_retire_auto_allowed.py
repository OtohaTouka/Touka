"""ADR-0350、ADR-0401：記憶的封存（forget）、整理重複（manage_dups）與 update 都是 safe。

Auto（含沒人在場的心跳）直接放行、不交審查員；Manual 照舊每次要人按；看不懂的動作照舊 dangerous。
純函式測試：完整求值只用受版控的 ``.example``；``auth_policies.json`` 開發時就是掛進容器的設定，
只讀這三個分類，失敗時也只印這三個值。不碰 singleton、不寫磁碟。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import BUILTIN_TOOL_RISK, AuthPoliciesConfig, with_builtin_tool_risk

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
        ("Auto", "update", True, "ALLOW"),  # 改、補充和 save 一樣（ADR-0401）
        ("Auto", "update", False, "ALLOW"),
        ("Manual", "update", True, "CONFIRM"),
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
    retire = (actions.get("forget"), actions.get("manage_dups"), actions.get("update"))
    assert retire == ("safe",) * 3, f"memory_tools forget/manage_dups/update are {retire}"


# --- 使用者自己的設定檔還沒有 update（ADR-0401） ---------------------------------------


def _loaded(memory: Any, **others: Any) -> AuthPoliciesConfig:
    """以前裝好的設定檔載入之後的樣子；只有記憶工具那一格不一樣."""
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    data["tool_risk"]["tools"] = {**others, "memory_tools": memory}
    return with_builtin_tool_risk(AuthPoliciesConfig.model_validate(data))


@pytest.mark.parametrize(
    ("actions", "update"),
    [
        ({"query": "read_only", "save": "safe"}, "safe"),
        ({"save": "dangerous", "forget": "safe"}, "dangerous"),  # 他要存東西都問他：改也要問
        ({"save": "read_only"}, "safe"),  # 會讓記憶不算數的不能連 Manual 都免按
        # 取代一筆記憶（supersede）本來就要先審的，改用 update 做同一件事也要
        ({"save": "safe", "manage_dups": "dangerous"}, "dangerous"),
        ({"save": "dangerous", "manage_dups": "safe"}, "dangerous"),
        ({"save": "safe", "manage_dups": "read_only"}, "safe"),
        ({"save": "safe", "update": "dangerous"}, "dangerous"),  # 他自己寫了就照他的
        ({"save": "dangerous", "update": "safe"}, "safe"),
        ({"query": "read_only"}, "dangerous"),  # 沒有 save：看不出他要什麼，照沒列到的算
    ],
)
@pytest.mark.parametrize("complete", [False, True], ids=["older", "nothing else missing"])
def test_an_older_settings_file_treats_update_like_what_it_replaces(
    actions: dict[str, str], update: str, complete: bool
) -> None:
    others = {
        name: entry if isinstance(entry, str) else entry.model_dump()
        for name, entry in BUILTIN_TOOL_RISK.items()
    }
    policies = _loaded({"action_param": "action", "actions": actions}, **others if complete else {})
    risk = policies.tool_risk
    assert risk.class_for("memory_tools", "update") == update
    kept = {name: risk.class_for("memory_tools", name) for name in actions}
    assert kept == actions
    assert BUILTIN_TOOL_RISK.keys() <= risk.tools.keys()


@pytest.mark.parametrize("whole", ["safe", "dangerous"])
def test_one_class_for_the_whole_memory_tool_stays(whole: str) -> None:
    assert _loaded(whole).tool_risk.tools["memory_tools"] == whole


def test_filling_in_update_does_not_change_what_was_read() -> None:
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    data["tool_risk"]["tools"]["memory_tools"]["actions"].pop("update", None)
    read = AuthPoliciesConfig.model_validate(data)
    assert with_builtin_tool_risk(read).tool_risk.class_for("memory_tools", "update") == "safe"
    assert "update" not in read.tool_risk.tools["memory_tools"].actions
