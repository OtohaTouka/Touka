"""ADR-0069 Phase D — 對話裡的創建工具（管理員或主人全是管理員的靈魂）。委派 services.creation.api。

身分由 ToolExecutor 注入（``kwargs['identity']``）；先過 ``_gate``，再委派與路由
**同一個**門面（DRY）。回傳給 agent 的結果字串（失敗是結構化錯誤或以 ❌ 開頭，供成功偵測）。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from src.core.exceptions import ToukaException
from src.models.identity import SYSTEM_AGENT_IDS
from src.services import tool_errors
from src.services.authorization_gateway import has_another_owner, only_admins_own
from src.services.creation import api as creation_api
from src.services.creation.kinds import launch_context
from src.services.creation.models import (
    McpScaffoldSpec,
    McpSpec,
    ParamSpec,
    SkillSpec,
    ToolSpec,
)
from src.services.isolation.agent_command import take_grant

if TYPE_CHECKING:
    from src.models.identity import AgentIdentity
    from src.services.creation.models import CreationResult

logger = logging.getLogger(__name__)

# 寫進全系統技能或 MCP 設定的工具：建立三個、部署演化出來的 MCP、從內建市集安裝
SYSTEM_TOOLS: Final = frozenset(
    {"create_skill", "create_mcp", "scaffold_mcp", "request_mcp_creation", "request_skill_install"}
)


OWNERS_UNREAD: Final = "owners_unread"


def writes_system_settings(name: str, args: dict[str, Any]) -> bool:
    """這次呼叫會不會寫進全系統的設定；演化工具只有要求一併部署時才算."""
    return name in SYSTEM_TOOLS or (
        name == "evolution_implement_and_verify" and args.get("submit_for_deploy") is True
    )


def system_tool_refusal(identity: AgentIdentity | None) -> str | None:
    """``SYSTEM_TOOLS`` 只給管理員與主人全是管理員的靈魂（ADR-0377 決定 14）；能用是 None.

    執行器在跳卡與送審之前問一次，工具自己再問一次。讀不到主人就拒絕。
    """
    try:
        if identity and (identity.is_admin_authority() or only_admins_own(identity)):
            return None
        soul = identity and not identity.is_human and identity.agent_id not in SYSTEM_AGENT_IDS
        ownerless = soul and not has_another_owner(identity, "")
    except ToukaException:
        logger.exception("Could not check who owns this soul")
        return tool_errors.build_tool_error(
            tool_errors.INTERNAL_ERROR,
            "Touka could not check who owns this soul, so nothing was changed.",
            suggestion="This is usually temporary; try once more, then tell the user.",
            reason=OWNERS_UNREAD,
        )
    if ownerless:
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            "This soul has no owner, so it cannot add skills or MCP servers, which the whole "
            "system shares.",
            suggestion="Do not retry or do it another way. Tell the user that an admin can add it "
            "in the settings, or make an admin the owner of this soul in user management.",
            reason="soul_without_owner",
        )
    return tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED,
        "Skills and MCP servers are shared by the whole system. In chat, only souls whose owners "
        "are all admins can add them.",
        suggestion="Do not retry or do it another way; tell the user to ask an admin to add it "
        "in the settings.",
        reason="admins_only",
    )


def _gate(identity: Any) -> str | None:
    """權限門檻：角色要是 Owner/admin，再看 ``system_tool_refusal``；通過回 None。

    改讀雙欄位謂詞（ADR-0141 P3）：``is_owner_or_admin()``＝{Owner, admin}
    家族（含 P6-d 前的 admin 代打過渡條款），與拆分前 ``role in {Owner, admin}``
    行為等價（特徵化矩陣 test_tool_layer_creation_gate 對釘）。None 顯式先擋。
    """
    if identity is None or not identity.is_owner_or_admin():
        return tool_errors.build_tool_error(
            tool_errors.PERMISSION_DENIED,
            "Creation tools are only for the owner or an admin.",
            suggestion="Do not retry. Tell the user who can do this.",
            reason="owner_or_admin_only",
        )
    return system_tool_refusal(identity)


def _summarize(res: CreationResult) -> str:
    """CreationResult → 給 agent 的結果字串。"""
    if res.committed:
        eval_n = len(res.evaluation.tasks) if res.evaluation else 0
        cid = res.commit.id if res.commit else "?"
        return f"✅ 已創建 {cid}（SMOKE 通過；EVAL 基線 {eval_n} 題）。"
    if not res.validation.ok:
        return "❌ 驗證未通過：" + "；".join(res.validation.errors)
    if res.smoke and not res.smoke.ok:
        return f"❌ SMOKE 試跑失敗：{res.smoke.detail}"
    return "❌ 創建未完成（未知狀態）。"


async def create_skill(**kwargs: Any) -> str:
    """以創建引擎建立 skill。"""
    blocked = _gate(kwargs.get("identity"))
    if blocked:
        return blocked
    skill_id = kwargs.get("id")
    if not skill_id:
        return "❌ 缺少必要參數：id。"
    spec = SkillSpec(
        id=skill_id,
        name=kwargs.get("name", ""),
        description=kwargs.get("description", ""),
        category=kwargs.get("category", "General"),
        author=kwargs.get("author", "") or kwargs.get("agent_id", ""),
        system_prompt=kwargs.get("system_prompt", ""),
        required_tools=kwargs.get("required_tools") or [],
        mcp_servers=kwargs.get("mcp_servers") or [],
    )
    return _summarize(await creation_api.create_skill(spec))


async def create_mcp(**kwargs: Any) -> str:
    """以創建引擎註冊既有指令的 MCP server。"""
    blocked = _gate(kwargs.get("identity"))
    if blocked:
        return blocked
    name = kwargs.get("name")
    command = kwargs.get("command")
    if not name or not command:
        return "❌ 缺少必要參數：name 與 command。"
    spec = McpSpec(
        name=name,
        command=command,
        args=kwargs.get("args") or [],
        env=kwargs.get("env") or {},
        description=kwargs.get("description", ""),
    )
    context = await launch_context("creation", take_grant(
        kwargs["identity"], kwargs.get("session_id"), kwargs.get("_call_id"),
        tool="create_mcp", args=kwargs,
    ))
    return _summarize(await creation_api.create_mcp(spec, context=context))


async def scaffold_mcp(**kwargs: Any) -> str:
    """從零 scaffold 一個 MCP server stub 並走完整流水線。"""
    blocked = _gate(kwargs.get("identity"))
    if blocked:
        return blocked
    name = kwargs.get("name")
    raw_tools = kwargs.get("tools")
    if not name or not raw_tools:
        return "❌ 缺少必要參數：name 與 tools。"
    spec = McpScaffoldSpec(
        name=name,
        description=kwargs.get("description", ""),
        tools=[
            ToolSpec(
                name=t.get("name", ""),
                description=t.get("description", ""),
                params=[
                    ParamSpec(name=p.get("name", ""), type=p.get("type", "str"))
                    for p in (t.get("params") or [])
                ],
            )
            for t in raw_tools
        ],
    )
    context = await launch_context("scaffold", take_grant(
        kwargs["identity"], kwargs.get("session_id"), kwargs.get("_call_id"),
        tool="scaffold_mcp", args=kwargs,
    ))
    sres, cres = await creation_api.scaffold_and_create_mcp(spec, context=context)
    if not sres.ok:
        return "❌ Scaffold 失敗：" + "；".join(sres.errors)
    head = f"✅ 已生成 server stub：{sres.server_path}。"
    return head + (" " + _summarize(cres) if cres else "")
