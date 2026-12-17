"""看子代理做了什麼（ADR-0359 PR 2）：``/ui/sessions/{id}/subagent-run`` 兩個只讀入口.

誰看得到子代理的東西只有 ``subagent_visible`` 一個判斷，工作狀態（``/ui/activity``）也用它。
看不到和沒有紀錄回的一模一樣，不能拿來試探編號存不存在。
"""

import asyncio
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from src.models.identity import AgentIdentity
from src.models.subagent_run import (
    MAX_CALL_ID_CHARS,
    SubagentOutputResponse,
    SubagentRunRecord,
    SubagentRunResponse,
)
from src.services.authorization_gateway import can_access_session, require_authenticated
from src.services.stream_buffer_service import same_requester
from src.services.subagent_outputs import MAX_OUTPUT_CHARS
from src.services.subagent_runs import SubagentRun, held_run, masked_steps, stored_run
from src.utils.activity_visibility import agent_visibility
from src.utils.step_redaction import mask_text

router = APIRouter(prefix="/ui/sessions", tags=["UI Sessions"])
_require_authenticated = require_authenticated
CallId = Annotated[str, Query(min_length=1, max_length=MAX_CALL_ID_CHARS)]


def subagent_visible(
    parent_agent_id: str,
    identity: AgentIdentity,
    can_see: Callable[[object], bool],
    *,
    incognito: bool,
    requester: AgentIdentity | None,
) -> bool:
    """看得到派它的靈魂才看得到；無痕對話別人打不開，只給送出那一輪的人（ADR-0342 決定 14）.

    用代理人身分送出的無痕回合誰都不給：同一個靈魂身分查詢的人都對得上。
    """
    if not can_see(parent_agent_id):
        return False
    if not incognito:
        return True
    return requester is not None and requester.is_human and same_requester(requester, identity)


async def _visible_run(
    session_id: str, call_id: str, identity: AgentIdentity
) -> SubagentRun | SubagentRunRecord | None:
    """這個人看得到的紀錄：還在跑（或只在記憶體）的，或硬碟上的；其他一律 None。"""
    can_see = agent_visibility(lambda agent: can_access_session(identity, agent))
    key = (session_id, call_id)
    run = held_run(key)
    if run is not None:
        shown = subagent_visible(
            run.parent_agent_id,
            identity,
            can_see,
            incognito=run.incognito,
            requester=run.requester,
        )
        return (run.record or run) if shown else None
    record = await stored_run(key)
    return record if record is not None and can_see(record.parent_agent_id) else None


@router.get("/{session_id}/subagent-run", response_model=SubagentRunResponse)
async def get_subagent_run(
    session_id: str,
    call_id: CallId,
    response: Response,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SubagentRunResponse:
    """派工那一步（``call_id``，群組是 ``<編號>#<序號>``）的子代理做了什麼."""
    response.headers["Cache-Control"] = "no-store"
    found = await _visible_run(session_id, call_id, identity)
    if found is None:
        return SubagentRunResponse()
    if isinstance(found, SubagentRunRecord):
        fields = found.model_dump(exclude={"parent_agent_id", "output"})
        return SubagentRunResponse(state="finished", **fields)
    return SubagentRunResponse(
        state="running",
        label=mask_text(found.label),
        started_at=found.started_at,
        **await asyncio.to_thread(masked_steps, found.steps.node_fields()),
    )


@router.get("/{session_id}/subagent-run/output", response_model=SubagentOutputResponse)
async def get_subagent_output(
    session_id: str,
    call_id: CallId,
    response: Response,
    identity: AgentIdentity = Depends(_require_authenticated),  # noqa: B008
) -> SubagentOutputResponse:
    """子代理交回的完整輸出；還在跑時只回 ``state``."""
    response.headers["Cache-Control"] = "no-store"
    found = await _visible_run(session_id, call_id, identity)
    if found is None:
        return SubagentOutputResponse()
    if not isinstance(found, SubagentRunRecord):
        return SubagentOutputResponse(state="running")
    return SubagentOutputResponse(
        state="finished",
        text=found.output,
        total_chars=found.output_chars,
        cut=found.output_chars > MAX_OUTPUT_CHARS,
    )
