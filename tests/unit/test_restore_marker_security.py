"""命令列還原的標記（第二批 PR-B0）：寫任何東西之前放進最終資料根，換上每個資料庫的前後與結束時重寫.

標記在的時候 Proxy 不認任何送出紀錄，下次啟動先讓還原進來的狀態失效；放不進去就整個不還原。
"""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.utils import async_db, sent_messages_db
from src.utils.owner_message import ProjectScopeNow

from tests.support.review_grants import add_grant, grants
from tests.support.session_scope import EMPTY, raw_row, seed
from tests.support.session_scope import scope_db as scope_db

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("manage_backup_marker", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for key in module.OAUTH_SECRET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return module


class Site:
    """一份假的安裝：專案根、現在的 ``.env``、現在的資料根，和備份記的另一個資料根."""

    def __init__(self, mod: ModuleType, root: Path) -> None:
        self.mod = mod
        self.project = root / "project"
        self.config = self.project / "ToukaProxy" / "config"
        self.config.mkdir(parents=True)
        self.env = self.project / ".env"
        self.now = root / "data-now"
        self.now.mkdir()
        self.backup_root = root / "data-in-backup"
        self.env.write_text(f"SANCTUARY_DATA_PATH={self.now.as_posix()}\n", encoding="utf-8")
        self.zip = root / "snapshot.zip"

    def write_zip(self, members: dict[str, bytes], env: str | None = None) -> None:
        text = env or f'X=1\r\nSANCTUARY_DATA_PATH="{self.backup_root.as_posix()}"\r\n'
        with zipfile.ZipFile(self.zip, "w") as archive:
            archive.writestr(".env", text)
            for name, content in members.items():
                archive.writestr(name, content)

    def restore(self, new_data_path: Path | None = None, *, data_root: Path | None = None) -> None:
        resolver = self.mod.PathResolver(
            self.project, env_path=self.env, config_dir=self.config, data_root=data_root
        )
        self.mod.RestoreEngine(resolver).run_restore(
            str(self.zip), str(new_data_path) if new_data_path else None
        )

    def marker(self, root: Path) -> Path:
        return root / self.mod.RESTORE_PENDING_FILENAME


@pytest.fixture
def site(mod: ModuleType, tmp_path: Path) -> Site:
    return Site(mod, tmp_path.resolve())


def test_the_file_name_matches_the_proxy(mod: ModuleType) -> None:
    assert async_db.get_restore_pending_path().name == mod.RESTORE_PENDING_FILENAME


def test_the_marker_goes_to_the_folder_in_the_restored_env(site: Site) -> None:
    """``.env`` 會被換掉：標記放在還原之後的資料根（還不存在就建立），不是現在這個."""
    site.write_zip({"data/soul/a.json": b"{}"})
    site.restore()
    assert site.marker(site.backup_root).read_bytes() == b"pending\n"
    assert (site.backup_root / "soul" / "a.json").exists()
    assert not site.marker(site.now).exists()


def test_the_marker_goes_to_the_new_data_path(site: Site, tmp_path: Path) -> None:
    site.write_zip({})
    site.restore(tmp_path / "moved")
    assert site.marker(tmp_path / "moved").exists()
    assert not site.marker(site.backup_root).exists()


def test_the_proxy_keeps_its_own_folder(site: Site) -> None:
    site.write_zip({})
    site.restore(data_root=site.now)
    assert site.marker(site.now).exists()
    assert not site.backup_root.exists()


def test_the_proxy_still_fails_when_its_folder_is_missing(site: Site, tmp_path: Path) -> None:
    """沒掛上的資料根：照舊失敗，不建立、不寫任何東西."""
    before = site.env.read_bytes()
    site.write_zip({})
    with pytest.raises(RuntimeError, match="data root not found"):
        site.restore(data_root=tmp_path / "not-mounted")
    assert not (tmp_path / "not-mounted").exists()
    assert site.env.read_bytes() == before


@pytest.mark.parametrize("blocked", ["folder_is_a_file", "marker_is_a_folder", "disk_error"])
def test_nothing_is_written_when_the_marker_cannot_be_placed(
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    blocked: str,
) -> None:
    before = site.env.read_bytes()
    site.write_zip({"data/soul/a.json": b"{}", "config/proxy/connections.json": b"{}"})
    if blocked == "folder_is_a_file":
        site.backup_root.write_bytes(b"")
    elif blocked == "marker_is_a_folder":
        site.marker(site.backup_root).mkdir(parents=True)
    else:

        def refuse(_dst: Path, _data: bytes) -> None:
            raise OSError(28, "no space")

        monkeypatch.setattr(site.mod, "_write_atomically", refuse)
    with pytest.raises(SystemExit) as stopped:
        site.restore()
    assert stopped.value.code == site.mod.EXIT_MARKER_FAILED
    assert site.env.read_bytes() == before
    assert list(site.config.iterdir()) == []
    assert not (site.backup_root / "soul").exists()
    assert capsys.readouterr().out.splitlines() == list(site.mod.MARKER_FAILED_LINES)


def test_stopping_before_anything_is_written_leaves_no_marker(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    def abort(*_args: Any, **_kwargs: Any) -> None:
        raise site.mod.RestoreAbortedError

    monkeypatch.setattr(site.mod, "prepare_users_members", abort)
    site.write_zip({})
    with pytest.raises(SystemExit) as stopped:
        site.restore()
    assert stopped.value.code == site.mod.EXIT_RESTORE_ABORTED
    assert not site.backup_root.exists()


def test_the_marker_is_back_after_every_database(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proxy 在途中重啟、做完失效刪掉標記，腳本才把資料庫蓋回去：每寫完一個就有標記."""
    site.write_zip({"data/a.db": b"1", "data/ui_sessions.db": b"2", "data/soul/a.json": b"{}"})
    marker = site.marker(site.backup_root)
    seen: list[tuple[str, bool]] = []
    real_extract = zipfile.ZipFile.extract

    def extract(archive: zipfile.ZipFile, member: str, path: Any) -> str:
        seen.append((member, marker.exists()))
        marker.unlink(missing_ok=True)  # Proxy 這時做完失效
        return real_extract(archive, member, path)

    monkeypatch.setattr(zipfile.ZipFile, "extract", extract)
    site.restore()
    assert seen == [("data/a.db", True), ("data/ui_sessions.db", True), ("data/soul/a.json", True)]
    assert marker.exists()  # 最後一個不是資料庫：靠結束時那一次


def test_the_marker_is_there_when_a_database_lands(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """換上資料庫之後馬上被強制結束：標記要在換上之前就寫回去."""
    site.write_zip({"data/ui_sessions.db": b"2"})
    marker = site.marker(site.backup_root)
    real_extract, real_move = zipfile.ZipFile.extract, site.mod.shutil.move
    seen: list[bool] = []

    def extract(archive: zipfile.ZipFile, member: str, path: Any) -> str:
        marker.unlink(missing_ok=True)  # Proxy 這時做完失效
        return real_extract(archive, member, path)

    def move(src: Path, dst: Path) -> Any:
        seen.append(marker.exists())
        return real_move(src, dst)

    monkeypatch.setattr(zipfile.ZipFile, "extract", extract)
    monkeypatch.setattr(site.mod.shutil, "move", move)
    site.restore()
    assert seen == [True]


def test_a_briefly_locked_marker_does_not_stop_the_restore(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows 上防毒剛好占用標記檔：隔一下再試，不要讓還原停在一半."""
    site.write_zip({"data/ui_sessions.db": b"2"})
    marker = site.marker(site.backup_root)
    real_write = Path.write_bytes
    calls: list[Path] = []

    def write_bytes(path: Path, data: bytes) -> int:
        if path == marker:
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError(13, "locked")
        return real_write(path, data)

    monkeypatch.setattr(site.mod, "PUBLISH_RETRY_DELAY_S", 0)
    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    site.restore()
    assert len(calls) == 4  # 換上資料庫之前（鎖住一次再試）與之後、結束時
    assert (site.backup_root / "ui_sessions.db").read_bytes() == b"2"
    assert marker.exists()


@pytest.mark.parametrize("locked", ["env", "marker"])
def test_a_briefly_locked_file_is_replaced_on_the_next_try(
    site: Site, monkeypatch: pytest.MonkeyPatch, locked: str
) -> None:
    """換上 ``.env`` 或第一次放標記時剛好被占用：隔一下再換，還原照樣做完."""
    site.write_zip({"data/ui_sessions.db": b"2"})
    marker = site.marker(site.backup_root)
    target = {"env": site.env, "marker": marker}[locked]
    real_replace = Path.replace
    calls: list[Path] = []

    def replace(path: Path, dst: Path) -> Path:
        if Path(dst) == target:
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError(13, "locked")
        return real_replace(path, dst)

    monkeypatch.setattr(site.mod, "PUBLISH_RETRY_DELAY_S", 0)
    monkeypatch.setattr(Path, "replace", replace)
    site.restore()
    assert len(calls) == 2
    assert site.backup_root.as_posix() in site.env.read_text(encoding="utf-8")
    assert (site.backup_root / "ui_sessions.db").read_bytes() == b"2"
    assert marker.exists()


def test_a_restore_that_fails_halfway_leaves_the_marker(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.write_zip({"data/ui_sessions.db": b"2"})
    marker = site.marker(site.backup_root)

    def broken(*_args: Any, **_kwargs: Any) -> None:
        marker.unlink()
        raise OSError(5, "read error")

    monkeypatch.setattr(zipfile.ZipFile, "extract", broken)
    with pytest.raises(OSError, match="read error"):
        site.restore()
    assert marker.exists()


@pytest.mark.parametrize(
    "line",
    [
        "SANCTUARY_DATA_PATH=D:/data\n",
        'SANCTUARY_DATA_PATH="D:/data"\r\n',
        "SANCTUARY_DATA_PATH= 'D:/my data' \n",
        "# SANCTUARY_DATA_PATH=no\nSANCTUARY_DATA_PATH=yes\n",
    ],
)
def test_the_backup_env_is_read_like_the_live_one(site: Site, line: str) -> None:
    site.env.write_bytes(line.encode())
    site.write_zip({}, env=line)
    resolver = site.mod.PathResolver(site.project, env_path=site.env, config_dir=site.config)
    with zipfile.ZipFile(site.zip) as archive:
        restored = resolver.get_restored_data_path(archive, None)
    assert restored == resolver.get_sanctuary_path()


async def test_the_next_start_forgets_the_restored_words(
    scope_db: Any, mod: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """命令列還原 → 下次啟動：先跑資料表準備、再補做失效；刪對話的觸發器還在."""
    await seed(tree=EMPTY, project_id="game")
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, updatedAt, scope_token, scope_root) "
            "VALUES ('game', 'game', '/p', 1, 'old-token', '/p')"
        )
        await db.execute(
            "INSERT INTO human_sent_messages VALUES "
            "('chat', 'm1', 'me', 'x', 'game', 'old-token', 1, 1, 'typed', 'm1')"
        )
        await db.commit()
    await add_grant("g1")  # 你刪掉的授權會隨備份回來：還原之後一筆都不留
    data = tmp_path.resolve() / "restored"
    root = tmp_path.resolve() / "install"
    root.mkdir()
    site = Site(mod, root)
    site.write_zip({"data/ui_sessions.db": scope_db.path.read_bytes()})
    site.restore(data)
    monkeypatch.setattr(async_db, "get_db_path", lambda: data / "ui_sessions.db")
    monkeypatch.setattr(async_db, "get_restore_pending_path", lambda: site.marker(data))
    await async_db.init_db_async()
    assert await async_db.session_service.project_scope_now("chat") is None
    await async_db.session_service.recover_pending_restore()
    assert not site.marker(data).exists()
    now = await async_db.session_service.project_scope_now("chat")
    assert now == ProjectScopeNow("game", now.scope_token if now else None, folder_matches=True)
    assert now is not None and now.scope_token not in {None, "old-token"}
    async with async_db.get_async_db() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM human_sent_messages")
        row = await cursor.fetchone()
        assert row is not None and row[0] == 0
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        assert {item[0] for item in await cursor.fetchall()} == set(sent_messages_db.KNOWN_TRIGGERS)
    assert await grants() == {}
    assert (await raw_row())["session_scope_version"] == 0
