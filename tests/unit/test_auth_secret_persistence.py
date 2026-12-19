"""認證金鑰下次重啟還會是同一把嗎（ADR-0352：不是就拒絕登記 TOTP）。"""

import pytest
from src import config
from src.core import security
from src.core.security import AuthSecretManager

KEY = "TOUKA_AUTH_SECRET"
CURRENT = "c" * 64


@pytest.fixture(autouse=True)
def _restore_manager():
    saved = (AuthSecretManager._secret, AuthSecretManager._generated_here)
    yield
    AuthSecretManager._secret, AuthSecretManager._generated_here = saved


def _use(
    secret: str, *, generated: bool, stored: dict[str, str], monkeypatch, exists: bool = True
) -> None:
    AuthSecretManager._secret = secret
    AuthSecretManager._generated_here = generated
    monkeypatch.setattr(security, "env_file_exists", lambda: exists)
    monkeypatch.setattr(security, "read_persisted_secret_values", lambda keys: dict(stored))


def test_configured_secret_matching_env_file_is_persistent(monkeypatch):
    _use(CURRENT, generated=False, stored={KEY: CURRENT}, monkeypatch=monkeypatch)
    assert AuthSecretManager.is_persistent()


def test_secret_injected_without_an_env_file_entry_is_persistent(monkeypatch):
    _use(CURRENT, generated=False, stored={}, monkeypatch=monkeypatch)
    assert AuthSecretManager.is_persistent()


def test_secret_generated_by_this_process_is_not_yet_persistent(monkeypatch):
    # 產生後即使寫進 .env，也要等下一次啟動讀回來才算（容器環境變數可能是空字串）
    _use(CURRENT, generated=True, stored={KEY: CURRENT}, monkeypatch=monkeypatch)
    assert not AuthSecretManager.is_persistent()


def test_env_file_changed_but_not_restarted_is_not_persistent(monkeypatch):
    _use(CURRENT, generated=False, stored={KEY: "d" * 64}, monkeypatch=monkeypatch)
    assert not AuthSecretManager.is_persistent()


def test_env_file_blanked_is_not_persistent(monkeypatch):
    _use(CURRENT, generated=False, stored={KEY: ""}, monkeypatch=monkeypatch)
    assert not AuthSecretManager.is_persistent()


def test_missing_env_file_is_not_persistent(monkeypatch):
    """讀不存在的 .env 不會出錯、只會讀到空的；那不是「金鑰從環境變數注入」。"""
    _use(CURRENT, generated=False, stored={}, monkeypatch=monkeypatch, exists=False)
    assert not AuthSecretManager.is_persistent()


def test_unreadable_env_file_is_not_persistent(monkeypatch):
    AuthSecretManager._secret = CURRENT
    AuthSecretManager._generated_here = False
    monkeypatch.setattr(security, "env_file_exists", lambda: True)

    def _boom(keys):
        raise OSError

    monkeypatch.setattr(security, "read_persisted_secret_values", _boom)
    assert not AuthSecretManager.is_persistent()


def test_env_file_exists_follows_the_resolved_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "resolve_env_file_path", lambda: tmp_path / ".env")
    assert not config.env_file_exists()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    assert config.env_file_exists()
