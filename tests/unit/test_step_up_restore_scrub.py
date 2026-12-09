"""還原時清掉本人驗證狀態（ADR-0352）。

還原會整份蓋回 users.json：已登出或被撤銷的那處會連同驗證時間一起回來。還原腳本解出
users.json 時，先在記憶體裡清掉每處的驗證時間與單次票、每個帳號登記中的秘密，再原子寫入。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from src.models.step_up import StepUpState
from src.models.user import RefreshSession
from src.routers import system as system_router
from src.services import step_up_service

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"


def _load():
    spec = importlib.util.spec_from_file_location("manage_backup_step_up_scrub", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _users_doc() -> dict:
    return {
        "users": [
            {
                "id": "u1",
                "email": "a@test.com",
                "refresh_sessions": [
                    {"sid": "s1", "verified_at": 1700000000, "fresh_ticket": {"x": 1}, "jti": "j"},
                    {"sid": "s2", "verified_at": None},
                ],
                "step_up": {"totp": {"secret_sealed": "v1:AAAA"}, "pending_totp": {"sid": "s1"}},
            },
            {"id": "u2", "email": "b@test.com"},
        ]
    }


def test_scrub_clears_verification_but_keeps_enrolment():
    mod = _load()
    cleaned = json.loads(mod.scrub_step_up_verification(json.dumps(_users_doc()).encode()))
    first = cleaned["users"][0]
    assert all(s["verified_at"] is None for s in first["refresh_sessions"])
    assert all(s["fresh_ticket"] is None for s in first["refresh_sessions"])
    assert first["refresh_sessions"][0]["jti"] == "j"
    assert first["step_up"]["pending_totp"] is None
    assert first["step_up"]["totp"] == {"secret_sealed": "v1:AAAA"}
    assert cleaned["users"][1] == {"id": "u2", "email": "b@test.com"}


def test_scrub_returns_unreadable_input_untouched():
    mod = _load()
    for raw in (b"{not json", b"[]", b'{"users": "x"}', "雜".encode()):
        assert mod.scrub_step_up_verification(raw) == raw


def test_scrub_field_names_match_the_models():
    mod = _load()
    for name in mod.STEP_UP_SESSION_FIELDS:
        assert name in RefreshSession.model_fields
    for name in mod.STEP_UP_USER_FIELDS:
        assert name in StepUpState.model_fields


def test_restoring_users_json_writes_the_scrubbed_copy(tmp_path):
    mod = _load()
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("config/proxy/users.json", json.dumps(_users_doc()))
        zf.writestr("config/proxy/other.json", '{"keep": true}')
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with zipfile.ZipFile(archive) as zf:
        for member in ("config/proxy/users.json", "config/proxy/other.json"):
            mod.restore_proxy_config_member(zf, member, member.split("/")[-1], str(config_dir))
    users = json.loads((config_dir / "users.json").read_text(encoding="utf-8"))
    assert users["users"][0]["refresh_sessions"][0]["verified_at"] is None
    assert json.loads((config_dir / "other.json").read_text(encoding="utf-8")) == {"keep": True}
    assert not list(config_dir.glob("users.json.*.tmp"))


def test_scrub_skips_malformed_entries_without_stopping_the_restore():
    """欄位型別不對（數字、物件）也不能讓還原中斷：那時 .env 已經蓋回去了。"""
    mod = _load()
    doc = _users_doc()
    doc["users"].insert(0, {"id": "bad1", "refresh_sessions": 5, "step_up": "x"})
    doc["users"].insert(0, {"id": "bad2", "refresh_sessions": {"sid": "s"}})
    doc["users"].insert(0, "not-a-user")
    cleaned = json.loads(mod.scrub_step_up_verification(json.dumps(doc).encode()))
    good = next(u for u in cleaned["users"] if isinstance(u, dict) and u["id"] == "u1")
    assert good["refresh_sessions"][0]["verified_at"] is None
    assert good["step_up"]["pending_totp"] is None


@pytest.mark.parametrize("arcname", ["Users.json", "USERS.JSON", "users.json.", "users.json "])
def test_names_that_alias_users_json_are_scrubbed_too(tmp_path, arcname):
    """大小寫不分、會去掉結尾句點與空白的檔案系統上，這些名稱寫的就是 users.json。"""
    mod = _load()
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"config/proxy/{arcname}", json.dumps(_users_doc()))
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with zipfile.ZipFile(archive) as zf:
        mod.restore_proxy_config_member(zf, f"config/proxy/{arcname}", arcname, str(config_dir))
    written = json.loads((config_dir / arcname).read_text(encoding="utf-8"))
    assert written["users"][0]["refresh_sessions"][0]["verified_at"] is None
    assert written["users"][0]["step_up"]["pending_totp"] is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_restoring_users_json_keeps_the_file_mode(tmp_path):
    mod = _load()
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("config/proxy/users.json", json.dumps(_users_doc()))
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    existing = config_dir / "users.json"
    existing.write_text("{}", encoding="utf-8")
    existing.chmod(0o640)
    member = "config/proxy/users.json"
    with zipfile.ZipFile(archive) as zf:
        mod.restore_proxy_config_member(zf, member, "users.json", str(config_dir))
    assert existing.stat().st_mode & 0o777 == 0o640


def test_full_restore_writes_the_scrubbed_users_json(zone_data_root, tmp_path):
    """經 ``RestoreEngine.run_restore`` 整段還原，寫出的 users.json 已清掉驗證狀態。"""
    mod = _load()
    project = tmp_path.resolve() / "project"
    config = project / "ToukaProxy" / "config"
    config.mkdir(parents=True)
    env = project / ".env"
    env_text = f"SANCTUARY_DATA_PATH={zone_data_root.as_posix()}\n"
    env.write_text(env_text, encoding="utf-8")
    resolver = mod.PathResolver(project, env_path=env, data_root=zone_data_root, config_dir=config)
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(".env", env_text)
        zf.writestr("config/proxy/users.json", json.dumps(_users_doc()))
    mod.RestoreEngine(resolver).run_restore(str(archive))
    users = json.loads((config / "users.json").read_text(encoding="utf-8"))
    sessions = users["users"][0]["refresh_sessions"]
    assert [s["verified_at"] for s in sessions] == [None, None]
    assert [s["fresh_ticket"] for s in sessions] == [None, None]
    assert users["users"][0]["step_up"]["pending_totp"] is None
    assert users["users"][0]["step_up"]["totp"] == {"secret_sealed": "v1:AAAA"}


def test_restore_marks_step_up_unavailable_while_it_runs(monkeypatch, tmp_path):
    """經 Touka 還原時，子程序跑的期間本人驗證一律不能用；失敗後恢復（成功會重啟行程）。"""
    seen: list[bool] = []

    def _fake_run(_cmd, **_kwargs):
        seen.append(step_up_service.restore_running())
        raise subprocess.CalledProcessError(1, "restore")

    monkeypatch.setattr(system_router.time, "sleep", lambda _s: None)
    monkeypatch.setattr(system_router, "run_sync", _fake_run)
    monkeypatch.setattr(system_router.os, "_exit", lambda _code: None)
    step_up_service.clear_restore_running()
    system_router._execute_restore(tmp_path / "manage_backup.py", tmp_path / "b.zip")
    assert seen == [True]
    assert not step_up_service.restore_running()
