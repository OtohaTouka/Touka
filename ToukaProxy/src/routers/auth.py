"""Authentication Router for ToukaProxy.

Handles registration, login, logout, and token refresh.
Enforces Identity SSOT and Error SSOT mandates.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass

import jwt
from fastapi import (  # noqa: TC002
    APIRouter,
    Cookie,
    Depends,
    File,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field  # noqa: TC002
from starlette.background import BackgroundTask

from src.config import (
    AUTH_RATE_LIMIT_MAX,
    AUTH_RATE_LIMIT_WINDOW_SEC,
    CLOUD_MODE,
    SECURE_COOKIES,
)
from src.core.exceptions import ErrorCode, ToukaException
from src.core.security import AuthSecretManager
from src.models.user import LogoutResult, User, UserCreate, UserOut  # noqa: TC001
from src.services.auth_service import (
    AuthService,
    access_token_is_stale,
    access_token_principal,
    refresh_token_place,
)
from src.services.avatar_service import delete_avatar, save_avatar
from src.services.environment_record import get_environment_record
from src.services.gdpr_export_service import create_encrypted_export
from src.services.isolation.project_binding import clear_owned_projects
from src.services.password_work import (  # noqa: TC001
    SignInCard,
    confirm_password,
    count_password_attempt,
    run_password_retry,
    run_password_work,
)
from src.services.registration import refuse_if_registration_closed
from src.services.resource_manager import resource_manager
from src.services.user_service import UserService
from src.utils import schedules_db
from src.utils.async_db import guarded_db
from src.utils.client_source import client_source
from src.utils.csrf_guard import verify_origin
from src.utils.rate_limiter import RateLimiter, take
from src.utils.time_utils import get_current_epoch

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# 登入算兩格（ADR-0380）：同一個來源試同一個信箱（打對只清這格）、
# 同一個來源全部加起來（成功也算、不清）
LOGIN_SOURCE_FACTOR = 5
REFRESH_PLACE_FACTOR = 10  # 續期照登入的那一處算，不照來源
login_rate_limiter = RateLimiter(
    max_attempts=AUTH_RATE_LIMIT_MAX,
    window_sec=AUTH_RATE_LIMIT_WINDOW_SEC,
)
login_source_limiter = RateLimiter(
    max_attempts=AUTH_RATE_LIMIT_MAX * LOGIN_SOURCE_FACTOR,
    window_sec=AUTH_RATE_LIMIT_WINDOW_SEC,
)

# P6 fix: rate limiters for register and refresh endpoints
register_rate_limiter = RateLimiter(
    max_attempts=AUTH_RATE_LIMIT_MAX,
    window_sec=AUTH_RATE_LIMIT_WINDOW_SEC,
)
refresh_rate_limiter = RateLimiter(
    max_attempts=AUTH_RATE_LIMIT_MAX * REFRESH_PLACE_FACTOR,
    window_sec=AUTH_RATE_LIMIT_WINDOW_SEC,
)


def _source(request: Request) -> str:
    """登入與註冊計次用的來源（規則在 ``client_source``）。"""
    return client_source(
        request.client.host if request.client else None,
        request.headers.get("X-Real-IP"),
        ",".join(request.headers.getlist("X-Forwarded-For")),
        cloud_mode=CLOUD_MODE,
    )


def get_auth_service() -> AuthService:
    """獲取驗證服務實例。"""
    return AuthService()


def get_current_user(
    token: str = Depends(oauth2_scheme),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> User:
    """根據 Access Token 獲取目前的使用者身分物件。"""
    try:
        payload = jwt.decode(token, AuthSecretManager.get_secret(), algorithms=["HS256"])
        user_id: str | None = payload.get("sub")
        if user_id is None:
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
        # #1/#3 fix: a refresh/service token must not authenticate as a Bearer.
        # ADR-0304：人類只收 access；沒有 type 的卡（首裝卡、代理人卡）不能變成使用者
        if payload.get("type") != "access":
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    except jwt.InvalidTokenError as e:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN) from e

    users = auth_service.get_all_users()
    user = next((u for u in users if u.id == user_id), None)
    if user is None:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    if not user.is_active:  # DA23: suspended users' tokens are rejected
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    # 修復 1：改密碼即撤——簽發於最近一次密碼變更之前的 access token 立即失效
    # （不再有 1h 殘活窗）。判準 SSOT 見 auth_service.access_token_is_stale。
    if access_token_is_stale(payload, user):
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    return user


@dataclass(frozen=True)
class UserSession:
    """已登入的人類與這處登入狀態的 ``sid``（本人驗證用，ADR-0352）。"""

    user: User
    sid: str


def get_current_user_session(
    token: str = Depends(oauth2_scheme),  # noqa: B008
    user: User = Depends(get_current_user),  # noqa: B008
) -> UserSession:
    """``get_current_user`` 再加上這處的 ``sid``；沒有 ``sid`` 的舊卡回 401，讓前端續期換新卡。"""
    principal = access_token_principal(token)
    if principal is None or principal[0] != user.id or principal[1] is None:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    return UserSession(user=user, sid=principal[1])


class LoginRequest(BaseModel):
    """使用者登入請求模型。"""

    email: EmailStr
    password: str


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """Set the refresh token HttpOnly cookie (H1 SSOT helper).

    Uses SECURE_COOKIES config value to control the secure flag:
    - False  → development (HTTP localhost)
    - True   → production (requires HTTPS / TLS at reverse proxy)
    """
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        max_age=30 * 24 * 3600,
        samesite="lax",
        path="/",
        secure=SECURE_COOKIES,  # H1 fix: configurable via SECURE_COOKIES env var
    )


@router.post("/register", response_model=UserOut)
async def register(
    request: Request,
    user_data: UserCreate,
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> UserOut:
    """註冊新使用者（管理員能關掉；ADR-0381）。關著時格式正確的都得到同一個回答，不記次數。"""
    refuse_if_registration_closed()
    if not take(get_current_epoch(), (register_rate_limiter, _source(request))):
        raise ToukaException(ErrorCode.AUTH_RATE_LIMITED)

    def _create() -> User:
        refuse_if_registration_closed()  # 排隊等算密碼的時候可能剛被關掉
        return auth_service.create_user(
            email=user_data.email, password=user_data.password, role="normal"
        )

    return await run_password_work(_create)


@router.post("/login")
async def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> dict:
    """使用者登入：核發 Access Token 並在 Cookie 設定 Refresh Token.

    H2、ADR-0380：先記次數、再驗密碼（驗證在執行緒裡，驗完才記的話，同時送很多個就全部過得了檢查）。
    H1 fix: sets Cookie secure flag from SECURE_COOKIES config.
    ADR-0337：先查來源（其他埠的網頁不能換掉這個瀏覽器的續期卡，也不用掉次數）。
    """
    verify_origin(request)
    source = _source(request)
    account = f"{source}|{req.email}"
    if not take(get_current_epoch(), (login_rate_limiter, account), (login_source_limiter, source)):
        raise ToukaException(ErrorCode.AUTH_RATE_LIMITED)

    # 同一個瀏覽器重新登入：換掉它原本那張續期卡，不另外多一處（ADR-0334）
    tokens = await run_password_work(
        auth_service.authenticate_user,
        req.email,
        req.password,
        replaces_refresh_token=request.cookies.get("refresh_token"),
    )
    login_rate_limiter.reset(account)

    # H1: use helper that reads SECURE_COOKIES config
    _set_refresh_cookie(response, tokens["refresh_token"])

    return {
        "access_token": tokens["access_token"],
        "token_type": tokens["token_type"],
    }


@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(None),
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> dict:
    """重新整理 Access Token.

    H6 fix: also rotates the refresh token (issues a new one in the cookie).
    ADR-0337：先查來源、再算次數與讀 cookie——同一台電腦其他埠的網頁會帶著這個瀏覽器的 cookie，
    不擋的話能讀到登入卡、換掉續期卡，或用掉你的續期次數。
    ADR-0380：次數照登入的那一處算；沒帶卡或卡無效的本來就換不到，不計次。
    """
    verify_origin(request)
    if not refresh_token:
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN, detail_override="Missing refresh token")
    place = refresh_token_place(refresh_token)
    if place and not take(get_current_epoch(), (refresh_rate_limiter, place)):
        raise ToukaException(ErrorCode.AUTH_RATE_LIMITED)

    # H6: refresh_access_token now returns both tokens (rotation)
    new_tokens = auth_service.refresh_access_token(refresh_token)

    # H1 + H6: rotate cookie with new refresh token
    _set_refresh_cookie(response, new_tokens["refresh_token"])

    return {
        "access_token": new_tokens["access_token"],
        "token_type": "bearer",
    }


def _logout_with_cookie(
    request: Request, response: Response, auth_service: AuthService, *, everywhere: bool
) -> LogoutResult:
    """兩個登出端點共用：憑 refresh cookie 登出，處理完成時不論有沒有登出都清 cookie。

    P3（認證縫）：憑 refresh cookie、不靠 get_current_user（需有效 Bearer）——使用者閒置逾 1h
    （access 過期）點登出即得 401 → revoke 從未執行 → 30 天 refresh cookie 完好 → 下次開頁
    session 自動復活（「登出了其實沒登出」）。ADR-0334 修訂：只有帳號裡現存的一處的卡才動手，
    作廢的舊卡不能再拿來把人登出；回應的 ``revoked`` 說有沒有真的登出。
    ADR-0337：先查來源，其他埠的網頁不能經由後端把你登出。
    """
    verify_origin(request)
    revoked = auth_service.logout_with_refresh_token(
        request.cookies.get("refresh_token"), everywhere=everywhere
    )
    response.delete_cookie("refresh_token", path="/")
    return LogoutResult(message="Logged out", revoked=revoked)


@router.post("/logout", response_model=LogoutResult)
async def logout(
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> LogoutResult:
    """只登出這一處（ADR-0336）：別處的登入不受影響，這處的登入卡立刻失效。"""
    return _logout_with_cookie(request, response, auth_service, everywhere=False)


@router.post("/logout/all", response_model=LogoutResult)
async def logout_all(
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
) -> LogoutResult:
    """登出所有地方（ADR-0336）：撤銷這個帳號所有登入並設水位；換後端也走這裡（ADR-0297）。

    其他網站靠 refresh cookie 的 SameSite=lax 送不出 cookie；同一台電腦其他埠的網頁算同站、
    送得出，所以和另外三個 cookie 入口一樣先查來源（ADR-0337，名單和 CORS 共用）。
    """
    return _logout_with_cookie(request, response, auth_service, everywhere=True)


@router.get("/me", response_model=UserOut)
async def get_me(
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> UserOut:
    """獲取目前登入使用者的詳細資料。"""
    return current_user


class ChangePasswordRequest(BaseModel):
    """Self-service password change payload (DA25)."""

    current_password: str
    new_password: str = Field(min_length=8)


@router.post("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),  # noqa: B008
    card: SignInCard = None,
) -> dict:
    """Change the authenticated user's OWN password (DA25).

    Requires the current password (a stolen access token alone cannot rotate it); clears
    any temp-password flag and revokes existing refresh tokens, so the user must re-login.
    """
    count_password_attempt(card, current_user.id)  # 改成功後這一處的卡就作廢，不用清次數
    change = UserService().change_own_password
    await run_password_retry(
        change, current_user.id, req.current_password, req.new_password, card=card
    )
    return {"status": "success", "message": "Password changed. Please log in again."}


# users.json 每個請求都會讀：每個人能放進去的字數要有上限。只限「改自己」這一步，不寫在 User 上——
# 已經存進去的超長內容仍要讀得進來，管理員也還能處理那個帳號。
PROFILE_NAME_MAX_CHARS = 100
PROFILE_URL_MAX_CHARS = 2_048
PROFILE_BIO_MAX_CHARS = 2_000


class UpdateProfileRequest(BaseModel):
    """Self-service profile-update payload.

    Only the caller's own profile fields are accepted; ``extra="forbid"`` rejects
    role/email/status/owned_agents/password/etc. at the schema boundary (422) — defense
    in depth over ``UserService.update_user_profile``'s safe_fields whitelist.
    """

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=PROFILE_NAME_MAX_CHARS)
    avatar_url: str | None = Field(default=None, max_length=PROFILE_URL_MAX_CHARS)
    bio: str | None = Field(default=None, max_length=PROFILE_BIO_MAX_CHARS)


@router.patch("/me", response_model=UserOut)
async def update_me(
    req: UpdateProfileRequest,
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> UserOut:
    """Update the authenticated user's OWN profile (display_name / avatar_url / bio).

    Identity comes from the verified JWT (``get_current_user``) — never a path param, so
    there is no IDOR surface (unlike the admin ``PATCH /users/{id}``). Only the three
    profile fields are writable; ``extra="forbid"`` and the service-layer whitelist both
    block privilege escalation. Persists via the atomic users write (禁令 21).
    """
    return UserService().update_user_profile(
        current_user.id, req.model_dump(exclude_unset=True)
    )


@router.post("/avatar", response_model=UserOut)
async def upload_avatar(
    file: UploadFile = File(...),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> UserOut:
    """ADR-0106: upload the authenticated user's OWN avatar image (multipart).

    Identity comes from the verified JWT (``get_current_user``) → only the caller's
    own avatar is writable (no IDOR). ``save_avatar`` validates size + magic-byte
    format (rejects SVG/non-images) and stores it via ResourceManager. On success,
    ``avatar_url`` is set to the internal serving path with a cache-busting ``?v``.
    """
    data = await file.read()
    save_avatar(current_user.id, data)  # validates + persists; raises ToukaException on error
    epoch = get_current_epoch()
    return UserService().update_user_profile(
        current_user.id,
        {"avatar_url": f"/v1/users/{current_user.id}/avatar?v={epoch}"},
    )


@router.delete("/avatar", response_model=UserOut)
async def remove_avatar(
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> UserOut:
    """ADR-0106: delete the authenticated user's OWN avatar file and clear avatar_url."""
    delete_avatar(current_user.id)
    return UserService().update_user_profile(current_user.id, {"avatar_url": None})


class ClearMyDataRequest(BaseModel):
    """ADR-0107: self-service personal-data clear payload (password re-entry)."""

    model_config = ConfigDict(extra="forbid")

    current_password: str


@router.post("/clear-my-data")
async def clear_my_data(
    req: ClearMyDataRequest,
    http_request: Request,
    current_user: User = Depends(get_current_user),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
    card: SignInCard = None,
) -> dict:
    """ADR-0107: clear the caller's OWN personal data.

    Scope: profile (display_name/bio), avatar (file + url), the SETTINGS of
    projects the caller owns (DB rows; physical ``root_path`` folders are KEPT,
    and owned projects' sessions are un-linked via ``project_id=NULL`` — their
    conversation content is preserved), every soul avatar source the caller
    set (ADR-0351), and the record of when the caller's computer settings
    changed (ADR-0397; what a soul was already told stays in the conversation),
    and when the caller's schedules ran (ADR-0400; the last hour and the schedules
    themselves stay). Account (email/password/role/owned_agents),
    agent conversations/memory, and audit trails are NOT touched.

    Safeguards: identity from JWT (self only, no IDOR), CSRF Origin guard, and
    password re-entry (a stolen access token alone cannot trigger it — DA25 pattern).
    No full-system backup (deliberately light per the data scope).
    """
    verify_origin(http_request)
    await confirm_password(card, current_user, req.current_password, auth_service=auth_service)

    # 1) Owned-project settings: delete rows + un-link sessions; keep physical folders.
    cleared_projects = await clear_owned_projects(current_user.id)
    # 2) Profile fields (incl. avatar_url=None) — the reliable DB clear runs first so a
    #    locked/unremovable avatar FILE cannot leave the profile half-cleared.
    UserService().update_user_profile(
        current_user.id, {"display_name": "", "bio": "", "avatar_url": None}
    )
    # 3) Avatar file — best-effort (avatar_url is already cleared); a locked file
    #    (e.g. AV scan) must not 500 the whole clear (mirrors user_service.delete_user).
    with contextlib.suppress(Exception):
        delete_avatar(current_user.id)
    logger.warning(
        "AUDIT: user %s self-cleared personal data (project_settings=%d; "
        "physical folders + agent data + account + audit retained)",
        current_user.id,
        cleared_projects,
    )
    # 4) These two last: if they cannot be deleted, the rest is already cleared (still a 500).
    async with guarded_db() as db:
        await schedules_db.clear_runs(db, current_user.id)
        await db.commit()
    await get_environment_record().forget_person(current_user.id)
    return {
        "status": "cleared",
        "cleared": {"profile": True, "avatar": True, "project_settings": cleared_projects,
                    "setting_changes": True, "schedule_runs": True},
        "retained": {
            "account": True,
            "agent_data": True,
            "project_folders": True,
            "schedules": True,
            "audit": True,
        },
    }


class ExportMyDataRequest(BaseModel):
    """ADR-0110：自助 GDPR 資料匯出請求（密碼再驗 + 加密密語）。"""

    model_config = ConfigDict(extra="forbid")

    current_password: str
    # 匯出含對話與記憶（高敏個資）→ 強制加密；密語下限 12（比照 ADR-0108 下載）。
    passphrase: str = Field(min_length=12)


@router.post("/export-my-data")
async def export_my_data(
    req: ExportMyDataRequest,
    http_request: Request,
    current_user: User = Depends(get_current_user),  # noqa: B008
    auth_service: AuthService = Depends(get_auth_service),  # noqa: B008
    card: SignInCard = None,
) -> FileResponse:
    """ADR-0110：匯出呼叫者本人的完整個資為 AES-256 加密 ZIP（GDPR 資料可攜權）。

    內含（脫敏）profile、頭像、對話、專案，以及每個自有 agent 的事實記憶與個人硬碟檔案。
    機密（密碼雜湊／token）、向量嵌入（衍生）與全域設定一律排除。

    防護：身分取自 JWT（僅本人、無 IDOR），CSRF Origin 守衛，密碼再驗（被竊 access
    token 亦無法單獨觸發——DA25 模式），即時加密（明文永不離開伺服器），串流後即刪暫存。
    **純唯讀**——完全不修改任何既有資料（含 agent / soul），符合常駐約束。
    """
    verify_origin(http_request)
    current_user = await confirm_password(
        card, current_user, req.current_password, auth_service=auth_service
    )
    enc_path = await create_encrypted_export(current_user, req.passphrase)
    logger.warning("AUDIT: user %s exported personal data (GDPR, encrypted)", current_user.id)
    epoch = int(get_current_epoch())
    return FileResponse(
        enc_path,
        media_type="application/zip",
        filename=f"touka_export_{current_user.id}_{epoch}.zip",
        background=BackgroundTask(resource_manager.remove_file, enc_path),
    )
