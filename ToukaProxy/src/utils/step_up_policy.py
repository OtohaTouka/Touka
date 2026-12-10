"""本人驗證的純規則與常數（ADR-0352）。

這裡只放純函式：期限與暫停的判斷、請求摘要、恢復碼、一次性憑證、TOTP 秘密的封存。
不讀時間（呼叫端傳 ``now``，禁令 43）、不碰檔案；判斷不過一律回 ``False``／``None``，
不丟帶字串的例外（禁令 10）。常數只在這裡定義（SSOT）。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.utils.ports import WEB_SCHEMES

if TYPE_CHECKING:
    from src.utils.ui_origin import UiOriginPolicy

# ── 常數（SSOT） ─────────────────────────────────────────────────────

# 路由等級的時間窗（PR 2a）：看畫面 24 小時、動作 1 小時內驗證過
VIEW_WINDOW_SEC = 86400
ACTION_WINDOW_SEC = 3600
# 從關閉打開本人驗證（PR 2a D3-7）：PR 2c（隔離外的執行要當下驗證）合併前一律不能打開；
# 讀的地方在呼叫時才讀這個模組屬性（測試用沙盒把它打開）
STEP_UP_ENROLLMENT_OPEN = False

# 當下驗證的單次票：發出後多久內有效；前端重送原請求時放在這個標頭
FRESH_TICKET_TTL_SEC = 120
STEP_UP_TICKET_HEADER = "X-Touka-Step-Up"
# 也綁進摘要的標頭（PR 2a D5）：換一個靈魂、對話就是另一件事
DIGEST_CONTEXT_HEADERS = ("X-Touka-Soul-ID", "X-Touka-Session-ID", "X-ToukaChat-Session-ID")
# 登記中的 TOTP 秘密（含一次性登記憑證）有效多久
PENDING_TOTP_TTL_SEC = 600

RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_LENGTH = 20  # 20 字元 × 5 bits = 100 bits
_RECOVERY_GROUP = 5
# 類 Crockford base32：去掉 I、L、O、U，讀錯的字母在正規化時對回去
_RECOVERY_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RECOVERY_LOOKALIKES = str.maketrans({"O": "0", "I": "1", "L": "1"})

TOTP_PERIOD_SEC = 30
TOTP_DIGITS = 6
TOTP_WINDOW_STEPS = 1
TOTP_SECRET_BYTES = 20
TOTP_ISSUER = "Touka"

# 這處（一個登入狀態）：第 5 次失敗起暫停，之後每次加倍
SESSION_FAILURE_THRESHOLD = 5
SESSION_LOCK_BASE_SEC = 30
SESSION_LOCK_MAX_SEC = 900
# 帳號層：24 小時窗內累計（驗證成功不歸零，恢復成功才歸零）
ACCOUNT_FAILURE_THRESHOLD = 20
ACCOUNT_LOCK_BASE_SEC = 60
ACCOUNT_LOCK_MAX_SEC = 3600
ACCOUNT_FAILURE_WINDOW_SEC = 86400
# 恢復碼的嘗試上限，只算這處
RECOVERY_ATTEMPTS_PER_WINDOW = 10
RECOVERY_WINDOW_SEC = 900

# 通行密鑰（WebAuthn）。RP ID 寫死，不從請求推導；IP 不能當 RP ID，所以只能從 localhost 開
WEBAUTHN_RP_ID = "localhost"
WEBAUTHN_RP_NAME = "Touka"
WEBAUTHN_CHALLENGE_BYTES = 32
WEBAUTHN_TIMEOUT_MS = 120000  # 給瀏覽器的逾時
WEBAUTHN_CHALLENGE_TTL_SEC = 180  # 伺服器端：登記、驗證、重新確認的 challenge
WEBAUTHN_MAX_CREDENTIALS = 10  # 每個帳號
WEBAUTHN_NAME_MAX_CHARS = 64
WEBAUTHN_CREDENTIAL_ID_MAX_BYTES = 1023  # 規格上限，套件不檢查
WEBAUTHN_USER_ID_MAX_BYTES = 64  # 規格上限
WEBAUTHN_RSA_MIN_BITS = 2048
WEBAUTHN_CREDENTIAL_JSON_MAX_BYTES = 16384
# 每處的記憶體限速：通行密鑰的 options、verify 與 TOTP 的 confirm、verify 共用（PR 2a D9；
# 擋大量請求反覆重寫 users.json。TOTP 失敗另外算兩層失敗與暫停，通行密鑰不算）
STEP_UP_ATTEMPTS_PER_WINDOW = 20
STEP_UP_ATTEMPT_WINDOW_SEC = 300
# 恢復登記（兩種方式）的期限；這段時間是「恢復進行中」，舊方式不能用
RECOVERY_PENDING_TTL_SEC = 600
# 重新確認（還原帶回來的方式）第一步到第二步的期限
RECONFIRM_TTL_SEC = 180
# 管理員重設請求：放在 users.json 所在資料夾底下的這個子資料夾（備份只收根目錄的 *.json，不收它）；
# 超過這個時間沒被套用就丟掉
RESET_REQUEST_DIRNAME = "step_up_reset_requests"
RESET_REQUEST_MAX_AGE_SEC = 86400
# 請求摘要的金鑰：每個行程啟動時隨機產生、只在記憶體。摘要只要撐過「403 → 驗證 → 重送」這一段；
# 存進 users.json 與備份的摘要沒有金鑰就拿來離線猜內容（例如帶密碼的請求；1b 審查）
_DIGEST_KEY = secrets.token_bytes(32)

# 封存格式的版本與金鑰派生用途（換格式時換版本字串）
_SEAL_VERSION = "v1"
_SEAL_INFO = b"touka-step-up-totp-secret-v1"
_SEAL_NONCE_BYTES = 12
_RECOVERY_HASH_DOMAIN = "touka-step-up-recovery-v1"
_TOKEN_BYTES = 32
_FORM_CONTENT_TYPES = frozenset({"multipart/form-data", "application/x-www-form-urlencoded"})


# ── 期限與暫停 ───────────────────────────────────────────────────────


def within_ttl(issued_at: int | None, now: int, ttl: int) -> bool:
    """發出後 ``ttl`` 秒內（含）有效；沒有發出時間或發出時間在未來（時鐘往回跳）都無效。"""
    if issued_at is None:
        return False
    return 0 <= now - issued_at <= ttl


def next_lock_sec(failures: int, *, threshold: int, base: int, maximum: int) -> int:
    """累計 ``failures`` 次失敗後要暫停幾秒：未達門檻 0，之後每次加倍，不超過 ``maximum``。"""
    if failures < threshold:
        return 0
    exponent = min(failures - threshold, 32)
    return min(base * (2**exponent), maximum)


def lock_active(locked_at: int | None, lock_sec: int, now: int) -> bool:
    """暫停中：``−lock_sec ≤ 現在 − 開始 < lock_sec``。

    時鐘往回跳時暫停最多拉長到兩倍，不會無限延長。
    """
    if locked_at is None or lock_sec <= 0:
        return False
    elapsed = now - locked_at
    return -lock_sec <= elapsed < lock_sec


def lock_remaining(locked_at: int | None, lock_sec: int, now: int) -> int:
    """還要暫停幾秒（給 ``retry_after``）；不在暫停中回 0，最多 ``lock_sec``。"""
    if not lock_active(locked_at, lock_sec, now) or locked_at is None:
        return 0
    return min(lock_sec, locked_at + lock_sec - now)


def window_expired(window_start: int | None, now: int, window_sec: int) -> bool:
    """失敗計算窗要不要重開：沒有開始時間、超過窗長，或開始時間在未來（時鐘往回跳）。"""
    if window_start is None:
        return True
    elapsed = now - window_start
    return elapsed < 0 or elapsed > window_sec


# ── 通行密鑰允許的網頁來源 ───────────────────────────────────────────


def webauthn_origins(policy: UiOriginPolicy) -> list[str]:
    """通行密鑰接受的網頁來源：網頁埠的 ``http://localhost:埠``，加上明列的 localhost 來源.

    寫成瀏覽器 ``clientDataJSON.origin`` 的樣子（80／443 省略）；私網 IP、``127.0.0.1`` 都不收
    （RP ID 是 localhost，瀏覽器在那些位址根本不給用）。
    """
    found = {f"http://{WEBAUTHN_RP_ID}:{port}" for port in policy.ports}
    for scheme, host, port in policy.origins:
        if host == WEBAUTHN_RP_ID:
            suffix = "" if WEB_SCHEMES.get(scheme) == port else f":{port}"
            found.add(f"{scheme}://{host}{suffix}")
    return sorted(found)


# ── 請求摘要 ─────────────────────────────────────────────────────────


def request_digest(
    *, user_id: str, sid: str, method: str, path: str, query: str, agent_id: str | None,
    body: bytes, context_headers: tuple[str | None, ...] = (),
) -> str:
    """當下驗證綁定的請求摘要。

    欄位以 JSON 陣列編碼，彼此不會混淆；``X-Agent-ID`` 也算在內（同樣的請求換一個靈魂就是
    另一件事）。方法不分大小寫，``X-Agent-ID`` 去掉前後空白。用行程內的隨機金鑰做 HMAC，
    Proxy 重開後舊摘要對不上（重新驗證就好；Proxy 是單一行程，ADR-0207）。使用者與那一處也算在內：
    別的帳號送同樣的請求拿到的摘要不同，不能拿 403 的摘要比對檔案裡留著的票（1b 第 2 輪審查）。
    ``context_headers`` 是 ``DIGEST_CONTEXT_HEADERS`` 那幾個標頭的值（PR 2a D5），同樣去掉前後空白。
    """
    canonical = json.dumps(
        [
            user_id,
            sid,
            method.upper(),
            path,
            query,
            (agent_id or "").strip(),
            hashlib.sha256(body).hexdigest(),
            [(value or "").strip() for value in context_headers],
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hmac.new(_DIGEST_KEY, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def is_form_content_type(content_type: str | None) -> bool:
    """表單或 multipart 的請求（FastAPI 會先讀表單，之後就讀不到原始內容）。"""
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type in _FORM_CONTENT_TYPES


# ── 恢復碼 ───────────────────────────────────────────────────────────


def generate_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """產生 ``count`` 組不重複的恢復碼，每組分成 5 個字元一段，以 ``-`` 連接。"""
    codes: set[str] = set()
    while len(codes) < count:
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        groups = [raw[i : i + _RECOVERY_GROUP] for i in range(0, len(raw), _RECOVERY_GROUP)]
        codes.add("-".join(groups))
    return sorted(codes)


def normalize_recovery_code(raw: object) -> str | None:
    """去掉破折號與空白、轉大寫、讀錯的字母對回去；長度或字元不對回 ``None``。"""
    if not isinstance(raw, str):
        return None
    cleaned = "".join(raw.split()).replace("-", "").upper().translate(_RECOVERY_LOOKALIKES)
    if len(cleaned) != RECOVERY_CODE_LENGTH:
        return None
    if any(ch not in _RECOVERY_ALPHABET for ch in cleaned):
        return None
    return cleaned


def hash_recovery_code(user_id: str, normalized_code: str) -> str:
    """恢復碼的雜湊（綁使用者）。高熵亂數，用 SHA-256，不需要慢雜湊。"""
    material = f"{_RECOVERY_HASH_DOMAIN}\0{user_id}\0{normalized_code}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


# ── 一次性憑證（當下驗證的票、登記憑證） ─────────────────────────────


def new_token() -> str:
    """產生一次性憑證（只交給前端一次，伺服器只存雜湊）。"""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def token_hash(token: str) -> str:
    """一次性憑證的雜湊（伺服器只存這個）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: object, stored_hash: str | None) -> bool:
    """常數時間比對；任一邊缺值都不符。"""
    if not isinstance(token, str) or not token or not stored_hash:
        return False
    return hmac.compare_digest(token_hash(token), stored_hash)


# ── TOTP 秘密封存 ────────────────────────────────────────────────────


def _seal_key(key_material: str) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_SEAL_INFO)
    return hkdf.derive(key_material.encode("utf-8"))


def seal_secret(key_material: str, user_id: str, plaintext: str) -> str:
    """AES-GCM 封存，每次用隨機 96-bit nonce，AAD 是使用者 id；字串帶版本前綴。"""
    nonce = secrets.token_bytes(_SEAL_NONCE_BYTES)
    ciphertext = AESGCM(_seal_key(key_material)).encrypt(
        nonce, plaintext.encode("utf-8"), user_id.encode("utf-8")
    )
    encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return f"{_SEAL_VERSION}:{encoded}"


def open_secret(key_material: str, user_id: str, sealed: str) -> str | None:
    """解開封存；版本不對、格式壞了、金鑰或使用者不對都回 ``None``（fail closed）。"""
    version, sep, encoded = sealed.partition(":")
    if not sep or version != _SEAL_VERSION:
        return None
    try:
        blob = base64.urlsafe_b64decode(encoded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError):
        return None
    if len(blob) <= _SEAL_NONCE_BYTES:
        return None
    nonce, ciphertext = blob[:_SEAL_NONCE_BYTES], blob[_SEAL_NONCE_BYTES:]
    try:
        plaintext = AESGCM(_seal_key(key_material)).decrypt(
            nonce, ciphertext, user_id.encode("utf-8")
        )
    except InvalidTag:
        return None
    return plaintext.decode("utf-8")
