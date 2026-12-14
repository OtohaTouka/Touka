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
from src.models.step_up import StepUpState, TotpCredential, WebAuthnCredential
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
    cleaned = json.loads(mod.scrub_step_up_verification(json.dumps(_users_doc()).encode(), None))
    first = cleaned["users"][0]
    assert all(s["verified_at"] is None for s in first["refresh_sessions"])
    assert all(s["fresh_ticket"] is None for s in first["refresh_sessions"])
    assert first["refresh_sessions"][0]["jti"] == "j"
    assert first["step_up"]["pending_totp"] is None
    # 重灌後還原（還原前沒有 users.json）：帶回來的方式一律待確認
    assert first["step_up"]["totp"] == {"secret_sealed": "v1:AAAA", "needs_reconfirm": True}
    assert cleaned["users"][1] == {"id": "u2", "email": "b@test.com"}


@pytest.mark.parametrize("current_value", [None, 999])
def test_restore_keeps_the_backups_temp_password_flag(current_value):
    """「請改密碼」跟著備份裡的密碼雜湊走：還原後等於備份裡的值（PR 2a D13）。"""
    mod = _load()
    backup = _users_doc()
    backup["users"][0]["step_up"]["temp_password_set_at"] = 1700000000
    current = _users_doc()
    current["users"][0]["step_up"]["temp_password_set_at"] = current_value
    cleaned = json.loads(
        mod.scrub_step_up_verification(
            json.dumps(backup).encode(), json.dumps(current).encode()
        )
    )
    assert cleaned["users"][0]["step_up"]["temp_password_set_at"] == 1700000000


def test_scrub_returns_unreadable_input_untouched():
    mod = _load()
    for raw in (b"{not json", b"[]", b'{"users": "x"}', "雜".encode()):
        assert mod.scrub_step_up_verification(raw, None) == raw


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
    cleaned = json.loads(mod.scrub_step_up_verification(json.dumps(doc).encode(), None))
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
    assert users["users"][0]["step_up"]["totp"] == {
        "secret_sealed": "v1:AAAA", "needs_reconfirm": True,
    }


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


# ── 還原比對（PR 1b）：和還原前的 users.json 比，不讓還原把東西變寬鬆 ──────


H1, H2, H3 = "1" * 64, "2" * 64, "3" * 64


def _key(cid: str, public: str = "PK", count: int = 0, waiting: bool = False) -> dict:
    return {
        "credential_id": cid, "public_key": public, "sign_count": count,
        "created_at": 1, "name": cid, "needs_reconfirm": waiting,
    }


def _doc(step_up, uid: str = "u1") -> bytes:
    user = {"id": uid, "email": f"{uid}@test.com", "refresh_sessions": []}
    if step_up is not ...:
        user["step_up"] = step_up
    return json.dumps({"users": [user]}).encode()


def _merged(backup, before, uid_before: str = "u1") -> dict:
    mod = _load()
    current = None if before is None else _doc(before, uid_before)
    out = json.loads(mod.scrub_step_up_verification(_doc(backup), current))
    return out["users"][0]["step_up"]


def _on(**extra) -> dict:
    return {
        "totp": {"secret_sealed": "v1:SAME", "last_counter": 5},
        "webauthn": [_key("K1", count=3)],
        "recovery_code_hashes": [H1, H2],
        "methods_epoch": 2,
        **extra,
    }


def test_the_same_totp_stays_and_keeps_the_larger_counter():
    before = _on(totp={"secret_sealed": "v1:SAME", "last_counter": 9})
    merged = _merged(_on(), before)
    assert merged["totp"]["needs_reconfirm"] is False
    assert merged["totp"]["last_counter"] == 9


def test_another_or_missing_totp_waits_for_reconfirm():
    assert _merged(_on(), _on(totp={"secret_sealed": "v1:OTHER"}))["totp"]["needs_reconfirm"]
    assert _merged(_on(), _on(totp=None))["totp"]["needs_reconfirm"]


def test_a_waiting_flag_on_either_side_survives():
    waiting = {"secret_sealed": "v1:SAME", "last_counter": 5, "needs_reconfirm": True}
    assert _merged(_on(), _on(totp=waiting))["totp"]["needs_reconfirm"]
    assert _merged(_on(totp=waiting), _on())["totp"]["needs_reconfirm"]
    keys_waiting = _on(webauthn=[_key("K1", count=3, waiting=True)])
    assert _merged(_on(), keys_waiting)["webauthn"][0]["needs_reconfirm"]


def test_keys_compare_id_and_public_key():
    backup = _on(webauthn=[_key("K1", count=3), _key("K2", "OLD", 7), _key("K3")])
    before = _on(webauthn=[_key("K1", count=8), _key("K2", "NEW", 2)])
    merged = {k["credential_id"]: k for k in _merged(backup, before)["webauthn"]}
    assert merged["K1"]["needs_reconfirm"] is False and merged["K1"]["sign_count"] == 8
    assert merged["K2"]["public_key"] == "NEW" and merged["K2"]["sign_count"] == 2
    assert merged["K2"]["needs_reconfirm"] is True
    assert merged["K3"]["needs_reconfirm"] is True


def test_recovery_codes_keep_only_those_on_both_sides():
    merged = _merged(_on(), _on(recovery_code_hashes=[H2, H3]))
    assert merged["recovery_code_hashes"] == [H2]


def test_turned_off_after_the_backup_removes_what_the_backup_brings():
    before = {"totp": None, "webauthn": [], "disabled_at": 123, "enabled_at": None}
    merged = _merged(_on(enabled_at=50, recovery_codes_issued_at=40), before)
    assert merged["totp"] is None and merged["webauthn"] == []
    assert merged["recovery_code_hashes"] == [] and merged["recovery_codes_issued_at"] is None
    assert merged["enabled_at"] is None and merged["disabled_at"] == 123


@pytest.mark.parametrize("before", [..., None, {}])
def test_no_or_empty_step_up_before_counts_as_off(before):
    # 沒有 step_up、是 null（退回舊映像寫出的檔）或空的，都是確定沒登記
    mod = _load()
    out = json.loads(mod.scrub_step_up_verification(_doc(_on()), _doc(before)))
    merged = out["users"][0]["step_up"]
    assert merged["totp"] is None and merged["webauthn"] == []


@pytest.mark.parametrize("before", ["x", {"totp": "x"}, {"webauthn": "x"}, {"webauthn": ["x"]}])
def test_an_unreadable_step_up_before_is_handled_conservatively(before):
    merged = _merged(_on(), before)
    assert merged["totp"]["needs_reconfirm"] is True
    assert all(k["needs_reconfirm"] for k in merged["webauthn"])
    assert merged["recovery_code_hashes"] == []


def test_the_applied_reset_marker_is_taken_from_before_the_restore():
    # 刪不掉的重設請求不能在還原後再套用一次（審查 1b：會把方式與密碼改回去）
    applied = "b" * 64
    merged = _merged(_on(last_reset_request_id="a" * 64), _on(last_reset_request_id=applied))
    assert merged["last_reset_request_id"] == applied
    merged = _merged(_on(last_reset_request_id="a" * 64), {"totp": None, "webauthn": []})
    assert merged["last_reset_request_id"] is None


def test_a_restore_after_reinstall_keeps_the_backup_codes():
    for before, uid in ((None, "u1"), (_on(), "someone-else")):
        merged = _merged(_on(), before, uid_before=uid)
        assert merged["totp"]["needs_reconfirm"] is True
        assert all(k["needs_reconfirm"] for k in merged["webauthn"])
        assert merged["recovery_code_hashes"] == [H1, H2]


def test_a_user_deleted_after_the_backup_loses_the_codes():
    mod = _load()
    backup = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on()},
        {"id": "u2", "email": "b@test.com", "step_up": _on()},
    ]}).encode()
    current = json.dumps({"users": [{"id": "u2", "email": "b@test.com", "step_up": _on()}]})
    out = json.loads(mod.scrub_step_up_verification(backup, current.encode()))
    gone = out["users"][0]["step_up"]
    assert gone["totp"]["needs_reconfirm"] is True
    assert gone["recovery_code_hashes"] == []
    assert out["users"][1]["step_up"]["recovery_code_hashes"] == [H1, H2]


@pytest.mark.parametrize("odd_id", [["u2"], {"u": 2}, 7, None])
def test_an_odd_user_id_in_the_backup_does_not_stop_the_restore(odd_id):
    # 備份裡 id 不是字串（清單、物件不能當字典的鍵）：當成找不到那個使用者，不中斷還原
    mod = _load()
    backup = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on()},
        {"id": odd_id, "email": "b@test.com", "step_up": _on()},
    ]}).encode()
    out = json.loads(mod.scrub_step_up_verification(backup, _doc(_on())))
    assert out["users"][0]["step_up"]["totp"]["needs_reconfirm"] is False
    odd = out["users"][1]["step_up"]
    assert odd["totp"]["needs_reconfirm"] is True and odd["recovery_code_hashes"] == []


def test_an_unreadable_backup_step_up_fails_closed():
    # 看得懂的部分設待確認、恢復碼清空，其他形狀原樣留著讓 Proxy 讀取時拒絕
    merged = _merged(_on(webauthn="x"), _on())
    assert merged["totp"]["needs_reconfirm"] is True
    assert merged["webauthn"] == "x" and merged["recovery_code_hashes"] == []
    merged = _merged(_on(webauthn=[_key("K1"), "junk"], recovery_code_hashes="x"), _on())
    assert merged["webauthn"][0]["needs_reconfirm"] is True and merged["webauthn"][1] == "junk"
    assert merged["recovery_code_hashes"] == []


def test_the_epoch_is_the_larger_plus_one_and_new_fields_are_cleared():
    mod = _load()
    backup = _on(methods_epoch=3, pending_webauthn={"sid": "s"})
    doc = json.loads(_doc(backup))
    doc["users"][0]["refresh_sessions"] = [
        {"sid": "s", "webauthn_challenge": {"c": 1}, "pending_reconfirm": {"m": 1}},
    ]
    current = _doc(_on(methods_epoch=7))
    out = json.loads(mod.scrub_step_up_verification(json.dumps(doc).encode(), current))
    step_up = out["users"][0]["step_up"]
    assert step_up["methods_epoch"] == 8
    assert step_up["pending_webauthn"] is None
    session = out["users"][0]["refresh_sessions"][0]
    assert session["webauthn_challenge"] is None and session["pending_reconfirm"] is None


def test_running_the_restore_again_never_loosens_it():
    mod = _load()
    backup = _doc(_on(webauthn=[_key("K1", count=3), _key("K2")]))
    before = _doc(_on(webauthn=[_key("K1", count=8)], recovery_code_hashes=[H2]))
    first = mod.scrub_step_up_verification(backup, before)
    second = json.loads(mod.scrub_step_up_verification(backup, first))["users"][0]["step_up"]
    once = json.loads(first)["users"][0]["step_up"]
    assert second["recovery_code_hashes"] == once["recovery_code_hashes"] == [H2]
    for a, b in zip(once["webauthn"], second["webauthn"], strict=True):
        assert b["needs_reconfirm"] >= a["needs_reconfirm"]
        assert b["sign_count"] >= a["sign_count"]
    assert second["methods_epoch"] > once["methods_epoch"]


def test_restoring_compares_against_the_users_json_it_replaces(tmp_path):
    mod = _load()
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("config/proxy/users.json", _doc(_on()))
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "users.json").write_bytes(_doc(_on(recovery_code_hashes=[H1])))
    with zipfile.ZipFile(archive) as zf:
        mod.restore_proxy_config_member(
            zf, "config/proxy/users.json", "users.json", str(config_dir)
        )
    written = json.loads((config_dir / "users.json").read_text(encoding="utf-8"))
    step_up = written["users"][0]["step_up"]
    assert step_up["recovery_code_hashes"] == [H1]
    assert step_up["totp"]["needs_reconfirm"] is False


def test_merge_field_names_match_the_models():
    mod = _load()
    known = set(StepUpState.model_fields) | set(RefreshSession.model_fields)
    known |= set(TotpCredential.model_fields) | set(WebAuthnCredential.model_fields)
    for name in mod.STEP_UP_MERGE_FIELDS:
        assert name in known, name
