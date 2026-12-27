"""專案的 git 畫面：頂列的分支、側欄的狀態、一個檔的 diff（ADR-0341 PR 2）.

只讀，全部經 ``services/git_read``（不跑 git、不啟動子程序）。

- 誰能看：看得到專案的人（``_can_access_project``，同 ``/files``），再過共用專案根閘門
  （``structural=True``：根路上有連結、受保護的位置、專用空間結構層 ``refused`` 一律 403）。
- 同時數：讀 git 的名額滿了回 429 ``PROJECT_GIT_BUSY``（畫面不重試，等下一次更新）。
- 讀不了：頂列與側欄照 ``state`` 回 200（畫面照狀態說明）；diff 回 409 ``PROJECT_GIT_UNSUPPORTED``
  帶 ``state`` 與 ``reason``。路徑、``base``、``expect`` 不合格 422 ``VALIDATION_ERROR``（``reason``
  是哪一個）。``base`` 只收 ``HEAD`` 或 40 位 commit 編號。
"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Query

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity  # noqa: TC001
from src.models.project_git import GitDiffView, GitHeadView, GitStatusView
from src.routers.ui_sessions import _can_access_project
from src.services import git_read
from src.services.authorization_gateway import require_authenticated
from src.services.project_place import refuse_if_on_computer
from src.services.project_root_gate import check_project_root
from src.utils.git_objects import GitReadError, check_oid
from src.utils.one_at_a_time import KeyBusyError, OneAtATime

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ui/projects", tags=["Project git"])
_require_authenticated = require_authenticated  # 授權閘道（ADR-0245；Guard #24 認 _require_）

MAX_PATH_CHARS = 4096
OID_CHARS = 40
# 讀 git 的名額全系統只有幾個：同一個人同時只能佔一個（多開分頁的另一個回忙碌）
_PER_PERSON = OneAtATime()


async def readable_root(project_id: str, identity: AgentIdentity) -> str:
    """看得到專案、而且專案根過了共用閘門，才回專案根."""
    if not await _can_access_project(identity, project_id):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    verdict = await check_project_root(project_id, identity, structural=True)
    if verdict.reason or not verdict.root:
        logger.info("Files of project %s refused (%s).", project_id, verdict.reason)
        await refuse_if_on_computer(project_id)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return verdict.root


async def _read[T](
    project_id: str, identity: AgentIdentity, work: Callable[[str], Awaitable[T]]
) -> T:
    root = await readable_root(project_id, identity)
    try:
        return await _PER_PERSON.run(identity.agent_id, work(root))
    except (KeyBusyError, git_read.GitBusyError) as exc:
        raise ToukaException(ErrorCode.PROJECT_GIT_BUSY) from exc


@router.get("/{project_id}/git/head")
async def get_git_head(
    project_id: str, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> GitHeadView:
    """頂列：分支、HEAD 的 commit、另外開的 worktree、會不會推到 main."""
    summary = await _read(project_id, identity, git_read.head_summary)
    return GitHeadView.model_validate(dataclasses.asdict(summary))


@router.get("/{project_id}/git")
async def get_git_status(
    project_id: str, identity: Annotated[AgentIdentity, Depends(_require_authenticated)]
) -> GitStatusView:
    """側欄：分支、最近 5 個 commit、已暫存／已修改／新檔（最多 500 個）."""
    status = await _read(project_id, identity, git_read.status)
    return GitStatusView.model_validate(dataclasses.asdict(status))


def _checked_base(base: str) -> str:
    if base == git_read.BASE_HEAD:
        return base
    try:
        return check_oid(base)
    except GitReadError as exc:
        raise ToukaException(ErrorCode.VALIDATION_ERROR, reason="base") from exc


@router.get("/{project_id}/git/diff")
async def get_git_diff(
    project_id: str,
    identity: Annotated[AgentIdentity, Depends(_require_authenticated)],
    path: Annotated[str, Query(max_length=MAX_PATH_CHARS)],
    base: Annotated[str, Query(max_length=OID_CHARS)] = git_read.BASE_HEAD,
    expect: Annotated[str | None, Query(max_length=OID_CHARS)] = None,
) -> GitDiffView:
    """一個檔的工作區內容和 ``base`` 比；``expect`` 是之前看到的內容編號（不同就標出來）."""
    checked = _checked_base(base)

    async def work(root: str) -> git_read.FileDiff:
        try:
            return await git_read.file_diff(root, path, base=checked, expect=expect)
        except git_read.GitStateError as exc:
            if exc.state == git_read.BAD_REQUEST:
                raise ToukaException(ErrorCode.VALIDATION_ERROR, reason=exc.reason) from exc
            raise ToukaException(
                ErrorCode.PROJECT_GIT_UNSUPPORTED, state=exc.state, reason=exc.reason
            ) from exc

    diff = await _read(project_id, identity, work)
    return GitDiffView.model_validate(dataclasses.asdict(diff))
