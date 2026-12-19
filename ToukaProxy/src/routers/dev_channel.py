"""開發者通道的入口（ADR-0335 PR 1b，暫時功能）.

- 管理員入口 ``/dev-channel/admin/*``：只給人類管理員（管理員代打不算），寫入另查 CSRF Origin。
- 開發者入口 ``/dev-channel/dev/*``：只認開發者憑證（標頭由 ``dev_channel_auth`` 讀），
  不認登入身分；憑證不轉成身分。
檢查（開關、開啟者）都在存檔服務的鎖裡做，這裡只把結果對到錯誤碼。
"""

import logging
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request, Response

from src.core.exceptions import ErrorCode, ToukaException
from src.models.dev_channel import (
    DEFAULT_REPORT_PAGE,
    MAX_REPORT_PAGE,
    ActiveWork,
    DevAnnouncementCreated,
    DevAnnouncementIn,
    DevChannelHistory,
    DevChannelState,
    DevChannelStatus,
    DevChannelSwitch,
    DevCredentialCreated,
    DevReport,
    DevReportPage,
    DevReportStatusIn,
    ReportStatus,
)
from src.models.identity import AgentIdentity
from src.routers.system import restore_in_progress
from src.services.active_work import active_work_counts
from src.services.authorization_gateway import require_admin_human
from src.services.dev_channel_auth import require_dev_channel_token
from src.services.dev_channel_store import (
    REFUSED_BACKWARDS,
    REFUSED_BUSY,
    REFUSED_CLOSED,
    REFUSED_NOT_ENABLER,
    REFUSED_NOT_FOUND,
    REFUSED_OFF,
    Outcome,
    get_dev_channel_admin_store,
    get_dev_channel_dev_store,
)
from src.utils.csrf_guard import verify_origin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dev-channel", tags=["dev-channel"])

_require_admin_human = require_admin_human
_require_dev_token = require_dev_channel_token

_REFUSAL_CODES: Final = {
    REFUSED_OFF: ErrorCode.DEV_CHANNEL_SWITCH_OFF,
    REFUSED_NOT_ENABLER: ErrorCode.DEV_CHANNEL_NOT_ENABLER,
    REFUSED_NOT_FOUND: ErrorCode.DEV_CHANNEL_REPORT_NOT_FOUND,
    REFUSED_BACKWARDS: ErrorCode.DEV_CHANNEL_STATUS_BACKWARDS,
    REFUSED_BUSY: ErrorCode.DEV_CHANNEL_BUSY,
    REFUSED_CLOSED: ErrorCode.DEV_CHANNEL_OFF,
}


def _value[T](outcome: Outcome[T]) -> T:
    if outcome.refusal is not None or outcome.value is None:
        raise ToukaException(_REFUSAL_CODES.get(outcome.refusal or "", ErrorCode.SYSTEM_ERROR))
    return outcome.value


def _status(state: DevChannelState) -> DevChannelStatus:
    return DevChannelStatus(
        enabled=state.enabled,
        enabled_by=state.enabled_by,
        enabled_at=state.enabled_at,
        has_credential=bool(state.token_hash),
    )


# --- 管理員入口 ---


@router.get("/admin/status", response_model=DevChannelStatus)
def channel_status(
    _admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> DevChannelStatus:
    """開關與有沒有憑證（不含雜湊）。"""
    return _status(get_dev_channel_admin_store().state())


@router.post("/admin/switch", response_model=DevChannelStatus)
async def set_switch(
    request: Request,
    body: DevChannelSwitch,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> DevChannelStatus:
    """打開或關閉；換一位管理員打開時舊憑證作廢。"""
    verify_origin(request)
    store = get_dev_channel_admin_store()
    state = _value(await store.set_switch(admin.agent_id, enabled=body.enabled))
    logger.info("Dev channel switched %s by %s.", "on" if body.enabled else "off", admin.agent_id)
    return _status(state)


@router.post("/admin/credential", response_model=DevCredentialCreated)
async def create_credential(
    request: Request,
    response: Response,
    admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> DevCredentialCreated:
    """產生開發者憑證：只有開啟者、開關開著；明文只在這次回應出現。"""
    verify_origin(request)
    response.headers["Cache-Control"] = "no-store"
    token = _value(await get_dev_channel_admin_store().create_credential(admin.agent_id))
    logger.info("Dev channel credential created by %s.", admin.agent_id)
    return DevCredentialCreated(token=token)


@router.delete("/admin/credential", response_model=DevChannelStatus)
async def revoke_credential(
    request: Request, admin: Annotated[AgentIdentity, Depends(_require_admin_human)]
) -> DevChannelStatus:
    """作廢開發者憑證（降低風險的動作，任何人類管理員都可以）。"""
    verify_origin(request)
    store = get_dev_channel_admin_store()
    _value(await store.revoke_credential())
    logger.info("Dev channel credential revoked by %s.", admin.agent_id)
    return _status(store.state())


@router.get("/admin/history", response_model=DevChannelHistory)
def channel_history(
    response: Response,
    _admin: Annotated[AgentIdentity, Depends(_require_admin_human)],
) -> DevChannelHistory:
    """全部回報與公告（設定頁用，開關關著也能看歷史）；回報是代理人寫的不可信文字。"""
    response.headers["Cache-Control"] = "no-store"
    return get_dev_channel_admin_store().history()


# --- 開發者入口 ---


@router.get("/dev/reports", response_model=DevReportPage)
def list_reports(
    _state: Annotated[DevChannelState, Depends(_require_dev_token)],
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_REPORT_PAGE)] = DEFAULT_REPORT_PAGE,
    status: ReportStatus | None = None,
) -> DevReportPage:
    """編號大於 ``after`` 的回報（舊到新）與目前最新的編號。"""
    reports, latest = get_dev_channel_dev_store().list_reports(
        after=after, limit=limit, status=status
    )
    return DevReportPage(reports=reports, latest_id=latest)


@router.get("/dev/reports/{report_id}", response_model=DevReport)
def get_report(
    report_id: int, _state: Annotated[DevChannelState, Depends(_require_dev_token)]
) -> DevReport:
    """一則回報。"""
    report = get_dev_channel_dev_store().get_report(report_id)
    if report is None:
        raise ToukaException(ErrorCode.DEV_CHANNEL_REPORT_NOT_FOUND)
    return report


@router.post("/dev/reports/{report_id}/status", response_model=DevReport)
async def set_report_status(
    report_id: int,
    body: DevReportStatusIn,
    state: Annotated[DevChannelState, Depends(_require_dev_token)],
) -> DevReport:
    """標狀態，只往前。"""
    store = get_dev_channel_dev_store()
    return _value(
        await store.set_report_status(report_id, body.status, credential_hash=state.token_hash)
    )


@router.post("/dev/announcements", response_model=DevAnnouncementCreated)
async def add_announcement(
    body: DevAnnouncementIn, state: Annotated[DevChannelState, Depends(_require_dev_token)]
) -> DevAnnouncementCreated:
    """發公告給全部或指定的靈魂。"""
    store = get_dev_channel_dev_store()
    created = await store.add_announcement(
        body.text, body.targets, credential_hash=state.token_hash
    )
    return DevAnnouncementCreated(announcement_id=_value(created))


@router.get("/dev/activity", response_model=ActiveWork)
async def activity(
    _state: Annotated[DevChannelState, Depends(_require_dev_token)],
) -> ActiveWork:
    """正在跑的工作，只有數量。要在事件迴圈上跑：串流、核准的登記表只能在那裡碰。"""
    return active_work_counts(restoring=restore_in_progress())
