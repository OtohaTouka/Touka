"""可以跑程式的資料夾不能放的位置（ADR-0353 PR 3b）.

籠子可以在可以跑程式的資料夾裡放 PowerShell 設定檔、git 設定、和常用程式同名的檔案；資料夾若
是你的身分會自動讀或執行的位置，你下次開 PowerShell 或跑 git 就會中招。所以這些位置本身、
裡面、上層都不行：

- 使用者資料夾的上一層（放所有使用者資料夾的地方），以及已知資料夾
  （桌面、文件、下載…、啟動、公用）。
- 工具會自動讀的環境變數（PATH、PSModulePath、PYTHONPATH、HOME、GIT_CONFIG_GLOBAL…，
  行程、HKCU、HKLM 都讀）。
- PowerShell 設定檔與 git 設定檔實際所在的資料夾（可能用連結放在別處）。
- 呼叫的人另外給的位置（小幫手自己、它用的 Python、Touka 資料夾、系統資料夾、Docker 掛載）。

每一項都比原寫法與實際位置（解開 junction、符號連結、短檔名、subst）；還不存在的，解析最近
存在的上層再接回去。任何一項讀不到或解不開（含懸空的連結）就整個拒絕。要開放的資料夾本身
也必須就是它的實際位置。每次判斷都重新讀：PATH 之類會變。來源都可以注入，Linux 上的測試用
假的；真的實作在 ``winapi.py``。
"""

from __future__ import annotations

import ntpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.paths import anchor_of, is_plain_absolute, join, related, same_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

# SHGetKnownFolderPath 要查的已知資料夾（名稱對應的 FOLDERID 在 winapi.py）
KNOWN_FOLDERS: Final = (
    "Desktop",
    "Documents",
    "Downloads",
    "Pictures",
    "Music",
    "Videos",
    "OneDrive",
    "Startup",
    "CommonStartup",
    "Public",
    "PublicDesktop",
)
# 值是一個資料夾、一個檔案、或用分號隔開的清單
_FOLDER_VARIABLES: Final = (
    "HOME",
    "XDG_CONFIG_HOME",
    "GIT_EXEC_PATH",
    "GIT_TEMPLATE_DIR",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "TEMP",
    "TMP",
)
_FILE_VARIABLES: Final = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "PYTHONSTARTUP")
_LIST_VARIABLES: Final = ("PATH", "PSModulePath", "PYTHONPATH", "NODE_PATH")
# 讀不到時說是哪一項，最多這麼多字（整段 PATH 可能上千字）
_DETAIL_CHARS: Final = 200
_LONG_PREFIXES: Final = ("\\\\?\\", "\\\\.\\")
_POWERSHELL_PROFILES: Final = (
    ("WindowsPowerShell", "profile.ps1"),
    ("WindowsPowerShell", "Microsoft.PowerShell_profile.ps1"),
    ("PowerShell", "profile.ps1"),
    ("PowerShell", "Microsoft.PowerShell_profile.ps1"),
)
_UNEXPANDED: Final = "%"


@dataclass(frozen=True)
class LocationSources:
    """位置的來源。

    - ``known_folder``：已知資料夾登記的路徑；這台電腦沒有就回 None，讀取出錯丟 ``OSError``。
    - ``registry_values``：某個環境變數在 HKCU、HKLM 的原文（還沒展開，沒有就是空字串）。
    - ``environment``：這個程式自己的環境變數（名稱不分大小寫比對）。
    - ``expand``：展開 ``%VAR%``；出錯丟 ``OSError``。
    - ``keeps_permissions``：這顆磁碟記不記得住權限；讀取出錯丟 ``OSError``。
    - ``resolve``：實際位置（解開連結與短檔名）；不存在回 None，其他錯誤丟 ``OSError``。
    """

    user_profile: str
    known_folder: Callable[[str], str | None]
    registry_values: Callable[[str], list[str]]
    environment: Callable[[], Mapping[str, str]]
    expand: Callable[[str], str]
    resolve: Callable[[str], str | None]
    profile_children: Callable[[], list[str]]
    is_reparse: Callable[[str], bool]
    keeps_permissions: Callable[[str], bool]


class ExecLocations:
    """``GrantBook`` 的 ``exec_locations``：不合規則丟 ``Refused``。"""

    def __init__(self, sources: LocationSources) -> None:
        self._sources = sources

    def __call__(self, path: str, also: Sequence[str] = ()) -> None:
        """``path`` 能不能開放成可以跑程式；``also`` 是另外要擋的位置（也比實際位置）。"""
        try:
            blocked = self.blocked()
            for place in also:
                blocked += self._with_real(place)
            real = self._real(path)
            keeps = self._sources.keeps_permissions(anchor_of(path))
        except OSError as exc:
            # 說是哪一項讀不到，人才知道要修哪裡（例如 PATH 裡拔掉的隨身碟）
            where = exc.filename or next((a for a in exc.args if isinstance(a, str)), "")
            raise Refused("locations_unreadable", str(where)[:_DETAIL_CHARS]) from exc
        # subst 磁碟代號這類別名：字串比不出來在哪裡，只收實際位置本身
        if real is None or not same_path(real, path):
            raise Refused("not_real_place")
        if any(related(path, place) for place in blocked):
            raise Refused("exec_location")
        if not keeps:
            raise Refused("no_permissions")

    def blocked(self) -> list[str]:
        """這次要擋的全部位置（原寫法與實際位置）。讀不到丟 ``OSError``。"""
        src = self._sources
        places: list[str] = []
        profile = src.user_profile
        places += self._with_real(ntpath.dirname(profile))
        places += self._with_real(profile)
        for name in KNOWN_FOLDERS:
            registered = src.known_folder(name)
            if registered:
                places += self._with_real(registered)
        for child in src.profile_children():
            full = join(profile, child)
            if src.is_reparse(full):
                places += self._with_real(full)
        env = {name.casefold(): value for name, value in src.environment().items()}
        for name in _LIST_VARIABLES:
            for raw in self._values(env, name):
                places += self._list_places(raw)
        for name in _FOLDER_VARIABLES:
            for raw in self._values(env, name):
                places += self._with_real(self._expanded(raw))
        for name in _FILE_VARIABLES:
            for raw in self._values(env, name):
                places += self._with_real(ntpath.dirname(self._expanded(raw)))
        for config in self._config_files(env):
            real = self._real(config)
            if real is not None and not same_path(real, config):
                places += self._with_real(ntpath.dirname(real))
        return [p for p in places if is_plain_absolute(p)]

    def _values(self, env: Mapping[str, str], name: str) -> list[str]:
        """這個程式自己的值，加上登錄（HKCU、HKLM）的原文；空的不算。"""
        found = [env.get(name.casefold(), ""), *self._sources.registry_values(name)]
        return [value for value in found if value.strip()]

    def _config_files(self, env: Mapping[str, str]) -> Iterable[str]:
        """你的身分一啟動就會讀的設定檔；它們可能用連結放在別的地方。"""
        src = self._sources
        profile = src.user_profile
        documents = src.known_folder("Documents") or join(profile, "Documents")
        for folder, name in _POWERSHELL_PROFILES:
            yield join(documents, folder, name)
        yield join(profile, ".gitconfig")
        homes = [self._expanded(v) for v in self._values(env, "XDG_CONFIG_HOME")]
        for base in homes or [join(profile, ".config")]:
            yield join(base, "git", "config")

    def _list_places(self, raw: str) -> list[str]:
        """先展開再切（和 Windows 一樣）：變數裡可以藏好幾個位置。"""
        places: list[str] = []
        for item in self._expanded(raw).split(";"):
            text = item.strip().strip('"')
            if text:
                places += self._with_real(text)
        return places

    def _expanded(self, text: str) -> str:
        expanded = self._sources.expand(text)
        if _UNEXPANDED in expanded:
            # 變數不存在時 Windows 原樣留下 %X%：當成讀不到
            raise OSError(text)
        return expanded

    def _with_real(self, path: str) -> list[str]:
        """原寫法（去掉長路徑前綴、解開 ``..``）加實際位置。相對路徑與網路路徑擋不了，略過。"""
        for prefix in _LONG_PREFIXES:
            if path.startswith(prefix):
                path = path[len(prefix) :]
        if not is_plain_absolute(path):
            return []
        path = ntpath.normpath(path)
        real = self._real(path)
        return [path] if real is None or same_path(real, path) else [path, real]

    def _real(self, path: str) -> str | None:
        """實際位置。還不存在時解析最近存在的上層，再接回後面的段（之後才建的檔也擋得到）。

        路上遇到解不開的連結（懸空）丟 ``OSError``：不知道它指到哪裡。整條都不存在回 None。
        """
        src = self._sources
        rest: list[str] = []
        current = path
        while True:
            real = src.resolve(current)
            if real is not None:
                return join(real, *reversed(rest)) if rest else real
            if src.is_reparse(current):
                raise OSError(current)
            parent = ntpath.dirname(current)
            if same_path(parent, current):
                return None
            rest.append(ntpath.basename(current))
            current = parent
