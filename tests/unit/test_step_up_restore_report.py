"""還原後的本人驗證報告與「先算好再寫」（ADR-0352 決定 17 修訂）.

還原前先讀一次 users.json 當快照，把所有 users.json 成員的新內容算好才開始寫；算不出來就整個
不還原。寫出去之後和快照比，把要處理的帳號分類印出來。印出的內容整塊貼進終端機也不會被執行：
指令以外的行都以 ``# `` 開頭、欄位過白名單轉碼，指令行只放帳號 id 算出的指紋。
"""

from __future__ import annotations

import importlib.util
import json
import re
import zipfile
from pathlib import Path

import pytest
from src.core.exceptions import ToukaException
from src.models.user import User
from src.services import step_up_core
from src.services.auth_service import AuthService

from tests.helpers.step_up_users import isolated_users

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
H1, H2 = "1" * 64, "2" * 64
MARK = "SECRET-MARK-9f2c"
# 以 ``# `` 開頭的行只能有這些字元（``\x`` 轉碼也在裡面）
SAFE_COMMENT = re.compile(r"# [A-Za-z0-9 #@._+\-:\\/=,]*")
# 指令行：只有這些字元，以指紋結尾，不帶 --yes
COMMAND = re.compile(r"[A-Za-z0-9 ._/=-]*--user-sha=[0-9a-f]{16}")


def _load():
    spec = importlib.util.spec_from_file_location("manage_backup_step_up_report", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load()


def _totp(waiting: bool = False) -> dict:
    return {"secret_sealed": "v1:SAME", "created_at": 1, "needs_reconfirm": waiting}


def _user(uid: str, *, totp=None, keys=(), codes=(), role="normal", email=None) -> dict:
    return {
        "id": uid, "email": email or f"{uid}@test.com", "role": role, "hashed_password": "h",
        "refresh_sessions": [],
        "step_up": {"totp": totp, "webauthn": list(keys), "recovery_code_hashes": list(codes)},
    }


def _doc(*users) -> bytes:
    return json.dumps({"users": list(users)}).encode()


def _lines(before: bytes | None, after: bytes | None, *, unreadable: bool = False) -> list[str]:
    snapshot = mod.UsersSnapshot(raw=before, unreadable=unreadable)
    return mod.build_report_lines(snapshot, after, backup_name="Touka_Backup.zip", when="now")


def _check_safe(lines: list[str]) -> None:
    for line in lines:
        if line.startswith("#"):
            assert SAFE_COMMENT.fullmatch(line), line
        else:
            assert COMMAND.fullmatch(line), line
            assert "--yes" not in line


def _row(lines: list[str], uid: str) -> str:
    fp = mod.account_fingerprint(uid)
    start = next(i for i, line in enumerate(lines) if line.startswith(f"# account {fp}"))
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("# account ")), len(lines)
    )
    return "\n".join(lines[start:end])


# ── 分類 ───────────────────────────────────────────────────────────────


def test_each_kind_of_account_is_listed():
    before = _doc(
        _user("self", totp=_totp()),
        _user("recover", totp=_totp(), codes=[H1]),
        _user("reset", totp=_totp()),
        _user("gone", totp=_totp()),
        _user("off", totp=_totp()),
    )
    after = _doc(
        _user("self", totp=_totp(), keys=[{"credential_id": "K", "needs_reconfirm": True}]),
        _user("recover", totp=_totp(waiting=True), codes=[H1]),
        _user("reset", totp=_totp(waiting=True)),
        _user("off"),
        _user("new", totp=_totp(waiting=True)),
    )
    lines = _lines(before, after)
    _check_safe(lines)
    assert "reconfirm_self" in _row(lines, "self")
    assert "use_recovery" in _row(lines, "recover")
    assert "needs_reset" in _row(lines, "reset")
    assert "lost" in _row(lines, "gone") and "lost" in _row(lines, "off")
    assert "appeared" in _row(lines, "new")


def test_needs_reset_gets_two_command_lines_and_appeared_gets_none():
    before = _doc(_user("reset", totp=_totp()))
    after = _doc(_user("reset", totp=_totp(waiting=True)), _user("new", totp=_totp(waiting=True)))
    lines = _lines(before, after)
    commands = [line for line in lines if not line.startswith("#")]
    fp = mod.account_fingerprint("reset")
    assert len(commands) == 2 and all(line.endswith(f"--user-sha={fp}") for line in commands)
    assert not any(line.endswith(mod.account_fingerprint("new")) for line in commands)


def test_admins_come_first():
    before = _doc(_user("b", totp=_totp()), _user("a", totp=_totp(), role="admin"))
    after = _doc(
        _user("b", totp=_totp(waiting=True)), _user("a", totp=_totp(waiting=True), role="admin")
    )
    rows = [line for line in _lines(before, after) if line.startswith("# account ")]
    assert mod.account_fingerprint("a") in rows[0]


def test_a_reinstall_lists_accounts_without_appeared():
    after = _doc(_user("u1", totp=_totp(waiting=True)))
    for before in (None, b"{}"):
        lines = _lines(before, after)
        assert "needs_reset" in _row(lines, "u1")
        assert "appeared" not in "\n".join(lines)


@pytest.mark.parametrize("before", [b"[]", b'{"users": "x"}', b'{"users": null}', b"{bad"])
def test_a_whole_unreadable_snapshot_prints_every_row_and_no_command(before):
    after = _doc(_user("u1", totp=_totp(waiting=True)), _user("u2"))
    lines = _lines(before, after, unreadable=True)
    _check_safe(lines)
    text = "\n".join(lines)
    assert all(line.startswith("#") for line in lines)
    assert "prior methods were not carried" in text
    assert "cannot tell" in text
    assert mod.account_fingerprint("u2") in text
    assert "lost" not in text and "appeared" not in text


def test_methods_not_carried_and_recovery_codes_are_counted():
    before = _doc(_user("u1", totp=_totp(), keys=[{"credential_id": "OLD"}], codes=[H1, H2]))
    after = _doc(_user("u1", totp=_totp(), codes=[H1]))
    row = _row(_lines(before, after), "u1")
    assert "methods not carried 1" in row
    assert "recovery codes before 2 now 1" in row


def test_odd_fields_are_escaped_and_the_command_uses_the_fingerprint():
    odd_id = "id; rm -rf ~ $(x) `y` 'q' \"z\"\n& | ^ %"
    email = "a&calc&'$(id)'@x.com"
    before = _doc(_user(odd_id, totp=_totp(), email=email))
    after = _doc(_user(odd_id, totp=_totp(waiting=True), email=email))
    lines = _lines(before, after)
    _check_safe(lines)
    fp = mod.account_fingerprint(odd_id)
    assert sum(line.endswith(f"--user-sha={fp}") for line in lines) == 2


def test_a_bad_row_does_not_hide_the_others(monkeypatch):
    real = mod._row_lines

    def _row_lines(user, uid, *args, **kwargs):
        if uid == "x9":
            raise ValueError(MARK)
        return real(user, uid, *args, **kwargs)

    monkeypatch.setattr(mod, "_row_lines", _row_lines)
    after = _doc(_user("x9"), _user("u1", totp=_totp(True)))
    lines = _lines(_doc(_user("u1", totp=_totp())), after)
    assert "# this row could not be shown" in lines
    assert "needs_reset" in _row(lines, "u1")
    assert MARK not in "\n".join(lines)


def test_a_restored_users_json_the_proxy_refuses_is_named():
    lines = _lines(_doc(_user("u1")), b"{bad")
    assert any("the Proxy will refuse it" in line for line in lines)
    lines = _lines(_doc(_user("u1")), b"{}")
    assert any("has no accounts" in line for line in lines)
    _check_safe(lines)


def _key(cid: str, waiting: bool = False) -> dict:
    return {
        "credential_id": cid, "public_key": "PK", "sign_count": 0, "created_at": 1, "name": cid,
        "needs_reconfirm": waiting,
    }


@pytest.mark.parametrize("step_up", [
    {}, {"totp": _totp()}, {"totp": _totp(True)}, {"webauthn": [_key("K1")]},
    {"webauthn": [_key("K1", True)]}, {"totp": _totp(True), "webauthn": [_key("K1", True)]},
    {"totp": _totp(True), "webauthn": [_key("K1")]}, {"recovery_code_hashes": [H1]},
])
def test_the_report_checks_match_step_up_core(step_up):
    user = User.model_validate({**_user("u1"), "step_up": step_up})
    dumped = user.model_dump(mode="json")["step_up"]
    assert mod._enrolled(dumped) == step_up_core.is_step_up_enrolled(user)
    assert mod._usable(dumped) == step_up_core.has_usable(user, 1_800_000_000)


@pytest.mark.parametrize("raw", [
    b"[]", b'{"users": "x"}', b'{"users": null}', b"{}", b'{"other": 1}', b'{"users": {}}',
    b'{"users": ""}', b'{"users": {"a": 1}}', b"{bad",
])
def test_the_snapshot_reads_the_top_level_like_the_proxy(raw):
    with isolated_users():
        AuthService().users_file_path.write_bytes(raw)
        try:
            count = len(AuthService()._read_users())
        except ToukaException:
            count = None
    users, unreadable, skipped = mod._snapshot_users(raw)
    assert unreadable == (count is None)
    assert count is None or len(users) == count
    assert skipped == 0


@pytest.mark.parametrize("bad", [1, {"no": "id"}, {"id": 5}])
def test_a_bad_entry_is_skipped_alone_unlike_the_proxy(bad):
    # 計畫第 4、7 點：Proxy 會整份拒收，還原時只略過那一筆，不拖累其他帳號
    users, unreadable, skipped = mod._snapshot_users(_doc(bad, _user("u1")))
    assert not unreadable and skipped == 1 and list(users) == ["u1"]


def test_unknown_entries_before_the_restore_are_not_a_reinstall_in_the_report():
    lines = _lines(_doc({"no": "id"}), _doc(_user("u1", totp=_totp(True))))
    row = _row(lines, "u1")
    assert "appeared" in row and "may be one of them" in row and "delete it again" not in row
    assert not any(COMMAND.fullmatch(line) for line in lines)
    _check_safe(lines)


def test_a_duplicated_id_in_the_snapshot_takes_the_first_like_the_proxy():
    users, _unreadable, _skipped = mod._snapshot_users(_doc(_user("u1", role="admin"), _user("u1")))
    assert users["u1"]["role"] == "admin"


def test_a_valid_account_reads_the_same_as_the_proxy():
    raw = _doc(_user("u1", totp=_totp()), _user("u2"))
    with isolated_users():
        AuthService().users_file_path.write_bytes(raw)
        ids = [u.id for u in AuthService()._read_users()]
    users, unreadable, _skipped = mod._snapshot_users(raw)
    assert not unreadable and list(users) == ids


@pytest.mark.parametrize("raw", [
    b"[" * 100_000 + b"]" * 100_000,
    b'{"users": [{"id": "u1", "n": ' + b"9" * 5_000 + b"}]}",
], ids=["deep", "long_int"])
def test_very_deep_or_very_long_json_is_unreadable_and_kept_as_is(raw):
    assert mod._snapshot_users(raw) == ({}, True, 0)
    assert mod.scrub_step_up_verification(raw, None) == raw


def test_a_backup_with_no_accounts_or_bad_entries_is_named():
    lines = _lines(_doc(_user("u1")), b'{"users": {}}')
    assert any("has no accounts" in line for line in lines)
    lines = _lines(_doc(_user("u1")), json.dumps({"users": [{"id": ["x"]}]}).encode())
    assert any("the Proxy will refuse it" in line for line in lines)


def test_a_duplicated_id_gets_no_command():
    after = _doc(_user("u1", totp=_totp(True)), _user("u1", totp=_totp(True)), _user("u2"))
    lines = _lines(_doc(_user("u2")), after)
    _check_safe(lines)
    assert sum("appears more than once" in line for line in lines) == 2
    assert not any(COMMAND.fullmatch(line) for line in lines)


def test_a_reinstall_still_lists_enrolled_accounts_that_are_gone():
    lines = _lines(_doc(_user("u9", totp=_totp())), _doc(_user("u1")))
    assert "lost" in _row(lines, "u9")
    assert "appeared" not in "\n".join(lines)


def test_the_text_escaping():
    assert mod.safe_text("a@b.c+d-e_f") == "a@b.c+d-e_f"
    assert mod.safe_text("a b") == "a\\x20b"
    assert mod.safe_text("\\") == "\\x5c"
    assert mod.safe_text("\ud800") == "\\xed\\xa0\\x80"
    assert mod.safe_text("ab:x\\y/z w", path=True) == "ab:x\\x5cy/z\\x20w"
    assert mod.safe_text("ab:c") == "ab\\x3ac"
    assert mod.account_fingerprint("u1") == mod.account_fingerprint("u1")
    assert re.fullmatch(r"[0-9a-f]{16}", mod.account_fingerprint("\ud800"))


# ── 整段還原 ───────────────────────────────────────────────────────────


def _setup(zone_data_root, tmp_path, users: bytes | None):
    project = tmp_path.resolve() / "project"
    config = project / "ToukaProxy" / "config"
    config.mkdir(parents=True)
    env = project / ".env"
    env_text = f"SANCTUARY_DATA_PATH={zone_data_root.as_posix()}\n"
    env.write_text(env_text, encoding="utf-8")
    if users is not None:
        (config / "users.json").write_bytes(users)
    resolver = mod.PathResolver(project, env_path=env, data_root=zone_data_root, config_dir=config)
    return resolver, config, env


def _archive(tmp_path, members: dict[str, bytes], name: str = "backup.zip") -> Path:
    archive = tmp_path / name
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(".env", "SANCTUARY_DATA_PATH=restored\n")
        for member, data in members.items():
            zf.writestr(member, data)
    return archive


def test_a_snapshot_that_cannot_be_read_stops_before_writing(
    zone_data_root, tmp_path, monkeypatch, capsys
):
    before = _doc(_user("u1", totp=_totp(), codes=[H1]))
    resolver, config, env = _setup(zone_data_root, tmp_path, before)
    env_before = env.read_bytes()
    archive = _archive(tmp_path, {"config/proxy/users.json": _doc(_user("u1", codes=[H1]))})
    real = Path.read_bytes

    def _locked(self):
        if self.name == "users.json" and self.parent == config:
            raise PermissionError(MARK)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", _locked)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    with pytest.raises(SystemExit) as stop:
        mod.RestoreEngine(resolver).run_restore(str(archive))
    assert stop.value.code not in (0, None)
    monkeypatch.setattr(Path, "read_bytes", real)
    assert env.read_bytes() == env_before
    assert (config / "users.json").read_bytes() == before
    out, err = capsys.readouterr()
    assert MARK not in out + err
    assert "--treat-snapshot-unreadable" in out
    assert "move" not in out.lower() and "delete users.json" not in out.lower()
    _check_safe(out.splitlines())


def test_the_unreadable_option_clears_codes_and_finishes(zone_data_root, tmp_path, capsys):
    before = _doc(_user("u1", totp=_totp(), codes=[H1]))
    resolver, config, _env = _setup(zone_data_root, tmp_path, before)
    archive = _archive(tmp_path, {"config/proxy/users.json": _doc(_user("u1", totp=_totp(),
                                                                         codes=[H1]))})
    mod.RestoreEngine(resolver).run_restore(str(archive), treat_snapshot_unreadable=True)
    step_up = json.loads((config / "users.json").read_bytes())["users"][0]["step_up"]
    assert step_up["totp"]["needs_reconfirm"] is True and step_up["recovery_code_hashes"] == []
    out = capsys.readouterr().out
    assert "prior methods were not carried" in out


def test_an_error_after_parsing_stops_before_writing(
    zone_data_root, tmp_path, monkeypatch, capsys
):
    before = _doc(_user("u1", totp=_totp()))
    resolver, config, env = _setup(zone_data_root, tmp_path, before)
    env_before = env.read_bytes()
    archive = _archive(tmp_path, {"config/proxy/users.json": _doc(_user("u1"))})

    def _boom(*_args, **_kwargs):
        raise KeyError(MARK)

    monkeypatch.setattr(mod, "_merge_step_up", _boom)
    with pytest.raises(SystemExit) as stop:
        mod.RestoreEngine(resolver).run_restore(str(archive))
    assert stop.value.code not in (0, None)
    assert env.read_bytes() == env_before
    assert (config / "users.json").read_bytes() == before
    out, err = capsys.readouterr()
    assert MARK not in out + err
    assert "--treat-snapshot-unreadable" in out
    _check_safe(out.splitlines())


def test_a_failure_after_users_json_still_prints_the_report(
    zone_data_root, tmp_path, monkeypatch, capsys
):
    resolver, config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    archive = _archive(tmp_path, {
        "config/proxy/users.json": _doc(_user("u1")),
        "data/soul/Alice/core.json": b"{}",
    })

    def _boom(*_args, **_kwargs):
        raise OSError(MARK)

    monkeypatch.setattr(mod, "_restorable", _boom)
    with pytest.raises(SystemExit) as stop:
        mod.RestoreEngine(resolver).run_restore(str(archive))
    assert stop.value.code not in (0, None)
    out, err = capsys.readouterr()
    assert "step_up_reset --list" in out
    assert mod.account_fingerprint("u1") in out
    assert MARK not in out + err and "Traceback" not in err
    _check_safe(out.splitlines())


@pytest.mark.parametrize("name", ["USERS~1.JSO", "users.json::$DATA", "sub~1/x.json"])
def test_names_that_may_be_users_json_on_disk_are_skipped(zone_data_root, tmp_path, capsys, name):
    resolver, config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    raw = _doc({**_user("u1", totp=_totp()), "refresh_sessions": [{"verified_at": 5}]})
    archive = _archive(tmp_path, {
        "config/proxy/users.json": _doc(_user("u1", totp=_totp())),
        f"config/proxy/{name}": raw,
    })
    mod.RestoreEngine(resolver).run_restore(str(archive))
    assert b"verified_at" not in (config / "users.json").read_bytes()
    assert mod.skipped_line(f"config/proxy/{name}") in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    "name",
    [
        "users.json.example", "Users.JSON.example.", "users.json.example.example",
        "users.json.example/",
    ],
)
def test_an_example_that_bootstrap_turns_into_users_json_is_skipped(
    zone_data_root, tmp_path, capsys, name
):
    resolver, config, _env = _setup(zone_data_root, tmp_path, None)
    raw = _doc({**_user("u1", totp=_totp()), "refresh_sessions": [{"verified_at": 5}]})
    archive = _archive(tmp_path, {f"config/proxy/{name}": raw})
    mod.RestoreEngine(resolver).run_restore(str(archive))
    assert not any(b"verified_at" in f.read_bytes() for f in config.iterdir() if f.is_file())
    assert not (config / name.rstrip("/. ")).exists()
    assert mod.skipped_line(f"config/proxy/{name}") in capsys.readouterr().out.splitlines()


def test_an_empty_restored_users_json_is_named_as_refused(zone_data_root, tmp_path, capsys):
    resolver, _config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    archive = _archive(tmp_path, {"config/proxy/users.json": b""})
    mod.RestoreEngine(resolver).run_restore(str(archive))
    out = capsys.readouterr().out
    assert "the Proxy will refuse it" in out
    assert mod.REPORT_UNAVAILABLE_LINES[0] not in out.splitlines()


def test_a_hard_link_to_users_json_is_skipped(zone_data_root, tmp_path, capsys):
    resolver, config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    (config / "alias.json").hardlink_to(config / "users.json")
    raw = _doc({**_user("u1", totp=_totp()), "refresh_sessions": [{"verified_at": 5}]})
    archive = _archive(tmp_path, {"config/proxy/alias.json": raw})
    mod.RestoreEngine(resolver).run_restore(str(archive))
    assert b"verified_at" not in (config / "users.json").read_bytes()
    assert mod.skipped_line("config/proxy/alias.json") in capsys.readouterr().out.splitlines()


def test_an_unreadable_restored_file_prints_report_unavailable(
    zone_data_root, tmp_path, monkeypatch, capsys
):
    resolver, config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    archive = _archive(tmp_path, {"config/proxy/users.json": _doc(_user("u1", totp=_totp()))})
    real = Path.read_bytes
    calls = {"users": 0}

    def _read(path):
        if path.name == "users.json":
            calls["users"] += 1
            if calls["users"] > 1:
                raise PermissionError(MARK)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", _read)
    mod.RestoreEngine(resolver).run_restore(str(archive))
    lines = capsys.readouterr().out.splitlines()
    start = lines.index(mod.REPORT_UNAVAILABLE_LINES[0])
    assert lines[start:start + 2] == list(mod.REPORT_UNAVAILABLE_LINES)
    assert MARK not in "\n".join(lines) and not any("refuse" in line for line in lines)


def test_aliases_compare_with_one_snapshot(zone_data_root, tmp_path, capsys):
    before = _doc(_user("u1", totp=_totp(), codes=[H1]))
    resolver, config, _env = _setup(zone_data_root, tmp_path, before)
    archive = _archive(tmp_path, {
        "config/proxy/Users.json": b'{"users": []}',
        "config/proxy/users.json": _doc(_user("u1", totp=_totp(), codes=[H1])),
    })
    mod.RestoreEngine(resolver).run_restore(str(archive))
    step_up = json.loads((config / "users.json").read_bytes())["users"][0]["step_up"]
    # 先寫的空別名不能讓後面的成員變成重灌：恢復碼仍是交集，方式仍是同一個、能用
    assert step_up["recovery_code_hashes"] == [H1]
    assert step_up["totp"]["needs_reconfirm"] is False


@pytest.mark.parametrize("name", ["users.json.", "users.json ", "a/../users.json", "/users.json"])
def test_prepared_members_match_what_the_loop_writes(zone_data_root, tmp_path, name):
    resolver, config, _env = _setup(zone_data_root, tmp_path, _doc(_user("u1", totp=_totp())))
    archive = _archive(tmp_path, {f"config/proxy/{name}": _doc(_user("u1"))})
    with zipfile.ZipFile(archive) as zf:
        _snapshot, prepared = mod.prepare_users_members(zf, str(config))
        expected = {
            member for member in zf.namelist()
            if member.startswith("config/proxy/")
            and mod._plain_relative(member.replace("config/proxy/", ""))
            and member.replace("config/proxy/", "").rstrip(". ").casefold() == mod.USERS_FILENAME
        }
    assert set(prepared) == expected
    mod.RestoreEngine(resolver).run_restore(str(archive))


def test_a_missing_backup_file_fails_with_a_safe_line(tmp_path, capsys, zone_data_root):
    resolver, _config, _env = _setup(zone_data_root, tmp_path, None)
    with pytest.raises(SystemExit) as stop:
        mod.RestoreEngine(resolver).run_restore(str(tmp_path / "no $(x) & here.zip"))
    assert stop.value.code not in (0, None)
    _check_safe(capsys.readouterr().out.splitlines())


def test_the_whole_restore_output_is_safe(zone_data_root, tmp_path, capsys):
    before = _doc(_user("u1", totp=_totp(), email="o'$(x)@a.com"))
    resolver, _config, _env = _setup(zone_data_root, tmp_path, before)
    archive = _archive(tmp_path, {
        "config/proxy/users.json": _doc(_user("u1", email="o'$(x)@a.com")),
        "config/proxy/../x'$(y).json": b"{}",
        "data/../evil'$(z)": b"x",
    }, name="b $(q) 'x'.zip")
    mod.RestoreEngine(resolver).run_restore(str(archive), str(tmp_path / "new $(d) data"))
    _check_safe(capsys.readouterr().out.splitlines())
