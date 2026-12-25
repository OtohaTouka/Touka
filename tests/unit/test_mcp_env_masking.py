"""P1: MCP env 機密遮罩（write-only）。

GET /mcp/ui/config 回傳時遮罩 env 的 secret 類值；POST 收到遮罩佔位時保留磁碟既值
（sentinel 永不落盤），比照 config/connections 的金鑰遮罩標準（ADR-0099）。
找不到既值時拒絕存檔、請使用者重填（ADR-0361 決定 14 修訂）。
純函式測試（無 FastAPI/IO）。
"""
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.routers.mcp import _preserve_masked_env, _redact_env
from src.utils.secrets import MASK


def test_redact_env_masks_secret_keys():
    cfg = {"mcpServers": {"gh": {"command": "npx", "args": [], "env": {"API_KEY": "secret123", "DEBUG": "1"}}}}
    out = _redact_env(cfg)
    assert out["mcpServers"]["gh"]["env"]["API_KEY"] == MASK
    assert out["mcpServers"]["gh"]["env"]["DEBUG"] == "1"  # 非 secret 鍵維持明文


def test_redact_env_empty_value_unchanged():
    out = _redact_env({"mcpServers": {"x": {"env": {"API_KEY": ""}}}})
    assert out["mcpServers"]["x"]["env"]["API_KEY"] == ""  # 空值維持空（前端據此判斷未設定）


def test_preserve_masked_env_keeps_disk_value():
    existing = {"gh": {"env": {"API_KEY": "real-secret"}}}
    incoming = {"mcpServers": {"gh": {"env": {"API_KEY": MASK}}}}
    out = _preserve_masked_env(incoming, existing)
    assert out["mcpServers"]["gh"]["env"]["API_KEY"] == "real-secret"


def test_preserve_masked_env_writes_new_value():
    existing = {"gh": {"env": {"API_KEY": "old"}}}
    incoming = {"mcpServers": {"gh": {"env": {"API_KEY": "new-secret"}}}}
    out = _preserve_masked_env(incoming, existing)
    assert out["mcpServers"]["gh"]["env"]["API_KEY"] == "new-secret"


def test_preserve_masked_env_sentinel_never_persists():
    incoming = {"mcpServers": {"gh": {"env": {"API_KEY": MASK}}}}
    with pytest.raises(ToukaException) as refused:
        _preserve_masked_env(incoming, {})  # 無既有
    assert refused.value.code is ErrorCode.SECRET_REENTRY_REQUIRED
    assert refused.value.detail["names"] == "gh"
    assert MASK not in incoming["mcpServers"]["gh"]["env"].values()
