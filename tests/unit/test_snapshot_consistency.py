"""系統快照（manage_backup）：不覆蓋既有快照、執行中的 SQLite 用 backup API 取一致複本、
Qdrant 的 meta.json 與 collection 資料對得上；路徑由參數給時不猜 .env，資料根不存在就失敗。

全部在 tmp_path 裡建資料（含 Docker 式配置：腳本往上找不到 .env、.env 放在別處），不碰實體 data/。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from memory_server import factual as fm
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from src.services.memory_scrub import leftovers, swap

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
FIXED_NOW = datetime(2026, 10, 15, 13, 15, 42)
STEM = "Touka_Backup_20261015_131542"
COMMITTED_ROWS = 40
PENDING_ROWS = 400
ROW_BYTES = 2048


def _load():
    spec = importlib.util.spec_from_file_location("manage_backup_snapshot_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _FrozenClock:
    @staticmethod
    def now() -> datetime:
        return FIXED_NOW


@pytest.fixture
def mb(monkeypatch: pytest.MonkeyPatch):
    module = _load()
    monkeypatch.setattr(module, "datetime", _FrozenClock)
    return module


@pytest.fixture
def layout(tmp_path: Path) -> dict[str, Path]:
    """Docker 式配置：.env 在 host_root、資料根與設定目錄各在別處、腳本目錄往上沒有 .env。"""
    data = tmp_path / "data"
    (data / "soul" / "Alice").mkdir(parents=True)
    (data / "soul" / "Alice" / "soul.md").write_text("persona", encoding="utf-8")
    (data / "vault").mkdir()
    env = tmp_path / "host_root" / ".env"
    env.parent.mkdir()
    env.write_text("NORMAL_SETTING=kept\n", encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    heartbeat = env.parent / "heartbeat-config" / "config.json"
    heartbeat.parent.mkdir()
    heartbeat.write_text('{"schedules": []}', encoding="utf-8")  # 沒有的話，每次備份都會警告
    return {
        "app": tmp_path / "app",
        "data": data,
        "env": env,
        "config": config,
        "out": env.parent / "backups",
    }


def _engine(mb, layout: dict[str, Path], data_root: Path | None = None):
    resolver = mb.PathResolver(
        layout["app"],
        env_path=layout["env"],
        data_root=data_root or layout["data"],
        config_dir=layout["config"],
    )
    return mb.BackupEngine(resolver)


def _names(archive_path: Path) -> set[str]:
    with zipfile.ZipFile(archive_path) as archive:
        return set(archive.namelist())


def _make_facts_db(path: Path, rows: int) -> None:
    with fm.FactualStore._connection(path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, body BLOB)")
        conn.executemany(
            "INSERT INTO facts (body) VALUES (?)", [(b"x" * ROW_BYTES,) for _ in range(rows)]
        )


def _rows_and_integrity(path: Path) -> tuple[int, str]:
    with fm.FactualStore._connection(path) as conn:
        verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
        count = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    return count, verdict


# ── 檔名：同一秒連做也不互蓋，絕不覆蓋既有快照 ──────────────────────────────────


def test_same_second_backups_get_distinct_names(mb, layout):
    engine = _engine(mb, layout)

    first = engine.run_backup(layout["out"], "Touka_Backup")
    first_bytes = first.read_bytes()
    second = engine.run_backup(layout["out"], "Touka_Backup")

    assert first.name == f"{STEM}.zip"
    assert second.name == f"{STEM}_2.zip"
    assert first.read_bytes() == first_bytes
    assert sorted(p.name for p in layout["out"].iterdir()) == [f"{STEM}.zip", f"{STEM}_2.zip"]


def test_existing_snapshot_is_never_overwritten(mb, layout):
    layout["out"].mkdir()
    taken = layout["out"] / f"{STEM}.zip"
    taken.write_bytes(b"older snapshot")

    created = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert taken.read_bytes() == b"older snapshot"
    assert created.name == f"{STEM}_2.zip"
    assert "data/soul/Alice/soul.md" in _names(created)


def test_missing_data_root_fails_without_leaving_files(mb, layout, tmp_path):
    engine = _engine(mb, layout, data_root=tmp_path / "not-mounted")

    with pytest.raises(RuntimeError):
        engine.run_backup(layout["out"], "Touka_Backup")

    assert not layout["out"].exists() or list(layout["out"].iterdir()) == []


# ── SQLite：寫入中途做快照，拿到的是某個提交點 ─────────────────────────────────────


def test_memory_db_snapshot_is_a_commit_point_while_a_write_is_in_flight(mb, layout):
    db = layout["data"] / "vault" / "core_memory.db"
    _make_facts_db(db, COMMITTED_ROWS)
    spilled = threading.Event()
    release = threading.Event()

    def _writer() -> None:
        conn = fm.sqlite3.connect(db, isolation_level=None, check_same_thread=False)
        try:
            conn.execute("PRAGMA cache_size=2")  # 逼頁面在提交前就寫進檔案（拿到 EXCLUSIVE 鎖）
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "INSERT INTO facts (body) VALUES (?)",
                [(b"y" * ROW_BYTES,) for _ in range(PENDING_ROWS)],
            )
            spilled.set()
            release.wait(10)
            conn.execute("COMMIT")
        finally:
            conn.close()

    writer = threading.Thread(target=_writer)
    writer.start()
    assert spilled.wait(10)
    # 前提：資料庫檔已有未提交頁面，旁邊有熱 journal——直接複製檔案會拿到一半的狀態。
    assert (db.parent / "core_memory.db-journal").exists()

    result: dict[str, Path] = {}
    engine = _engine(mb, layout)
    snapshot = threading.Thread(
        target=lambda: result.update(zip=engine.run_backup(layout["out"], "Touka_Backup"))
    )
    snapshot.start()
    time.sleep(0.5)
    release.set()
    writer.join(10)
    snapshot.join(30)

    names = _names(result["zip"])
    assert "data/vault/core_memory.db" in names
    assert not any(name.endswith(("-journal", "-wal", "-shm")) for name in names)
    extracted = layout["out"] / "check"
    with zipfile.ZipFile(result["zip"]) as archive:
        archive.extract("data/vault/core_memory.db", extracted)
    count, verdict = _rows_and_integrity(extracted / "data" / "vault" / "core_memory.db")
    assert verdict == "ok"
    assert count in {COMMITTED_ROWS, COMMITTED_ROWS + PENDING_ROWS}


def test_copy_sqlite_snapshot_reads_source_only(tmp_path):
    source = tmp_path / "live.db"
    _make_facts_db(source, 3)
    before = source.read_bytes()

    fm.FactualStore.copy_sqlite_snapshot(source, tmp_path / "copy.db")

    assert source.read_bytes() == before
    assert _rows_and_integrity(tmp_path / "copy.db") == (3, "ok")
    with pytest.raises(FileNotFoundError):
        fm.FactualStore.copy_sqlite_snapshot(tmp_path / "absent.db", tmp_path / "other.db")


# ── Qdrant 本機模式：快照解開後打得開，collection 與點數對得上 ───────────────────────


def _seed_qdrant(path: Path) -> QdrantClient:
    client = QdrantClient(path=str(path))
    for name, points in (("memory_Alice", 3), ("memory_Bob", 2)):
        client.create_collection(
            collection_name=name, vectors_config=VectorParams(size=3, distance=Distance.COSINE)
        )
        client.upsert(
            collection_name=name,
            points=[PointStruct(id=i, vector=[1.0, 0.5, i], payload={}) for i in range(points)],
        )
    return client


def test_qdrant_snapshot_restores_and_reopens_with_matching_collections(mb, layout, tmp_path):
    qdrant = layout["data"] / "vault" / "_qdrant_db"
    live = _seed_qdrant(qdrant)  # 和執行中的 Proxy 一樣，client 開著、握著 .lock
    (qdrant / "collection" / "memory_Ghost").mkdir()  # 沒列在 meta.json 的殘留資料夾
    try:
        archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
    finally:
        live.close()

    names = _names(archive_path)
    qdrant_members = {n for n in names if n.startswith("data/vault/_qdrant_db/")}
    assert qdrant_members == {
        "data/vault/_qdrant_db/meta.json",
        "data/vault/_qdrant_db/collection/memory_Alice/storage.sqlite",
        "data/vault/_qdrant_db/collection/memory_Bob/storage.sqlite",
    }

    # 用同一組參數還原到新的資料根（.env 寫回參數給的位置）
    restored = tmp_path / "restored"
    restored.mkdir()
    env_after = tmp_path / "restored_env" / ".env"
    env_after.parent.mkdir()
    restore_resolver = mb.PathResolver(
        layout["app"], env_path=env_after, data_root=restored, config_dir=layout["config"]
    )
    mb.RestoreEngine(restore_resolver).run_restore(str(archive_path))

    assert env_after.read_text(encoding="utf-8") == "NORMAL_SETTING=kept\n"
    assert (restored / "soul" / "Alice" / "soul.md").read_text(encoding="utf-8") == "persona"
    reopened = QdrantClient(path=str(restored / "vault" / "_qdrant_db"))
    try:
        assert {c.name for c in reopened.get_collections().collections} == {
            "memory_Alice",
            "memory_Bob",
        }
        assert reopened.count("memory_Alice").count == 3
        assert reopened.count("memory_Bob").count == 2
    finally:
        reopened.close()


@pytest.mark.parametrize("storage_missing", [False, True], ids=["empty", "listed-no-storage"])
def test_qdrant_collection_without_points_survives_snapshot_and_restore(
    mb, layout, tmp_path, storage_missing
):
    """collection 沒有任何點（或 meta 列了、storage 不在）：快照照樣成功，還原後打得開。"""
    qdrant = layout["data"] / "vault" / "_qdrant_db"
    client = QdrantClient(path=str(qdrant))
    vectors = VectorParams(size=3, distance=Distance.COSINE)
    client.create_collection(collection_name="memory_Empty", vectors_config=vectors)
    client.close()
    storage = qdrant / "collection" / "memory_Empty" / "storage.sqlite"
    assert storage.is_file()  # QdrantLocal 建 collection 時就建出空的 storage.sqlite
    if storage_missing:
        storage.unlink()

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    member = "data/vault/_qdrant_db/collection/memory_Empty/storage.sqlite"
    assert (member in _names(archive_path)) is not storage_missing
    restored = tmp_path / "restored"
    restored.mkdir()
    resolver = mb.PathResolver(
        layout["app"], env_path=tmp_path / "env", data_root=restored, config_dir=layout["config"]
    )
    mb.RestoreEngine(resolver).run_restore(str(archive_path))
    reopened = QdrantClient(path=str(restored / "vault" / "_qdrant_db"))
    try:
        assert [c.name for c in reopened.get_collections().collections] == ["memory_Empty"]
        assert reopened.count("memory_Empty").count == 0
    finally:
        reopened.close()


def _plain_qdrant_dir(layout: dict[str, Path]) -> Path:
    qdrant = layout["data"] / "vault" / "_qdrant_db"
    _seed_qdrant(qdrant).close()
    return qdrant


def test_qdrant_meta_changing_mid_copy_is_retried(mb, layout, monkeypatch):
    qdrant = _plain_qdrant_dir(layout)
    meta = qdrant / "meta.json"
    real_copy = fm.FactualStore.copy_sqlite_snapshot
    calls = {"n": 0}

    def _copy_then_touch_meta(source: Path, target: Path, **how) -> None:
        calls["n"] += 1
        if calls["n"] == 1:  # 第一次複製途中，有人新增／刪除了 collection
            meta.write_text(meta.read_text(encoding="utf-8") + " ", encoding="utf-8")
        real_copy(source, target, **how)

    monkeypatch.setattr(fm.FactualStore, "copy_sqlite_snapshot", _copy_then_touch_meta)

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("data/vault/_qdrant_db/meta.json") == meta.read_bytes()
    assert calls["n"] > 2


def test_qdrant_meta_that_never_settles_fails_the_snapshot(mb, layout, monkeypatch):
    qdrant = _plain_qdrant_dir(layout)
    meta = qdrant / "meta.json"
    real_copy = fm.FactualStore.copy_sqlite_snapshot

    def _always_touch(source: Path, target: Path, **how) -> None:
        meta.write_text(meta.read_text(encoding="utf-8") + " ", encoding="utf-8")
        real_copy(source, target, **how)

    monkeypatch.setattr(fm.FactualStore, "copy_sqlite_snapshot", _always_touch)

    with pytest.raises(RuntimeError):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
    assert not any(p.suffix == ".zip" for p in layout["out"].iterdir())


# ── 由 Proxy 呼叫：四個路徑參數一起給，不猜 .env ──────────────────────────────────


def test_main_with_explicit_paths_never_guesses_env(mb, layout, monkeypatch):
    guessed: list[object] = []

    monkeypatch.setattr(mb, "find_project_root", guessed.append)
    monkeypatch.setattr(mb.PathResolver, "get_heartbeat_config_path", lambda _self: layout["app"])
    argv = [
        "manage_backup.py", "backup", "--no-docker",
        "--data-root", str(layout["data"]),
        "--env-file", str(layout["env"]),
        "--config-dir", str(layout["config"]),
        "--output-dir", str(layout["out"]),
    ]  # fmt: skip
    monkeypatch.setattr(sys, "argv", argv)

    mb.main()

    created = layout["out"] / f"{STEM}.zip"
    assert guessed == []  # 沒有往上找 .env
    assert {"data/soul/Alice/soul.md", ".env"} <= _names(created)


def test_main_rejects_partial_path_arguments(mb, layout, monkeypatch):
    argv = ["manage_backup.py", "backup", "--no-docker", "--data-root", str(layout["data"])]
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit):
        mb.main()


# ── 發布：改名失敗不留下空檔、暫時占用會重試、發布後資料夾落盤（ADR-0262 補記，丙-1） ──


class _Locked(PermissionError):
    """改名失敗時丟的那個錯誤；用子類別才分得出往外丟的是不是它。"""


def _flaky_publish(
    mb,
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
    *,
    write: bytes = b"",
    drop_target: bool = False,
    error: type[BaseException] = _Locked,
):
    """暫存檔改名成正式檔名時，前 ``failures`` 次丟 ``error``（防毒、索引占用）。

    ``sleep`` 換成只記下秒數的替身，只換腳本自己的 ``time``，不動整個行程。
    """
    calls = {"n": 0}
    sleeps: list[float] = []
    real_replace = Path.replace

    def replace(self: Path, target):
        if self.name.endswith(mb.PARTIAL_SUFFIX) and calls["n"] < failures:
            calls["n"] += 1
            if write:
                Path(target).write_bytes(write)
            if drop_target:
                Path(target).unlink(missing_ok=True)
            raise error
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(mb, "time", SimpleNamespace(sleep=sleeps.append))
    monkeypatch.setattr(mb, "LOOK_AGAIN_SECONDS", ())  # 只數改名的重試，不數收集時的再看一次
    return calls, sleeps


def test_publish_failure_leaves_no_empty_backup(mb, layout, monkeypatch):
    _flaky_publish(mb, monkeypatch, failures=99)

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert list(layout["out"].iterdir()) == []  # 沒有 0 位元組的 .zip，也沒有 .partial


def test_publish_retries_a_briefly_locked_rename(mb, layout, monkeypatch):
    calls, sleeps = _flaky_publish(mb, monkeypatch, failures=mb.PUBLISH_RENAME_ATTEMPTS - 1)

    created = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert calls["n"] == mb.PUBLISH_RENAME_ATTEMPTS - 1
    assert sleeps == [mb.PUBLISH_RETRY_DELAY_S] * (mb.PUBLISH_RENAME_ATTEMPTS - 1)
    assert created.name == f"{STEM}.zip"
    assert "data/soul/Alice/soul.md" in _names(created)


def test_publish_gives_up_after_the_last_attempt(mb, layout, monkeypatch):
    calls, sleeps = _flaky_publish(mb, monkeypatch, failures=mb.PUBLISH_RENAME_ATTEMPTS)

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert calls["n"] == mb.PUBLISH_RENAME_ATTEMPTS
    assert len(sleeps) == mb.PUBLISH_RENAME_ATTEMPTS - 1  # no wait after the last failure
    assert list(layout["out"].iterdir()) == []


def test_publish_does_not_retry_other_errors(mb, layout, monkeypatch):
    calls, sleeps = _flaky_publish(mb, monkeypatch, failures=99, error=IsADirectoryError)

    with pytest.raises(IsADirectoryError):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert (calls["n"], sleeps) == (1, [])
    assert list(layout["out"].iterdir()) == []


def test_publish_interrupted_while_waiting_cleans_up(mb, layout, monkeypatch):
    _flaky_publish(mb, monkeypatch, failures=99)

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(mb, "time", SimpleNamespace(sleep=interrupt))

    with pytest.raises(KeyboardInterrupt):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert list(layout["out"].iterdir()) == []


def test_publish_keeps_a_placeholder_that_is_no_longer_empty(mb, layout, monkeypatch):
    _flaky_publish(mb, monkeypatch, failures=99, write=b"written by someone else")

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert (layout["out"] / f"{STEM}.zip").read_bytes() == b"written by someone else"


def _locked_unlink(monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    """名稱以 ``suffix`` 結尾的檔刪不掉（Windows 上被別的程序開著）。"""
    real_unlink = Path.unlink

    def unlink(self: Path, *args, **kwargs):
        if self.name.endswith(suffix):
            raise PermissionError
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)


def test_publish_reports_the_rename_error_when_the_placeholder_is_locked(
    mb, layout, monkeypatch, capsys
):
    _flaky_publish(mb, monkeypatch, failures=99)
    _locked_unlink(monkeypatch, ".zip")

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert "could not remove the empty placeholder" in capsys.readouterr().err


def test_publish_reports_the_rename_error_when_the_partial_is_locked(
    mb, layout, monkeypatch, capsys
):
    _flaky_publish(mb, monkeypatch, failures=99)
    _locked_unlink(monkeypatch, mb.PARTIAL_SUFFIX)

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert "could not remove the partial backup" in capsys.readouterr().err
    assert not (layout["out"] / f"{STEM}.zip").exists()


def test_publish_placeholder_already_gone_is_not_a_warning(mb, layout, monkeypatch, capsys):
    _flaky_publish(mb, monkeypatch, failures=99, drop_target=True)

    with pytest.raises(_Locked):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert "WARNING" not in capsys.readouterr().err


def test_publish_retry_matches_the_scrub_swap(mb):
    assert (mb.PUBLISH_RENAME_ATTEMPTS, mb.PUBLISH_RETRY_DELAY_S) == (
        swap.RENAME_ATTEMPTS,
        swap.RENAME_RETRY_DELAY_S,
    )


def test_directory_sync_only_on_posix(mb):
    assert mb._SUPPORTS_DIR_FSYNC is (os.name != "nt")


_DIR_FD = -7  # 假的資料夾 fd：Windows 不能開資料夾，用替身記下呼叫


def _fake_dir_sync(mb, monkeypatch: pytest.MonkeyPatch, backup_dir: Path, *, fail: bool = False):
    events: list[str] = []
    real_open, real_fsync, real_close = os.open, os.fsync, os.close

    def fake_open(path, flags, *args, **kwargs):
        if Path(path) == backup_dir and flags == os.O_RDONLY:
            events.append("open")
            return _DIR_FD
        return real_open(path, flags, *args, **kwargs)

    def fake_fsync(fd):
        if fd != _DIR_FD:
            return real_fsync(fd)
        published = (backup_dir / f"{STEM}.zip").stat().st_size > 0
        events.append("fsync-after-publish" if published else "fsync-before-publish")
        if fail:
            raise OSError  # fsync not supported here
        return None

    def fake_close(fd):
        if fd == _DIR_FD:
            events.append("close")
            return None
        return real_close(fd)

    monkeypatch.setattr(mb, "_SUPPORTS_DIR_FSYNC", True)
    monkeypatch.setattr(mb.os, "open", fake_open)
    monkeypatch.setattr(mb.os, "fsync", fake_fsync)
    monkeypatch.setattr(mb.os, "close", fake_close)
    return events


def test_publish_syncs_the_directory_after_the_rename(mb, tmp_path, monkeypatch):
    tmp = tmp_path / f".{STEM}.abcdefgh{mb.PARTIAL_SUFFIX}"
    tmp.write_bytes(b"zip bytes")
    events = _fake_dir_sync(mb, monkeypatch, tmp_path)

    final = mb._publish_new(tmp, tmp_path, STEM)

    assert final.read_bytes() == b"zip bytes"
    assert events == ["open", "fsync-after-publish", "close"]


def test_publish_directory_sync_failure_only_warns(mb, tmp_path, monkeypatch, capsys):
    tmp = tmp_path / f".{STEM}.abcdefgh{mb.PARTIAL_SUFFIX}"
    tmp.write_bytes(b"zip bytes")
    events = _fake_dir_sync(mb, monkeypatch, tmp_path, fail=True)

    final = mb._publish_new(tmp, tmp_path, STEM)

    assert final.read_bytes() == b"zip bytes"
    assert events == ["open", "fsync-after-publish", "close"]
    assert "WARNING" in capsys.readouterr().err


# ── 對話資料庫（data 根的 *.db、舊對話庫、搬走的舊對話庫）：一致複本（ADR-0262 2026-12-26 補記） ──

UI_DB = "ui_sessions.db"
LEGACY_DB = "legacy/Alice/legacy_history.db"
RETIRED_DB = "retired/legacy/Alice-1/legacy_history.db"
LIVE_DBS = [UI_DB, "feedback.db", LEGACY_DB, RETIRED_DB]


def _live_dbs(layout: dict[str, Path], rows: int = COMMITTED_ROWS) -> dict[str, Path]:
    paths = {name: layout["data"] / name for name in LIVE_DBS}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        _make_facts_db(path, rows)
    return paths


def _connect(path: Path, **kwargs) -> fm.sqlite3.Connection:
    return fm.sqlite3.connect(path, isolation_level=None, check_same_thread=False, **kwargs)


def _spill_uncommitted(conn: fm.sqlite3.Connection) -> None:
    """寫入交易進行中，而且頁面已經寫進檔案（旁邊有 journal、拿著 EXCLUSIVE 鎖）."""
    conn.execute("PRAGMA cache_size=2")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE facts SET body = ?", (b"y" * ROW_BYTES,))
    conn.executemany(
        "INSERT INTO facts (body) VALUES (?)", [(b"y" * ROW_BYTES,) for _ in range(PENDING_ROWS)]
    )


def _member_state(archive_path: Path, name: str, into: Path) -> tuple[int, str]:
    with zipfile.ZipFile(archive_path) as archive:
        archive.extract(f"data/{name}", into)
    return _rows_and_integrity(into / "data" / name)


def _restore(mb, layout: dict[str, Path], archive_path: Path, target: Path) -> Path:
    target.mkdir()
    env = target.parent / f"{target.name}_env"
    resolver = mb.PathResolver(
        layout["app"], env_path=env, data_root=target, config_dir=layout["config"]
    )
    mb.RestoreEngine(resolver).run_restore(str(archive_path))
    return target


def _files(folder: Path) -> dict[str, tuple[int, bytes]]:
    return {
        path.relative_to(folder).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in folder.rglob("*")
        if path.is_file()
    }


def _never_wait_long(monkeypatch: pytest.MonkeyPatch) -> None:
    """等鎖的 5 秒縮短，測試不用真的等."""
    real = fm.FactualStore._connection
    monkeypatch.setattr(
        fm.FactualStore, "_connection", lambda *a, **k: real(*a, **{**k, "timeout": 0.05})
    )


@pytest.mark.parametrize("name", LIVE_DBS)
def test_live_db_snapshot_is_a_commit_point_while_a_write_is_in_flight(
    mb, layout, tmp_path, capsys, name
):
    db = _live_dbs(layout)[name]
    writer = _connect(db)
    _spill_uncommitted(writer)
    assert db.with_name(f"{db.name}-journal").exists()
    commit = threading.Timer(0.5, writer.execute, ["COMMIT"])
    commit.start()
    try:
        archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
    finally:
        commit.join()
        writer.close()

    count, verdict = _member_state(archive_path, name, tmp_path / "check")
    with fm.FactualStore._connection(tmp_path / "check" / "data" / name) as conn:
        written = {row[0] for row in conn.execute("SELECT DISTINCT substr(body, 1, 1) FROM facts")}
    assert verdict == "ok"
    assert (written, count) in [
        ({b"x"}, COMMITTED_ROWS), ({b"y"}, COMMITTED_ROWS + PENDING_ROWS)
    ]  # fmt: skip
    # 舊的 journal 跟著回來，會把一致的複本改壞
    assert not any(n.endswith(("-journal", "-wal", "-shm")) for n in _names(archive_path))
    assert "WARNING" not in capsys.readouterr().err


def test_just_committed_rows_still_in_the_wal_are_in_the_snapshot(mb, layout, tmp_path):
    """現在的庫都不用 WAL；有人換成 WAL 時，還沒合併的內容也要在."""
    dbs = _live_dbs(layout)
    writer = _connect(dbs[UI_DB])
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("INSERT INTO facts (body) VALUES ('just saved')")
        beside = sorted(p.name for p in layout["data"].iterdir())
        archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
        assert sorted(p.name for p in layout["data"].iterdir()) == beside
    finally:
        writer.close()

    assert _member_state(archive_path, UI_DB, tmp_path / "check") == (COMMITTED_ROWS + 1, "ok")


def test_a_prune_between_the_two_copies_loses_nothing(mb, layout, tmp_path, monkeypatch):
    """剪裁先寫舊對話庫、再從對話庫拿掉；剛好落在兩次複製中間，還原後每一則至少在一邊."""
    dbs = _live_dbs(layout, rows=0)
    ui, legacy = _connect(dbs[UI_DB]), _connect(dbs[LEGACY_DB])
    ui.executemany("INSERT INTO facts (id, body) VALUES (?, 'said')", [(i,) for i in range(10)])
    copied: list[str] = []
    real_write = zipfile.ZipFile.write

    def write(self, filename, arcname=None, *args, **kwargs):
        real_write(self, filename, arcname, *args, **kwargs)
        name = Path(arcname).as_posix().removeprefix("data/")
        if name not in {UI_DB, LEGACY_DB}:
            return
        copied.append(name)
        if len(copied) == 1:
            legacy.executemany(
                "INSERT INTO facts (id, body) VALUES (?, 'said')", [(i,) for i in range(6)]
            )
            ui.execute("DELETE FROM facts WHERE id < 6")

    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    try:
        archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
    finally:
        ui.close()
        legacy.close()

    restored = _restore(mb, layout, archive_path, tmp_path / "restored")
    kept: set[int] = set()
    for name in (UI_DB, LEGACY_DB):
        with fm.FactualStore._connection(restored / name) as conn:
            kept |= {row[0] for row in conn.execute("SELECT id FROM facts")}
    assert kept == set(range(10))
    assert copied == [UI_DB, LEGACY_DB]


def _broken_header(path: Path) -> None:
    path.write_bytes(b"this is not a database " * 400)


def _broken_page(path: Path) -> None:
    """打得開、抄得完、讀得到內容，只有 integrity_check 的結果看得出來（第 3 頁的零碎空間不對）."""
    raw = bytearray(path.read_bytes())
    raw[2 * 4096 + 7] ^= 0x21
    path.write_bytes(raw)


def _backup_must_work(engine, out: Path) -> Path:
    try:
        return engine.run_backup(out, "Touka_Backup")
    except Exception as exc:
        pytest.fail(f"the backup failed: {exc!r}")


@pytest.mark.parametrize("damage", [_broken_header, _broken_page])
@pytest.mark.parametrize("name", [UI_DB, LEGACY_DB])
def test_a_damaged_live_db_is_copied_as_it_is_with_a_warning(mb, layout, capsys, name, damage):
    dbs = _live_dbs(layout)
    damage(dbs[name])

    archive_path = _backup_must_work(_engine(mb, layout), layout["out"])

    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read(f"data/{name}") == dbs[name].read_bytes()
    assert {f"data/{other}" for other in LIVE_DBS} | {".env"} <= _names(archive_path)
    warnings = [x for x in capsys.readouterr().err.splitlines() if x.startswith("WARNING:")]
    assert len(warnings) == 1
    assert f"data/{name}" in warnings[0]
    assert [p.name for p in layout["out"].iterdir()] == [f"{STEM}.zip"]


def test_a_damaged_memory_db_still_fails_the_backup(mb, layout):
    _live_dbs(layout)
    memory = layout["data"] / "vault" / "core_memory.db"
    _make_facts_db(memory, COMMITTED_ROWS)
    _broken_page(memory)

    with pytest.raises(fm.sqlite3.DatabaseError):
        _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")
    assert list(layout["out"].iterdir()) == []


def test_a_db_that_stays_locked_does_not_hold_up_the_backup(mb, layout, monkeypatch, capsys):
    dbs = _live_dbs(layout)
    _never_wait_long(monkeypatch)
    holder = _connect(dbs[UI_DB])
    holder.execute("BEGIN EXCLUSIVE")
    done: dict[str, Path] = {}
    engine = _engine(mb, layout)
    backup = threading.Thread(
        target=lambda: done.update(zip=engine.run_backup(layout["out"], "Touka_Backup")),
        daemon=True,
    )
    try:
        backup.start()
        backup.join(15)
        assert "zip" in done
    finally:
        holder.close()
        backup.join(30)

    assert f"data/{UI_DB}" in capsys.readouterr().err
    with zipfile.ZipFile(done["zip"]) as archive:
        assert archive.read(f"data/{UI_DB}") == dbs[UI_DB].read_bytes()


def _save_during_the_copy(
    monkeypatch: pytest.MonkeyPatch, db: Path, times: int, step_pages: int = 4
) -> list[int]:
    """分段抄的時候，前 ``times`` 段之後各存一次檔（完全不等鎖）；回傳每一段之後剩幾頁."""
    monkeypatch.setattr(fm, "LIVE_COPY_STEP_PAGES", step_pages)
    real = fm._give_up_on_setbacks
    left: list[int] = []

    def hooked():
        watch = real()

        def step(status: int, remaining: int, total: int) -> None:
            left.append(remaining)
            if len(left) <= times:
                conn = _connect(db, timeout=0)
                conn.execute("INSERT INTO facts (body) VALUES ('saved meanwhile')")
                conn.close()
            watch(status, remaining, total)

        return step

    monkeypatch.setattr(fm, "_give_up_on_setbacks", hooked)
    return left


def test_saving_is_possible_during_the_copy_and_the_copy_starts_over(
    mb, layout, tmp_path, monkeypatch, capsys
):
    db = layout["data"] / UI_DB
    _make_facts_db(db, COMMITTED_ROWS)
    left = _save_during_the_copy(monkeypatch, db, times=1)

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert len(left) > 1  # 分段抄，段與段之間存得進去
    assert left[1] >= left[0]  # 從頭來過
    assert _member_state(archive_path, UI_DB, tmp_path / "check") == (COMMITTED_ROWS + 1, "ok")
    assert "WARNING" not in capsys.readouterr().err


def test_a_db_that_never_settles_is_copied_as_it_is_with_a_warning(
    mb, layout, monkeypatch, capsys
):
    db = layout["data"] / UI_DB
    _make_facts_db(db, COMMITTED_ROWS)
    left = _save_during_the_copy(monkeypatch, db, times=1000)

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert len(left) == fm.LIVE_COPY_MAX_SETBACKS + 2
    assert f"data/{UI_DB}" in capsys.readouterr().err
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read(f"data/{UI_DB}") == db.read_bytes()


def test_a_long_copy_without_setbacks_is_never_given_up(mb, layout, tmp_path, monkeypatch, capsys):
    db = layout["data"] / UI_DB
    _make_facts_db(db, COMMITTED_ROWS)
    left = _save_during_the_copy(monkeypatch, db, times=0)

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert len(left) > fm.LIVE_COPY_MAX_SETBACKS + 2
    assert left == sorted(left, reverse=True)
    assert _member_state(archive_path, UI_DB, tmp_path / "check") == (COMMITTED_ROWS, "ok")
    assert "WARNING" not in capsys.readouterr().err


def test_one_step_holds_the_lock_for_at_most_four_megabytes(mb, layout, monkeypatch):
    """一段抄完才放開鎖。Docker 掛載的 Windows 資料夾上 4 MB 要大半秒，「等你回來」清單只等 1 秒."""
    db = layout["data"] / UI_DB
    _make_facts_db(db, 3 * 1024)  # 一列佔一頁（4 KB）：約 12 MB
    left = _save_during_the_copy(monkeypatch, db, times=0, step_pages=fm.LIVE_COPY_STEP_PAGES)
    pages = db.stat().st_size // 4096

    _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert max(before - after for before, after in zip([pages, *left], left, strict=False)) <= 1024


def _crash_mid_write(db: Path, beside: str, prepare: str) -> None:
    """留下當掉那一刻的樣子：資料庫檔與旁邊的 journal／WAL，沒有人開著."""
    conn = _connect(db)
    conn.execute(prepare)
    if beside == "-wal":
        conn.execute("INSERT INTO facts (body) VALUES ('only in the wal')")
    else:
        _spill_uncommitted(conn)
    crashed = {p: p.read_bytes() for p in (db, db.with_name(db.name + beside))}
    conn.close()
    for path, raw in crashed.items():
        path.write_bytes(raw)
    db.with_name(f"{db.name}-shm").unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("beside", "prepare", "rows"),
    [
        ("-journal", "PRAGMA journal_mode = DELETE", COMMITTED_ROWS),
        ("-wal", "PRAGMA journal_mode = WAL", COMMITTED_ROWS + 1),
    ],
)
def test_a_crashed_old_conversation_db_keeps_what_repairs_it(
    mb, layout, tmp_path, capsys, beside, prepare, rows
):
    """當掉留下的 journal 只有寫得進去的連線能收：整組照原樣收，還原後打開就修好."""
    dbs = _live_dbs(layout)
    _crash_mid_write(dbs[LEGACY_DB], beside, prepare)
    before = _files(layout["data"])

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert _files(layout["data"]) == before
    assert f"data/{LEGACY_DB}{beside}" in _names(archive_path)
    assert f"data/{LEGACY_DB}" in capsys.readouterr().err
    restored = _restore(mb, layout, archive_path, tmp_path / "restored")
    assert _rows_and_integrity(restored / LEGACY_DB) == (rows, "ok")


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_the_backup_leaves_the_source_databases_alone(mb, layout, journal_mode):
    for path in _live_dbs(layout).values():
        conn = _connect(path)
        conn.execute(f"PRAGMA journal_mode = {journal_mode}")
        conn.close()
    before = _files(layout["data"])
    assert not any(name.endswith(("-journal", "-wal", "-shm")) for name in before)

    _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert _files(layout["data"]) == before


def test_the_member_list_is_the_same_as_before_and_everything_restores(mb, layout, tmp_path):
    dbs = _live_dbs(layout)
    _make_facts_db(layout["data"] / "vault" / "core_memory.db", 3)
    (layout["data"] / "legacy" / "Alice" / "old.json").write_text("{}", encoding="utf-8")
    (layout["config"] / "identity_map.json").write_text("{}", encoding="utf-8")

    archive_path = _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    with zipfile.ZipFile(archive_path) as archive:
        assert sorted(archive.namelist()) == sorted(
            [
                ".env",
                "config/heartbeat/schedules.json",
                "config/proxy/identity_map.json",
                "data/legacy/Alice/old.json",
                "data/soul/Alice/soul.md",
                "data/vault/core_memory.db",
                *(f"data/{name}" for name in LIVE_DBS),
            ]
        )
    restored = _restore(mb, layout, archive_path, tmp_path / "restored")
    for name in dbs:
        assert _rows_and_integrity(restored / name) == (COMMITTED_ROWS, "ok")


@pytest.mark.parametrize(("damaged", "most"), [(False, 1), (True, 0)])
def test_copies_are_dropped_one_by_one(mb, layout, monkeypatch, damaged, most):
    """暫存空間最多是最大的那一個資料庫，不是全部加起來；抄完才發現壞掉的，先刪再照原樣收."""
    for path in _live_dbs(layout).values():
        if damaged:
            _broken_page(path)
    held: dict[str, int] = {}
    names: set[str] = set()
    real_write = zipfile.ZipFile.write

    def write(self, filename, arcname, *args, **kwargs):
        copies = [p.name for p in layout["out"].rglob("*") if ".sqlite" in p.name]
        held[Path(arcname).as_posix()] = len(copies)
        names.update(copies)
        real_write(self, filename, arcname, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "write", write)

    _engine(mb, layout).run_backup(layout["out"], "Touka_Backup")

    assert held.pop("data/soul/Alice/soul.md") == 0  # 不等下一個庫、也不等整份做完
    assert sorted(held) == sorted(f"data/{name}" for name in LIVE_DBS)
    assert set(held.values()) == {most}
    assert bool(names) is not damaged
    # 當機留下的，清除連備份時照名稱認：名稱不符，整個暫存資料夾就不會被清掉
    assert all(leftovers._WORK_FILE_RE.match(name) for name in names)
    assert [p.name for p in layout["out"].iterdir()] == [f"{STEM}.zip"]


def test_a_journal_listed_before_its_db_is_still_left_out(mb, layout, monkeypatch):
    """有些檔案系統列出的順序不固定；交易這時剛好結束，列到的 journal 已經不在也沒關係."""
    dbs = _live_dbs(layout)
    dbs[LEGACY_DB].with_name("legacy_history.db-journal").write_bytes(b"")
    engine = _engine(mb, layout)
    items = engine.collect_items()
    monkeypatch.setattr(engine, "collect_items", lambda: items[::-1])

    archive_path = engine.run_backup(layout["out"], "Touka_Backup")

    assert not any(name.endswith("-journal") for name in _names(archive_path))


@pytest.mark.parametrize("listed", [1, -1], ids=["db-first", "journal-first"])
def test_a_journal_is_copied_right_after_its_db(mb, layout, tmp_path, monkeypatch, listed):
    """照原樣收的庫和 journal 要是同一筆交易的；中間又換一筆，還原後打開會把庫改壞."""
    db = _live_dbs(layout)[LEGACY_DB]
    (db.parent / "old.json").write_text("{}", encoding="utf-8")

    def too_busy(*_args, **_kwargs) -> None:
        raise fm.sqlite3.OperationalError

    monkeypatch.setattr(fm.FactualStore, "copy_sqlite_snapshot", too_busy)
    writer = _connect(db)
    _spill_uncommitted(writer)
    engine = _engine(mb, layout)
    items = engine.collect_items()
    engine.collect_items = lambda: items[::listed]
    copied: list[str] = []
    real_write = zipfile.ZipFile.write

    def write(self, filename, arcname=None, *args, **kwargs):
        real_write(self, filename, arcname, *args, **kwargs)
        copied.append(Path(arcname).as_posix())
        if copied[-2:-1] == [f"data/{LEGACY_DB}"]:
            writer.execute("COMMIT")
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE facts SET body = ? WHERE id % 7 = 0", (b"z" * ROW_BYTES,))
            writer.execute("DELETE FROM facts WHERE id > 300")

    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    try:
        archive_path = engine.run_backup(layout["out"], "Touka_Backup")
    finally:
        writer.close()

    restored = _restore(mb, layout, archive_path, tmp_path / "restored")
    assert _rows_and_integrity(restored / LEGACY_DB) == (COMMITTED_ROWS, "ok")


def test_any_other_file_that_is_gone_by_then_still_fails_the_backup(mb, layout):
    """不見了就略過只准用在 journal 類檔；一般檔默默少一個，會讓人誤以為有完整的備份."""
    extra = _live_dbs(layout)[LEGACY_DB].with_name("old.json")
    extra.write_text("{}", encoding="utf-8")
    engine = _engine(mb, layout)
    items = engine.collect_items()
    extra.unlink()
    engine.collect_items = lambda: items

    with pytest.raises(FileNotFoundError):
        engine.run_backup(layout["out"], "Touka_Backup")
    assert list(layout["out"].iterdir()) == []


def test_a_journal_that_is_gone_by_then_does_not_fail_the_backup(mb, layout, capsys):
    dbs = _live_dbs(layout)
    _broken_header(dbs[LEGACY_DB])
    journal = dbs[LEGACY_DB].with_name("legacy_history.db-journal")
    journal.write_bytes(b"x")
    engine = _engine(mb, layout)
    items = engine.collect_items()
    journal.unlink()
    engine.collect_items = lambda: items

    archive_path = _backup_must_work(engine, layout["out"])

    assert f"data/{LEGACY_DB}" in _names(archive_path)
    assert "WARNING" in capsys.readouterr().err
