"""ADR-0074：SkillCatalogService 的目錄（範本＋這台自己的）與 entry schema 測試。"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.services.identity_router import get_verified_identity
from src.services.skill_catalog_service import (
    CatalogFile,
    SkillCatalogEntry,
    SkillCatalogService,
)

from tests.support.skill_catalogs import empty_config_catalogs, put_catalogs

_VALID_ENTRY: dict = {
    "id": "skill-creator",
    "name": "Skill Creator",
    "category": "Dev",
    "description": "Build new skills.",
    "repo": "anthropics/skills",
    "commit": "a" * 40,
    "base_path": "skills/skill-creator",
    "files": [{"path": "SKILL.md", "sha256": "a" * 64}],
    "author": "Anthropic",
    "license": "Apache-2.0",
}


# 目錄檔放在測試自己的資料夾，經真的 ResourceManager 讀（ADR-0293 T3：不換掉 resource_manager）
def test_get_catalog_reads_from_json(tmp_path):
    catalog = tmp_path / "skill_catalog.json"
    catalog.write_text(json.dumps({"catalog": [_VALID_ENTRY]}), encoding="utf-8")
    svc = SkillCatalogService(catalog_path=str(catalog))
    assert svc.get_catalog() == [_VALID_ENTRY]


def test_get_catalog_falls_back_to_example(tmp_path):
    catalog = tmp_path / "skill_catalog.json"
    seed = tmp_path / "skill_catalog.json.example"
    seed.write_text(json.dumps({"catalog": [_VALID_ENTRY]}), encoding="utf-8")
    svc = SkillCatalogService(catalog_path=str(catalog))
    assert svc.get_catalog() == [_VALID_ENTRY]


def test_get_catalog_empty_when_both_missing(tmp_path):
    svc = SkillCatalogService(catalog_path=str(tmp_path / "skill_catalog.json"))
    assert svc.get_catalog() == []


def _entry(skill_id, **changes):
    return {**_VALID_ENTRY, "id": skill_id, **changes}


def _put(folder, *, template=None, local=None):
    put_catalogs(folder, template=template, local=local)
    return SkillCatalogService(catalog_path=str(folder / "skill_catalog.json"))


def test_an_updated_template_shows_up_next_to_the_old_local_catalog(tmp_path):
    """已裝好的 Touka 留著第一次啟動時複製的舊目錄：範本新加的看得到、換了版本的用範本的。"""
    pinned, moved = _entry("same", commit="b" * 40), _entry("same", commit="a" * 40)
    added, mine = _entry("added"), _entry("mine")
    svc = _put(tmp_path, template=[added, pinned], local=[mine, moved])
    assert svc.get_catalog() == [added, pinned, mine]


def test_an_entry_the_template_withdrew_stays_on_this_machine(tmp_path):
    svc = _put(tmp_path, template=[_entry("kept")], local=[_entry("withdrawn"), _entry("kept")])
    assert [e["id"] for e in svc.get_catalog()] == ["kept", "withdrawn"]


def test_ids_are_compared_exactly(tmp_path):
    svc = _put(tmp_path, template=[_entry("same")], local=[_entry("Same")])
    assert [e["id"] for e in svc.get_catalog()] == ["same", "Same"]


def test_items_that_are_not_objects_are_skipped(tmp_path):
    odd = _entry(["not", "a", "name"])
    svc = _put(tmp_path, template=["x", _entry("a")], local=[None, odd, _entry("a")])
    assert svc.get_catalog() == [_entry("a"), odd]


@pytest.mark.parametrize(
    "local",
    [
        "{", "[]", "[1]", "3", '"catalog"', "null", "{}", '{"catalog": {}}', '{"catalog": []}',
        "\ud800",
    ],
)
def test_a_broken_local_catalog_leaves_the_template(tmp_path, local):
    svc = _put(tmp_path, template=[_entry("a")])
    (tmp_path / "skill_catalog.json").write_bytes(local.encode("utf-8", "surrogatepass"))
    assert svc.get_catalog() == [_entry("a")]


BROKEN_TEMPLATES = {
    "not json": ('{"catalog": [', "line 1, column 14"),
    "top level": ("[]", "top level"),
    "misspelled": ('{"catalogue": []}', "catalog"),
    "not a list": ('{"catalog": {}}', "catalog"),
}


@pytest.mark.parametrize("name", BROKEN_TEMPLATES)
def test_a_broken_template_gives_no_catalog_at_all(tmp_path, name):
    """不知道哪些 id 該以範本為準時，不能退到這台的目錄。"""
    text, where = BROKEN_TEMPLATES[name]
    svc = _put(tmp_path, template=text, local=[_entry("mine")])
    with pytest.raises(ToukaException) as exc:
        svc.get_catalog()
    assert exc.value.code == ErrorCode.CONFIG_UNREADABLE
    problem = exc.value.detail
    assert (problem["file"], problem["where"]) == ("skill_catalog.json.example", where)


def test_a_template_that_cannot_be_read_right_now_gives_no_catalog(tmp_path, monkeypatch):
    svc = _put(tmp_path, template=[_entry("a")], local=[_entry("mine")])

    def locked(path, *_args, **_kwargs):
        raise PermissionError(path)

    monkeypatch.setattr("src.utils.config_document.resource_manager.read_file_text", locked)
    with pytest.raises(ToukaException) as exc:
        svc.get_catalog()
    assert exc.value.code == ErrorCode.PERSISTENCE_ERROR


def test_reading_the_catalog_writes_nothing(tmp_path):
    svc = _put(tmp_path, template=[_entry("a")], local=[_entry("a", commit="b" * 40)])

    def seen():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.iterdir()}

    before = seen()
    assert svc.get_catalog()
    assert seen() == before


@pytest.fixture
def config_catalogs():
    """端點讀的是設定資料夾裡的兩份。"""
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="AdminUser", role="admin", is_human=True
    )
    with empty_config_catalogs() as folder:
        yield folder
    app.dependency_overrides.clear()


def test_the_catalog_endpoint_shows_the_merged_list(config_catalogs):
    _put(config_catalogs, template=[_entry("added")], local=[_entry("mine")])
    response = TestClient(app).get("/v1/skills/catalog")
    assert response.status_code == 200, response.text
    assert [e["id"] for e in response.json()["catalog"]] == ["added", "mine"]


def test_the_catalog_endpoint_says_which_file_is_broken(config_catalogs):
    _put(config_catalogs, template="{", local=[_entry("mine")])
    response = TestClient(app).get("/v1/skills/catalog")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "CONFIG_UNREADABLE"
    assert detail["file"] == "skill_catalog.json.example"
    assert detail["where"].startswith("line 1")


def test_entry_validates_minimal_fields():
    entry = SkillCatalogEntry.model_validate(_VALID_ENTRY)
    assert entry.id == "skill-creator"
    assert entry.files[0].path == "SKILL.md"
    assert entry.files[0].sha256 == "a" * 64
    assert entry.license == "Apache-2.0"


def test_entry_rejects_missing_required_field():
    bad = {k: v for k, v in _VALID_ENTRY.items() if k != "repo"}
    with pytest.raises(ValidationError):
        SkillCatalogEntry.model_validate(bad)


_OUTSIDE_THE_PIN = [
    {"repo": "owner"}, {"repo": "owner/name/main"}, {"repo": "../name"}, {"repo": "owner/.."},
    {"repo": "owner/name?x"}, {"repo": "https://example.com/owner"}, {"repo": ""},
    {"repo": "owner/."},
    {"base_path": ".."}, {"base_path": "../../../other/name/main"}, {"base_path": "a/%2e%2e/b"},
    {"base_path": "..\\..\\x"}, {"base_path": "skills\test"}, {"base_path": "a\x00"},
    *({"files": [{"path": path, "sha256": "a" * 64}]} for path in ("../x/SKILL.md", "%2e%2e/x")),
]


@pytest.mark.parametrize("changes", _OUTSIDE_THE_PIN, ids=str)
def test_entry_rejects_an_address_outside_the_pinned_commit(changes):
    """不然實際下載的 repo 或分支，會和畫面、記錄寫的不同。"""
    with pytest.raises(ValidationError):
        SkillCatalogEntry.model_validate({**_VALID_ENTRY, **changes})


@pytest.mark.parametrize("changes", [
    {"base_path": ""}, {"base_path": "skills/.curated/x"}, {"base_path": "a..b"},
    {"base_path": "."}, {"base_path": "./skills/x"}, {"base_path": "skills/x/."},
    {"files": [{"path": "./assets/a..b", "sha256": "a" * 64}]},
    {"repo": "Owner-1/name_2.x"}, {"repo": "owner/.github"},
], ids=str)
def test_entry_accepts_ordinary_addresses(changes):
    assert SkillCatalogEntry.model_validate({**_VALID_ENTRY, **changes})


@pytest.mark.parametrize("path", ["", ".", "./", "/"])
def test_entry_rejects_a_path_that_names_no_file(path):
    with pytest.raises(ValidationError):
        CatalogFile.model_validate({"path": path, "sha256": "a" * 64})


def test_entry_rejects_bad_sha256():
    bad = {**_VALID_ENTRY, "files": [{"path": "SKILL.md", "sha256": "not-64-hex"}]}
    with pytest.raises(ValidationError):
        SkillCatalogEntry.model_validate(bad)
