"""映像裡的無畫面瀏覽器：怎麼裝、誰會裝到 Playwright.

- 瀏覽器自成一層；Playwright 只有映像裝，自帶的 Node 在同一個 ``RUN`` 換成映像那一份
  （``NOTICE`` 的部分在 ``tests/lint/test_release_licensing.py``）。
- 真的開不開得起來只有 CI 的 ``container`` 工作答得出來（``tests/docker/browser_check.py``）。
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from tests.unit.test_executor_compose_security import DOCKERFILE, _dockerfile_line, _run_lines

ROOT = Path(__file__).resolve().parents[2]
MEMBERS = ("ToukaProxy", "ToukaMemory", "ToukaHeartbeat", "ToukaDispatch")
CHROMIUM = "chromium-headless-shell"


def _layers() -> list[str]:
    """每個 ``RUN`` 一行，空白收成一個."""
    return [" ".join(line.split()) for line in _run_lines()]


# ── 映像 ─────────────────────────────────────────────────────────────────────────


def test_the_browser_is_its_own_layer_after_the_programs_souls_use():
    """剛好一個套件，版本印在建置紀錄裡（安全更新庫只留最新的一份，所以不釘）."""
    layer = (
        f"apt-get update && apt-get install -y --no-install-recommends {CHROMIUM}"
        f" && dpkg-query -W {CHROMIUM} && rm -rf /var/lib/apt/lists/*"
    )
    assert [line for line in _layers() if "chrom" in line] == [layer]
    programs = _dockerfile_line(r"\bffmpeg\b.*\\$")
    browser = _dockerfile_line(rf"--no-install-recommends {CHROMIUM}\b")
    assert programs < browser < _dockerfile_line(r"^COPY --chown=appuser:appuser \. \.$")


def test_playwright_runs_on_the_node_of_the_image():
    """換 Node 和安裝在同一個 ``RUN``：分開寫，舊的那一份還會留在映像裡."""
    [install] = [line for line in _layers() if "uv sync" in line]
    assert "uv sync --locked --no-dev --group browser --package" in install
    # Playwright 裝在哪裡由 Dockerfile 自己決定：環境的位置（PATH）與基底映像的 Python 版本
    environment = re.search(r'(?m)^ENV PATH="(\S+)/bin:', DOCKERFILE)[1]
    python = re.search(r"(?m)^FROM python:(3\.\d+)-", DOCKERFILE)[1]
    driver = f"{environment}/lib/python{python}/site-packages/playwright/driver"
    assert install.endswith(f" && cd {driver} && test -f node && ln -sf /usr/local/bin/node node")
    assert [line for line in _layers() if "playwright" in line] == [install]


def test_nothing_downloads_another_browser():
    """``playwright install`` 會抓它自己的瀏覽器：映像和檢查都用 Debian 的那一個."""
    places = [ROOT / "ToukaProxy/Dockerfile", ROOT / ".github/workflows/isolation.yml"]
    places += [path for path in (ROOT / "tests/docker").iterdir() if path.is_file()]
    assert len(places) > 2
    for path in places:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"playwright\W+install\b", text), path.name


# ── 依賴 ─────────────────────────────────────────────────────────────────────────


def _toml(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def test_only_the_image_installs_playwright():
    """只在 proxy 的 ``browser`` 群組、釘死版本：開發者的 ``uv sync --all-packages`` 不會下載."""
    projects = {name: _toml(f"{name}/pyproject.toml") for name in MEMBERS}
    projects["root"] = _toml("pyproject.toml")
    declared = {
        (name, group, requirement)
        for name, document in projects.items()
        for group, requirements in {
            "": document["project"].get("dependencies", []),
            **document["project"].get("optional-dependencies", {}),
            **document.get("dependency-groups", {}),
        }.items()
        for requirement in requirements
        if "playwright" in requirement
    }
    [(name, group, requirement)] = declared
    assert (name, group) == ("ToukaProxy", "browser")
    pinned = re.fullmatch(r"playwright==(\d+\.\d+\.\d+)", requirement)
    assert pinned
    locked = {one["name"]: one["version"] for one in _toml("uv.lock")["package"]}
    assert locked["playwright"] == pinned[1]
    for document in projects.values():  # 預設就會裝的群組裡沒有它
        assert "default-groups" not in document.get("tool", {}).get("uv", {})


@pytest.mark.parametrize("member", MEMBERS)
def test_no_product_code_imports_playwright(member):
    """只有映像裝了它：產品程式一匯入，別處就起不來."""
    files = [*(ROOT / member).glob("*.py"), *(ROOT / member / "src").rglob("*.py")]
    assert files
    found = [
        path.relative_to(ROOT).as_posix()
        for path in files
        if re.search(r"(?m)^\s*(?:from|import)\s+playwright\b", path.read_text(encoding="utf-8"))
    ]
    assert found == []
