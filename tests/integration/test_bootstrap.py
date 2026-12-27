import pytest
from src import config
from src.core.bootstrap import ensure_system_bootstrap, get_bootstrap_status


def test_config_self_healing(tmp_path):
    """驗證配置自癒邏輯：缺失時自動從 .example 復原"""
    # 模擬環境結構
    root = tmp_path / "touka_root"
    proxy_config = root / "ToukaProxy" / "config"
    proxy_config.mkdir(parents=True)
    
    # 建立範本
    example_env = root / ".env.example"
    example_env.write_text("TEST_VAR=true")
    
    example_json = proxy_config / "test_config.json.example"
    example_json.write_text('{"test": true}')
    
    # 執行引導 (此時 .env 與 .json 均缺失)
    ensure_system_bootstrap(root)
    
    # 驗證復原
    assert (root / ".env").exists()
    assert (root / ".env").read_text() == "TEST_VAR=true"
    
    assert (proxy_config / "test_config.json").exists()
    assert (proxy_config / "test_config.json").read_text() == '{"test": true}'

def test_bootstrap_status(tmp_path):
    """驗證引導狀態報告"""
    root = tmp_path / "touka_root"
    proxy_config = root / "ToukaProxy" / "config"
    proxy_config.mkdir(parents=True)
    
    (proxy_config / "missing.json.example").write_text("{}")
    
    status = get_bootstrap_status(root)
    assert "missing.json" in status["missing_configs"]


@pytest.mark.parametrize("proxy_has_env", [True, False])
def test_the_root_template_is_copied_only_without_an_env_file_in_use(
    monkeypatch, tmp_path, proxy_has_env
):
    """只有 ``ToukaProxy/.env`` 時不在根目錄多建一份：下次啟動會改讀那份空的（全面檢查 170）."""
    proxy_config = tmp_path / "ToukaProxy" / "config"
    proxy_config.mkdir(parents=True)
    (proxy_config / "sample.json.example").write_text("{}", encoding="utf-8")
    (tmp_path / ".env.example").write_text("TEST_VAR=template\n", encoding="utf-8")
    in_use = tmp_path / "ToukaProxy" / ".env"
    if proxy_has_env:
        in_use.write_text("TEST_VAR=mine\n", encoding="utf-8")
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setattr(config, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(config, "resolve_env_file_path", lambda: in_use)

    config._trigger_bootstrap()

    assert (tmp_path / ".env").exists() is not proxy_has_env
    assert (proxy_config / "sample.json").exists()  # 其他設定照舊補齊
