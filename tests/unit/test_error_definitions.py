"""Unit tests for verifying system error configurations."""

import importlib.util
import json
from pathlib import Path

import pytest
from src import config
from src.config import PROXY_ROOT
from src.core import exceptions


def test_errors_json_ids_are_unique():
    """驗證 tracked 出貨範本的全部錯誤碼 id 唯一，不讀 runtime 覆寫。"""
    errors_json_path = (
        Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "errors.json.example"
    )
    assert errors_json_path.exists(), f"errors.json not found at {errors_json_path}"

    with errors_json_path.open(encoding="utf-8") as f:
        errors = json.load(f)

    ids = []
    duplicates = {}
    for key, val in errors.items():
        err_id = val.get("id")
        if err_id in ids:
            duplicates[err_id] = duplicates.get(err_id, [])
            if key not in duplicates[err_id]:
                duplicates[err_id].append(key)
        else:
            ids.append(err_id)

    # 找出與當前 err_id 重複的其他 key
    for err_id, keys in duplicates.items():
        # 把原本第一次出現的 key 也找出來
        first_key = next(k for k, v in errors.items() if v.get("id") == err_id and k not in keys)
        keys.insert(0, first_key)

    assert not duplicates, f"偵測到重複的錯誤碼 ID (SSOT 衝突)！\n重複詳情：{duplicates}"


def test_duplicate_error_ids_still_fail(monkeypatch):
    """Changing the input to the shipped template must retain the duplicate check."""
    monkeypatch.setattr(json, "load", lambda _stream: {"FIRST": {"id": 7}, "SECOND": {"id": 7}})
    with pytest.raises(AssertionError, match="重複的錯誤碼 ID"):
        test_errors_json_ids_are_unique()


_EXAMPLE = PROXY_ROOT / "config" / "errors.json.example"


def test_shipped_list_is_the_same_as_the_template():
    """程式旁邊那份由 sync_errors.py 從範本產生；忘了重跑會紅。"""
    shipped = exceptions.SHIPPED_ERRORS_PATH.read_text(encoding="utf-8")
    assert json.loads(shipped) == json.loads(_EXAMPLE.read_text(encoding="utf-8"))


def test_shipped_list_is_not_in_the_settings_folder():
    """GHCR 的設定資料夾是 volume，換映像不會更新；放在裡面就會讀到舊版的清單。"""
    assert not exceptions.SHIPPED_ERRORS_PATH.is_relative_to(PROXY_ROOT / "config")


def test_settings_from_an_older_version_still_have_every_new_code(tmp_path, monkeypatch):
    """0.1.5 的設定資料夾少了 40 個碼；新版載入時就要用到，少一個就整個起不來。"""
    template = json.loads(_EXAMPLE.read_text(encoding="utf-8"))
    settings = tmp_path / "config"
    settings.mkdir()
    for name in ("errors.json", "errors.json.example"):
        older = json.dumps({"SYSTEM_ERROR": template["SYSTEM_ERROR"]})
        (settings / name).write_text(older, encoding="utf-8")
    monkeypatch.setattr(config, "PROXY_ROOT", tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", settings)
    spec = importlib.util.spec_from_file_location("upgraded_exceptions", exceptions.__file__)
    upgraded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upgraded)
    assert {code.value for code in upgraded.ErrorCode} == set(template)
