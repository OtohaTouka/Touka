"""單獨先匯入主迴圈一帶的模組也不會循環匯入失敗（ADR-0369）.

測試行程由 ``conftest`` 先匯入 ``src.main``，循環匯入會被它的匯入順序蓋住；Docker 裡改一處匯入
順序就可能起不來。這裡只解析原始碼、模擬匯入順序（不匯入專案，禁令 63）：``from M import name``
執行時 ``M`` 還在初始化、``name`` 也還沒定義，就是執行期的 ``ImportError``。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PROXY = Path(__file__).resolve().parents[2] / "ToukaProxy"
ENTRIES = (
    "src.handlers.react_core",
    "src.services.compactor",
    "src.tools.subagent_tools",
    "src.services.sns_gateway",
    "src.handlers.claude_handler",
    "src.main",
)


def _path(module: str) -> Path | None:
    base = PROXY.joinpath(*module.split("."))
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return base.with_suffix(".py") if base.with_suffix(".py").is_file() else None


def _top(body: list[ast.stmt]):
    for node in body:
        if isinstance(node, ast.If):
            name = getattr(node.test, "id", None) or getattr(node.test, "attr", None)
            if name != "TYPE_CHECKING":
                yield from _top(node.body)
            yield from _top(node.orelse)
        elif isinstance(node, ast.Try):
            yield from _top(node.body)
            for handler in node.handlers:
                yield from _top(handler.body)
            yield from _top(node.orelse)
            yield from _top(node.finalbody)
        else:
            yield node


def _bound(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {node.name}
    if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return set()


class _Importer:
    def __init__(self) -> None:
        self.state: dict[str, str] = {}
        self.defined: dict[str, set[str]] = {}
        self.problems: list[str] = []

    def load(self, module: str) -> None:
        path = _path(module)
        if module in self.state or path is None:
            return
        if "." in module:
            self.load(module.rsplit(".", 1)[0])
            if module in self.state:
                return
        self.state[module], self.defined[module] = "running", set()
        package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
        for node in _top(ast.parse(path.read_text(encoding="utf-8")).body):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "src":
                        self.load(alias.name)
                    self.defined[module].add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                self._from(module, package, node)
            else:
                self.defined[module] |= _bound(node)
        self.state[module] = "done"

    def _from(self, module: str, package: str, node: ast.ImportFrom) -> None:
        if node.level:
            parts = package.split(".")[: len(package.split(".")) - node.level + 1]
            target = ".".join(parts + ([node.module] if node.module else []))
        else:
            target = node.module or ""
        names = [alias.asname or alias.name for alias in node.names]
        if target.split(".")[0] == "src":
            self.load(target)
            for alias in node.names:
                if _path(f"{target}.{alias.name}") is not None:
                    self.load(f"{target}.{alias.name}")
                elif self.state.get(target) == "running" and alias.name not in self.defined.get(
                    target, set()
                ):
                    self.problems.append(
                        f"{module}:{node.lineno} from {target} import {alias.name}"
                    )
        self.defined[module].update(names)


@pytest.mark.parametrize("entry", ENTRIES)
def test_importing_first_does_not_hit_a_partially_initialized_module(entry: str):
    importer = _Importer()
    importer.load(entry)
    assert importer.state.get(entry) == "done"
    assert importer.problems == []


def test_the_simulation_catches_a_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "a.py").write_text("from src.b import B\n\ndef A():\n    pass\n", encoding="utf-8")
    (src / "b.py").write_text("from src.a import A\n\nB = 1\n", encoding="utf-8")
    monkeypatch.setitem(globals(), "PROXY", tmp_path)
    importer = _Importer()
    importer.load("src.a")
    assert importer.problems == ["src.b:1 from src.a import A"]
