"""身分服務 (IdentityService) 模組.

負責 Touka 系統中代理人身分的發行與驗證。
採用 JWT (JSON Web Token) 作為核心認證機制，並與權限系統 (PermissionService) 深度連動，
確保所有入站請求具備合法且經驗證的身分主權.
"""

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

import jwt

from src.core.security import AuthSecretManager
from src.models.identity import AgentIdentity
from src.models.user import User
from src.services import auth_service as auth_service_module
from src.services.agent_service import agent_service
from src.services.permission_service import permission_service
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)

# 首裝卡（LDH）的記號（ADR-0304）：系統認領後驗卡一律拒絕
LDH_CARD_SOURCE = "ldh"
JWT_ALGORITHM = "HS256"


class BearerKind(StrEnum):
    """一張 Bearer 卡是什麼（ADR-0352 PR 2a D3-1）."""

    HUMAN = "human"  # 人類的 access token（使用者還在、啟用中、沒被撤銷）
    AGENT = "agent"  # 其他有效的卡（代理卡，沒有 type）
    LDH = "ldh"  # 首裝卡，系統還沒認領
    INVALID = "invalid"  # 解不開、沒有 sub、type 不對、帳號不在、停權、已撤銷、已認領的首裝卡


@dataclass(frozen=True)
class BearerClass:
    """``classify_bearer`` 的結果；``HUMAN`` 時帶使用者與這處的 ``sid``（舊卡沒有）."""

    kind: BearerKind
    user: User | None = None
    sid: str | None = None


def decode_bearer(token: str) -> dict[str, Any] | None:
    """解 Bearer 卡：驗簽章、到期與 ``iat``（和 ``routers/auth.get_current_user`` 同一組選項）."""
    try:
        return jwt.decode(token, AuthSecretManager.get_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        return None


def classify_bearer(payload: dict[str, Any] | None, users: list[User]) -> BearerClass:
    """把解開的卡分類（ADR-0352 PR 2a D3-1）；``verify_token`` 與本人驗證的閘道共用.

    照 ``verify_token`` 原本的順序：沒有 ``sub``、``type`` 不是 None 或 access → 無效；``sub``
    是使用者時，要是 access、啟用中、沒被撤銷才是人類；access 卡的帳號不在了（被刪）就無效；
    首裝卡只在系統還沒認領時有效；其他都是代理卡。純函式：users 由呼叫端讀。
    """
    if payload is None:
        return BearerClass(BearerKind.INVALID)
    sub = payload.get("sub")
    card_type = payload.get("type")
    if not isinstance(sub, str) or not sub or card_type not in (None, "access"):
        return BearerClass(BearerKind.INVALID)
    user = next((u for u in users if u.id == sub), None)
    if user is not None:
        if (
            card_type != "access"
            or not user.is_active
            or auth_service_module.access_token_is_stale(payload, user)
        ):
            return BearerClass(BearerKind.INVALID)
        sid = payload.get("sid")
        return BearerClass(
            BearerKind.HUMAN, user=user, sid=sid if isinstance(sid, str) and sid else None
        )
    if card_type == "access":  # 只有人領得到這種卡：帳號被刪，卡就跟著失效
        return BearerClass(BearerKind.INVALID)
    if payload.get("src") == LDH_CARD_SOURCE:
        claimed = auth_service_module.users_claimed(users)
        return BearerClass(BearerKind.INVALID if claimed else BearerKind.LDH)
    return BearerClass(BearerKind.AGENT)


def ldh_identity(target_id: str) -> AgentIdentity:  # noqa: IDENTITY_SSOT
    """把首裝卡上的 id（發卡時的 ``X-Agent-ID``、驗卡時的 ``sub``）轉成身分（ADR-0304）.

    發卡與驗卡用同一個判斷。刻意不帶類型旗標（ADR-0147）：``X-Agent-ID`` 由呼叫者控制，
    帶旗標會讓既有靈魂的 id 解析成 Owner。DebugAgent 經 agent_overrides 照舊是 Debugger，
    其他 id 落回 default。
    """
    role = permission_service.get_role_key(target_id)
    caps = permission_service.get_capabilities_by_id(target_id)
    return AgentIdentity.for_role(target_id, role, capabilities=caps)


class IIdentityService(Protocol):
    """身分提供者介面 (Dependency Inversion).

    定義身分驗證與 Token 核發的行為標準，確保系統可以抽換不同的認證供應商.
    """

    def verify_token(self, token: str) -> AgentIdentity | None:
        """驗證 Token 並回傳身分物件."""
        ...

    def issue_token(
        self, identity: AgentIdentity, expires_delta: int | None = None, *, ldh: bool = False
    ) -> str:
        """為指定代理人核發新的 Token；``ldh`` 為 True 時帶首裝卡記號."""
        ...


class JWTAuthenticationProvider(IIdentityService):
    """JWT 身分提供者 (SOLID - Implementation).

    負責 Token 簽署、過期驗證與 AgentIdentity 轉換。
    此實作與權限系統連動，在驗證身分的同時會載入該 Agent 的角色與能力標籤 (Capabilities).
    """

    ALGORITHM = JWT_ALGORITHM
    DEFAULT_EXPIRY = 3600 * 24 * 7  # 預設一週 (7天)

    @property
    def secret(self) -> str:
        """動態獲取驗證金鑰，避免快取 stall。"""
        return AuthSecretManager.get_secret()

    def verify_token(self, token: str) -> AgentIdentity | None:
        """驗證並將 JWT 酬載轉譯為實體 AgentIdentity (SSOT).

        此過程包括：
        1. JWT 簽章與過期校驗.
        2. 提取 'sub' 宣告作為核心 ID.
        3. 向 PermissionService 查詢並綁定角色與能力.

        Args:
            token (str): 待驗證的 JWT 字串.

        Returns:
            AgentIdentity | None: 經驗證的身分物件，若驗證失敗則回傳 None.
        """
        try:
            payload = jwt.decode(token, self.secret, algorithms=[self.ALGORITHM])
            # ADR-0352 PR 2a：分類抽成 classify_bearer，和本人驗證的閘道共用同一個判斷。
            # #1/#3：refresh/service 卡不能當 Bearer；ADR-0304：人類只收 access，沒有 type 的卡
            # 寫了使用者 id 也不能變成那個人；DA23：停權即失效；修復 1／ADR-0336：改密碼、
            # 登出、被擠掉或被撤銷那一處的卡失效；首裝卡只在系統認領前有效。
            # 讀使用者清單出錯會落到下面的 except，回 None（拒絕）
            found = classify_bearer(payload, auth_service_module.AuthService().get_all_users())
            agent_id = payload["sub"] if found.kind is not BearerKind.INVALID else None
            if found.kind is BearerKind.INVALID or agent_id is None:
                logger.warning("Rejected a Bearer card (invalid, revoked or wrong type).")
                return None
            if found.kind is BearerKind.HUMAN and found.user is not None:
                user = found.user
                return AgentIdentity(
                    agent_id=agent_id,
                    human_role=user.role,  # User.role ∈ {admin, normal}＝人類面
                    is_human=True,
                    owned_agents=user.owned_agents,
                    capabilities=["heartbeat_awakening"] if user.role == "admin" else []
                )
            if found.kind is BearerKind.LDH:
                return ldh_identity(agent_id)

            # 非人類：獲取與身分綁定的代理人角色與能力標籤 (連動 PermissionService SSOT)
            # ADR-0147：經 agent_service 帶類型旗標（is_toukasoul/is_custom）套 tag_rules，
            # 靈魂才會解析成 Owner（而非全塌 default Base）。
            role, caps = agent_service.resolve_role_and_caps(agent_id)

            return AgentIdentity.for_role(agent_id, role, is_human=False, capabilities=caps)

        except jwt.ExpiredSignatureError:
            logger.warning("JWT Token has expired.")
            return None
        except jwt.InvalidTokenError as e:
            logger.warning(f"Invalid JWT Token: {e}")
            return None
        except Exception:
            logger.exception("Unexpected error in verify_token")
            return None

    def issue_token(
        self, identity: AgentIdentity, expires_delta: int | None = None, *, ldh: bool = False
    ) -> str:
        """為 Agent 核發 JWT (Identity Issue SSOT).

        Args:
            identity (AgentIdentity): 經驗證的身分對象.
            expires_delta (int | None): 過期秒數，若未提供則使用預設值.
            ldh (bool): 首裝卡（LDH）帶記號，系統認領後驗卡一律拒絕（ADR-0304）.

        Returns:
            str: 簽署完成的 JWT 字串.
        """
        agent_id = identity.agent_id
        now = int(get_current_epoch())
        expiry = now + (expires_delta or self.DEFAULT_EXPIRY)
        payload = {"sub": agent_id, "exp": expiry, "iat": now, "iss": "ToukaProxy"}
        if ldh:
            payload["src"] = LDH_CARD_SOURCE
        return jwt.encode(payload, self.secret, algorithm=self.ALGORITHM)

    def get_identity(self, identity_id: str) -> AgentIdentity:
        """透過 Agent ID 快速解析並組裝身分物件 (不經過 Token 驗證).
        
        此方法主要用於內部服務 (如 Heartbeat 或系統排程) 在已知 ID 的情況下
        獲取該 ID 綁定的角色與能力標籤。
        """
        # ADR-0147：同 verify_token，經 agent_service 帶類型旗標套 tag_rules
        # （靈魂→Owner）；heartbeat/排程喚醒的靈魂才不會全塌 Base。
        role, caps = agent_service.resolve_role_and_caps(identity_id)
        return AgentIdentity.for_role(identity_id, role, capabilities=caps)


# 單例實例 (SSOT Identity Provider)
identity_service = JWTAuthenticationProvider()
