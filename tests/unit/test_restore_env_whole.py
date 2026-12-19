"""還原備份時 ``.env`` 整份換上：中途出錯，原本的金鑰還在（ADR-0361 修訂）."""

from __future__ import annotations

import errno
import importlib.util
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
OLD = b"TOUKA_AUTH_SECRET=now\n"


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("manage_backup_env", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for key in module.OAUTH_SECRET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return module


class Site:
    """一份假的安裝，與一個記著自己資料根的備份."""

    def __init__(self, mod: ModuleType, root: Path) -> None:
        self.mod = mod
        self.config = root / "project" / "ToukaProxy" / "config"
        self.config.mkdir(parents=True)
        self.env = root / "project" / ".env"
        self.env.write_bytes(OLD)
        self.data = root / "data"
        self.saved = (
            f"TOUKA_AUTH_SECRET=saved\r\nSANCTUARY_DATA_PATH={self.data.as_posix()}\r\n"
            f"MEMORY_APP_DATA_DIR={self.data.as_posix()}\r\nLAST=1"
        ).encode()
        self.zip = root / "snapshot.zip"
        with zipfile.ZipFile(self.zip, "w") as archive:
            archive.writestr(".env", self.saved)

    def restore(self, new_data_path: Path | None = None) -> None:
        resolver = self.mod.PathResolver(
            self.env.parent, env_path=self.env, config_dir=self.config
        )
        self.mod.RestoreEngine(resolver).run_restore(
            str(self.zip), str(new_data_path) if new_data_path else None
        )


@pytest.fixture
def site(mod: ModuleType, tmp_path: Path) -> Site:
    return Site(mod, tmp_path.resolve())


def test_the_saved_settings_come_back_byte_for_byte(site: Site) -> None:
    site.restore()
    assert site.env.read_bytes() == site.saved


def test_a_new_data_path_replaces_only_those_two_lines(site: Site, tmp_path: Path) -> None:
    new = tmp_path.resolve() / "elsewhere"
    site.restore(new)
    assert site.env.read_bytes() == site.saved.replace(
        site.data.as_posix().encode(), new.as_posix().encode()
    )


def _leftovers(site: Site) -> list[str]:
    return sorted(path.name for path in site.env.parent.iterdir())


def test_settings_in_use_stay_as_they_were(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    """換檔那一步被占用：丟錯、原檔一個位元都不變，不改成就地寫."""
    real = Path.replace

    def in_use(self: Path, target: Any) -> Path:
        if Path(target) == site.env:
            raise PermissionError(errno.EACCES, "in use")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", in_use)
    monkeypatch.setattr(site.mod.time, "sleep", lambda _seconds: None)
    with pytest.raises(PermissionError):
        site.restore()
    assert site.env.read_bytes() == OLD
    assert _leftovers(site) == [".env", "ToukaProxy"]


def _no_new_files(site: Site, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    for name in ("mkstemp", "TemporaryFile"):
        real = getattr(site.mod.tempfile, name)

        def refuse(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            if Path(kwargs["dir"]) == site.env.parent:
                raise OSError(code, "no new file")
            return _real(*args, **kwargs)

        monkeypatch.setattr(site.mod.tempfile, name, refuse)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EROFS])
def test_a_folder_without_room_for_a_new_file_still_restores(
    site: Site, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """主機上只放寬了 ``.env`` 這個檔：照舊就地寫."""
    _no_new_files(site, monkeypatch, code)
    site.restore()
    assert site.env.read_bytes() == site.saved


def test_a_linked_settings_file_stays_a_link(site: Site, tmp_path: Path) -> None:
    """``.env`` 是連結時換掉它指到的檔，連結留著."""
    real = tmp_path.resolve() / "elsewhere.env"
    site.env.replace(real)
    try:
        site.env.symlink_to(real)
    except OSError:
        pytest.skip("this machine does not allow symbolic links")
    site.restore()
    assert site.env.is_symlink()
    assert real.read_bytes() == site.saved


def test_a_full_disk_is_an_error_not_an_empty_file(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_new_files(site, monkeypatch, errno.ENOSPC)
    with pytest.raises(OSError, match="no new file"):
        site.restore()
    assert site.env.read_bytes() == OLD
