"""SkillCatalogService — 真技能策展目錄的讀取 (SSOT: skill_catalog.json.example)。

ADR-0074：探索中心「真技能目錄」的清單來源。每筆描述一個已審的能力型 .skill：
``repo`` + 釘 40-hex ``commit`` + ``base_path`` + 確切 ``files``；安裝時逐檔從
``raw.githubusercontent.com``（已在 allowlist、不可變）抓取，runtime 零 api.github.com。

目錄＝範本（``config/skill_catalog.json.example``，跟著版本更新）＋這台自己的
（``config/skill_catalog.json``）裡範本沒有的 id；同 id 以範本為準。讀的時候合併，不寫回。
實際安裝/驗證在 SkillService 邊界。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from src.config import get_config_dir
from src.services.resource_manager import resource_manager
from src.utils import config_document

logger = logging.getLogger(__name__)

# 禁令 55 ③：只裝這三種開源授權（安裝邊界強制）。
ALLOWED_LICENSES = frozenset({"Apache-2.0", "MIT", "BSD-3-Clause"})
# 釘版守則：commit 必須為 40-hex（非 branch ref）→ 來源不可變（安裝邊界強制）。
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# 內容完整性：每檔釘 sha256（64-hex）→ 安裝時逐檔比對下載內容（防 GitHub 被黑/MITM/損毀）。
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _stays_put(v: str) -> str:
    """不能往上走：下載到的要和畫面、記錄寫的同一個版本。

    ``%`` 與反斜線對方可能會解開或當成斜線，控制字元送不出去，也都不收。
    """
    if re.search(r"[%\\\x00-\x1f\x7f]", v) or ".." in v.split("/"):
        msg = "must not contain '..' segments, '%', backslashes or control characters"
        raise ValueError(msg)
    return v


class CatalogFile(BaseModel):
    """策展真技能的單一檔案：相對路徑 ＋ 釘 sha256（安裝時逐檔內容驗證）。"""

    path: str
    sha256: str

    @field_validator("path")
    @classmethod
    def _check_path(cls, v: str) -> str:
        if set(v.split("/")) <= {"", "."}:
            msg = "must name a file"
            raise ValueError(msg)
        return _stays_put(v)

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, v: str) -> str:
        if not SHA256_RE.fullmatch(v):
            msg = "sha256 must be 64 lowercase hex chars"
            raise ValueError(msg)
        return v


class SkillCatalogEntry(BaseModel):
    """單筆策展真技能的結構 schema（安裝邊界 model_validate 用）。"""

    id: str
    name: str
    category: str
    description: str
    repo: str = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    commit: str
    base_path: str
    files: list[CatalogFile]
    author: str = "Community"
    license: str = "Unknown"

    @field_validator("repo")
    @classmethod
    def _check_repo(cls, v: str) -> str:
        if {".", ".."} & set(v.split("/")):
            msg = "must be owner/name"
            raise ValueError(msg)
        return v

    @field_validator("base_path")
    @classmethod
    def _check_base_path(cls, v: str) -> str:
        return _stays_put(v)


def _check_shape(document: dict[str, Any]) -> None:
    config_document.require_any_key(document, ("catalog",))
    if not isinstance(document.get("catalog", []), list):
        raise config_document.BadShapeError("catalog")


class SkillCatalogService:
    """真技能策展目錄讀取 (SSOT: skill_catalog.json.example)。"""

    def __init__(self, catalog_path: str | None = None) -> None:
        self.catalog_path = catalog_path or str(get_config_dir() / "skill_catalog.json")

    def get_template_entries(self) -> list[dict[str, Any]]:
        """範本的條目；沒有這個檔是空的，讀不懂或暫時讀不到時丟例外。"""
        document = config_document.read_for_update(f"{self.catalog_path}.example", _check_shape)
        return [entry for entry in document.get("catalog", []) if isinstance(entry, dict)]

    def _local_entries(self) -> list[dict[str, Any]]:
        """這台自己的條目；讀不到、形狀不對當成沒有（範本照樣能用）。"""
        document = resource_manager.read_json(self.catalog_path)
        entries = document.get("catalog") if isinstance(document, dict) else None
        if isinstance(entries, list):
            return [entry for entry in entries if isinstance(entry, dict)]
        if document is not None:
            logger.warning("Ignoring %s: it has no catalog list.", self.catalog_path)
        return []

    def get_catalog(self) -> list[dict[str, Any]]:
        """範本的條目，加上這台才有的 id。

        範本壞掉時整份不給：不知道哪些 id 該以範本為準，退到這台的就是放寬。
        """
        template = self.get_template_entries()
        curated = [entry.get("id") for entry in template]
        return template + [e for e in self._local_entries() if e.get("id") not in curated]
