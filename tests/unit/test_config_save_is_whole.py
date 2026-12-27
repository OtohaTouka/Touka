"""存設定時先寫好新檔再換過去：中途出錯，原本的檔一個位元都不變（ADR-0361）."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.routers import config as config_router
from src.services.resource_manager import resource_manager
from src.tools.builtin import system as system_tools
from src.utils import atomic_file, bootstrap, brain_persistence, config_utils, custom_io

if TYPE_CHECKING:
    from collections.abc import Callable

ARIA = AgentIdentity(agent_id="Aria")
OWNER = AgentIdentity.for_role(agent_id="OwnerUser", role="Owner", is_human=True)


class DiskFullError(OSError):
    """寫到一半時丟的錯."""


def _config(folder: Path) -> Path:
    path = folder / "models.json"
    path.write_text('{"keep": 1}', encoding="utf-8")
    return path


def _save_config(_path: Path) -> None:
    config_utils.save_config_json("models.json", {"new": "x" * 50})


def _custom(folder: Path) -> Path:
    path = folder / "custom" / "config.json"
    path.parent.mkdir()
    path.write_text('{"keep": 1}', encoding="utf-8")
    return path


def _save_custom(_path: Path) -> None:
    assert not custom_io.write_custom_file(ARIA, "config.json", '{"new": 1}')


def _brain(folder: Path) -> Path:
    path = folder / "vault" / "brain_settings.json"
    path.parent.mkdir()
    path.write_text('{"Bea": {"active_brain": "m1"}}', encoding="utf-8")
    return path


def _save_brain(_path: Path) -> None:
    brain_persistence.set_active_brain(ARIA, "m2")


def _env(folder: Path) -> Path:
    path = folder / ".env"
    path.write_text("KEEP=1\n", encoding="utf-8", newline="\n")
    return path


def _save_env(path: Path) -> None:
    atomic_file.replace_env_text(path, "NEW=1\n")


SAVES: dict[str, tuple[Callable[[Path], Path], Callable[[Path], None]]] = {
    "config": (_config, _save_config),
    "custom-model": (_custom, _save_custom),
    "soul-models": (_brain, _save_brain),
    "env": (_env, _save_env),
}


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(custom_io, "get_custom_dir", lambda _identity: tmp_path / "custom")
    monkeypatch.setattr(
        brain_persistence, "_get_settings_path", lambda: tmp_path / "vault" / "brain_settings.json"
    )
    return tmp_path


def _everything(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("kind", SAVES)
def test_a_save_that_fails_half_way_leaves_the_old_file_and_nothing_else(
    box: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    prepare, save = SAVES[kind]
    path = prepare(box)
    before = _everything(box)

    def _full(*_args: Any) -> None:
        raise DiskFullError(28, "No space left on device")

    monkeypatch.setattr("os.fsync", _full)
    if kind == "custom-model":
        save(path)
    else:
        with pytest.raises((DiskFullError, ToukaException)):
            save(path)

    assert _everything(box) == before


@pytest.mark.parametrize("kind", SAVES)
def test_a_save_that_works_replaces_the_file(box: Path, kind: str) -> None:
    prepare, save = SAVES[kind]
    path = prepare(box)
    before = path.read_bytes()

    if kind == "custom-model":
        assert custom_io.write_custom_file(ARIA, "config.json", '{"new": 1}')
    else:
        save(path)

    assert path.read_bytes() != before
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_something_json_cannot_hold_leaves_the_old_file(box: Path) -> None:
    path = _config(box)

    with pytest.raises(TypeError):
        config_utils.save_config_json("models.json", {"a": 1, "b": object()})

    assert json.loads(path.read_text(encoding="utf-8")) == {"keep": 1}


def test_a_default_file_is_created_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """沒有範本時自己建的空設定：建到一半也不能留下讀不懂的檔（下次會開不起來）."""
    monkeypatch.setattr(bootstrap, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(bootstrap, "ESSENTIAL_CONFIGS", ["a.json"])

    def _full(*_args: Any) -> None:
        raise DiskFullError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", _full)
        assert bootstrap.ensure_configs() == []
    assert list(tmp_path.iterdir()) == []

    assert bootstrap.ensure_configs() == ["a.json"]
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == {}


# ── 換過去那一步：Windows 上檔案剛好被別的程式開著 ───────────────────────────────


def _busy(monkeypatch: pytest.MonkeyPatch, target: Path, times: int) -> list[int]:
    """換成 ``target`` 的前 ``times`` 次都失敗；回傳試了幾次的紀錄."""
    tries: list[int] = []
    real = Path.replace

    def _replace(self: Path, destination: Any) -> Any:
        if Path(destination) == target:
            tries.append(1)
            if len(tries) <= times:
                raise PermissionError(13, "in use", str(destination))
        return real(self, destination)

    monkeypatch.setattr(Path, "replace", _replace)
    monkeypatch.setattr(atomic_file, "_pause", lambda _seconds: None)
    return tries


def test_a_file_in_use_for_a_moment_is_tried_again(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config(box)
    monkeypatch.setattr(atomic_file, "RETRY_WHEN_IN_USE", True)
    tries = _busy(monkeypatch, path, 2)

    config_utils.save_config_json("models.json", {"new": 1})

    assert len(tries) == 3
    assert json.loads(path.read_text(encoding="utf-8")) == {"new": 1}


def test_a_file_that_stays_in_use_is_reported_and_kept(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _config(box)
    monkeypatch.setattr(atomic_file, "RETRY_WHEN_IN_USE", True)
    tries = _busy(monkeypatch, path, 99)

    with pytest.raises(PermissionError):
        config_utils.save_config_json("models.json", {"new": 1})

    assert len(tries) == atomic_file.REPLACE_ATTEMPTS
    assert _everything(box) == {"models.json": b'{"keep": 1}'}


def test_elsewhere_a_refusal_is_not_retried(box: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux 上的拒絕就是沒有權限：重試只會卡住主迴圈，修權限另有機制."""
    path = _config(box)
    monkeypatch.setattr(atomic_file, "RETRY_WHEN_IN_USE", False)
    tries = _busy(monkeypatch, path, 99)

    with pytest.raises(PermissionError):
        resource_manager.write_file_text(path, "x")

    assert len(tries) == 1


def test_only_windows_retries() -> None:
    assert (sys.platform == "win32") is atomic_file.RETRY_WHEN_IN_USE


# ── .env ───────────────────────────────────────────────────────────────────────


async def test_saving_keys_from_the_page_goes_through_the_whole_file_write(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _env(box)
    monkeypatch.setattr(config_router, "_env_file_paths", lambda: (path, path))
    monkeypatch.setattr(config_router, "check_global_change", lambda *_a: None)
    monkeypatch.setattr(config_router, "acting_user_id", AsyncMock(return_value="u"))
    monkeypatch.setattr(config_router, "notify_config_change", lambda *_a: None)

    def _full(*_args: Any) -> None:
        raise DiskFullError(28, "No space left on device")

    update = config_router.EnvUpdate(settings={"TAVILY_API_KEY": "v"})
    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", _full)
        with pytest.raises(ToukaException):
            await config_router.update_env(update, AsyncMock(), OWNER)
    assert _everything(box) == {".env": b"KEEP=1\n"}

    await config_router.update_env(update, AsyncMock(), OWNER)
    assert path.read_text(encoding="utf-8") == "KEEP=1\nTAVILY_API_KEY=v\n"


def test_the_first_env_file_can_be_created(tmp_path: Path) -> None:
    atomic_file.replace_env_text(tmp_path / ".env", "A=1\n")

    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 沒有這種權限位元")
@pytest.mark.parametrize("mode", [0o600, 0o644, 0o664])
def test_the_env_file_keeps_who_may_read_it(tmp_path: Path, mode: int) -> None:
    """compose 用主機使用者讀它：改成只有容器使用者能讀，下次就啟動不了."""
    path = _env(tmp_path)
    path.chmod(mode)

    atomic_file.replace_env_text(path, "NEW=1\n")

    assert stat.S_IMODE(path.stat().st_mode) == mode


def test_the_mode_is_copied_before_the_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在 Windows 上也驗得到順序：先把原檔的權限套到暫存檔，再換過去."""
    path = _env(tmp_path)
    steps: list[tuple[str, int]] = []
    real_chmod, real_replace = Path.chmod, Path.replace

    def _chmod(self: Path, mode: int, **kwargs: Any) -> None:
        steps.append(("chmod", mode))
        real_chmod(self, mode, **kwargs)

    def _replace(self: Path, target: Any) -> Any:
        steps.append(("replace", 0))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "chmod", _chmod)
    monkeypatch.setattr(Path, "replace", _replace)

    expected = stat.S_IMODE(path.stat().st_mode)
    atomic_file.replace_env_text(path, "NEW=1\n")

    assert steps == [("chmod", expected), ("replace", 0)]


def test_a_folder_that_takes_no_new_file_still_gets_the_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Linux 主機上可能只放寬了檔案、沒放寬資料夾：以前寫得進去，現在也要."""
    path = _env(tmp_path)

    def _refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("tempfile.mkstemp", _refuse)

    atomic_file.replace_env_text(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "NEW=1\n"
    assert "in place" in caplog.text


def test_a_full_disk_never_empties_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """建不了新檔的原因是磁碟滿時，就地寫會先把原檔清空."""
    path = _env(tmp_path)

    def _full(*_args: Any, **_kwargs: Any) -> Any:
        raise DiskFullError(28, "No space left on device")

    monkeypatch.setattr("tempfile.mkstemp", _full)

    with pytest.raises(DiskFullError):
        atomic_file.replace_env_text(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "KEEP=1\n"


def test_a_linked_env_file_stays_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real.env"
    real.write_text("KEEP=1\n", encoding="utf-8")
    link = tmp_path / ".env"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("這台電腦不能建 symlink")

    atomic_file.replace_env_text(link, "NEW=1\n")

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "NEW=1\n"


def test_a_leftover_half_file_counts_as_an_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """暫存檔裡是全部的金鑰：名字要照 ``.env`` 類保護（git 忽略、代理人讀不到）."""
    names: list[str] = []
    real = Path.replace

    def _replace(self: Path, target: Any) -> Any:
        names.append(self.name)
        return real(self, target)

    monkeypatch.setattr(Path, "replace", _replace)

    atomic_file.replace_env_text(_env(tmp_path), "NEW=1\n")

    assert names
    assert names[0].startswith(".env.")


# ── 靈魂選的模型 ───────────────────────────────────────────────────────────────


def _settings(box: Path, text: str) -> Path:
    path = _brain(box)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("text", ["{", "[1]", '"x"', ""])
def test_a_broken_model_choice_file_starts_over(box: Path, text: str) -> None:
    """例外：這個檔壞掉時照舊從空的開始，不然永遠選不了模型、不能聊天."""
    path = _settings(box, text)
    assert brain_persistence.get_active_brain(ARIA) is None
    assert brain_persistence.list_active_brains() == {}

    brain_persistence.set_active_brain(ARIA, "m2")

    assert brain_persistence.get_active_brain(ARIA) == "m2"
    assert json.loads(path.read_text(encoding="utf-8"))["Aria"]["active_brain"] == "m2"


def _locked(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    real = Path.open

    def _open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _open)


def test_a_model_choice_file_that_cannot_be_opened_is_left_alone(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _brain(box)
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        _locked(patch, path)
        for change in (
            lambda: brain_persistence.set_active_brain(ARIA, "m2"),
            lambda: brain_persistence.clear_agent(ARIA),
        ):
            with pytest.raises(ToukaException) as raised:
                change()
            assert raised.value.code == ErrorCode.PERSISTENCE_ERROR
        brain_persistence.record_working_brain(ARIA, "m2")

    assert path.read_bytes() == before


async def test_switching_models_does_not_claim_a_success_it_did_not_have(
    box: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _brain(box)
    _locked(monkeypatch, path)

    result = await system_tools.agent_control("switch_brain", ARIA, target_model="m2")

    assert "ready" not in result
    assert "Error" in result


@pytest.mark.parametrize("failure", [DiskFullError(28, "full"), PermissionError(13, "no")])
def test_remembering_a_working_model_never_breaks_the_reply(
    box: Path, monkeypatch: pytest.MonkeyPatch, failure: OSError
) -> None:
    """它在回覆成功之後才呼叫：丟錯會被當成模型失敗，改用備援再花一次錢."""
    _brain(box)

    def _fail(*_args: Any) -> None:
        raise failure

    monkeypatch.setattr("os.fsync", _fail)

    brain_persistence.record_working_brain(ARIA, "m2")


def test_a_model_name_that_cannot_be_written_never_breaks_the_reply(box: Path) -> None:
    before = _brain(box).read_bytes()

    brain_persistence.record_working_brain(ARIA, "model-\ud800")

    assert (box / "vault" / "brain_settings.json").read_bytes() == before
