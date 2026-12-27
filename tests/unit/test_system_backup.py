"""軌B Batch 6：系統備份服務 SSOT（create_backup）——成功/缺腳本/子程序失敗（零-API，mock subprocess）。"""
from __future__ import annotations

import logging
import subprocess

import pytest

from src.core.exceptions import ToukaException
from src.services import system_backup


class _FakeCompleted:
    stdout = "backup written: backups/touka-backup.zip"
    stderr = ""


def test_create_backup_success(monkeypatch, tmp_path):
    script = tmp_path / "manage_backup.py"
    script.write_text("# stub", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    monkeypatch.setattr(system_backup, "backup_script", lambda: script)
    monkeypatch.setattr(system_backup, "backup_dir", lambda: backups)

    def _run(*_a, **_k):
        (backups / "touka-backup.zip").write_bytes(b"PK\x03\x04")
        return _FakeCompleted()

    monkeypatch.setattr(system_backup.subprocess, "run", _run)

    result = system_backup.create_backup()
    assert result["status"] == "success"
    # 回傳這次新增的快照檔名，不回傳腳本輸出（有絕對路徑）
    assert result["filename"] == "touka-backup.zip"
    assert "output" not in result


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize(
    ("new_files", "done"),
    [(["Touka_Backup_1.zip"], True), ([], False), (["Touka_Backup_1.zip", "x.zip"], False)],
)
def test_a_finished_backup_leaves_one_audit_line(
    monkeypatch, tmp_path, caplog, new_files, done, auto
):
    """更新 Docker 前要能從紀錄看出有沒有剛做好的備份；只寫檔名，說不準是哪一份時不說做好了。"""
    script = tmp_path / "manage_backup.py"
    script.write_text("# stub", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    monkeypatch.setattr(system_backup, "backup_script", lambda: script)
    monkeypatch.setattr(system_backup, "backup_dir", lambda: backups)

    def _run(*_a, **_k):
        for name in new_files:
            (backups / name).write_bytes(b"PK\x03\x04")
        return _FakeCompleted()

    monkeypatch.setattr(system_backup.subprocess, "run", _run)
    with caplog.at_level(logging.WARNING, logger=system_backup.logger.name):
        system_backup.create_backup(auto=auto)

    lines = [r.getMessage() for r in caplog.records if r.name == system_backup.logger.name]
    assert ("AUDIT: backup done: 'Touka_Backup_1.zip'" in lines) is done
    assert len(lines) == 1
    assert str(tmp_path) not in lines[0]


def test_warnings_of_a_finished_backup_reach_the_log(monkeypatch, tmp_path, caplog):
    """備份做好了、但某個資料庫只能照原樣收：要看得到是哪個檔，回應裡不帶腳本輸出（禁令 23）."""
    script = tmp_path / "manage_backup.py"
    script.write_text("# stub", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    monkeypatch.setattr(system_backup, "backup_script", lambda: script)
    monkeypatch.setattr(system_backup, "backup_dir", lambda: backups)
    done = _FakeCompleted()
    done.stderr = (
        "some library notice\nWARNING: data/ui_sessions.db was copied as it is: api_key=sk-"
        + "a" * 40
    )

    def _run(*_a, **_k):
        (backups / "touka-backup.zip").write_bytes(b"PK\x03\x04")
        return done

    monkeypatch.setattr(system_backup.subprocess, "run", _run)
    with caplog.at_level(logging.WARNING, logger=system_backup.logger.name):
        result = system_backup.create_backup()

    lines = [r.getMessage() for r in caplog.records if r.name == system_backup.logger.name]
    assert len(lines) == 2
    assert "WARNING: data/ui_sessions.db was copied as it is" in lines[0]
    assert "a" * 40 not in lines[0]
    assert "backup done" in lines[1]
    assert "ui_sessions" not in str(result)


def test_create_backup_missing_script(monkeypatch, tmp_path):
    monkeypatch.setattr(system_backup, "backup_script", lambda: tmp_path / "absent.py")
    with pytest.raises(ToukaException):
        system_backup.create_backup()


def test_create_backup_subprocess_failure(monkeypatch, tmp_path):
    script = tmp_path / "manage_backup.py"
    script.write_text("# stub", encoding="utf-8")
    monkeypatch.setattr(system_backup, "backup_script", lambda: script)

    def _boom(*_a, **_k):
        raise subprocess.CalledProcessError(1, "cmd", stderr="boom")

    monkeypatch.setattr(system_backup.subprocess, "run", _boom)
    with pytest.raises(ToukaException):
        system_backup.create_backup()
