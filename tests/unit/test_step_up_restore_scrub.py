"""還原時清掉本人驗證狀態（ADR-0352）。

還原會整份蓋回 users.json：已登出或被撤銷的那處會連同驗證時間一起回來。還原腳本解出
users.json 時，先在記憶體裡清掉每處的驗證時間與單次票、每個帳號登記中的秘密，再原子寫入。
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from src.models.step_up import StepUpState, TotpCredential, WebAuthnCredential
from src.models.user import RefreshSession, User, UserOut
from src.routers import system as system_router
from src.services import step_up_service
from src.utils import step_up_policy as policy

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
    # 備份裡沒有 step_up 的帳號補成空的再比（還原較舊備份的缺口）：一樣沒登記
    second = cleaned["users"][1]
    assert {k: second[k] for k in ("id", "email")} == {"id": "u2", "email": "b@test.com"}
    assert second["step_up"]["totp"] is None and second["step_up"]["webauthn"] == []
    assert second["step_up"]["recovery_code_hashes"] == []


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
    assert mod.RESTORE_ID_FIELD in User.model_fields


def _restore_ids(mod, doc: dict) -> list[object]:
    cleaned = json.loads(mod.scrub_step_up_verification(json.dumps(doc).encode(), None))
    return [user.get(mod.RESTORE_ID_FIELD) for user in cleaned["users"]]


def test_every_restore_marks_every_account_with_a_new_random_number():
    """本機租約靠它收回（ADR-0353 PR 3c-2）：還原後帳號和開租約時一模一樣也要收回。

    不用時間：同一秒還原兩次、時鐘往回跳都要不同。本人驗證形狀怪的帳號也要有。
    """
    mod = _load()
    doc = _users_doc()
    doc["users"].append({"id": "u3", "email": "c@test.com", "step_up": "odd"})
    doc["users"][0][mod.RESTORE_ID_FIELD] = "from-the-backup"
    first, second = _restore_ids(mod, doc), _restore_ids(mod, doc)
    for found in (first, second):
        assert len(found) == 3
        assert len(set(found)) == 1
        assert len(found[0]) == 32
    assert first != second


def test_the_restore_number_survives_the_next_write():
    """寫回使用者檔時整份重寫：模型沒有的欄位第一次寫入就會不見。"""
    mod = _load()
    user = User(id="u1", email="a@test.com", hashed_password="x", restore_id="r" * 32)
    assert User(**user.model_dump()).restore_id == "r" * 32
    assert mod.RESTORE_ID_FIELD not in UserOut.model_validate(user, from_attributes=True).model_dump()


def test_restoring_users_json_writes_the_scrubbed_copy(tmp_path):
    mod = _load()
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("config/proxy/users.json", json.dumps(_users_doc()))
        zf.writestr("config/proxy/other.json", '{"keep": true}')
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    with zipfile.ZipFile(archive) as zf:
        _, prepared = mod.prepare_users_members(zf, str(config_dir))
        for member in ("config/proxy/users.json", "config/proxy/other.json"):
            mod.restore_proxy_config_member(
                zf, member, member.split("/")[-1], str(config_dir), prepared
            )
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
        _, prepared = mod.prepare_users_members(zf, str(config_dir))
        mod.restore_proxy_config_member(
            zf, f"config/proxy/{arcname}", arcname, str(config_dir), prepared
        )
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
        _, prepared = mod.prepare_users_members(zf, str(config_dir))
        mod.restore_proxy_config_member(zf, member, "users.json", str(config_dir), prepared)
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
NOW = 1_800_000_000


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
        _, prepared = mod.prepare_users_members(zf, str(config_dir))
        mod.restore_proxy_config_member(
            zf, "config/proxy/users.json", "users.json", str(config_dir), prepared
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


# ── 還原較舊備份的缺口：還原前才有的方式帶過來、標待確認 ──────────────


SEALED_PRIOR = "v1:PRIOR"


def _totp(sealed: str = SEALED_PRIOR, **extra) -> dict:
    return {"secret_sealed": sealed, "created_at": 1, "last_counter": 4, **extra}


def _full_key(cid: str, **extra) -> dict:
    return {**_key(cid), "last_used_at": None, "backed_up": False, **extra}


def _prior(**extra) -> dict:
    return {
        "totp": _totp(), "webauthn": [_full_key("P1")], "recovery_code_hashes": [H1],
        "methods_epoch": 4, "enabled_at": 30, "last_reset_request_id": "c" * 64, **extra,
    }


@pytest.mark.parametrize("backup", [..., None, {}])
def test_a_backup_without_step_up_carries_the_methods_from_before_waiting(backup):
    merged = _merged(backup, _prior())
    assert merged["totp"]["secret_sealed"] == SEALED_PRIOR
    assert merged["totp"]["needs_reconfirm"] is True
    assert [k["credential_id"] for k in merged["webauthn"]] == ["P1"]
    assert merged["webauthn"][0]["needs_reconfirm"] is True
    # 恢復碼照舊取交集（Owner 選甲）：備份沒有，就一個都不留
    assert merged["recovery_code_hashes"] == [] and merged["recovery_codes_issued_at"] is None
    assert merged["enabled_at"] == 30 and merged["last_reset_request_id"] == "c" * 64


def test_keys_only_before_the_restore_are_added_waiting():
    backup = _on(webauthn=[_key("K1", count=3)])
    before = _on(webauthn=[_key("K1", count=4), _full_key("K2")])
    merged = _merged(backup, before)
    assert [k["credential_id"] for k in merged["webauthn"]] == ["K1", "K2"]
    assert merged["webauthn"][0]["needs_reconfirm"] is False
    assert merged["webauthn"][1]["needs_reconfirm"] is True


def test_a_totp_only_before_the_restore_is_added_waiting():
    merged = _merged(_on(totp=None), _on(totp=_totp()))
    assert merged["totp"]["secret_sealed"] == SEALED_PRIOR and merged["totp"]["needs_reconfirm"]


def test_a_key_the_backup_gives_another_account_is_not_carried():
    mod = _load()
    backup = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on(webauthn=[])},
        {"id": "u2", "email": "b@test.com", "step_up": _on(webauthn=[_key("K9")])},
    ]}).encode()
    before = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on(webauthn=[_full_key("K9")])},
    ]}).encode()
    out = json.loads(mod.scrub_step_up_verification(backup, before))
    assert out["users"][0]["step_up"]["webauthn"] == []


def test_a_key_is_carried_once_even_if_two_accounts_had_it():
    mod = _load()
    backup = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on(webauthn=[])},
        {"id": "u2", "email": "b@test.com", "step_up": _on(webauthn=[])},
    ]}).encode()
    before = json.dumps({"users": [
        {"id": "u1", "email": "a@test.com", "step_up": _on(webauthn=[_full_key("K7")])},
        {"id": "u2", "email": "b@test.com", "step_up": _on(webauthn=[_full_key("K7")])},
    ]}).encode()
    out = json.loads(mod.scrub_step_up_verification(backup, before))
    carried = [k["credential_id"] for u in out["users"] for k in u["step_up"]["webauthn"]]
    assert carried == ["K7"]


def test_carried_keys_stop_at_the_proxy_limit():
    backup = _on(webauthn=[_key(f"B{i}") for i in range(9)])
    before = _on(webauthn=[_full_key(f"P{i}") for i in range(3)])
    assert len(_merged(backup, before)["webauthn"]) == policy.WEBAUTHN_MAX_CREDENTIALS


@pytest.mark.parametrize(
    "bad",
    [
        {"credential_id": "AA\n"},
        {"credential_id": "A A"},
        {"public_key": "+/="},
        {"sign_count": True},
        {"sign_count": -1},
        {"created_at": "1"},
        {"name": ""},
        {"name": "n" * (policy.WEBAUTHN_NAME_MAX_CHARS + 1)},
        {"name": "\ud800"},
        {"needs_reconfirm": "no"},
        {"last_used_at": 1.5},
    ],
)
def test_a_malformed_key_from_before_is_not_carried(bad):
    merged = _merged(_on(webauthn=[]), _on(webauthn=[_full_key("P1", **bad)]))
    assert merged["webauthn"] == []


@pytest.mark.parametrize(
    "bad",
    [{"secret_sealed": "v1:AA\n"}, {"secret_sealed": "x1:AA"}, {"created_at": None},
     {"last_counter": "4"}],
)
def test_a_malformed_totp_from_before_is_not_carried(bad):
    merged = _merged(_on(totp=None), _on(totp=_totp(**bad)))
    assert merged["totp"] is None


def test_carried_entries_keep_only_the_model_fields():
    merged = _merged(
        _on(totp=None, webauthn=[]),
        _on(totp=_totp(extra="x"), webauthn=[_full_key("P1", evil=1)]),
    )
    assert set(merged["totp"]) <= set(TotpCredential.model_fields)
    assert set(merged["webauthn"][0]) <= set(WebAuthnCredential.model_fields)


def test_the_counters_and_the_lock_come_from_one_side_each(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: float(NOW))
    backup = _on(failures=1, failure_window_start=10, locked_at=NOW - 100, lock_sec=200)
    before = _on(failures=4, failure_window_start=20, locked_at=NOW - 10, lock_sec=60)
    merged = _merged(backup, before)
    assert (merged["failures"], merged["failure_window_start"]) == (4, 20)
    # 兩組都在暫停中，取晚結束的
    assert (merged["locked_at"], merged["lock_sec"]) == (NOW - 100, 200)
    merged = _merged(_on(locked_at=100, lock_sec=50), _on(locked_at=120, lock_sec=10))
    assert (merged["locked_at"], merged["lock_sec"]) == (None, 0)  # 都早就結束了
    merged = _merged(_on(failures="x", lock_sec="y"), _on(failures=None, lock_sec=None))
    assert merged["failures"] == 0 and merged["lock_sec"] == 0


@pytest.mark.parametrize("fake", [(NOW + 10**7, 1), (10**12, -1), (NOW + 5_000, 4_000), (NOW, 0)])
def test_a_lock_that_is_not_running_cannot_lift_a_running_one(monkeypatch, fake):
    monkeypatch.setattr(time, "time", lambda: float(NOW))
    before = _on(locked_at=NOW - 10, lock_sec=3600)
    merged = _merged(_on(locked_at=fake[0], lock_sec=fake[1]), before)
    assert (merged["locked_at"], merged["lock_sec"]) == (NOW - 10, 3600)
    assert policy.lock_active(merged["locked_at"], merged["lock_sec"], NOW)


def test_a_lock_starting_in_the_future_starts_now_and_keeps_its_end(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: float(NOW))
    before = _on(locked_at=NOW - 10, lock_sec=600)
    merged = _merged(_on(locked_at=NOW + 2000, lock_sec=2000), before)
    assert (merged["locked_at"], merged["lock_sec"]) == (NOW, 4000)
    # Proxy 的時鐘慢幾秒也仍在暫停中
    assert policy.lock_active(merged["locked_at"], merged["lock_sec"], NOW - 5)


def test_unknown_entries_before_the_restore_are_not_a_reinstall():
    mod = _load()
    before = json.dumps({"users": [{"no": "id"}]}).encode()
    out = json.loads(mod.scrub_step_up_verification(_doc(_on()), before))
    step_up = out["users"][0]["step_up"]
    assert step_up["recovery_code_hashes"] == []
    assert step_up["totp"]["needs_reconfirm"] is True


def test_the_lock_check_matches_the_policy():
    mod = _load()
    for locked_at in (None, 0, 50, 100, 150, 10**12):
        for lock_sec in (-1, 0, 1, 50, 100):
            for now in (0, 99, 100, 149, 150, 200):
                expected = policy.lock_active(locked_at, lock_sec, now)
                assert mod.lock_active(locked_at, lock_sec, now) == expected


def test_a_backup_missing_lists_still_carries_from_an_unreadable_before():
    merged = _merged({"totp": None}, {"webauthn": ["x"], "totp": _totp()})
    assert merged["totp"]["secret_sealed"] == SEALED_PRIOR and merged["totp"]["needs_reconfirm"]
    assert merged["webauthn"] == [] and merged["recovery_code_hashes"] == []
    assert merged["recovery_codes_issued_at"] is None


def test_a_bad_key_or_time_from_before_is_not_copied():
    mod = _load()
    before = {"totp": None, "webauthn": [{"credential_id": "K1"}], "recovery_code_hashes": [H1]}
    out = json.loads(mod.scrub_step_up_verification(_doc(_on()), _doc(before)))
    key = next(k for k in out["users"][0]["step_up"]["webauthn"] if k["credential_id"] == "K1")
    assert key["public_key"] == "PK" and key["needs_reconfirm"] is True
    out = json.loads(mod.scrub_step_up_verification(
        _doc(_on()), _doc({"totp": None, "webauthn": [], "disabled_at": "junk"})
    ))
    assert out["users"][0]["step_up"]["disabled_at"] is None


def test_enabled_and_disabled_times():
    merged = _merged(_on(enabled_at=None, disabled_at=5), _on(enabled_at=30, disabled_at=None))
    assert merged["enabled_at"] == 30 and merged["disabled_at"] is None
    merged = _merged(_on(enabled_at=40), _on(enabled_at=30))
    assert merged["enabled_at"] == 40


def test_an_unreadable_before_keeps_what_can_be_read_waiting():
    before = {"totp": _totp(), "webauthn": [_full_key("P1"), "junk"], "recovery_code_hashes": [H1]}
    merged = _merged(_on(totp=None, webauthn=[]), before)
    assert merged["totp"]["secret_sealed"] == SEALED_PRIOR and merged["totp"]["needs_reconfirm"]
    assert [k["credential_id"] for k in merged["webauthn"]] == ["P1"]
    assert merged["recovery_code_hashes"] == []


@pytest.mark.parametrize("before", ["x", {"webauthn": ["x"]}, {"totp": "x", "webauthn": []}])
def test_an_unreadable_before_with_nothing_left_is_not_counted_as_off(before):
    merged = _merged(_on(), before)
    assert merged["totp"]["needs_reconfirm"] is True
    assert all(k["needs_reconfirm"] for k in merged["webauthn"])
    assert merged["recovery_code_hashes"] == []


def test_enrolled_before_but_nothing_left_is_turned_off():
    before = {"totp": _totp(sealed="bad"), "webauthn": [], "recovery_code_hashes": [H1],
              "enabled_at": 3}
    merged = _merged({"totp": None, "webauthn": [], "recovery_code_hashes": [H1],
                      "recovery_codes_issued_at": 9, "enabled_at": 2}, before)
    assert merged["totp"] is None and merged["webauthn"] == []
    assert merged["recovery_code_hashes"] == [] and merged["recovery_codes_issued_at"] is None
    assert merged["enabled_at"] is None and isinstance(merged["disabled_at"], int)


@pytest.mark.parametrize("current", [b"[]", b'{"users": "x"}', b'{"users": null}', b"{bad"])
def test_a_whole_unreadable_users_json_before_is_not_a_reinstall(current):
    mod = _load()
    out = json.loads(mod.scrub_step_up_verification(_doc(_on()), current))
    step_up = out["users"][0]["step_up"]
    assert step_up["totp"]["needs_reconfirm"] is True
    assert step_up["recovery_code_hashes"] == []


@pytest.mark.parametrize("current", [None, b"{}", b'{"other": 1}', b'{"users": []}'])
def test_no_users_before_is_a_reinstall(current):
    mod = _load()
    out = json.loads(mod.scrub_step_up_verification(_doc(_on()), current))
    assert out["users"][0]["step_up"]["recovery_code_hashes"] == [H1, H2]


def test_the_unreadable_flag_overrides_a_readable_users_json():
    mod = _load()
    out = json.loads(
        mod.scrub_step_up_verification(_doc(_on()), _doc(_on()), prior_unreadable=True)
    )
    step_up = out["users"][0]["step_up"]
    assert step_up["totp"]["needs_reconfirm"] is True and step_up["recovery_code_hashes"] == []


def test_the_copies_match_the_models():
    mod = _load()
    assert set(mod.TOTP_FIELDS) == set(TotpCredential.model_fields)
    assert set(mod.WEBAUTHN_FIELDS) == set(WebAuthnCredential.model_fields)
    assert mod.WEBAUTHN_MAX_CREDENTIALS == policy.WEBAUTHN_MAX_CREDENTIALS
    assert mod.WEBAUTHN_NAME_MAX_CHARS == policy.WEBAUTHN_NAME_MAX_CHARS
    for sealed in ("v1:AA", "v12:A-_=", "v1:AA\n", "v١:AA", "v:AA", " v1:AA", "v1:"):
        try:
            TotpCredential(secret_sealed=sealed, created_at=1)
            model_ok = True
        except ValueError:
            model_ok = False
        assert (mod._clean_totp(_totp(sealed=sealed)) is not None) is model_ok, sealed
    for cid in ("AA", "A-_", "AA\n", "A=", "", "Ａ"):
        try:
            WebAuthnCredential(**_full_key(cid))
            model_ok = True
        except ValueError:
            model_ok = False
        assert (mod._clean_key(_full_key(cid)) is not None) is model_ok, cid


def _valid_user(uid: str, step_up: dict | None) -> dict:
    user = {"id": uid, "email": f"{uid}@test.com", "hashed_password": "h", "refresh_sessions": []}
    if step_up is not None:
        user["step_up"] = step_up
    return user


def _random_shape(rng, depth: int = 0):
    pick = rng.randrange(10 if depth < 3 else 7)
    simple = [None, True, rng.randrange(-3, 10**30), "v1:AA", "\ud800", 1.5, f"K{rng.randrange(4)}"]
    if pick < 7:
        return simple[pick]
    if pick == 7:
        return [_random_shape(rng, depth + 1) for _ in range(rng.randrange(3))]
    keys = ["totp", "webauthn", "recovery_code_hashes", "secret_sealed", "credential_id",
            "public_key", "name", "sign_count", "created_at", "failures", "lock_sec", "locked_at",
            "disabled_at", "enabled_at", "needs_reconfirm"]
    return {rng.choice(keys): _random_shape(rng, depth + 1) for _ in range(rng.randrange(4))}


def _random_step_up(rng) -> dict:
    keys = [_full_key(f"K{rng.randrange(4)}", needs_reconfirm=rng.random() < 0.3)
            for _ in range(rng.randrange(3))]
    totp = _totp(sealed=f"v1:S{rng.randrange(3)}") if rng.random() < 0.6 else None
    codes = rng.sample([H1, H2, H3], rng.randrange(4))
    return {"totp": totp, "webauthn": keys, "recovery_code_hashes": codes}


def test_odd_shapes_never_stop_the_merge_and_a_valid_backup_stays_valid():
    mod = _load()
    rng = random.Random(1215)
    for _ in range(300):
        backup = {"users": [_valid_user("u1", _random_step_up(rng))]}
        before = {"users": [{"id": "u1", "step_up": _random_shape(rng)}]}
        out = json.loads(
            mod.scrub_step_up_verification(json.dumps(backup).encode(),
                                           json.dumps(before).encode())
        )
        User.model_validate(out["users"][0])


def test_odd_shapes_on_both_sides_never_stop_the_merge():
    mod = _load()
    rng = random.Random(1216)
    for _ in range(300):
        backup = {"users": [_valid_user("u1", _random_shape(rng))]}
        before = {"users": [{"id": "u1", "step_up": _random_shape(rng)}]}
        out = json.loads(
            mod.scrub_step_up_verification(json.dumps(backup).encode(),
                                           json.dumps(before).encode())
        )
        assert out["users"][0]["id"] == "u1"


def _usable(step_up: dict) -> set:
    found = set()
    totp = step_up.get("totp")
    if isinstance(totp, dict) and not totp.get("needs_reconfirm"):
        found.add(("totp", totp["secret_sealed"]))
    for key in step_up.get("webauthn", []):
        if not key.get("needs_reconfirm"):
            found.add(("key", key["credential_id"], key["public_key"]))
    return found


def test_only_methods_usable_on_both_sides_stay_usable():
    mod = _load()
    rng = random.Random(42)
    for _ in range(300):
        backup_state, before_state = _random_step_up(rng), _random_step_up(rng)
        if not (before_state["totp"] or before_state["webauthn"]):
            continue  # 還原前沒登記是另一條規則（移除備份帶來的）
        out = json.loads(mod.scrub_step_up_verification(
            json.dumps({"users": [_valid_user("u1", backup_state)]}).encode(),
            json.dumps({"users": [_valid_user("u1", before_state)]}).encode(),
        ))["users"][0]["step_up"]
        assert _usable(out) <= (_usable(backup_state) & _usable(before_state))
        both = set(backup_state["recovery_code_hashes"]) & set(before_state["recovery_code_hashes"])
        assert set(out["recovery_code_hashes"]) <= both


def test_after_a_reinstall_every_method_waits_and_only_backup_codes_stay():
    mod = _load()
    rng = random.Random(7)
    for _ in range(100):
        backup_state = _random_step_up(rng)
        out = json.loads(mod.scrub_step_up_verification(
            json.dumps({"users": [_valid_user("u1", backup_state)]}).encode(), None,
        ))["users"][0]["step_up"]
        assert _usable(out) == set()
        assert out["recovery_code_hashes"] == backup_state["recovery_code_hashes"]
