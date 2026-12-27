"""Authentication and User Management Service.

Handles user CRUD against the users.json SSOT, password hashing, and token generation.
"""

import contextlib
import hashlib
import json
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import bcrypt
import jwt

from src.config import (
    AUTH_REFRESH_GRACE_PERIOD_SEC,
    CONFIG_DIR,
    get_initial_admin_password_file,
)
from src.core.exceptions import ErrorCode, ToukaException, load_error_definitions
from src.core.security import AuthSecretManager
from src.models.user import RefreshSession, User
from src.services.resource_manager import resource_manager
from src.services.running_commands import running_commands
from src.services.stream_buffer_service import stream_buffer_service
from src.utils import step_up_policy
from src.utils.time_utils import get_current_epoch
from src.utils.user_access import access_snapshot, lost_access

load_error_definitions()  # Trigger loading of errors.json in case it was cached

logger = logging.getLogger(__name__)

# N4 fix: module-level lock so every AuthService instance shares the same
# serialization guard for the users.json file. threading.Lock is used (not
# asyncio.Lock) because _read_users/_write_users are synchronous and may be
# called from a thread-pool worker in FastAPI's sync-to-async bridge.
_users_file_lock: threading.Lock = threading.Lock()
# 只包住「換檔」與「讀檔」那一下，讓兩者錯開：從 Windows 掛進容器的資料夾，換檔的瞬間檔案會看成不在
# （ADR-0380 決定 12）。可以在拿著 _users_file_lock 時再拿這把，反過來不行
_users_swap_lock: threading.Lock = threading.Lock()
# 讀到過帳號的使用者檔：之後檔案不在就是出錯，不是首次安裝。整個程式共用，因為幾乎每次查帳號都是
# 新的 AuthService；重新啟動就忘記，所以刪掉檔案再重新啟動仍是首次安裝
_files_with_users: set[Path] = set()

# 修復 0（2026-07-11 空密碼事故）：伺服器端密碼策略 SSOT。與前端表單／自助改密碼
# 端點的 pydantic min_length=8 同值；服務層為最終防線，涵蓋所有寫入呼叫者
# （create_user／admin_update_user／change_own_password），前端驗證只是 UX。
MIN_PASSWORD_LENGTH = 8

# 續期卡效期。
REFRESH_TOKEN_TTL_SEC = 30 * 24 * 3600
# 每個帳號最多同時登入幾處（每處一筆 RefreshSession）；超過時最久沒用的那處要重新登入。
MAX_REFRESH_SESSIONS = 10
_INVALID_REFRESH_MSG = "Invalid credentials or password"
# 沒有這個信箱時拿來比的雜湊（輪數和 hash_password 一樣）：有沒有帳號都算一次 bcrypt，回應時間才一樣
_NO_ACCOUNT_HASH = "$2b$12$zxNupYaD1HQYKSFBthbRqef7gD0OzHNKnQZe.RhzzXlFEr2Zo6npm"


@dataclass
class _RefreshOutcome:
    """一次續期的結果：要發的卡，或判定為重用（卡被偷）。"""

    session: RefreshSession | None = None
    reuse: bool = False


def _jti_matches(presented: Any, stored: str | None) -> bool:
    """DA26：常數時間比對（在驗過簽章之後）；兩邊都要是非空字串。"""
    if not (isinstance(presented, str) and presented and stored):
        return False
    return secrets.compare_digest(presented, stored)


def _in_grace(since: int | None, now_sec: int) -> bool:
    return since is not None and now_sec - since <= AUTH_REFRESH_GRACE_PERIOD_SEC


def revoke_all_sessions(user: User, now_sec: int) -> None:
    """撤銷這個帳號所有登入：每個裝置的 session、升級前的舊欄位，並設撤銷水位。

    重用（卡被偷）、停權與解除停權、登出所有地方共用這一個入口（ADR-0334 修訂、ADR-0336）。
    水位讓此刻之前簽發的 access token 與殘留的舊卡一起失效；只往後移，時鐘往回跳也不會放寬。
    """
    user.refresh_sessions = []
    _clear_legacy_fields(user)
    user.tokens_revoked_at = max(user.tokens_revoked_at or 0, now_sec)


def _clear_legacy_fields(user: User) -> None:
    """清掉升級前「帳號只記一張卡」的舊欄位（撤銷全部、舊卡轉換、只登出舊卡那一處共用）。"""
    user.refresh_token_exp = None
    user.refresh_token_jti = None
    user.previous_refresh_jti = None
    user.refresh_jti_rotated_at = None


def _admit_session(
    user: User, session: RefreshSession, now_sec: int, replaces: str | None = None
) -> None:
    """加一處登入：拿掉這個瀏覽器原本那筆（replaces）與過期的，超過上限時移除既有裡最久沒用的。

    新的一定留下（不靠排序，時鐘往回跳也一樣）。
    """
    live = sorted(
        (s for s in user.refresh_sessions if s.exp >= now_sec and s.sid != replaces),
        key=lambda s: s.last_used_at,
    )
    keep = MAX_REFRESH_SESSIONS - 1
    user.refresh_sessions = [*live[max(0, len(live) - keep):], session]


def _session_id_in(refresh_token: str | None, user_id: str) -> str | None:
    """這個瀏覽器原本那張續期卡的 sid（要是同一個使用者、簽章對）；讀不出來回 None。"""
    if not refresh_token:
        return None
    try:
        payload = jwt.decode(
            refresh_token, AuthSecretManager.get_secret(), algorithms=["HS256"],
            options={"verify_exp": False, "verify_iat": False},
        )
    except jwt.InvalidTokenError:
        return None
    sid = payload.get("sid")
    if payload.get("type") != "refresh" or payload.get("sub") != user_id:
        return None
    return sid if isinstance(sid, str) else None


def access_token_principal(token: str | None) -> tuple[str, str | None] | None:
    """人類 access token 的 ``(sub, sid)``；簽章不對、過期或不是 access 回 None（ADR-0352）。

    本人驗證用它找「請求背後的人類與那一處」：admin 用 X-Agent-ID 代打時，身分變成靈魂，
    但 Bearer 仍是那位 admin 自己的卡。只讀卡，不查使用者；呼叫端自己讀 users.json。
    解卡的選項和 ``get_current_user`` 一致（PR 2a D3-1：``iat`` 在未來的卡也拒絕）。
    """
    if not token:
        return None
    try:
        payload = jwt.decode(token, AuthSecretManager.get_secret(), algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return None
    sub, sid = payload.get("sub"), payload.get("sid")
    if payload.get("type") != "access" or not isinstance(sub, str) or not sub:
        return None
    return sub, sid if isinstance(sid, str) and sid else None


def _new_session(now_sec: int, legacy_jti: str | None = None) -> RefreshSession:
    return RefreshSession(
        sid=str(uuid.uuid4()),
        jti=str(uuid.uuid4()),
        exp=now_sec + REFRESH_TOKEN_TTL_SEC,
        created_at=now_sec,
        last_used_at=now_sec,
        legacy_jti=legacy_jti,
    )


def _passes_watermark(user: User, presented_iat: Any) -> bool:
    """續期卡的水位閘：簽發於改密碼／撤銷（max 水位）之前的卡一律無效。

    P3（認證縫 #7）：無 iat 的舊制 token 在水位已設時 fail-closed；
    同秒放行（比照 access_token_is_stale）。
    """
    watermark = max(user.password_changed_at or 0, user.tokens_revoked_at or 0)
    if watermark <= 0:
        return True
    return isinstance(presented_iat, int | float) and presented_iat >= watermark


def _refresh_allowed(user: User, presented_iat: Any) -> bool:
    """停權（DA23）與水位閘，都在重用判定之前。"""
    return user.is_active and _passes_watermark(user, presented_iat)


def _mark_reuse(user: User, outcome: _RefreshOutcome, now_sec: int) -> None:
    revoke_all_sessions(user, now_sec)
    outcome.reuse = True


# 還沒轉換的升級前舊卡那一處：存在帳號的舊欄位裡，沒有 RefreshSession
_LEGACY_FIELDS: Literal["legacy-fields"] = "legacy-fields"
_LivePlace = RefreshSession | Literal["legacy-fields"]


def _live_place(user: User, payload: dict[str, Any], now_sec: int) -> _LivePlace | None:
    """這張（已驗過簽章、type、到期的）續期卡是帳號裡現存的哪一處；作廢的卡回 None。登出靠它判斷。

    有 sid：sid 要是字串而且還在 ``refresh_sessions``（同一處被換掉的舊副本也算，
    和拿去續期被判重用的結果相同）。沒有 sid（升級前的舊卡）：對得上某筆轉換過的 session，
    或對得上還沒轉換、沒過期的舊欄位（``_LEGACY_FIELDS``）。
    停權不擋登出。
    """
    if not _passes_watermark(user, payload.get("iat")):
        return None
    jti = payload.get("jti")
    if "sid" in payload:
        sid = payload["sid"]
        if not isinstance(sid, str):
            return None
        return next((s for s in user.refresh_sessions if s.sid == sid), None)
    converted = next((s for s in user.refresh_sessions if _jti_matches(jti, s.legacy_jti)), None)
    if converted is not None:
        return converted
    legacy_live = user.refresh_token_exp is not None and now_sec <= user.refresh_token_exp
    return _LEGACY_FIELDS if legacy_live and _jti_matches(jti, user.refresh_token_jti) else None


def _log_out_place(user: User, place: _LivePlace) -> None:
    """只登出這一處（ADR-0336）：移除那筆 session，或清掉還沒轉換的舊欄位；不設全域水位。

    這處的 access token 帶著 sid，session 不在了就由 ``access_token_is_stale`` 立刻判失效。
    """
    if place == _LEGACY_FIELDS:
        _clear_legacy_fields(user)
        return
    user.refresh_sessions = [s for s in user.refresh_sessions if s is not place]


def _refresh_with_sid(
    user: User, sid: str, jti: Any, now_sec: int, outcome: _RefreshOutcome
) -> None:
    session = next((s for s in user.refresh_sessions if s.sid == sid), None)
    if session is None or now_sec > session.exp:
        return  # 被擠掉、過期被清或已撤銷：只是無效，不算重用
    if _jti_matches(jti, session.jti):
        # 上一次輪替後 30 秒內不再輪替：這處的請求都拿同一張卡，上一張的寬限保留整整 30 秒，
        # 晚到的請求或回應不會因為中間又換了一次卡而被判成重用
        if not _in_grace(session.rotated_at, now_sec):
            session.previous_jti = session.jti
            session.rotated_at = now_sec
            session.jti = str(uuid.uuid4())
            session.exp = now_sec + REFRESH_TOKEN_TTL_SEC
    elif not (_jti_matches(jti, session.previous_jti) and _in_grace(session.rotated_at, now_sec)):
        if isinstance(jti, str) and jti:
            _mark_reuse(user, outcome, now_sec)
        return
    # 正常輪替，或寬限內（同一處多個分頁）改發這處目前的卡：沿用 jti 與 exp，不拉長寬限
    session.last_used_at = now_sec
    outcome.session = session


def _refresh_legacy(user: User, jti: Any, now_sec: int, outcome: _RefreshOutcome) -> None:
    """升級前的規則（帳號只記一張卡）；對上就轉換成這處的 session。"""
    if not user.refresh_token_exp or now_sec > user.refresh_token_exp:
        return
    stored = user.refresh_token_jti
    if _jti_matches(jti, stored):
        session = _new_session(now_sec, legacy_jti=jti)
        _admit_session(user, session, now_sec)
        user.legacy_converted_at = now_sec
        _clear_legacy_fields(user)
        outcome.session = session
    elif _jti_matches(jti, user.previous_refresh_jti) and _in_grace(
        user.refresh_jti_rotated_at, now_sec
    ):
        return  # 升級那一刻剛好在舊寬限內的並行續期：只當無效（已知限制）
    elif stored and isinstance(jti, str) and jti:
        _mark_reuse(user, outcome, now_sec)


def _refresh_without_sid(user: User, jti: Any, now_sec: int, outcome: _RefreshOutcome) -> None:
    """升級前沒有 sid 的舊卡。"""
    converted = next((s for s in user.refresh_sessions if _jti_matches(jti, s.legacy_jti)), None)
    if converted is not None:
        # 同一張舊卡從轉換那一刻算 30 秒內走寬限（多分頁），超過當成重用
        if _in_grace(converted.created_at, now_sec):
            converted.last_used_at = now_sec
            outcome.session = converted
        else:
            _mark_reuse(user, outcome, now_sec)
    elif user.legacy_converted_at is not None:
        # 轉換前只有一張合法的舊卡，其他沒有 sid 的卡在舊規則下也算重用
        if isinstance(jti, str) and jti:
            _mark_reuse(user, outcome, now_sec)
    else:
        _refresh_legacy(user, jti, now_sec, outcome)


def _rotate_refresh(
    user: User, payload: dict[str, Any], now_sec: int, outcome: _RefreshOutcome
) -> None:
    jti = payload.get("jti")
    if "sid" not in payload:
        _refresh_without_sid(user, jti, now_sec, outcome)
    elif isinstance(payload["sid"], str):
        _refresh_with_sid(user, payload["sid"], jti, now_sec, outcome)
    if outcome.session is not None:
        user.last_active_at = now_sec


def _decode_refresh_token(refresh_token: str) -> dict[str, Any]:
    try:
        # verify_iat=False：iat 用於水位閘（業務時鐘 get_current_epoch），不走 jwt 的 UTC iat
        # 「未成熟」驗證——避免與業務時鐘偏移衝突。簽章/exp 仍驗。
        payload = jwt.decode(
            refresh_token, AuthSecretManager.get_secret(), algorithms=["HS256"],
            options={"verify_iat": False},
        )
    except jwt.InvalidTokenError as e:  # 含 ExpiredSignatureError
        raise ToukaException(
            ErrorCode.AUTH_INVALID_TOKEN, detail_override=_INVALID_REFRESH_MSG
        ) from e
    if payload.get("type") != "refresh":
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN, detail_override=_INVALID_REFRESH_MSG)
    return payload


def refresh_token_place(refresh_token: str) -> str | None:
    """這張續期卡是哪一處登入（續期次數照它算，ADR-0380）；簽章不對、過期、不是續期卡回 None.

    同一處換過卡 ``sid`` 不變，次數接著算；升級前沒有 ``sid`` 的舊卡用使用者編號。
    """
    try:
        payload = _decode_refresh_token(refresh_token)
    except ToukaException:
        return None
    sid = payload.get("sid")
    return f"sid:{sid}" if isinstance(sid, str) else f"user:{payload.get('sub')}"


def _token_pair(user_id: str, now_sec: int, session: RefreshSession) -> dict[str, str]:
    """發一組卡。兩張都帶這處的 sid；refresh token 另帶 jti 與 exp。

    access token 帶 sid（ADR-0336）：這處登出後 session 不在了，``access_token_is_stale``
    立刻判它失效。sid 本身不能拿來做任何事，登出要靠簽過章的續期卡。
    """
    secret = AuthSecretManager.get_secret()
    # 修復 1：iat＝access／refresh 撤銷判準（access_token_is_stale／水位閘）的載體。
    access_payload = {
        "sub": user_id, "type": "access", "iat": now_sec, "exp": now_sec + 3600,
        "sid": session.sid,
    }
    refresh_payload = {
        "sub": user_id, "type": "refresh", "iat": now_sec, "exp": session.exp,
        "jti": session.jti, "sid": session.sid,
    }
    return {
        "access_token": jwt.encode(access_payload, secret, algorithm="HS256"),
        "refresh_token": jwt.encode(refresh_payload, secret, algorithm="HS256"),
    }


def validate_new_password(password: str) -> None:
    """驗證「新密碼」符合策略（非空字串且 ≥ MIN_PASSWORD_LENGTH）；不符即拋。

    只用於**設定新密碼**的路徑——驗證既有密碼（verify_password）不在此列，
    否則歷史短密碼帳號會連登入都不行。
    """
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ToukaException(
            ErrorCode.VALIDATION_ERROR,
            detail_override=(
                f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
            ),
        )


def users_claimed(users: Iterable[User]) -> bool:
    """系統已被人類認領：有任一使用者完成真密碼設定（非暫時密碼；修復 3、ADR-0144 的判準 SSOT）."""
    return any(not u.is_temp_password for u in users)


def access_token_is_stale(payload: dict[str, Any], user: User) -> bool:
    """修復 1：判定 access token 是否簽發於該使用者最近一次密碼變更之前（須拒絕）.

    改密碼的意圖就是「踢掉所有既有 session」——只清 refresh 會留下最長 1 小時的
    舊 access 存活窗（07-11 事故的「一小時後才鎖死」；被竊 token 同理）。判準：
    ``token.iat < user.password_changed_at``。無 ``iat`` 的舊制 token 在時間戳已
    設定時一律視為過期（fail-closed）；同秒邊界（iat == changed_at）放行，讓改完
    密碼立即重新登入不受阻。兩道 Bearer 閘（routers/auth.get_current_user 與
    identity_service.verify_token 人類分支）共用本判準（SSOT）。
    """
    # ADR-0336：帶 sid 的 access token，那一處登出、被擠掉或被撤銷（session 不在了）就失效。
    # 沒有 sid 的（升級前發的，最多 1 小時）照舊只看水位，升級不會把人登出。
    if "sid" in payload:
        sid = payload["sid"]
        if not (isinstance(sid, str) and any(s.sid == sid for s in user.refresh_sessions)):
            return True
    # P3（認證縫）：撤銷水位＝max(改密碼戳, 登出/撤銷戳)。登出（tokens_revoked_at）與
    # 改密碼（password_changed_at）共用同一「此刻之前的 access 全失效」判準（SSOT）。
    watermark = max(user.password_changed_at or 0, user.tokens_revoked_at or 0)
    if watermark <= 0:
        return False
    iat = payload.get("iat")
    if not isinstance(iat, int | float):
        return True
    return iat < watermark


def require_unchanged(card: dict[str, Any] | None, checked: User, now: User | None) -> User:
    """驗完密碼再比一次：帳號被刪、停權、換了密碼，或這張卡登出了就 401；回最新的那一份."""
    if (
        now is None
        or not now.is_active
        or now.hashed_password != checked.hashed_password
        or access_token_is_stale(card or {}, now)
    ):
        raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN)
    return now


def _users_snapshot(users: list[User]) -> list[dict[str, Any]]:
    """比對有沒有改動用（和寫檔同一份欄位）."""
    return [u.model_dump(mode="json") for u in users]


class AuthService:
    """Authentication and User Management Service.
    
    Handles user CRUD against the users.json SSOT, password hashing, and token generation.
    Enforces Error SSOT and Time SSOT mandates.
    Uses bcrypt with SHA256 pre-hashing to bypass the 72-byte password limit.
    """
    
    def __init__(self, users_file_path: str | None = None) -> None:
        """初始化認證服務.

        Args:
            users_file_path (str | None, optional): 使用者資料庫 (users.json) 的實體路徑。預設會從全域設定的 CONFIG_DIR 載入。
        """
        if users_file_path:
            self.users_file_path = Path(users_file_path)
        else:
            self.users_file_path = Path(CONFIG_DIR) / "users.json"

    def _read_users(self) -> list[User]:
        """Read and deserialize users from users.json.

        Distinguishes two cases:
        - File does not exist and this process never read a user from it: fresh install → return [].
        - Anything else (unreadable, corrupt, gone after users were read): raise
          ToukaException(PERSISTENCE_ERROR) so _atomic_users_write never proceeds to
          _write_users and silently overwrites with {"users": []}, and a file that is
          missing for a moment never looks like a fresh install.
        """
        try:
            # 寫入在密碼的執行緒裡，會和這裡同時發生，所以和換檔錯開；別的程式正在動它時稍等再讀
            for wait in (0.005, 0.01, 0.02, 0.04, None):
                try:
                    with _users_swap_lock:
                        seen = self.users_file_path in _files_with_users
                        if not seen and not self.users_file_path.exists():
                            return []
                        content = self.users_file_path.read_bytes().decode("utf-8")
                    break
                except OSError:
                    if wait is None:
                        raise
                    time.sleep(wait)
            data = json.loads(content)
            users = [User(**u) for u in data.get("users", [])]
        except Exception:
            logger.exception(
                "users.json is missing or unreadable; if you deleted it on purpose, restart Touka"
            )
            raise ToukaException(ErrorCode.PERSISTENCE_ERROR) from None
        if users:
            _files_with_users.add(self.users_file_path)
        return users

    def _write_users(self, users: list[User]) -> None:
        """Persist users list to users.json using atomic temp-file rename.

        Write flow: serialize → write to .tmp (same directory = same drive) →
        Path.replace() performs an atomic MoveFileExW rename on Windows.
        If write_bytes() raises mid-way, the target file is untouched.

        N4 fix: must only be called while _users_file_lock is held to prevent
        TOCTOU race conditions in concurrent read-modify-write operations.
        Callers MUST use _atomic_users_write() rather than calling this directly
        when they need atomicity.
        """
        from src.services.resource_manager import resource_manager  # noqa: LOCAL_IMPORT_BAN
        resource_manager.make_dir(self.users_file_path.parent)
        # P3（認證縫）：寫前逐筆重驗——把「毒化落盤→下次 _read_users 全站 500」翻轉成
        # 「毒化當下該請求 fail-loud」。07-11 事故形態＝admin 編輯面把關鍵欄位（role 等）
        # 寫成無效值 → users.json 從此讀不起來、登入/refresh/認證全掛需手工修檔。此處以
        # 與讀取同一份 User schema 重驗（既有合法資料恆通過，僅新毒化被擋）。
        dumped: list[dict[str, Any]] = []
        for u in users:
            u_dump = u.model_dump()
            try:
                User.model_validate(u_dump)
            except Exception as e:
                raise ToukaException(
                    ErrorCode.VALIDATION_ERROR,
                    detail_override="Refusing to persist an invalid user record.",
                ) from e
            dumped.append(u_dump)
        data = {"users": dumped}
        json_data = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        tmp_file = self.users_file_path.parent / f"{self.users_file_path.name}.{uuid.uuid4().hex}.tmp"
        try:
            resource_manager.write_file_binary(tmp_file, json_data)
            
            # Windows 平台併發取代重試防禦
            retries = 5
            for attempt in range(retries):
                try:
                    with _users_swap_lock:
                        resource_manager.move_file(tmp_file, self.users_file_path)
                    break
                except PermissionError as e:
                    if attempt == retries - 1:
                        raise e
                    time.sleep(0.01 * (2 ** attempt))  # 10ms, 20ms, 40ms, 80ms
        finally:
            if resource_manager.exists(tmp_file):
                try:
                    resource_manager.remove_file(tmp_file)
                except OSError:
                    pass
    def _atomic_users_write(self, mutate_fn: Any, *, skip_unchanged: bool = False) -> Any:
        """Atomically read-modify-write users.json under _users_file_lock.

        N4 fix (SOLID-SRP): Encapsulates the locking + read + mutate + write
        pattern so callers never accidentally bypass the serialization guard.

        Args:
            mutate_fn: Callable[[list[User]], Any] — receives the current user
                list, mutates it in place (or replaces it), and returns any
                extra value the caller needs.  The list passed in must be the
                same object that ends up written back.

            skip_unchanged: when True, nothing is written if the list is the
                same as read (ADR-0352: a refused step-up request must not
                rewrite users.json every time).

        Returns:
            Whatever mutate_fn returns.

        ADR-0363：這裡是改使用者檔的唯一入口，所以寫完、放掉鎖之後，在這裡叫停失去存取的人開的指令
        （刪除、停權、登出所有地方、偵測到登入卡重用、改密碼），以及換了主人的靈魂的指令。
        """
        with _users_file_lock:
            users = self._read_users()
            access = access_snapshot(users)
            before = _users_snapshot(users) if skip_unchanged else None
            result = mutate_fn(users)
            if before is None or _users_snapshot(users) != before:
                self._write_users(users)
            lost = lost_access(access, access_snapshot(users))
        if lost:
            running_commands.stop_soon(lost)
            stream_buffer_service.end_turns_soon(lost)  # 他開的輪也停，做過的事照存（ADR-0372）
        return result

    def hash_password(self, password: str) -> str:
        """Hash a password using SHA256 pre-hashing + bcrypt."""
        # Step 1: Pre-hash with SHA256 to handle > 72 bytes
        pre_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
        # Step 2: Bcrypt
        salt = bcrypt.gensalt()
        hashed = bcrypt.hashpw(pre_hash.encode("utf-8"), salt)
        return hashed.decode("utf-8")

    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        """Verify a password using SHA256 pre-hashing + bcrypt."""
        try:
            pre_hash = hashlib.sha256(plain_password.encode("utf-8")).hexdigest()
            return bcrypt.checkpw(pre_hash.encode("utf-8"), hashed_password.encode("utf-8"))
        except Exception:
            logger.exception("❌ Password verification failed")
            return False

    @staticmethod
    def hash_recovery_code(user_id: str, normalized_code: str) -> str:
        """本人驗證恢復碼的雜湊（ADR-0352）：高熵亂數，用綁使用者的 SHA-256，不用 bcrypt。"""
        return step_up_policy.hash_recovery_code(user_id, normalized_code)

    def get_all_users(self) -> list[User]:
        """Get all registered users."""
        return self._read_users()

    def any_claimed_user(self) -> bool:
        """系統是否已被人類「認領」：任一使用者完成真密碼設定（非暫時密碼）.

        修復 3（LDH 首裝限定）的判準 SSOT：bootstrap 產生的暫時密碼 admin 不算
        認領（首裝精靈仍可在本機無卡環境運作）；任何 create_user 註冊或改完密碼
        的帳號都算。一旦認領，identity_router 的 LDH 永久關閉（fail-loud 401）。
        """
        return users_claimed(self._read_users())

    def get_user_by_email(self, email: str) -> User | None:
        """Fetch user by their email address."""
        users = self._read_users()
        for u in users:
            if u.email == email:
                return u
        return None

    def get_user_by_id(self, user_id: str) -> User | None:
        """Fetch user by their unique UUID (sub)."""
        users = self._read_users()
        for u in users:
            if u.id == user_id:
                return u
        return None

    def ensure_admin_user(self, existing_agent_ids: list[str]) -> None:
        """Bootstrap the admin user and migrate ownership if not already present.

        N4 fix: the check-and-create is now atomic under _users_file_lock.
        """
        def _mutate(users: list[User]) -> None:
            admin = next((u for u in users if u.role == "admin"), None)
            if not admin:
                initial_password = secrets.token_urlsafe(16)
                # DA21: write the one-time password to a file instead of logging it in
                # plaintext. The persistent log rotates/aggregates and would otherwise
                # retain a valid admin credential forever (even after it is changed).
                pw_file = get_initial_admin_password_file()
                try:
                    resource_manager.write_file_text(
                        pw_file,
                        f"email: admin@touka.io\npassword: {initial_password}\n",
                    )
                except OSError:
                    raise ToukaException(ErrorCode.PERSISTENCE_ERROR) from None
                logger.warning(
                    "🛡️ No admin user found. Created default admin 'admin@touka.io'.\n"
                    "🔑 Initial password saved to: %s\n"
                    "⚠️ Log in, change the password immediately, then delete that file.",
                    pw_file,
                )
                users.append(User(
                    id=str(uuid.uuid4()),
                    email="admin@touka.io",
                    role="admin",
                    hashed_password=self.hash_password(initial_password),
                    owned_agents=existing_agent_ids,
                    is_temp_password=True,
                ))
            elif not admin.is_temp_password:
                # DA21: admin already finished setup — clean up any stale bootstrap file.
                with contextlib.suppress(OSError):
                    resource_manager.remove_file(get_initial_admin_password_file())

        self._atomic_users_write(_mutate)
    def create_user(self, email: str, password: str, role: str = "normal") -> User:
        """Register a new user in the system.

        N4 fix: email uniqueness check and append are atomic under the lock.
        修復 0（空密碼事故）：伺服器端密碼策略前置——空/短密碼拒建。
        """
        validate_new_password(password)
        hashed = self.hash_password(password)

        def _mutate(users: list[User]) -> User:
            for u in users:
                if u.email == email:
                    msg = "Email already registered"
                    raise ToukaException(ErrorCode.VALIDATION_ERROR, message=msg)
            new_user = User(
                id=str(uuid.uuid4()),
                email=email,
                role=role,
                hashed_password=hashed,
                owned_agents=[],
            )
            users.append(new_user)
            return new_user

        return self._atomic_users_write(_mutate)

    def authenticate_user(
        self, email: str, password: str, replaces_refresh_token: str | None = None
    ) -> dict[str, Any]:
        """Authenticate user and return access and refresh tokens.

        replaces_refresh_token：這個瀏覽器原本帶著的續期卡。是同一個使用者的話，原本那筆 session
        換成新的這筆（一個瀏覽器一張卡；被複製走的舊卡也跟著失效）。
        """
        user = self.get_user_by_email(email)
        matches = self.verify_password(password, user.hashed_password if user else _NO_ACCOUNT_HASH)
        if user is None or not matches:
            msg = "Invalid credentials or password"
            raise ToukaException(ErrorCode.AUTH_INVALID_CREDENTIALS, detail_override=msg)
        # DA23: a suspended account must not obtain new tokens. Checked AFTER the
        # password verify, so it cannot be used to enumerate which emails exist.
        if not user.is_active:
            raise ToukaException(
                ErrorCode.AUTH_PERMISSION_DENIED, detail_override="Account is suspended."
            )

        # N4 fix: update token state atomically under the lock
        now_sec = int(get_current_epoch())
        # 每次登入是一處新的裝置（P13：jti 給重用偵測用）。升級前的舊欄位不動，舊卡還能轉換。
        session = _new_session(now_sec)
        replaced_sid = _session_id_in(replaces_refresh_token, user.id)
        # P3（認證縫 #7）：verify 在鎖外（bcrypt CPU-bound），若合法使用者於 verify 之後、
        # 本 _mutate 之前改了密碼，舊密碼登入者不得重新武裝 refresh。鎖內比對 hashed_password
        # 快照未變＝這次登入用的密碼仍是當前密碼；不符即這次登入作廢（不寫 refresh 欄位）。
        pw_snapshot = user.hashed_password
        rearmed: list[bool] = []

        def _mutate(users: list[User]) -> None:
            target = next((u for u in users if u.id == user.id), None)
            # 密碼於驗證期間被改，或帳號在鎖外檢查之後被停權（停權會撤銷全部）→ 這次登入作廢
            if target is None or target.hashed_password != pw_snapshot or not target.is_active:
                return
            if not _passes_watermark(target, now_sec):
                # 水位在這次登入的時間之後（時鐘曾經快過頭、或撤銷落在取時間與取鎖之間）：發出去的卡
                # 一出生就失效，還會留下一筆永遠用不了的 session，所以作廢這次登入
                logger.warning(
                    "🛡️ Login for user %s refused: the revocation watermark is ahead of the clock",
                    target.id,
                )
                return
            _admit_session(target, session, now_sec, replaces=replaced_sid)
            target.last_active_at = now_sec
            rearmed.append(True)

        self._atomic_users_write(_mutate)
        if not rearmed:
            raise ToukaException(
                ErrorCode.AUTH_INVALID_CREDENTIALS,
                detail_override="Invalid credentials or password",
            )
        return {**_token_pair(user.id, now_sec, session), "token_type": "bearer"}

    def refresh_access_token(self, refresh_token: str) -> dict[str, str]:
        """Issue new access AND refresh tokens (H6 fix: token rotation).

        每個裝置一筆 RefreshSession，各自輪替、各自寬限；在別處登入或續期不會讓這處的卡過期。
        重用（舊卡超過寬限再拿來換）照舊撤銷這個帳號全部的卡（P13）。判斷順序：簽章與 type →
        停權（DA23）→ 水位閘 → 重用判定。

        Returns:
            dict with 'access_token' and 'refresh_token' keys.
        """
        payload = _decode_refresh_token(refresh_token)
        user_id = payload.get("sub")
        # N4 + H6 + P13: verify, detect reuse AND rotate atomically
        now_sec = int(get_current_epoch())
        outcome = _RefreshOutcome()

        def _mutate_refresh(users: list[User]) -> None:
            target = next((u for u in users if u.id == user_id), None)
            if target is not None and _refresh_allowed(target, payload.get("iat")):
                _rotate_refresh(target, payload, now_sec, outcome)

        # 沒改到就不寫檔：作廢的卡一直送來，不會每次都重寫使用者檔
        self._atomic_users_write(_mutate_refresh, skip_unchanged=True)
        if outcome.reuse:
            raise ToukaException(ErrorCode.AUTH_REFRESH_TOKEN_REUSE)
        if outcome.session is None or not isinstance(user_id, str):
            raise ToukaException(ErrorCode.AUTH_INVALID_TOKEN, detail_override=_INVALID_REFRESH_MSG)
        return _token_pair(user_id, now_sec, outcome.session)

    def logout_with_refresh_token(self, refresh_token: str | None, *, everywhere: bool) -> bool:
        """登出：這張續期卡是帳號裡現存的一處才動手（ADR-0334 修訂、ADR-0336）。

        ``everywhere=False``（只登出這一處）：移除那一處，不設全域水位；這處的 access token
        因為 sid 不在了立刻失效，別處不受影響。``everywhere=True``（登出所有地方、換後端）：
        撤銷這個帳號所有登入並設水位（P3：既有 access token 立即失效，對齊 ADR-0144）。
        作廢的舊卡（那一處已重新登入、被擠掉或已登出、簽發於水位之前、讀不出來或已到期）
        什麼都不做，不能再拿來把人登出；呼叫端照樣清 cookie。

        Returns:
            有沒有真的登出（撤銷）。
        """
        if not refresh_token:
            return False
        try:
            payload = _decode_refresh_token(refresh_token)
        except ToukaException:
            return False
        user_id = payload.get("sub")
        now_sec = int(get_current_epoch())
        revoked: list[bool] = []

        def _mutate(users: list[User]) -> None:
            target = next((u for u in users if u.id == user_id), None)
            place = None if target is None else _live_place(target, payload, now_sec)
            if target is None or place is None:
                return
            if everywhere:
                revoke_all_sessions(target, now_sec)
            else:
                _log_out_place(target, place)
            revoked.append(True)

        self._atomic_users_write(_mutate, skip_unchanged=True)
        if revoked:
            scope = "every session" if everywhere else "this session"
            logger.info(f"🛡️ Tokens revoked for user {user_id} ({scope})")
        return bool(revoked)
