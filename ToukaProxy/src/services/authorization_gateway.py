"""授權閘道 (Authorization Gateway) — 路由角色檢查的唯一實作（ADR-0239）。

各 router 原本各自定義的 ``_require_*`` 角色 helper 只是 ``AgentIdentity`` 判斷式的薄包裝，
原本歸納為 4 類相同行為加 1 個特例；ADR-0377 拿掉 Owner／admin 那一類，剩 4 個共用函式。
router 以「保留原名稱的別名」
引用（例如 ``_require_mcp_role = require_privileged``），端點簽名、依賴順序、Guard #24／#29
的名稱辨識與 dependency override 皆不變。

共同契約：同步 ``def``、唯一參數 ``identity`` 依賴 ``get_verified_identity``、不記錄日誌、
通過時回傳原 identity。拒絕的錯誤碼：

- ``require_privileged``：``is_admin_or_debugger()``（管理員、管理員代打、Debugger；靈魂不行）→
  ``AUTH_PERMISSION_DENIED``
- ``require_admin_authority``：``is_admin_authority()`` → ``AUTH_ADMIN_REQUIRED``
- ``require_authenticated``：任何已認證身分 → ``AUTH_PERMISSION_DENIED``
- ``require_admin_human``：人類且 admin → ``AUTH_ADMIN_REQUIRED``（自 ``routers/mcp_oauth.py``
  原樣搬移；沒有身分時同樣拒絕）

在函式內直接呼叫（debug／observability）與掛在 ``Depends`` 的兩種用法各自保留：前者遇到
格式錯誤的 body 回 422（body 先驗證），後者回 403（依賴先解）。

``require_human_requester``（ADR-0249 插話）：人類或 admin 代打 → 否則 ``AUTH_PERMISSION_DENIED``。

另有 ``can_drive_soul``／``require_soul_access``（ADR-0245 修補）：不是 Depends，由 pipeline
在解析出靈魂目標後呼叫，判斷呼叫者能不能以該靈魂為對話目標。

``only_admins_own``（ADR-0292）：某個代理人是不是只有人類管理員擁有（專案根的限制只套用在
一般使用者能用的靈魂）。

``require_own_soul``（ADR-0303、ADR-0377）：靈魂身分只能碰自己，或擁有它的每個人都擁有的靈魂
（編輯靈魂、內容快照與舊對話統計用）。

``project_requester``（ADR-0377）：這一輪用對話綁的專案時，要拿來和專案主人比的那個人。

``require_fresh_verification``（ADR-0352）：本人驗證的「每次都要當下驗證」；打開了本人驗證的人類，
這個請求要帶一張綁這處、綁請求摘要的單次票。沒打開的照舊通過（有管理員登記時照 D6 受限）。

``step_up_gate``（ADR-0352 PR 2a）：全 app 的驗證閘，掛在 ``FastAPI(dependencies=...)``，
排在每個路由的依賴前面。依 ``utils/step_up_routes.py`` 的等級檢查「多久內驗證過」或
「當下驗證」；壞卡與匿名放行，
讓端點照原本的認證回 401。WebSocket 只查來源。``require_fresh_now`` 是端點裡依內容再升級用的。
"""

import logging
from typing import cast

from fastapi import Depends, Request, WebSocketException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.security.utils import get_authorization_scheme_param
from starlette import status
from starlette.requests import HTTPConnection

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.user import User
from src.services import step_up_service
from src.services.auth_service import AuthService, access_token_principal
from src.services.identity_router import auth_scheme, get_verified_identity
from src.services.identity_service import BearerKind, classify_bearer, decode_bearer
from src.services.resource_manager import resource_manager
from src.services.step_up_core import is_step_up_enrolled
from src.services.step_up_service import FreshRequest, FreshVerification
from src.utils import step_up_routes
from src.utils.csrf_guard import verify_origin
from src.utils.step_up_policy import DIGEST_CONTEXT_HEADERS, STEP_UP_TICKET_HEADER
from src.utils.step_up_routes import StepUpLevel

logger = logging.getLogger(__name__)


def require_privileged(
    identity: AgentIdentity | None = Depends(get_verified_identity),  # noqa: B008
) -> AgentIdentity:
    """全系統設定閘：管理員權威或 Debugger（``is_admin_or_debugger``）；靈魂（Owner）不行。"""
    if not identity or not identity.is_admin_or_debugger():
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return identity


def require_admin_authority(
    identity: AgentIdentity | None = Depends(get_verified_identity),  # noqa: B008
) -> AgentIdentity:
    """admin-only 閘：人類 admin 權威（``is_admin_authority``，含 admin 代打）。"""
    if not identity or not identity.is_admin_authority():
        raise ToukaException(ErrorCode.AUTH_ADMIN_REQUIRED)
    return identity


def require_authenticated(
    identity: AgentIdentity | None = Depends(get_verified_identity),  # noqa: B008
) -> AgentIdentity:
    """已認證閘：任何有效身分即放行，不看角色。"""
    if not identity:
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return identity


def require_admin_human(
    identity: AgentIdentity | None = Depends(get_verified_identity),  # noqa: B008
) -> AgentIdentity:
    """人類 admin 閘：須為人類且具 admin 權威（admin 代打不算）；沒有身分一律拒絕。"""
    if not identity or not identity.is_admin_human():
        raise ToukaException(ErrorCode.AUTH_ADMIN_REQUIRED)
    return identity


def require_human_requester(
    identity: AgentIdentity | None = Depends(get_verified_identity),  # noqa: B008
) -> AgentIdentity:
    """人類呼叫者閘（ADR-0249 插話）：人類或 admin 代打；其他代理身分一律拒絕。

    非 admin 的 X-Agent-ID 代打、靈魂 token、DebugAgent 都是代理身分（``is_human=False``
    且沒有 admin 權威），不能把文字送進模型的 context。
    """
    if not identity or not (identity.is_human or identity.is_admin_authority()):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)
    return identity


def can_drive_soul(identity: AgentIdentity, soul: AgentIdentity) -> bool:
    """靈魂目標判斷（ADR-0245 修補）：``identity`` 能不能以 ``soul`` 為對話目標（套人設、家對話）。

    admin（含 X-Agent-ID 代打，ADR-0141 §8-1）一律可以；其他人類要擁有該靈魂；
    代理只能是靈魂本身或 DebugAgent。不是 Depends：呼叫端在解析出目標後自己呼叫。
    """
    if identity.is_admin_authority():
        return True
    if identity.is_human:
        return soul.agent_id in identity.owned_agents
    return identity.agent_id in (soul.agent_id, "DebugAgent")


def can_edit_project_reviewer_rules(identity: AgentIdentity, project_owner: str | None) -> bool:
    """專案「給審查員的規則」能不能存與匯入（ADR-0340 E3，禁令 70）。

    人類的專案主人本人，或人類管理員；沒有主人的舊專案只有人類管理員。管理員代打、靈魂、
    Debugger 都不行。不是 Depends：呼叫端查出專案主人後自己呼叫。
    """
    if not identity.is_human:
        return False
    if project_owner and identity.agent_id == project_owner:
        return True
    return identity.is_admin_human()


def only_admins_own(identity: AgentIdentity) -> bool:
    """這個代理人有擁有者，而且全是人類管理員（照 ``users.json`` 的 ``owned_agents``）。

    有一般使用者共同擁有時回 False：一般使用者也能用它對話，不能因為管理員也擁有就放寬。
    """
    roles = [
        user.role
        for user in AuthService().get_all_users()
        if identity.agent_id in user.owned_agents
    ]
    return bool(roles) and all(role == "admin" for role in roles)


def has_another_owner(identity: AgentIdentity, human_id: str) -> bool:
    """除了這個人以外，還有別的使用者擁有這個代理人（照 ``users.json`` 的 ``owned_agents``）。"""
    return identity.agent_id in souls_of_others(human_id)


def souls_of_others(human_id: str) -> frozenset[str]:
    """除了這個人以外的使用者擁有的代理人；一次要看很多個時用，帳號檔只讀一次。"""
    return frozenset(
        agent
        for user in AuthService().get_all_users()
        if user.id != human_id
        for agent in user.owned_agents
    )


def _active_admin(human_id: str) -> User | None:
    users = AuthService().get_all_users()
    user = next((u for u in users if u.id == human_id), None)
    return user if user is not None and user.role == "admin" and user.is_active else None


def is_active_admin(human_id: str) -> bool:
    """這個人現在是啟用中的管理員（開發者通道的開啟者，ADR-0335）。"""
    return _active_admin(human_id) is not None


def owned_only_by_active_admin(identity: AgentIdentity, human_id: str) -> bool:
    """這個人現在是啟用中的管理員、擁有這個代理人，而且沒有別人擁有（開發者通道，ADR-0335）。"""
    owner = _active_admin(human_id)
    if owner is None:
        return False
    return identity.agent_id in owner.owned_agents and not has_another_owner(identity, human_id)


def shares_human_owner(target: AgentIdentity, caller: AgentIdentity) -> bool:
    """擁有 ``caller`` 的每一位人類也都擁有 ``target``（``owned_agents`` 逐字比對）；沒人擁有不算。

    切成靈魂之後看不出是哪一位擁有者，所以有一位沒有 ``target`` 就不行，不然共同擁有者會碰到
    別人的靈魂（ADR-0303、ADR-0377）。SNS 另有 ``utils.sns_reach.sns_may_reach``（同一個靈魂
    直接成立、來源恰好一位擁有者，ADR-0327），不能互相替代。
    """
    owners = [u for u in AuthService().get_all_users() if caller.agent_id in u.owned_agents]
    return bool(owners) and all(target.agent_id in user.owned_agents for user in owners)


def require_own_soul(caller: AgentIdentity, target: AgentIdentity) -> None:
    """靈魂（Owner 角色）只能碰自己或 ``shares_human_owner`` 的靈魂；其他角色由呼叫端自己檢查."""
    if caller.agent_role != "Owner" or caller.agent_id == target.agent_id:
        return
    if not shares_human_owner(target, caller):
        logger.warning("🚫 Outside the owner's souls: %s → %s", caller.agent_id, target.agent_id)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


def project_requester(caller: AgentIdentity) -> str | None:
    """用對話綁的專案時要核對的人；管理員與 Debugger 不用核對，回 None（ADR-0377）.

    專案主人只會是人類：靈魂、被刪帳號留下的卡回空字串，對不上任何主人。
    """
    if caller.is_admin_or_debugger():
        return None
    return caller.agent_id if caller.is_human else ""


def require_soul_access(identity: AgentIdentity, soul: AgentIdentity) -> None:
    """``can_drive_soul`` 的拒絕版：不符回 403 ``AUTH_PERMISSION_DENIED``。"""
    if not can_drive_soul(identity, soul):
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


def can_access_session(
    caller: AgentIdentity,
    session_agent_id: str | None,
    owner_user_id: str | None = None,
) -> bool:
    """DA3 session 存取（IDOR 防線）；路由與 dispatcher 共用（ADR-0245 修補）。

    admin/Debugger 全看；人類是 ``owner_user_id`` 本人直接放行（ADR-0107 聯集）；其餘要
    擁有 session 綁的 agent（``resource_manager.is_owner``）；沒綁 agent 的舊 session 只給
    admin/Debugger。
    """
    if caller.is_admin_or_debugger():
        return True
    if owner_user_id and caller.is_human and caller.agent_id == owner_user_id:
        return True
    if not session_agent_id:
        return False
    if not caller.is_human:
        # 非人類呼叫者（代理）：只接受 session 綁的 agent 等於自己；不走 is_owner 的
        # 「無擁有者」與 30 天分支（ADR-0245 修補）。Debugger 已於上面放行。
        return caller.agent_id == session_agent_id
    return resource_manager.is_owner(AgentIdentity(agent_id=session_agent_id), caller)


async def acting_user_id(request: Request, identity: AgentIdentity) -> str | None:
    """這個請求背後的人類使用者 id（ADR-0352 帳號之間的規則用）.

    看 Bearer 的 ``sub``：admin 用 X-Agent-ID 代打時身分是靈魂，卡仍是 admin 自己的。沒有卡時，
    人類身分本身；都沒有回 None（規則一律當作沒登記）。不是 Depends：端點已有自己的認證依賴。
    """
    credentials = await auth_scheme(request)
    principal = access_token_principal(credentials.credentials if credentials else None)
    if principal is not None:
        return principal[0]
    return identity.agent_id if identity.is_human else None


def _bearer_token(conn: HTTPConnection) -> str | None:
    """Authorization 標頭的 Bearer 卡；和 ``HTTPBearer`` 一樣不分大小寫（PR 2a D1）."""
    scheme, param = get_authorization_scheme_param(conn.headers.get("Authorization"))
    return param if scheme.lower() == "bearer" and param else None


def fresh_request_from(
    conn: HTTPConnection, principal: tuple[str, str | None] | None
) -> FreshRequest:
    """從請求取出當下驗證要看的欄位（唯一一份；驗證閘、依賴與端點裡的升級共用，PR 2a D5）."""
    return FreshRequest(
        principal=principal,
        method=conn.scope["method"],
        path=conn.url.path,
        query=conn.url.query,
        agent_header=conn.headers.get("X-Agent-ID"),
        content_type=conn.headers.get("content-type"),
        ticket=conn.headers.get(STEP_UP_TICKET_HEADER),
        context_headers=tuple(conn.headers.get(name) for name in DIGEST_CONTEXT_HEADERS),
    )


async def require_fresh_verification(
    request: Request,
    _identity: AgentIdentity = Depends(get_verified_identity),  # noqa: B008
    credentials: HTTPAuthorizationCredentials | None = Depends(auth_scheme),  # noqa: B008
) -> FreshVerification:
    """當下驗證（ADR-0352）：打開了本人驗證的人類，要帶綁這處與這個請求的單次票.

    判斷在 ``step_up_service.require_fresh_now``；這裡只從請求取出要看的欄位。不通過回 403
    ``AUTH_STEP_UP_REQUIRED``，附伺服器算好的摘要，前端拿去 ``/auth/step-up/verify`` 換票再重送。
    只用在 ``/auth/step-up/*``（等級 ``SELF``、只影響自己的帳號），所以不套 D6：不然有管理員打開
    之後，其他帳號永遠打不開（PR 2a DEV-B）。這個前提要守住：那個 router 不得加會動到別人帳號的
    入口（管理員重設不給 HTTP 入口，ADR-0352 第 24 點）。
    """
    principal = access_token_principal(credentials.credentials if credentials else None)
    return await step_up_service.require_fresh_now(
        fresh_request_from(request, principal), request.body, self_only=True
    )


async def require_fresh_now(request: Request) -> FreshVerification:
    """端點裡依內容升級成當下驗證（PR 2a D7）：先查來源、再套 D6、最後才作廢票（和驗證閘同一套）."""
    verify_origin(request)
    principal = access_token_principal(_bearer_token(request))
    return await step_up_service.require_fresh_now(
        fresh_request_from(request, principal), request.body
    )


def _route_level(request: Request) -> tuple[str, StepUpLevel] | None:
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    if endpoint is None:
        return None
    key = step_up_routes.route_key(endpoint)
    level = step_up_routes.level_for(request.scope["method"], key)
    if level is None:
        logger.warning("Step-up: unlisted mutating route %s; treating it as ACTION.", key)
        level = StepUpLevel.ACTION
    return key, level


async def step_up_gate(conn: HTTPConnection) -> None:
    """全 app 的驗證閘（ADR-0352 PR 2a D1～D6、D10、D14）.

    - WebSocket：只查來源，不對回 1008。
    - ``PUBLIC``、``SELF``、``NONE``：不檢查。
    - 沒卡、不是 Bearer、壞卡（``classify_bearer`` 判無效）：放行，讓端點照原本的認證回 401。
    - 首裝卡：有人打開了本人驗證就拒絕。代理卡：``FRESH`` 在有管理員打開時拒絕，其他通過。
    - 人類：沒打開的照 D6（有管理員登記時可能回 1126）；打開的照等級檢查時間窗或當下驗證，
      還原中回 409。讀 users.json 出錯往外丟（拒絕）；同一個請求只讀一次。
    """
    if conn.scope["type"] == "websocket":
        try:
            verify_origin(conn)
        except ToukaException:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION) from None
        return
    request = cast("Request", conn)
    found_level = _route_level(request)
    if found_level is None:
        return
    key, level = found_level
    if level in (StepUpLevel.PUBLIC, StepUpLevel.SELF, StepUpLevel.NONE):
        return
    token = _bearer_token(request)
    payload = decode_bearer(token) if token else None
    if payload is None:
        return
    users = AuthService().get_all_users()
    bearer = classify_bearer(payload, users)
    if bearer.kind is BearerKind.INVALID:
        return
    if bearer.kind is BearerKind.LDH:
        step_up_service.refuse_first_install_card(users)
        return
    self_only = key in step_up_routes.SELF_ONLY_ROUTES
    user = bearer.user if bearer.kind is BearerKind.HUMAN else None
    if level is StepUpLevel.FRESH:
        verify_origin(request)
        principal = (user.id, bearer.sid) if user is not None else None
        await step_up_service.require_fresh_now(
            fresh_request_from(request, principal), request.body,
            users=users, self_only=self_only,
        )
        return
    if user is None:
        return
    if not is_step_up_enrolled(user):
        if step_up_service.enrollment_blocks(level, user, users, self_only=self_only):
            raise step_up_service.enroll_first()
        return
    step_up_service.require_recent(user, bearer.sid, level)
