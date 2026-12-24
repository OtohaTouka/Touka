"""靈魂的 git 寫入工具 ``git_write``（ADR-0341 PR 4a）：commit 與建新分支.

薄殼：專案只來自 ctx／session（禁令 66 ③），過共用專案根閘門、必須在專用空間；子代理一律拒絕（政策
也拒絕，這裡再擋一次）。核准由執行器的政策與審批卡做（``dangerous``、要隔離）；這裡和終端一樣用
``auth_level``（照執行器傳入，禁令 5）重新分類，要核准的只認人的卡或審查員的放行。檢查與流程在
``services/git_write``；每次 git 經 ``prepare_command`` 在執行器裡跑（專用空間只在執行器、不降級）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.services import destructive_ops
from src.services.approval_flow import approval_card_incomplete, presence_lapsed_error
from src.services.command_ownership import call_owner
from src.services.execution_broker import spawn_exec
from src.services.git_write import GitStep, GitWriteRefused, commit, new_branch
from src.services.isolation.agent_command import command_scope, prepare_command, take_grant
from src.services.isolation.policy import project_refusal, refusal_told, session_project_id
from src.services.isolation.profiles import configured_projects_root
from src.services.isolation.project_space import structural_scope
from src.services.isolation.runners import (
    ISOLATION_UNAVAILABLE,
    IsolationUnavailableError,
    executor_max_seconds,
)
from src.services.parent_turn import own_turn_over
from src.services.permission_service import permission_service
from src.services.process_registry import (
    process_registry,
    reap_cancelled_process,
    reap_process_tree,
    terminate_process_tree,
)
from src.services.project_root_gate import check_project_root
from src.services.running_commands import running_commands
from src.services.tool_errors import (
    PERMISSION_DENIED,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    build_tool_error,
    build_tool_success,
)
from src.tools.execution_context import APPROVED_BY_AUTO_REVIEWER
from src.utils.git_command import GIT_SEARCH_PATH, GIT_STEP_SECONDS
from src.utils.isolation_policy import GIT_WRITE_TOOL, NOT_IN_PROJECT_SPACE
from src.utils.presence import attended_now, turn_lapsed
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.services.isolation.agent_command import CommandScope
    from src.services.isolation.runners import LaunchPlan

ACTIONS = frozenset({"commit", "new_branch"})
MAX_GIT_OUTPUT = 64 * 1024  # 一次 git 的輸出最多留這麼多（其餘讀掉不留）


class _PresenceLapsedError(Exception):
    """這一輪已降級（ADR-0366）：說超過 1 小時沒操作，不說沒核准、也不說執行器不可用."""


def _agent_busy() -> GitWriteRefused:
    return GitWriteRefused(PERMISSION_DENIED, "agent_busy", "This agent is being reset or deleted.")


@dataclass(frozen=True)
class ExecutorGit:
    """正式的 ``GitRunner``：這個專案的 scope，每次經 runner 在執行器裡跑（cwd 是專案根）."""

    scope: CommandScope
    root: Path

    async def __call__(self, argv: Sequence[str]) -> GitStep:
        """環境只給固定的 PATH（``GIT_SEARCH_PATH``）與 ``LC_ALL``；profile 另外設 HOME 等."""
        prepared = await prepare_command(
            self.scope,
            argv,
            {"PATH": GIT_SEARCH_PATH, "LC_ALL": "C"},
            self.root,
            max_seconds=executor_max_seconds(GIT_STEP_SECONDS),
        )
        try:
            return await _spawn(prepared.plan, self.scope.identity)
        finally:
            prepared.report()


async def _spawn(plan: LaunchPlan, identity: AgentIdentity) -> GitStep:
    """同終端：登記到執行中子程序（重置與刪除停得到），登記後再看一次是否正在重置.

    不帶對話登記：按停止不從中間殺 git（會留下 ``index.lock``，之後每次都失敗），由
    ``services/git_write`` 停在下一步之前並還原暫存區（ADR-0318 2026-12-16 修訂）。
    """
    try:
        proc = await spawn_exec(
            *plan.argv,
            new_process_group=True,
            cwd=str(plan.cwd),
            env=plan.env,
            pass_fds=plan.pass_fds,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    finally:
        plan.release()
    process_registry.register(None, proc, agent_id=identity.agent_id)
    try:
        if destructive_ops.is_held(identity):
            await reap_process_tree(proc, terminate_process_tree)
            raise _agent_busy()
        output = await asyncio.wait_for(_drain(proc), GIT_STEP_SECONDS)
    except TimeoutError:
        await reap_process_tree(proc, terminate_process_tree)
        return GitStep(None, "")
    except asyncio.CancelledError:
        await reap_cancelled_process(proc, terminate_process_tree)
        raise
    finally:
        process_registry.unregister(None, proc, agent_id=identity.agent_id)
    return GitStep(proc.returncode, output)


async def _drain(proc: asyncio.subprocess.Process) -> str:
    kept = bytearray()
    assert proc.stdout is not None
    while chunk := await proc.stdout.read(MAX_GIT_OUTPUT):
        kept += chunk[: max(MAX_GIT_OUTPUT - len(kept), 0)]
    await proc.wait()
    return kept.decode("utf-8", "replace")


def _approved(
    kwargs: dict[str, Any], identity: AgentIdentity, action: str, public: dict[str, Any]
) -> bool:
    """同終端：重新分類（在執行器裡跑時的決策），要核准的只認人的卡或審查員的放行（可信 kwarg）.

    卡上沒有照實顯示全部（有參數被截斷，或有卡片畫不出 git 讀法的字，ADR-0346）時，人按的核准
    不算，直接拒絕並說原因。
    """
    environment = {
        "auth_level": kwargs.get("auth_level", "Manual"),
        "tool_action": action,
        "isolation": "executor",  # 不在執行器裡跑的之後一律拒絕
    }
    effect = permission_service.evaluate_policy(
        PolicyContext(
            actor=identity, resource=GIT_WRITE_TOOL, action="tool_call", environment=environment
        )
    ).effect
    human = kwargs.get("_hitl_preapproved") is True and effect != "DENY"
    if human and approval_card_incomplete(public, tool=GIT_WRITE_TOOL):
        raise GitWriteRefused(
            PERMISSION_DENIED,
            "card_truncated",
            "The approval card could not show every path or the whole message as git would read "
            "them; nothing was run. Commit fewer files at a time, use a shorter message, or remove "
            "characters the card cannot show (form feed, a lone carriage return, U+2028).",
        )
    reviewer = effect == "REVIEW" and kwargs.get("_approved_by") == APPROVED_BY_AUTO_REVIEWER
    approved = effect == "ALLOW" or human or reviewer
    if not approved and effect != "DENY" and turn_lapsed(
        kwargs.get("_ctx") or {}, get_current_epoch()
    ):  # YOLO 放行後才降級：模式封頂成 Auto、沒審過
        raise _PresenceLapsedError
    return approved


def _caller(kwargs: dict[str, Any], action: str, public: dict[str, Any]) -> AgentIdentity:
    identity, ctx = kwargs.get("identity"), kwargs.get("_ctx") or {}
    if not isinstance(identity, AgentIdentity) or ctx.get("subagent_run") is True:
        raise GitWriteRefused(
            PERMISSION_DENIED, "subagent", "Sub-agents cannot use git_write; report it instead."
        )
    if destructive_ops.is_held(identity):
        raise _agent_busy()
    if not _approved(kwargs, identity, action, public):
        raise GitWriteRefused(
            PERMISSION_DENIED,
            "not_approved",
            "git_write runs only after approval (the card, the Auto reviewer, or YOLO).",
        )
    return identity


async def _project_root(kwargs: dict[str, Any], identity: AgentIdentity) -> Path:
    """專案只來自 ctx 或 session 綁的專案；要過共用閘門，而且在專用空間裡."""
    ctx, session_id = kwargs.get("_ctx") or {}, kwargs.get("session_id")
    project_id = await session_project_id(ctx, session_id)
    verdict = None
    if project_id:
        verdict = await check_project_root(project_id, identity, structural=True)
    if verdict is None or not verdict.root:
        # 核准之後才換掉的、或剛好讀不到：說對原因，不說成沒有專案（ADR-0378）
        why = await project_refusal(ctx, session_id, found=(project_id, None))
        if why:
            message, suggestion = refusal_told(why)
            raise GitWriteRefused(PERMISSION_DENIED, why, message, suggestion=suggestion)
    if verdict is None or verdict.reason or not verdict.root:
        raise GitWriteRefused(
            PERMISSION_DENIED, "no_project", "This conversation has no project git_write can use."
        )
    root = Path(verdict.root)
    if structural_scope(root, configured_projects_root()).kind != "ok":
        raise GitWriteRefused(
            PERMISSION_DENIED,
            NOT_IN_PROJECT_SPACE,
            "git_write only works for projects in the dedicated project space.",
        )
    return root


async def _runner(
    kwargs: dict[str, Any], identity: AgentIdentity, public: dict[str, Any]
) -> tuple[Path, ExecutorGit]:
    root = await _project_root(kwargs, identity)
    grant = take_grant(
        identity, kwargs.get("session_id"), kwargs.get("_call_id"), tool=GIT_WRITE_TOOL, args=public
    )
    ctx = kwargs.get("_ctx") or {}
    now = get_current_epoch()  # 在場在執行當下重算：降級後層級變 none（ADR-0366）
    scope = await command_scope(identity, root, grant, attended=attended_now(ctx, now))
    if scope.grant.policy_level != "executor":
        if turn_lapsed(ctx, now):
            raise _PresenceLapsedError
        raise IsolationUnavailableError(ISOLATION_UNAVAILABLE)
    return root, ExecutorGit(scope, root)


async def git_write(action: str = "", **kwargs: Any) -> str:
    """在專用空間的專案裡 commit，或從目前的 commit 建新分支並切過去."""
    public = {
        "action": action,
        "branch": kwargs.get("branch"),
        "message": kwargs.get("message"),
        "paths": kwargs.get("paths"),
    }
    branch = str(public["branch"] or "")
    since = running_commands.mark()  # 讀專案之前（ADR-0363）
    if action not in ACTIONS:
        return build_tool_error(VALIDATION_ERROR, "Use commit or new_branch.", reason="bad_action")
    try:
        identity = _caller(kwargs, action, public)
        root, runner = await _runner(kwargs, identity, public)
        ctx, session_id = kwargs.get("_ctx") or {}, kwargs.get("session_id")
        project_id = await session_project_id(ctx, session_id)
        owner = call_owner(identity, ctx, session_id, project_id, root, since)

        def stopped() -> bool:
            return own_turn_over(ctx) or running_commands.called_off(owner) is not None

        if action == "new_branch":
            await new_branch(str(root), runner, identity, branch=branch, stopped=stopped)
            return build_tool_success(f"Created branch {branch} and switched to it.", branch=branch)
        paths = list(public["paths"] or [])
        new = await commit(
            str(root), runner, identity,
            branch=branch, message=str(public["message"] or ""), paths=paths, stopped=stopped,
        )  # fmt: skip
        return build_tool_success(
            f"Committed {len(paths)} file(s) to {branch}.", commit=new, branch=branch
        )
    except GitWriteRefused as exc:
        return exc.tool_error
    except _PresenceLapsedError:
        return presence_lapsed_error(GIT_WRITE_TOOL, kwargs.get("_ctx") or {})
    except IsolationUnavailableError as exc:
        return build_tool_error(
            UPSTREAM_ERROR,
            "git_write was not run: the isolated executor is not available for this project.",
            suggestion="Do not run it another way; tell the user.",
            reason=ISOLATION_UNAVAILABLE,
            isolation_reason=exc.reason,
        )
