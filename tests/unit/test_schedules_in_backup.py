"""系統備份帶到心跳的排程，還原後等人打開排程頁才放回去（ADR-0150 補記）：備份與還原腳本."""

from __future__ import annotations

import importlib.util
import json
import os
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest
from src.services import restored_schedules, system_backup
from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[2] / "ToukaProxy" / "scripts" / "manage_backup.py"
MEMBER = "config/heartbeat/schedules.json"
OLD_MEMBER = "config/heartbeat/config.json"
DOCKER, READY_MADE, DIRECT = (
    "ToukaHeartbeat/config/config.json",
    "heartbeat-config/config.json",
    "ToukaHeartbeat/config.json",
)


@pytest.fixture
def mod() -> ModuleType:
    spec = importlib.util.spec_from_file_location("manage_backup_schedules", _SCRIPT)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Site:
    """一個安裝資料夾：``.env``、心跳的設定檔、資料根."""

    def __init__(self, mod: ModuleType, home: Path, data: Path) -> None:
        self.mod, self.home, self.data = mod, home, data
        self.waiting = data / "config" / "restored_schedules.json"
        self.env()

    def env(self, *more: str) -> None:
        lines = [f"SANCTUARY_DATA_PATH={self.data.as_posix()}", *more]
        (self.home / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def heartbeat(self, place: str, *ids: str, age: int = 0) -> Path:
        """心跳存的設定檔；``age``：多久以前改的."""
        path = self.home / place
        path.parent.mkdir(parents=True, exist_ok=True)
        kept = {"heartbeat_token": "secret-of-this-pc", "api_base_url": "http://here:8000"}
        rows = [{"id": one, "agent_id": "Alice", "init_prompt": f"看信 {place}"} for one in ids]
        path.write_text(json.dumps({**kept, "schedules": rows}), encoding="utf-8")
        os.utime(path, (1_800_000_000 - age, 1_800_000_000 - age))
        return path

    def left_waiting(self, *rows: dict[str, Any]) -> None:
        self.waiting.parent.mkdir(exist_ok=True)
        self.waiting.write_text(json.dumps({"schedules": rows}), encoding="utf-8")

    def back_up(self) -> Path:
        engine = self.mod.BackupEngine(self.mod.PathResolver(self.home))
        return engine.run_backup(self.home / "backups", "t")

    def restore(self, archive: Path) -> None:
        self.mod.RestoreEngine(self.mod.PathResolver(self.home)).run_restore(str(archive))


@pytest.fixture
def site(mod: ModuleType, tmp_path: Path, zone_data_root: Path) -> Site:
    return Site(mod, tmp_path, zone_data_root)


def members(archive: Path) -> set[str]:
    with zipfile.ZipFile(archive) as zipf:
        return set(zipf.namelist())


def backed_up(archive: Path) -> list[str]:
    with zipfile.ZipFile(archive) as zipf:
        return [row["id"] for row in json.loads(zipf.read(MEMBER))["schedules"]]


# ── 備份 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("place", [DOCKER, READY_MADE, DIRECT])
def test_a_backup_takes_the_schedules_and_nothing_that_belongs_to_this_pc(
    site: Site, place: str, capsys: pytest.CaptureFixture[str]
) -> None:
    site.heartbeat(place, "mail", "news")

    archive = site.back_up()

    assert backed_up(archive) == ["mail", "news"]
    with zipfile.ZipFile(archive) as zipf:
        assert set(json.loads(zipf.read(MEMBER))) == {"schedules"}
        assert b"secret-of-this-pc" not in zipf.read(MEMBER)
    assert "WARNING" not in capsys.readouterr().err


def test_no_schedules_yet_is_not_the_same_as_not_backed_up(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    site.heartbeat(DOCKER)

    assert backed_up(site.back_up()) == []
    assert "WARNING" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("in_use", "left_behind"), [(DOCKER, DIRECT), (DIRECT, DOCKER), (READY_MADE, DOCKER)]
)
def test_the_file_heartbeat_changed_last_is_the_one_it_uses(
    site: Site, in_use: str, left_behind: str
) -> None:
    """搬過家的（``touka-init`` 是複製、改成不用 Docker）舊檔會一直留在原地."""
    site.heartbeat(left_behind, "deleted-long-ago", age=60)
    site.heartbeat(in_use, "now")

    archive = site.back_up()

    assert backed_up(archive) == ["now"]
    assert (OLD_MEMBER in members(archive)) is (in_use == DIRECT)


@pytest.mark.parametrize(
    "written",
    [
        "HEARTBEAT_CONFIG_DIR=./elsewhere",
        'HEARTBEAT_CONFIG_DIR="{}"',
        "HEARTBEAT_CONFIG_DIR='./elsewhere'  # GHCR",
        'HEARTBEAT_CONFIG_DIR="./elsewhere"# GHCR',
        "HEARTBEAT_CONFIG_DIR=./elsewhere  # GHCR；勿混用",
        "export HEARTBEAT_CONFIG_DIR = ./elsewhere",
        "HEARTBEAT_CONFIG_DIR=./before\nHEARTBEAT_CONFIG_DIR=./elsewhere",
    ],
    ids=["plain", "quoted", "single", "no space", "a note after it", "export", "written twice"],
)
def test_a_folder_named_in_the_settings_is_the_only_one_looked_at(
    site: Site, tmp_path: Path, written: str, capsys: pytest.CaptureFixture[str]
) -> None:
    site.env(written.format((tmp_path / "elsewhere").as_posix()))
    site.heartbeat(DOCKER, "not-this-one")
    there = site.heartbeat("elsewhere/config.json", "this-one", age=60)

    archive = site.back_up()
    assert backed_up(archive) == ["this-one"]

    there.unlink()  # 讀不到就說沒有，不拿別處過時的來充數
    assert MEMBER not in members(site.back_up())
    assert site.mod.NO_SCHEDULES in capsys.readouterr().err


def test_a_mark_inside_the_name_is_part_of_it(site: Site) -> None:
    site.env("HEARTBEAT_CONFIG_DIR=./home#1")
    site.heartbeat("home#1/config.json", "this-one")

    assert backed_up(site.back_up()) == ["this-one"]


@pytest.mark.parametrize("written", ["", "HEARTBEAT_CONFIG_DIR=", "#HEARTBEAT_CONFIG_DIR=./x"])
def test_a_folder_that_is_not_named_leaves_the_usual_places(site: Site, written: str) -> None:
    site.env(written)
    site.heartbeat(DOCKER, "usual")

    assert backed_up(site.back_up()) == ["usual"]


def test_the_settings_next_to_the_env_file_count_when_the_program_is_elsewhere(
    mod: ModuleType, tmp_path: Path, zone_data_root: Path
) -> None:
    """Docker 裡主程式在 ``/app``，``.env`` 和心跳的設定在掛進來的安裝資料夾."""
    installed, program = tmp_path / "installed", tmp_path / "program"
    installed.mkdir()
    site = Site(mod, installed, zone_data_root)
    old = site.heartbeat(DIRECT, "mail")
    resolver = mod.PathResolver(program, env_path=installed / ".env", data_root=zone_data_root)
    assert resolver.get_heartbeat_config_in_use() == old

    site.home = program  # 反過來：檔在程式那一邊
    newer = site.heartbeat(DIRECT, "mail", age=-60)
    assert resolver.get_heartbeat_config_in_use() == newer


@pytest.mark.parametrize("odd", [["a", "list"], {"an": "object"}, 3, None])
def test_an_odd_number_in_the_list_does_not_stop_the_backup(site: Site, odd: Any) -> None:
    """手動改壞的一筆，不能讓整份備份（自動的也是）都做不成."""
    path = site.heartbeat(DOCKER, "mail")
    kept = json.loads(path.read_bytes())
    path.write_text(json.dumps({**kept, "schedules": [{"id": odd}, *kept["schedules"]]}))
    site.left_waiting({"id": odd}, {"id": "news"})

    assert backed_up(site.back_up())[-2:] == ["mail", "news"]


@pytest.mark.parametrize("broken", ["missing", "not json", "not a list", "a folder", "too deep"])
def test_a_backup_without_schedules_is_made_and_says_so(
    site: Site, broken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (site.data / "stats").mkdir()
    (site.data / "stats" / "a.txt").write_text("kept", encoding="utf-8")
    if broken == "a folder":
        (site.home / DOCKER).mkdir(parents=True)
    elif broken != "missing":
        path = site.heartbeat(DOCKER, "mail")
        deep = "[" * 200_000 + "]" * 200_000
        content = {"not json": "{", "not a list": '{"schedules": 3}', "too deep": deep}
        path.write_text(content[broken], encoding="utf-8")

    archive = site.back_up()

    assert "data/stats/a.txt" in members(archive)
    assert MEMBER not in members(archive)
    assert site.mod.NO_SCHEDULES in capsys.readouterr().err


def test_a_folder_where_the_old_file_used_to_be_is_not_the_one_in_use(site: Site) -> None:
    """以前的單檔掛載會把 ``ToukaHeartbeat/config.json`` 建成資料夾，而且比現用的檔新."""
    now = site.heartbeat(DOCKER, "now", age=60)
    folder = site.home / DIRECT
    folder.mkdir()
    os.utime(folder, (now.stat().st_mtime + 60,) * 2)

    archive = site.back_up()

    assert backed_up(archive) == ["now"]
    assert OLD_MEMBER not in members(archive)


def test_a_damaged_old_file_is_not_kept(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    """不用 Docker 的：壞掉的收進去，還原時會把那時候好的換掉."""
    site.heartbeat(DIRECT, "mail").write_text("{", encoding="utf-8")

    archive = site.back_up()

    assert OLD_MEMBER not in members(archive)
    assert site.mod.NO_SCHEDULES in capsys.readouterr().err
    now = site.heartbeat(DIRECT, "mail").read_bytes()
    site.restore(archive)
    assert (site.home / DIRECT).read_bytes() == now


def test_the_service_understands_what_the_script_says(mod: ModuleType) -> None:
    """``create_backup`` 靠這一行知道沒有帶到；兩邊不能各寫各的."""
    assert mod.NO_SCHEDULES == system_backup.NO_SCHEDULES
    assert mod.NO_SCHEDULES.startswith("WARNING:")


def test_both_sides_mean_the_same_file(mod: ModuleType) -> None:
    there = restored_schedules.place().relative_to(resource_manager.get_base_path())
    assert there.as_posix() == mod.WAITING_SCHEDULES


def test_schedules_still_waiting_from_the_last_restore_are_not_lost(site: Site) -> None:
    """剛還原、還沒打開排程頁就又備份一次；編號一樣的以心跳現有的為準."""
    site.heartbeat(DOCKER, "mail")
    site.left_waiting({"id": "mail", "init_prompt": "old"}, {"id": "news", "agent_id": "Bob"})

    archive = site.back_up()

    assert backed_up(archive) == ["mail", "news"]
    with zipfile.ZipFile(archive) as zipf:
        assert "old" not in zipf.read(MEMBER).decode("utf-8")


def test_what_is_waiting_is_kept_when_heartbeat_cannot_be_read(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    site.left_waiting({"id": "news"})

    assert backed_up(site.back_up()) == ["news"]
    assert site.mod.NO_SCHEDULES in capsys.readouterr().err


# ── 還原 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("trouble", ["a folder in the way", "no folder", "damaged", "still there"])
def test_a_restore_finishes_without_the_list_and_says_so(
    site: Site, trouble: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """這是最後一步，別的都換好了：丟出去的話網頁會說還原失敗，也不重啟."""
    (site.data / "stats").mkdir()
    (site.data / "stats" / "a.txt").write_text("kept", encoding="utf-8")
    if trouble != "still there":
        site.heartbeat(DOCKER, "mail")
    archive = site.back_up()
    (site.data / "stats" / "a.txt").unlink()
    if trouble == "a folder in the way":
        site.waiting.mkdir(parents=True)
    elif trouble == "no folder":
        site.waiting.parent.write_text("not a folder")
    elif trouble == "damaged":
        stored = json.dumps({"schedules": []}).encode()[:12]
        content = archive.read_bytes()
        assert stored not in content  # 壓縮過；改它自己的那一段
        with zipfile.ZipFile(archive) as zipf:
            at = zipf.getinfo(MEMBER).header_offset + 30 + len(MEMBER)
        archive.write_bytes(content[:at] + b"\xff" * 8 + content[at + 8 :])
    else:
        site.left_waiting({"id": "from-another-backup"})
        in_use = Mock(side_effect=PermissionError("in use"))
        real = Path.unlink
        monkeypatch.setattr(
            Path,
            "unlink",
            lambda self, **how: (in_use if self == site.waiting else real)(self, **how),
        )

    capsys.readouterr()
    site.restore(archive)

    assert (site.data / "stats" / "a.txt").read_text(encoding="utf-8") == "kept"
    assert site.mod.NOT_RESTORED in capsys.readouterr().err


def test_what_heartbeat_has_without_docker_is_left_alone(site: Site) -> None:
    """不用 Docker 的心跳讀舊位置：排程另外放回去，備份之後新增的不能不見."""
    site.heartbeat(DIRECT, "mail")
    archive = site.back_up()
    now = site.heartbeat(DIRECT, "mail", "made-since").read_bytes()

    site.restore(archive)

    assert (site.home / DIRECT).read_bytes() == now
    assert [row["id"] for row in json.loads(site.waiting.read_bytes())["schedules"]] == ["mail"]


def test_a_restore_leaves_them_waiting_and_does_not_touch_heartbeat(site: Site) -> None:
    site.heartbeat(DOCKER, "mail")
    archive = site.back_up()
    now = site.heartbeat(DOCKER, "made-since").read_bytes()
    site.left_waiting({"id": "from-an-older-restore"})

    site.restore(archive)

    assert [row["id"] for row in json.loads(site.waiting.read_bytes())["schedules"]] == ["mail"]
    assert (site.home / DOCKER).read_bytes() == now


def test_the_last_restore_decides_what_is_waiting(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    """更早的備份沒有排程：上一次還原留下的不能跟著這一次放回去."""
    archive = site.back_up()  # 沒有心跳的設定檔
    site.left_waiting({"id": "from-another-backup"})

    site.restore(archive)

    assert not site.waiting.exists()
    capsys.readouterr()
    site.restore(archive)  # 本來就沒有也一樣，不必說什麼
    assert "WARNING" not in capsys.readouterr().err


def test_settings_kept_in_the_data_folder_do_not_bring_old_ones_back(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定資料夾剛好是 ``data/config``：那裡的 json 會原樣收，最後算數的還是排程那一份."""
    monkeypatch.setattr(
        site.mod.PathResolver, "get_proxy_config_dir", lambda _self: site.data / "config"
    )
    site.left_waiting({"id": "waiting"})
    site.heartbeat(DOCKER, "mail")
    archive = site.back_up()

    site.restore(archive)

    waiting = [row["id"] for row in json.loads(site.waiting.read_bytes())["schedules"]]
    assert waiting == ["mail", "waiting"]


def test_a_backup_from_before_puts_the_old_file_back_whole(site: Site, tmp_path: Path) -> None:
    """更早的備份只有這一份：現在用的就是它，照以前的蓋回去."""
    then = site.heartbeat(DIRECT, "mail").read_bytes()
    archive, before = site.back_up(), tmp_path / "before.zip"
    with zipfile.ZipFile(archive) as new, zipfile.ZipFile(before, "w") as old:
        for name in set(new.namelist()) - {MEMBER}:
            old.writestr(name, new.read(name))
    site.heartbeat(DIRECT, "made-since")

    site.restore(before)

    assert (site.home / DIRECT).read_bytes() == then

    left = site.heartbeat(DIRECT, "left-behind", age=60).read_bytes()
    site.heartbeat(DOCKER, "now")  # 改用 Docker 了：舊位置的沒有人讀，不寫
    site.restore(before)
    assert (site.home / DIRECT).read_bytes() == left


def test_an_old_settings_file_nobody_reads_is_not_put_back(site: Site) -> None:
    """放回去會變成最近改過的，下一次備份就拿錯."""
    direct = site.heartbeat(DIRECT, "stale")
    archive = site.back_up()
    assert OLD_MEMBER in members(archive)

    direct.unlink()
    site.heartbeat(DOCKER, "now")
    site.restore(archive)
    assert not direct.exists()

    (site.home / DOCKER).unlink()  # 新裝好、還沒有設定檔：照舊寫回去
    site.restore(archive)
    assert direct.is_file()
