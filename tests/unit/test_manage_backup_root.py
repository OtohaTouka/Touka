"""``manage_backup.find_project_root`` 單元測試（ADR-0052 多-.env 根偵測）。

回歸測試：當 root/.env 有 SANCTUARY_DATA_PATH、子專案 .env 沒有時，從子專案
scripts 目錄往上找，必須回傳含該 key 的 ROOT，而非第一個遇到的子專案 .env。
"""
from __future__ import annotations

import importlib.util
import os
import zipfile
from pathlib import Path

from src.services.resource_manager import resource_manager
from src.services.sliding_window_config import config_path

_SCRIPT = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
)


def _load_manage_backup():
    """以路徑載入獨立腳本（非套件），避免依賴 sys.path 設定。"""
    spec = importlib.util.spec_from_file_location("manage_backup_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_skips_subproject_env_without_key(tmp_path):
    """子專案 .env 缺 SANCTUARY_DATA_PATH 時，要爬到含該 key 的 ROOT。"""
    (tmp_path / ".env").write_text(
        "SANCTUARY_DATA_PATH=D:/ToukaSanctuary/data\n", encoding="utf-8"
    )
    scripts = tmp_path / "ToukaProxy" / "scripts"
    scripts.mkdir(parents=True)
    (tmp_path / "ToukaProxy" / ".env").write_text("PORT=8000\n", encoding="utf-8")

    mod = _load_manage_backup()
    assert mod.find_project_root(scripts) == tmp_path.resolve()


def test_climbs_past_multiple_keyless_envs(tmp_path):
    """連續多層子專案 .env 都缺 key 時，仍要一路爬到 ROOT。"""
    (tmp_path / ".env").write_text("SANCTUARY_DATA_PATH=D:/x\n", encoding="utf-8")
    deep = tmp_path / "ToukaProxy" / "scripts"
    deep.mkdir(parents=True)
    (tmp_path / "ToukaProxy" / ".env").write_text("A=1\n", encoding="utf-8")
    (deep / ".env").write_text("B=2\n", encoding="utf-8")

    mod = _load_manage_backup()
    assert mod.find_project_root(deep) == tmp_path.resolve()


def test_returns_dir_that_directly_has_key(tmp_path):
    """起點目錄自身的 .env 就含 key 時，直接回傳該目錄。"""
    (tmp_path / ".env").write_text('SANCTUARY_DATA_PATH="D:/q"\n', encoding="utf-8")

    mod = _load_manage_backup()
    assert mod.find_project_root(tmp_path) == tmp_path.resolve()


def test_collect_items_includes_legacy(tmp_path, zone_data_root):
    """collect_items 必須涵蓋 Sanctuary 的 legacy 子目錄（回歸保護）。

    data 根取自 ``zone_data_root``（ADR-0293：腳本碰到區的 I/O 測試絆線看得到）。
    """
    data = zone_data_root
    (data / "legacy" / "Alice").mkdir(parents=True)
    (data / "legacy" / "Alice" / "old.json").write_text("{}", encoding="utf-8")
    (data / "vault").mkdir()
    (data / "vault" / "core_memory.db").write_text("x", encoding="utf-8")
    (tmp_path / ".env").write_text(
        f"SANCTUARY_DATA_PATH={data.as_posix()}\n", encoding="utf-8"
    )

    mod = _load_manage_backup()
    engine = mod.BackupEngine(mod.PathResolver(tmp_path))
    arcs = {str(arc).replace("\\", "/") for _src, arc in engine.collect_items()}

    assert "data/legacy/Alice/old.json" in arcs
    assert "data/vault/core_memory.db" in arcs


def test_the_sliding_window_settings_are_backed_up_and_restored(tmp_path, zone_data_root):
    """滑動視窗與自動想起的設定在 data 底下：備份要收，還原要寫回同一處."""
    data = zone_data_root
    place = config_path().relative_to(resource_manager.get_base_path())
    (data / place).parent.mkdir(parents=True)
    (data / place).write_text('{"recall_enabled": false}', encoding="utf-8")
    # 設定資料夾可以指到同一處：那裡的帳號檔有自己的路（還原時會清過），不能原樣再收一份
    (data / place).with_name("users.json").write_text("{}", encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text(f"SANCTUARY_DATA_PATH={data.as_posix()}\n", encoding="utf-8")

    mod = _load_manage_backup()
    engine = mod.BackupEngine(mod.PathResolver(tmp_path))
    arcs = {Path(arc).as_posix() for _src, arc in engine.collect_items()}
    assert {arc for arc in arcs if arc.startswith("data/")} == {f"data/{place.as_posix()}"}
    assert [mod._restorable(f"config/{n}") for n in (place.name, "users.json")] == [True, False]
    archive = engine.run_backup(tmp_path / "backups", "t")
    (data / place).write_text('{"recall_enabled": true}', encoding="utf-8")
    mod.RestoreEngine(mod.PathResolver(tmp_path)).run_restore(str(archive))
    assert (data / place).read_text(encoding="utf-8") == '{"recall_enabled": false}'


def test_a_restore_leaves_the_heartbeat_settings_folder_alone(tmp_path, zone_data_root):
    """用舊位置那個檔的人，``ToukaHeartbeat/config/``（ADR-0150）可能也有東西：不能刪掉它."""
    (tmp_path / ".env").write_text(
        f"SANCTUARY_DATA_PATH={zone_data_root.as_posix()}\n", encoding="utf-8"
    )
    old = tmp_path / "ToukaHeartbeat" / "config.json"
    now = tmp_path / "ToukaHeartbeat" / "config" / "config.json"
    now.parent.mkdir(parents=True)
    old.write_text("backed up", encoding="utf-8")
    now.write_text("schedules", encoding="utf-8")
    os.utime(now, (0, 0))  # 最近改過的才是心跳現在用的

    mod = _load_manage_backup()
    site = mod.PathResolver(tmp_path)
    archive = mod.BackupEngine(site).run_backup(tmp_path / "backups", "t")
    old.write_text("changed since", encoding="utf-8")
    mod.RestoreEngine(site).run_restore(str(archive))
    assert [one.read_text(encoding="utf-8") for one in (old, now)] == ["backed up", "schedules"]
    assert {one for one in old.parent.rglob("*") if one.is_file()} == {old, now}
    old.unlink()
    now.unlink()
    old.mkdir()  # 以前的單檔掛載會建出來：還原不能停在一半
    mod.RestoreEngine(site).run_restore(str(archive))


def _no_private_folder(*_args, **_kwargs):
    raise AssertionError("on Windows, a file keeps the narrow permissions of a tempfile folder")


def test_a_restore_does_not_unpack_over_what_is_already_there(
    tmp_path, zone_data_root, monkeypatch
):
    """落點底下本來就有叫 data、config 的資料夾（例如資料路徑填錯一層）：不蓋也不刪裡面的."""
    data, settings = zone_data_root, tmp_path / "ToukaProxy" / "config"
    (tmp_path / ".env").write_text(f"SANCTUARY_DATA_PATH={data.as_posix()}\n", encoding="utf-8")
    ours = {
        data / "vault" / "a.txt": "backed up",
        data / "stats" / "b.txt": "backed up",
        settings / "autonomy.json": "backed up",
    }
    for path, text in ours.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    mod = _load_manage_backup()
    site = mod.PathResolver(tmp_path)
    archive = mod.BackupEngine(site).run_backup(tmp_path / "backups", "t")
    with zipfile.ZipFile(archive, "a") as zipf:  # 重新打包過的會多這種；排在檔案後面也不能清掉它
        zipf.writestr("data/stats/", "")

    theirs = [
        data / "data" / "vault" / "a.txt",
        data / "data" / "other.txt",
        settings / "config" / "proxy" / "autonomy.json",
        settings / "config" / "other.json",
        data / "stats" / "since.txt",
    ]
    for path in theirs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("theirs", encoding="utf-8")
    for path in ours:
        path.write_text("changed since", encoding="utf-8")
    for root in (data, settings):  # 上次還原被強制結束留下的：這次清掉
        (root / mod.RESTORE_WORKDIR / "data").mkdir(parents=True)
        (root / mod.RESTORE_WORKDIR / "data" / "left.db").write_text("copy", encoding="utf-8")
    monkeypatch.setattr(mod.tempfile, "mkdtemp", _no_private_folder)
    mod.RestoreEngine(site).run_restore(str(archive))
    assert not [one for root in (data, settings) for one in root.rglob(mod.RESTORE_WORKDIR)]
    assert {path.read_text(encoding="utf-8") for path in ours} == {"backed up"}
    assert {path.read_text(encoding="utf-8") for path in theirs} == {"theirs"}
    everything = {one for root in (data, settings) for one in root.rglob("*") if one.is_file()}
    assert everything - {data / mod.RESTORE_PENDING_FILENAME} == {*ours, *theirs}


def test_collect_items_includes_root_level_dbs(tmp_path, zone_data_root):
    """ADR-0104：data 根層的 ui_sessions.db / feedback.db 必須納入備份。

    這是「備份優先」名副其實的前提——DebugAgent 重置會刪 sessions/feedback，若備份漏了
    它們，刪除即不可還原。回歸保護：未來別再讓根層 DB 漏出備份範圍。data 根取自
    ``zone_data_root``。
    """
    data = zone_data_root
    (data / "ui_sessions.db").write_text("x", encoding="utf-8")
    (data / "feedback.db").write_text("x", encoding="utf-8")
    (data / "notes.txt").write_text("x", encoding="utf-8")  # 非 .db：不應被納入
    (tmp_path / ".env").write_text(
        f"SANCTUARY_DATA_PATH={data.as_posix()}\n", encoding="utf-8"
    )

    mod = _load_manage_backup()
    engine = mod.BackupEngine(mod.PathResolver(tmp_path))
    arcs = {str(arc).replace("\\", "/") for _src, arc in engine.collect_items()}

    assert "data/ui_sessions.db" in arcs
    assert "data/feedback.db" in arcs
    assert "data/notes.txt" not in arcs  # 僅 *.db 根層檔納入，範圍刻意收斂
