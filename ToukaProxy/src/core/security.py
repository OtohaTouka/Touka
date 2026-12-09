"""JWT 密鑰管理 (AuthSecretManager).

安全原則：
- 不使用任何公開已知的預設值作為 JWT 簽署密鑰。
- 若 TOUKA_AUTH_SECRET 未設定，啟動時自動生成隨機密鑰（不可持久，重啟後 Token 失效）。
- 建議生產環境務必透過環境變數設定強密鑰（>=32 字元）。
"""

import hmac
import logging
import secrets
import threading

from src.config import (  # noqa: TC001
    TOUKA_AUTH_SECRET,
    env_file_exists,
    persist_generated_secret,
    read_persisted_secret_values,
    usable_secret,
)

logger = logging.getLogger(__name__)


class AuthSecretManager:
    """密鑰管理 (SSOT)：負責讀取與維護驗證金鑰 (SOLID - SRP)。

    這是驗證 Token 的唯一事實來源。
    """

    _secret: str | None = None
    # 這個行程自己產生的金鑰（沒讀到可用的設定值）：下次啟動不一定讀得回同一把
    _generated_here: bool = False
    _lock = threading.Lock()

    @classmethod
    def get_secret(cls) -> str:
        """獲取驗證金鑰。

        優先使用 TOUKA_AUTH_SECRET 環境變數（歷來公開過的值當成沒設定，見 ``usable_secret``）。
        若未設定，啟動時自動生成 64-char 隨機 hex 密鑰；bootstrap 啟用時**持久化至 .env**
        （比照 HEARTBEAT_TOKEN，重啟後 Token 仍有效），持久化失敗才退回臨時密鑰並警告。
        延遲生成以 double-checked locking 保護，避免並行首呼各生成不同密鑰。
        """
        if cls._secret is None:
            with cls._lock:
                if cls._secret is None:  # 鎖內複查：先到者已生成則直接沿用
                    configured = usable_secret("TOUKA_AUTH_SECRET", TOUKA_AUTH_SECRET)
                    if configured:
                        cls._secret = configured
                    else:
                        cls._secret = secrets.token_hex(32)
                        cls._generated_here = True
                        # 禁令 15：持久密鑰首次隨機生成即持久化（免精靈、免重啟登出）。
                        if not persist_generated_secret("TOUKA_AUTH_SECRET", cls._secret):
                            logger.warning(
                                "⚠️  TOUKA_AUTH_SECRET 未設定且未能持久化——已生成臨時密鑰"
                                "（重啟後所有 Token 失效）。生產環境請設定 TOUKA_AUTH_SECRET。"
                            )
        return cls._secret

    @classmethod
    def is_persistent(cls) -> bool:
        """下次重啟還會用同一把金鑰嗎（ADR-0352：不是就拒絕登記 TOTP，因為 TOTP 秘密用它封存）.

        這個行程自己產生的金鑰不算（就算已寫進 .env，容器的環境變數可能仍是空的，要等下次
        啟動讀回來）。``.env`` 有這個鍵時值要和現在用的相同（改了還沒重啟、或改成空的都不算）；
        有 ``.env`` 但沒有這個鍵時，金鑰是從環境變數注入的，算（分不出是部署設定還是暫時設在
        shell 裡）。``.env`` 不存在或讀不到一律不算。
        """
        current = cls.get_secret()
        if cls._generated_here or not env_file_exists():
            return False
        try:
            stored = read_persisted_secret_values(("TOUKA_AUTH_SECRET",))
        except (OSError, UnicodeDecodeError):
            return False
        if "TOUKA_AUTH_SECRET" not in stored:
            return True
        return hmac.compare_digest(stored["TOUKA_AUTH_SECRET"].strip(), current)

    @classmethod
    def reset_for_test(cls) -> None:
        """重置快取密鑰（僅供測試使用）。"""
        cls._secret = None
        cls._generated_here = False

    @classmethod
    def verify_secret_strength(cls) -> bool:
        """判定密鑰強度是否足以對抗暴力破解（≥32 字元）。"""
        return len(cls.get_secret()) >= 32
