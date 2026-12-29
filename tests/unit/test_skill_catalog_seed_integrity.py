"""ADR-0074：skill_catalog.json.example 結構誠信驗證。

`.example` 為 tracked 種子（bootstrap 自癒植入、`get_catalog()` fallback、公開後同步來源）。
Phase A 可為空 `{"catalog": []}`；Phase C 充實後，每筆須過 schema、釘 40-hex commit、
授權為開源許可（避開 source-available 的文件類 skill）、files 無路徑穿越。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.services.skill_catalog_service import (
    ALLOWED_LICENSES,
    COMMIT_SHA_RE,
    SHA256_RE,
    SkillCatalogEntry,
)
from src.services.skill_service import MAX_CATALOG_FILES
from src.utils.isolation_policy import is_skill_segment

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "skill_catalog.json.example"
)
# 技能中心篩選鈕認得的分類（SkillCatalogView.tsx）；寫別的只有在「全部」才看得到。
_CATEGORIES = {"Dev", "Office", "Writing", "Creative", "Life"}


def _load_catalog() -> list[dict]:
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    return data["catalog"]


def test_example_exists_and_is_catalog():
    """skill_catalog.json.example 為 tracked 種子，須存在且 catalog 為 list。"""
    assert _EXAMPLE.exists(), "skill_catalog.json.example 應 tracked 於 repo"
    data = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(data.get("catalog"), list)


def test_each_entry_pinned_licensed_and_safe():
    """每筆（若有）過 schema、釘 40-hex commit、開源授權、files 含 64-hex sha256 且無穿越。"""
    for entry in _load_catalog():
        SkillCatalogEntry.model_validate(entry)
        assert COMMIT_SHA_RE.fullmatch(entry["commit"]), entry["id"]
        assert entry.get("license") in ALLOWED_LICENSES, entry["id"]
        for f in entry["files"]:
            path = f["path"]
            assert not path.startswith("/") and ".." not in path.split("/"), entry["id"]
            assert SHA256_RE.fullmatch(f["sha256"]), entry["id"]


def test_only_these_licenses_are_allowed():
    """禁令 55 ③：只收公認開源許可；source-available（如 anthropics 文件類）不自動散佈。"""
    assert {"Apache-2.0", "MIT", "BSD-3-Clause"} == ALLOWED_LICENSES


def test_each_entry_can_be_installed_and_recorded():
    """安裝器不會拒絕、附授權檔、記錄檔的名字沒被佔用、一個檔只列一次。"""
    catalog = _load_catalog()
    ids = [entry["id"] for entry in catalog]
    assert len(ids) == len({name.casefold() for name in ids})
    for entry in catalog:
        paths = [f["path"] for f in entry["files"]]
        assert is_skill_segment(entry["id"]), entry["id"]
        assert entry["category"] in _CATEGORIES, entry["id"]
        assert len(paths) <= MAX_CATALOG_FILES, entry["id"]
        assert len(paths) == len({path.casefold() for path in paths}), entry["id"]
        assert "SKILL.md" in paths, entry["id"]
        assert any(path.startswith("LICENSE") for path in paths), entry["id"]
        assert ".touka_source.json" not in paths, entry["id"]


def test_the_svg_redraw_skill_is_offered_at_the_reviewed_commit():
    """維護者審過、點頭的那一版；換版本要重新審，這裡會跟著紅。"""
    entry = next(e for e in _load_catalog() if e["id"] == "svg-character-redraw")
    assert entry["repo"] == "OtohaTouka/svg-character-redraw"
    assert entry["commit"] == "9b745066117a90e2e2f9a5fdfb6303ee0328f6b1"
    assert entry["base_path"] == "svg-character-redraw"
    assert (entry["category"], entry["license"], len(entry["files"])) == ("Creative", "MIT", 23)
    listed = "\n".join(sorted(f"{f['path']} {f['sha256']}" for f in entry["files"]))
    assert hashlib.sha256(listed.encode()).hexdigest() == (
        "ad9d0bf223e1644019e9437e302e407042203d57b565ceea21badc3ef94fd04b"
    )
