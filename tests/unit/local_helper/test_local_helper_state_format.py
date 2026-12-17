"""小幫手存在磁碟上的紀錄，和 ``STATE_FORMAT`` 一起釘住（ADR-0358）。

兩個版本的 ``STATE_FORMAT`` 相同，人就能按「換回上一版」直接互換。所以這裡任何一項變了，先想：
**舊版遇到新版留下的東西，會不會讀不懂、不處理或收不乾淨？** 包括欄位、同一個值換了意思、
資料夾的權限、系統設定。會的話把 ``touka_local/__init__.py`` 的 ``STATE_FORMAT`` 加一，再更新這裡。
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import fields
from pathlib import Path

from touka_local import STATE_FORMAT, exec_records, lease, operations, settings, update_choices
from touka_local.executable_scan import AutoRunItem

PACKAGE = Path(__file__).resolve().parents[3] / "ToukaLocal" / "touka_local"
WRITERS = {"durable_write_text", "durable_replace_text"}

# 寫紀錄的每一個函式 → 內容的指紋（不含說明與註解）。多一個、少一個、寫的東西變了都會紅
_WRITTEN: dict[str, str] = {
    "exec_records.py:ExecRecords._write": "eb6defee6a3a1c13",
    "exec_records.py:ExecRecords.save_baseline": "7d0631d503f25c15",
    "grants.py:GrantBook._commit": "93bb82cd2203e94c",
    "lease.py:LeaseBook._flush": "d223c1c80059a57d",
    "operations.py:Operations._write_journal": "7ca7f06cb648cf11",
    "rollback.py:VersionBook._point_to": "69648841ec019832",
    "settings.py:save_settings": "6964949009beb621",
    "settings.py:save_decision_key": "ff3e312d02d8fa3f",
    "settings.py:save_mode_following": "8967a9d5b446606e",
    "settings.py:save_mode_reset": "2ef031fadf1340d2",
    "update_choices.py:UpdateChoices._save": "d0e7bb20a5362620",
}
# 不直接寫檔，但決定寫進去什麼
_SHAPES: dict[str, str] = {
    "grants.py:_entry": "2d3ab05f7f4ce1cd",
    "lease.py:_text_for": "7701d84c3438a170",
    "operations.py:Operations._new_journal": "cf7472e6680f3a33",
    "operations.py:Operations.apply": "3819f3769037adce",
    "operations.py:Operations._run_item": "a14a564a235591e4",
    "operations.py:Operations.undo": "373e823961846f71",
    "../install.py:update_settings": "a02c330943dbb25b",
}
_NAMES = {
    "state format": 1,
    "settings": "settings.json",
    "grants": "grants.json",
    "key": "decision_key",
    "following": "mode_following.json",
    "reset": "mode_reset.json",
    "lease": ("lease.json", 3),
    "revoked": ("exec_revoked.json", 1),
    "baselines": ("exec_baseline", 1),
    "journal": ".json",
    "update": "update.json",
}


def _functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef]]:
    found = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            found.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            inner = [item for item in node.body if isinstance(item, ast.FunctionDef)]
            found += [(f"{node.name}.{item.name}", item) for item in inner]
    return found


def _digest(source: str, function: ast.FunctionDef) -> str:
    """說明、註解與換行不算；引數與內容算。"""
    body = function.body[1:] if ast.get_docstring(function) is not None else function.body
    parts = [ast.unparse(function.args)]
    for node in body:
        lines = (ast.get_source_segment(source, node) or "").splitlines()
        parts += [line.strip() for line in lines if not line.strip().startswith("#")]
    return hashlib.sha256("".join(parts).replace(" ", "").encode()).hexdigest()[:16]


def _names_in(node: ast.AST) -> set[str]:
    names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
    return names | {item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)}


def _writers() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name == "fsops.py":
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = _functions(tree)
        for name, function in functions:
            # 當成值傳出去也算，不只看呼叫
            if WRITERS & _names_in(function):
                found[f"{path.name}:{name}"] = _digest(source, function)
        outside = ast.Module([n for n in tree.body if not _holds_functions(n)], [])
        assert not WRITERS & _names_in(outside), f"{path.name} 在函式外面寫檔"
    return found


def _holds_functions(node: ast.stmt) -> bool:
    return isinstance(node, ast.FunctionDef | ast.ClassDef | ast.Import | ast.ImportFrom)


def _shape(where: str) -> str:
    file, name = where.split(":")
    source = (PACKAGE / file).read_text(encoding="utf-8")
    return _digest(source, dict(_functions(ast.parse(source)))[name])


def test_what_the_baseline_rows_hold() -> None:
    """``save_baseline`` 用 ``asdict``：多一個欄位，檔案就多一欄。"""
    assert [field.name for field in fields(AutoRunItem)] == [
        "rel",
        "dir",
        "size",
        "mtime_ns",
        "sha256",
    ]


def test_every_place_that_writes_a_record_is_known() -> None:
    assert _writers() == _WRITTEN


def test_what_goes_into_a_record_is_known() -> None:
    assert {where: _shape(where) for where in _SHAPES} == _SHAPES


def test_the_names_and_formats_are_known() -> None:
    # app.py 要 tkinter，Linux CI 沒有：看原始碼
    main = (PACKAGE / "app.py").read_text(encoding="utf-8")
    for name in ("settings.json", "grants.json", "journal", "exec"):
        assert f'"{name}"' in main
    assert {
        "state format": STATE_FORMAT,
        "settings": "settings.json",
        "grants": "grants.json",
        "key": settings.DECISION_KEY_FILE,
        "following": settings.MODE_FOLLOWING_FILE,
        "reset": settings.MODE_RESET_FILE,
        "lease": (lease.LEASE_FILE, lease._FORMAT),
        "revoked": (exec_records.REVOKED_FILE, exec_records._FORMAT),
        "baselines": (exec_records.BASELINE_FOLDER, exec_records._FORMAT),
        "journal": operations._JOURNAL_SUFFIX,
        "update": update_choices.UPDATE_FILE,
    } == _NAMES


def test_a_changed_meaning_is_noticed() -> None:
    """``acl_applied`` 從 false 變成 true 時，欄位沒變，意思變了。"""
    source = (PACKAGE / "exec_records.py").read_text(encoding="utf-8")
    assert source.count('"acl_applied": False') == 1
    changed = source.replace('"acl_applied": False', '"acl_applied": True')
    name = "ExecRecords.save_baseline"
    before = _digest(source, dict(_functions(ast.parse(source)))[name])
    assert _digest(changed, dict(_functions(ast.parse(changed)))[name]) != before


def test_notes_and_layout_are_not_changes() -> None:
    one = 'def f(a):\n    """x"""\n    # note\n    return {"a": a}\n'
    two = 'def f(a):\n    return {\n        "a": a}\n'
    digests = {_digest(s, dict(_functions(ast.parse(s)))["f"]) for s in (one, two)}
    assert len(digests) == 1
