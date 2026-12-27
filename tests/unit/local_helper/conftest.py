"""本機小幫手的測試工具：在記憶體裡模擬 Windows 檔案系統（ADR-0312）。

CI 只有 Linux，所以規則都用這個假的檔案系統測，真 Windows 的部分另外用 skipif。
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Final

import pytest
from touka_local import versions
from touka_local.fsops import EntryInfo

from tests.support.unseen_windows import unseen_windows, windows_released

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

HERE: Final = Path(__file__).parent


@dataclass
class _Node:
    is_dir: bool
    data: bytes = b""
    mtime_ns: int = 1
    reparse: bool = False
    hidden: bool = False
    links: int = 1


def _key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


class FakeFs:
    """Windows 語意：不分大小寫、rename 到已存在的目的地會失敗。"""

    def __init__(self) -> None:
        self.nodes: dict[str, _Node] = {}
        self.names: dict[str, str] = {}
        self.renames: list[tuple[str, str]] = []
        self.fail_rename_for: set[str] = set()
        self.tick = 100

    # 測試佈置
    def add_dir(self, path: str, *, reparse: bool = False, hidden: bool = False) -> None:
        pure = PureWindowsPath(path)
        for parent in reversed(pure.parents):
            if _key(str(parent)) not in self.nodes:
                self.nodes[_key(str(parent))] = _Node(is_dir=True)
                self.names[_key(str(parent))] = str(parent)
        self.nodes[_key(path)] = _Node(is_dir=True, reparse=reparse, hidden=hidden)
        self.names[_key(path)] = str(pure)

    def add_file(
        self,
        path: str,
        data: bytes = b"x",
        *,
        reparse: bool = False,
        hidden: bool = False,
        mtime_ns: int = 1,
        links: int = 1,
    ) -> None:
        parent = str(PureWindowsPath(path).parent)
        if _key(parent) not in self.nodes:
            self.add_dir(parent)
        self.nodes[_key(path)] = _Node(
            is_dir=False, data=data, reparse=reparse, hidden=hidden, mtime_ns=mtime_ns, links=links
        )
        self.names[_key(path)] = str(PureWindowsPath(path))

    def touch(self, path: str) -> None:
        self.nodes[_key(path)].mtime_ns += 1

    def exists(self, path: str) -> bool:
        return _key(path) in self.nodes

    def data(self, path: str) -> bytes:
        return self.nodes[_key(path)].data

    # Fs 合約
    def lstat(self, path: str) -> EntryInfo | None:
        node = self.nodes.get(_key(path))
        if node is None:
            return None
        return EntryInfo(
            is_dir=node.is_dir,
            size=len(node.data),
            mtime_ns=node.mtime_ns,
            is_reparse=node.reparse,
            is_hidden=node.hidden,
            links=node.links,
        )

    def children(self, path: str) -> list[str]:
        prefix = _key(path).rstrip("\\") + "\\"
        return sorted(
            PureWindowsPath(self.names[key]).name
            for key in self.nodes
            if key.startswith(prefix) and "\\" not in key[len(prefix) :]
        )

    def mkdir(self, path: str) -> None:
        if _key(path) in self.nodes:
            raise FileExistsError(path)
        self.add_dir(path)

    def create_new(self, path: str, data: bytes) -> None:
        if _key(path) in self.nodes:
            raise FileExistsError(path)
        self.add_file(path, data, mtime_ns=self.tick)

    def read(self, path: str, limit: int) -> bytes:
        return self.nodes[_key(path)].data[:limit]

    def digest(self, path: str, size: int, beat: Any) -> str:
        beat()
        return hashlib.sha256(self.nodes[_key(path)].data[:size]).hexdigest()

    def rename(self, source: str, destination: str) -> None:
        if _key(source) in self.fail_rename_for:
            raise PermissionError(source)
        if _key(destination) in self.nodes:
            raise FileExistsError(destination)
        prefix = _key(source).rstrip("\\") + "\\"
        moved = [key for key in self.nodes if key == _key(source) or key.startswith(prefix)]
        for key in moved:
            suffix = self.names[key][len(source) :]
            new_name = destination + suffix
            self.nodes[_key(new_name)] = self.nodes.pop(key)
            self.names[_key(new_name)] = new_name
            del self.names[key]
        self.renames.append((source, destination))

    def remove_tree_for_test(self, path: str) -> None:
        prefix = _key(path).rstrip("\\") + "\\"
        for key in [k for k in self.nodes if k == _key(path) or k.startswith(prefix)]:
            del self.nodes[key]
            del self.names[key]


class FakeTrash:
    """回收桶的假實作：成功、失敗、被中止。"""

    def __init__(self, fs: FakeFs) -> None:
        self.fs = fs
        self.sent: list[str] = []
        self.outcomes: dict[str, str] = {}

    def send(self, path: str) -> str:
        outcome = self.outcomes.get(path, "ok")
        if outcome == "ok":
            self.sent.append(path)
            self.fs.remove_tree_for_test(path)
        return outcome


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, object, object]:
    """fixture 收尾時 pytest 還拿著測試的參數，所以等整個測試結束才回收視窗。

    pytest 對每個測試都會叫這裡，不只這個資料夾的。
    """
    if item.path.parent != HERE:
        return (yield)
    with windows_released():
        return (yield)


@pytest.fixture(autouse=True)
def _unseen_windows() -> Iterator[None]:
    """每個測試開的視窗桌面上都看不到；比測試自己的 fixture 晚收，漏關的由它關掉。"""
    with unseen_windows():
        yield


@pytest.fixture(autouse=True)
def _no_real_identities(monkeypatch: pytest.MonkeyPatch) -> None:
    """測試不建也不刪真的 AppContainer 身分（ADR-0353 PR 4b），不建桌面、不改 WinSta0、不在籠子裡開
    程式（PR 4c-2）；那是 Owner 同意的實測才做的事。"""
    if sys.platform != "win32":
        return

    def never(_self: object, *given: object) -> str:
        raise AssertionError(given)

    for work in (
        "cage_api.WindowsCageApi.create_identity",
        "cage_api.WindowsCageApi.delete_identity",
        "cage_launch_api.WindowsLaunchApi.make_desk",
        "cage_launch_api.WindowsLaunchApi.set_station_security",
        "cage_launch_api.WindowsLaunchApi.start",
    ):
        monkeypatch.setattr(f"touka_local.{work}", never)


@pytest.fixture
def fs() -> FakeFs:
    return FakeFs()


@pytest.fixture
def trash(fs: FakeFs) -> FakeTrash:
    return FakeTrash(fs)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


class VersionMaker:
    """在假的小幫手資料夾裡放版本資料夾、寫指標（ADR-0358）。內容不同，名稱就不同。"""

    FILES = ("__init__.py", "app.py", "fsops.py", "versions.py")

    def __init__(self, helper: Path) -> None:
        self.helper = helper

    def manifest(self, contents: dict[str, bytes], /, **fields: object) -> dict[str, object]:
        return {
            "layout": versions.LAYOUT,
            "state_format": 1,
            "security_level": 1,
            "protocol": 5,
            "version": "0.9.0",
            "python": "3.14.10",
            "python_sha256": "ab" * 32,
            "launcher_sha256": "cd" * 32,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()},
            **fields,
        }

    def contents(self, marker: str) -> dict[str, bytes]:
        return {f"touka_local/{name}": f"# {marker} {name}\n".encode() for name in self.FILES}

    def add(self, marker: str = "a", **fields: object) -> str:
        """放好一個完整的版本，回傳它的指紋。"""
        files = self.contents(marker)
        data = json.dumps(self.manifest(files, **fields)).encode()
        digest = hashlib.sha256(data).hexdigest()
        folder = self.helper / versions.folder_name(digest)
        for name, content in {**files, versions.MANIFEST_FILE: data}.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return digest

    def point(self, current: str, previous: str | None = None) -> None:
        text = versions.pointer_text(versions.Pointer(current, previous))
        (self.helper / versions.POINTER_FILE).write_text(text, encoding="utf-8")


@pytest.fixture
def maker(tmp_path: Path) -> VersionMaker:
    helper = tmp_path / "helper"
    helper.mkdir()
    return VersionMaker(helper)
