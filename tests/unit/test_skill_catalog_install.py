"""ADR-0074：install_skill_from_catalog 安裝器測試（mock httpx 逐檔抓取）。

驗證策展真技能安裝：happy（含 scripts 落地）／不存在 id／path traversal／單檔超量／
非 40-hex commit（branch ref）皆被擋，且失敗不留半成品。各測試用獨立 id 並自清沙箱。

後半用真的目錄檔（``catalog_files`` 放進沙盒的設定資料夾）：同 id 裝範本那一版、授權名單、
逐檔記錄、被擋下時紀錄說得出原因、同時裝兩次、設定資料夾是另一個掛載時也裝得起來。
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.services.resource_manager import resource_manager
from src.services.skill_service import skill_service

from tests.support.skill_catalogs import empty_config_catalogs, put_catalogs

_SKILL_MD = b"---\nname: catalog-skill\ndescription: Build skills.\n---\n# Body\n"
_SKILL_MD_SHA = hashlib.sha256(_SKILL_MD).hexdigest()

_ENTRY: dict = {
    "id": "skill-creator",
    "name": "Skill Creator",
    "category": "Dev",
    "description": "Build new skills.",
    "repo": "anthropics/skills",
    "commit": "a" * 40,
    "base_path": "skills/skill-creator",
    "files": [{"path": "SKILL.md", "sha256": _SKILL_MD_SHA}],
    "author": "Anthropic",
    "license": "Apache-2.0",
}


def _mock_client(content_for):
    """建一個 async httpx client mock，client.get(url) 依 url 回傳對應 bytes。"""
    def _get(url):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.content = content_for(url)
        return resp

    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(side_effect=_get)
    return client


def _cleanup(skill_id: str) -> None:
    resource_manager.remove_dir(skill_service._skills_dir / skill_id, missing_ok=True)


@pytest.mark.asyncio
async def test_install_from_catalog_happy_path_lands_skill_and_scripts():
    entry = {
        **_ENTRY,
        "id": "catalog-happy",
        "files": [
            {"path": "SKILL.md", "sha256": _SKILL_MD_SHA},
            {"path": "scripts/run.py", "sha256": hashlib.sha256(b"print('hi')").hexdigest()},
        ],
    }
    client = _mock_client(lambda url: _SKILL_MD if url.endswith("SKILL.md") else b"print('hi')")
    try:
        with (
            patch("src.services.skill_service.httpx.AsyncClient", return_value=client),
            patch("src.services.skill_service.SkillCatalogService") as mock_cat,
        ):
            mock_cat.return_value.get_catalog.return_value = [entry]
            skill_id = await skill_service.install_skill_from_catalog("catalog-happy")

        assert skill_id == "catalog-happy"
        assert skill_service.get_skill("catalog-happy") is not None
        assert (skill_service._skills_dir / "catalog-happy" / "scripts" / "run.py").exists()
    finally:
        _cleanup("catalog-happy")


@pytest.mark.asyncio
async def test_install_from_catalog_unknown_id_raises_not_found():
    with patch("src.services.skill_service.SkillCatalogService") as mock_cat:
        mock_cat.return_value.get_catalog.return_value = []
        with pytest.raises(ToukaException) as exc:
            await skill_service.install_skill_from_catalog("nope")
    assert exc.value.code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_install_from_catalog_rejects_path_traversal():
    entry = {
        **_ENTRY,
        "id": "catalog-trav",
        "files": [{"path": "../evil.py", "sha256": hashlib.sha256(b"malicious").hexdigest()}],
    }
    client = _mock_client(lambda _url: b"malicious")
    try:
        with (
            patch("src.services.skill_service.httpx.AsyncClient", return_value=client),
            patch("src.services.skill_service.SkillCatalogService") as mock_cat,
        ):
            mock_cat.return_value.get_catalog.return_value = [entry]
            with pytest.raises(ToukaException) as exc:
                await skill_service.install_skill_from_catalog("catalog-trav")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert skill_service.get_skill("catalog-trav") is None
    finally:
        _cleanup("catalog-trav")


@pytest.mark.asyncio
async def test_install_from_catalog_rejects_oversize_file():
    entry = {**_ENTRY, "id": "catalog-big"}
    client = _mock_client(lambda _url: b"x" * 11)
    with (
        patch("src.services.skill_service.MAX_SKILL_DOWNLOAD_BYTES", 10),
        patch("src.services.skill_service.httpx.AsyncClient", return_value=client),
        patch("src.services.skill_service.SkillCatalogService") as mock_cat,
    ):
        mock_cat.return_value.get_catalog.return_value = [entry]
        with pytest.raises(ToukaException) as exc:
            await skill_service.install_skill_from_catalog("catalog-big")
    assert exc.value.code == ErrorCode.REQUEST_TOO_LARGE


@pytest.mark.asyncio
async def test_install_from_catalog_rejects_non_pinned_commit():
    entry = {**_ENTRY, "id": "catalog-branch", "commit": "main"}  # 非 40-hex branch ref
    with (
        patch("src.services.skill_service.httpx.AsyncClient") as mock_cls,
        patch("src.services.skill_service.SkillCatalogService") as mock_cat,
    ):
        mock_cat.return_value.get_catalog.return_value = [entry]
        with pytest.raises(ToukaException) as exc:
            await skill_service.install_skill_from_catalog("catalog-branch")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    mock_cls.assert_not_called()  # 釘版檢查在抓取之前


# --- 用真的目錄檔 ---

_FILES = {
    "SKILL.md": _SKILL_MD,
    "LICENSE": b"MIT",
    "scripts/run.py": b"print('hi')",
}


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _real_entry(skill_id, files=None, **changes):
    listed = [{"path": path, "sha256": _digest(data)} for path, data in (files or _FILES).items()]
    return {**_ENTRY, "id": skill_id, "files": listed, "base_path": "pkg", **changes}


def _serve(files=None):
    """假的下載來源：``pkg/`` 後面就是檔案路徑。"""
    client = _mock_client(lambda url: (files or _FILES)[url.partition("/pkg/")[2]])
    return client, patch("src.services.skill_service.httpx.AsyncClient", return_value=client)


def _record(skill_id):
    text = resource_manager.read_file_text(
        skill_service._skills_dir / skill_id / ".touka_source.json"
    )
    return json.loads(text)


def _on_disk(skill_id):
    root = skill_service._skills_dir / skill_id
    return {
        p.relative_to(root).as_posix(): _digest(p.read_bytes())
        for p in root.rglob("*")
        if p.is_file()
    }


def _leftovers():
    names = resource_manager.list_child_names(skill_service._skills_dir)
    return [name for name in names if name.startswith(".import-") or name.endswith(".bak")]


@pytest.fixture
def catalog_files():
    """寫範本與這台的目錄；結束時目錄檔放回原樣、裝進去的技能刪掉。"""
    with empty_config_catalogs() as folder:
        yield lambda template, local=None: put_catalogs(folder, template=template, local=local)
    for path in skill_service._skills_dir.glob("cat-*"):
        resource_manager.remove_dir(path)
    skill_service.load_config()


async def test_the_template_version_is_what_gets_installed(catalog_files):
    """這台的舊目錄裡有同一個 id：看到的和裝到的都是範本那一版。"""
    new, old = "b" * 40, "a" * 40
    catalog_files([_real_entry("cat-same", commit=new)], [_real_entry("cat-same", commit=old)])
    client, download = _serve()
    with download:
        await skill_service.install_skill_from_catalog("cat-same")
    assert _record("cat-same")["commit"] == new
    assert all(f"/{new}/" in call.args[0] for call in client.get.await_args_list)


async def test_an_entry_only_this_machine_has_still_installs(catalog_files):
    catalog_files([_real_entry("cat-other")], [_real_entry("cat-mine")])
    with _serve()[1]:
        assert await skill_service.install_skill_from_catalog("cat-mine") == "cat-mine"


async def test_a_broken_template_installs_nothing(catalog_files):
    catalog_files("{", [_real_entry("cat-mine")])
    client, download = _serve()
    with download, pytest.raises(ToukaException) as exc:
        await skill_service.install_skill_from_catalog("cat-mine")
    assert exc.value.code == ErrorCode.CONFIG_UNREADABLE
    client.get.assert_not_awaited()


@pytest.mark.parametrize("name", ["GPL-3.0", "Unknown", "", "mit", "MIT OR GPL-3.0", None])
async def test_a_license_that_is_not_allowed_is_refused_before_downloading(
    catalog_files, caplog, name,
):
    entry = _real_entry("cat-license", license=name)
    if name is None:
        del entry["license"]
    catalog_files([entry])
    client, download = _serve()
    with download, pytest.raises(ToukaException) as exc:
        await skill_service.install_skill_from_catalog("cat-license")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert exc.value.detail["reason"] == "license"
    assert "Refused to install 'cat-license': license" in caplog.text
    client.get.assert_not_awaited()
    assert skill_service.get_skill("cat-license") is None


@pytest.mark.parametrize("name", ["Apache-2.0", "MIT", "BSD-3-Clause"])
async def test_the_allowed_licenses_install(catalog_files, name):
    catalog_files([_real_entry("cat-license", license=name)])
    with _serve()[1]:
        await skill_service.install_skill_from_catalog("cat-license")
    assert skill_service.get_skill("cat-license") is not None


async def test_the_record_lists_every_installed_file(catalog_files):
    """記下的就是磁碟上真的有的：路徑照落地的位置寫，只差記錄檔自己。"""
    files = {**_FILES, "./assets/a.txt": b"a"}
    catalog_files([_real_entry("cat-record", files)])
    with _serve(files)[1]:
        await skill_service.install_skill_from_catalog("cat-record")
    disk = _on_disk("cat-record")
    disk.pop(".touka_source.json")
    assert _record("cat-record")["files"] == disk
    assert set(disk) == {"SKILL.md", "LICENSE", "scripts/run.py", "assets/a.txt"}


async def test_reinstalling_replaces_the_record(catalog_files):
    catalog_files([_real_entry("cat-again")])
    with _serve()[1]:
        await skill_service.install_skill_from_catalog("cat-again")
    newer = {"SKILL.md": _SKILL_MD, "LICENSE": b"MIT", "scripts/new.py": b"print('new')"}
    catalog_files([_real_entry("cat-again", newer, commit="b" * 40)])
    with _serve(newer)[1]:
        await skill_service.install_skill_from_catalog("cat-again")
    record = _record("cat-again")
    assert record["commit"] == "b" * 40
    assert set(record["files"]) == set(newer)
    assert set(_on_disk("cat-again")) == {*newer, ".touka_source.json"}
    assert _leftovers() == []


async def _refuse_an_upgrade(catalog_files, newer, download, error):
    """先裝好一版，再裝一次失敗：回傳例外；舊檔與舊記錄要原樣在、沒有殘留。"""
    catalog_files([_real_entry("cat-keep")])
    with _serve()[1]:
        await skill_service.install_skill_from_catalog("cat-keep")
    before, record = _on_disk("cat-keep"), _record("cat-keep")
    catalog_files([_real_entry("cat-keep", newer, commit="b" * 40)])
    with download, pytest.raises(error) as exc:
        await skill_service.install_skill_from_catalog("cat-keep")
    assert _on_disk("cat-keep") == before
    assert _record("cat-keep") == record
    assert _leftovers() == []
    return exc.value


async def test_a_failed_switch_keeps_the_old_files_and_record(catalog_files, monkeypatch):
    real, skills = resource_manager.move_file, skill_service._skills_dir

    def move(src, dst):
        if Path(src).parent != skills and (skills / "cat-keep.bak").exists():
            raise PermissionError(dst)
        real(src, dst)

    monkeypatch.setattr(resource_manager, "move_file", move)
    await _refuse_an_upgrade(catalog_files, None, _serve()[1], PermissionError)


async def test_a_changed_download_keeps_the_old_version(catalog_files):
    changed = {**_FILES, "scripts/run.py": b"print('changed')"}
    error = await _refuse_an_upgrade(catalog_files, None, _serve(changed)[1], ToukaException)
    assert error.code == ErrorCode.VALIDATION_ERROR


def _download_that_fails(status):
    """連不上（``None``），或回了這個狀態碼：讓真的 ``raise_for_status`` 判斷。"""

    async def get(url):
        if status is None:
            raise httpx.ConnectError("offline")
        elsewhere = {"location": "https://elsewhere.example/x"}
        return httpx.Response(status, headers=elsewhere, request=httpx.Request("GET", url))

    client = _mock_client(lambda _url: b"")
    client.get = get
    return patch("src.services.skill_service.httpx.AsyncClient", return_value=client)


@pytest.mark.parametrize("status, why", [(None, "ConnectError"), (404, "404"), (302, "302")])
async def test_a_failed_download_says_so_and_keeps_the_old_version(
    catalog_files, caplog, status, why
):
    """畫面只說下載不到；紀錄要說得出是哪個檔、為什麼，但不抄對方給的文字。"""
    download = _download_that_fails(status)
    error = await _refuse_an_upgrade(catalog_files, None, download, ToukaException)
    assert error.code == ErrorCode.NETWORK_CONNECTION_ERROR
    [line] = [r.getMessage() for r in caplog.records if "/pkg/SKILL.md" in r.getMessage()]
    assert line.endswith(f": {why}")
    assert "elsewhere" not in caplog.text


_NO_NAME = b"---\ndescription: d\n---\n"
_BAD_ENTRIES = {
    "not pinned": ({"commit": "main"}, "commit", False),
    "repo missing": ({"repo": None}, "repo", False),
    "repo with a branch": ({"repo": "a/b/main"}, "repo", False),
    "path leaves the repo": ({"base_path": "../../../c/d/main"}, "base_path", False),
    "files without sha256": ({"files": ["SKILL.md"]}, "files[0]", False),
    "sha256 too short": ({"files": [{"path": "x", "sha256": "0"}]}, "files[0].sha256", False),
    "file leaves the skill": (
        {"files": [{"path": "../pkg/SKILL.md", "sha256": _SKILL_MD_SHA}]}, "files[0].path", False,
    ),
    "no file name": ({"files": [{"path": "", "sha256": _SKILL_MD_SHA}]}, "files[0].path", False),
    "changed content": (
        {"files": [{"path": "SKILL.md", "sha256": "0" * 64}]}, "has a different sha256", True,
    ),
    "no SKILL.md": ({"files": [{"path": "x", "sha256": _SKILL_MD_SHA}]}, "no SKILL.md", True),
    "no name": ({"files": [{"path": "SKILL.md", "sha256": _digest(_NO_NAME)}]}, "SKILL.md", True),
}


@pytest.mark.parametrize("case", _BAD_ENTRIES)
async def test_a_refused_entry_says_why_in_the_log(catalog_files, caplog, case):
    """自己加條目寫錯時，畫面只說沒有通過檢查；是哪裡不對要在紀錄裡找得到。"""
    changes, where, downloads = _BAD_ENTRIES[case]
    catalog_files([{**_real_entry("cat-refused"), **changes}])
    client = _mock_client(lambda _url: _NO_NAME if case == "no name" else _SKILL_MD)
    download = patch("src.services.skill_service.httpx.AsyncClient", return_value=client)
    with download, pytest.raises(ToukaException) as exc:
        await skill_service.install_skill_from_catalog("cat-refused")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert "reason" not in exc.value.detail
    assert any(
        "cat-refused" in r.getMessage() and where in r.getMessage() for r in caplog.records
    ), caplog.text
    assert bool(client.get.await_count) is downloads
    assert _leftovers() == []


async def test_an_absolute_file_path_is_refused(catalog_files, caplog, tmp_path):
    """要寫去的地方用測試自己的資料夾：這道檢查哪天壞了，也不會寫到別處。"""
    target = tmp_path / "SKILL.md"
    catalog_files([_real_entry("cat-absolute", {target.as_posix(): _SKILL_MD})])
    download = patch(
        "src.services.skill_service.httpx.AsyncClient",
        return_value=_mock_client(lambda _url: _SKILL_MD),
    )
    with download, pytest.raises(ToukaException) as exc:
        await skill_service.install_skill_from_catalog("cat-absolute")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert "outside the skill" in caplog.text
    assert not target.exists()


@pytest.mark.parametrize(
    "base_path, folder", [("", ""), (".", "/."), ("skills/x", "/skills/x")],
)
async def test_the_download_address_has_no_empty_part(catalog_files, base_path, folder):
    """技能放在 repo 最上層時 ``base_path`` 是空的，網址不能變成雙斜線。"""
    catalog_files([_real_entry("cat-url", {"SKILL.md": _SKILL_MD}, base_path=base_path)])
    client = _mock_client(lambda _url: _SKILL_MD)
    with patch("src.services.skill_service.httpx.AsyncClient", return_value=client):
        await skill_service.install_skill_from_catalog("cat-url")
    root = f"https://raw.githubusercontent.com/anthropics/skills/{'a' * 40}"
    client.get.assert_awaited_once_with(f"{root}{folder}/SKILL.md")


async def test_two_installs_at_the_same_time_do_not_disturb_each_other(catalog_files):
    """兩位管理員同時按安裝：各用自己的暫存，兩邊都成功，留下的檔和記錄對得起來。"""
    catalog_files([_real_entry("cat-twice")])
    client, download = _serve()
    answer = client.get.side_effect

    async def take_turns(url):
        await asyncio.sleep(0)
        return answer(url)

    client.get.side_effect = take_turns
    with download:
        both = [skill_service.install_skill_from_catalog("cat-twice") for _ in range(2)]
        assert await asyncio.gather(*both) == ["cat-twice", "cat-twice"]
    disk = _on_disk("cat-twice")
    disk.pop(".touka_source.json")
    assert _record("cat-twice")["files"] == disk
    assert set(disk) == set(_FILES)
    assert _leftovers() == []


async def test_installing_works_when_the_config_folder_is_its_own_mount(catalog_files, monkeypatch):
    """Docker 裡設定與資料是兩個掛載，改名不能跨過去：從頭到尾都要在技能資料夾裡組裝。"""
    mount = skill_service._skills_dir.resolve()
    real = Path.replace

    def replace(self, target):
        inside = [Path(p).resolve().is_relative_to(mount) for p in (self, target)]
        if inside[0] != inside[1]:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    catalog_files([_real_entry("cat-mount")])
    for _install_then_reinstall in range(2):
        with _serve()[1]:
            await skill_service.install_skill_from_catalog("cat-mount")
    assert skill_service.get_skill("cat-mount") is not None
    assert _leftovers() == []
