"""檔名規則（ADR-0312）：受保護的資料夾、能新建什麼、搬移時不能改什麼。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.paths import is_hidden_character, is_misleading_character

if TYPE_CHECKING:
    from collections.abc import Sequence

GIT_FOLDER: Final = ".git"

_PROTECTED_NAMES: Final = frozenset(
    {
        GIT_FOLDER,
        ".github",
        ".ssh",
        ".aws",
        ".gnupg",
        ".vscode",
        ".idea",
        ".claude",
        ".codex",
        ".agents",
        ".kube",
        ".docker",
    }
)
_CREATABLE_EXTENSIONS: Final = frozenset({".txt", ".md", ".log"})
# AI 工具會自動讀的指示檔，不讓代理人寫進去
_FORBIDDEN_FILE_NAMES: Final = frozenset(
    {
        "claude.md",
        "claude.local.md",
        "agents.md",
        "agents.override.md",
        "agent.md",
        "gemini.md",
        "skill.md",
        "cmakelists.txt",  # 建置工具會當程式執行
    }
)
# 只減少誤讀，不是邊界：邊界是使用者開放了哪些資料夾
_SECRET_NAMES: Final = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        "_netrc",
        ".htpasswd",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".git-credentials",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credentials",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "wallet.dat",
    }
)
_SECRET_EXTENSIONS: Final = frozenset(
    {
        ".pem",
        ".key",
        ".pfx",
        ".p12",
        ".p8",
        ".kdbx",
        ".kdb",
        ".ppk",
        ".jks",
        ".keystore",
        ".ovpn",
        ".env",
        ".gpg",
        ".tfstate",
        ".rdp",
    }
)
_ENV_PREFIX: Final = ".env."
_ENV_EXAMPLES: Final = frozenset({".env.example", ".env.sample", ".env.template"})
_UNUSUAL_EXTENSIONS: Final = frozenset(
    {
        ".exe",
        ".bat",
        ".cmd",
        ".com",
        ".ps1",
        ".psm1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".hta",
        ".msi",
        ".msp",
        ".lnk",
        ".scr",
        ".cpl",
        ".pif",
        ".jar",
        ".reg",
        ".dll",
        ".py",
        ".pyw",
        ".url",
        ".html",
        ".htm",
        ".chm",
        ".msc",
        ".inf",
        ".docm",
        ".xlsm",
        ".ocx",
        ".sys",
        ".appinstaller",
        ".library-ms",
        # ADR-0317：這份清單現在決定要不要跳視窗，補上會被 Windows 或 Office 執行的類型
        ".xll",
        ".xlam",
        ".pptm",
        ".dotm",
        ".sct",
        ".wsc",
        ".ps1xml",
        ".application",
        ".appref-ms",
        ".scf",
        ".settingcontent-ms",
        ".iso",
        ".img",
        ".vhd",
        ".vhdx",
        ".msix",
        ".msixbundle",
        ".appx",
        ".appxbundle",
    }
)


def _extension(name: str) -> str:
    """比照 Windows：最後一個點起算，名稱開頭的點也算（``.exe`` 的副檔名就是 ``.exe``）。"""
    _, dot, suffix = name.rpartition(".")
    return f".{suffix}".casefold() if dot else ""


def is_protected_name(name: str) -> bool:
    """這個名稱的資料夾不進入、不搬、不刪。"""
    return name.casefold() in _PROTECTED_NAMES


def check_segment_allowed(name: str) -> None:
    """路徑裡的每一段都不能是受保護的名稱。"""
    if is_protected_name(name):
        raise Refused("protected")


def check_new_segments(parts: Sequence[str], *, kept_name: str | None = None) -> None:
    """新建或搬到的路徑。

    點開頭的常是工具自動讀的設定，整條路徑都不行。形似分隔線、空白或看不見的字元會讓人看錯路徑，
    只擋真的新取的名稱：上層資料夾早就存在，搬移時沿用原檔名也不算新名稱。
    """
    if any(name.startswith(".") for name in parts):
        raise Refused("file_name")
    last = parts[-1]
    if last != kept_name and any(
        is_misleading_character(c) or is_hidden_character(c) for c in last
    ):
        raise Refused("file_name")


def check_created_file_name(name: str) -> None:
    """新建的檔案只能是純文字類，也不能是 AI 工具會讀的指示檔。"""
    if name.casefold() in _FORBIDDEN_FILE_NAMES:
        raise Refused("file_name")
    if _extension(name) not in _CREATABLE_EXTENSIONS:
        raise Refused("file_type")


def check_move_names(source_name: str, destination_name: str) -> None:
    """搬移不能改副檔名，目的地也不能叫指示檔的名字。"""
    if destination_name.casefold() in _FORBIDDEN_FILE_NAMES:
        raise Refused("file_name")
    if _extension(source_name) != _extension(destination_name):
        raise Refused("extension_changed")


def is_secret_name(name: str) -> bool:
    """看起來是金鑰或密碼檔。"""
    folded = name.casefold()
    if folded in _ENV_EXAMPLES:
        return False
    return (
        folded in _SECRET_NAMES
        or folded.startswith(_ENV_PREFIX)
        or _extension(name) in _SECRET_EXTENSIONS
    )


def is_unusual_file(name: str) -> bool:
    """可執行或腳本類的副檔名，核准時要特別標出來。"""
    return _extension(name) in _UNUSUAL_EXTENSIONS


# --- 會被你的身分自動執行或載入的項目（ADR-0353 PR 3b）：開放成可以跑程式之前列給你看 ---

# 這些資料夾本身與裡面的檔（編輯器與 AI 工具打開資料夾時會讀、會跑）
_AUTO_RUN_FOLDERS: Final = frozenset(
    {
        ".vscode",
        ".idea",
        ".claude",
        ".codex",
        ".agents",
        ".cursor",
        ".gemini",
        ".windsurf",
        ".devcontainer",
        ".continue",
        ".zed",
    }
)
# AI 工具打開資料夾時會讀的指示與會啟動的 MCP 伺服器、MSBuild 自動匯入的檔
_AUTO_RUN_FILES: Final = frozenset(
    {
        ".gitmodules",
        "desktop.ini",
        "autorun.inf",
        ".mcp.json",
        "claude.md",
        "agents.md",
        "gemini.md",
        "directory.build.props",
        "directory.build.targets",
    }
)
_AUTO_RUN_EXTENSIONS: Final = frozenset(
    {
        ".lnk",
        ".url",
        ".website",
        ".scf",
        ".library-ms",
        ".searchconnector-ms",
        ".theme",
        ".themepack",
    }
)
# cmd 會先跑目前資料夾裡和常用指令同名的程式
COMMON_COMMANDS: Final = frozenset(
    {
        "git",
        "python",
        "python3",
        "py",
        "pip",
        "pip3",
        "node",
        "npm",
        "npx",
        "cmd",
        "powershell",
        "pwsh",
        "where",
        "curl",
        "uv",
        "conda",
    }
)
_COMMAND_EXTENSIONS: Final = frozenset(
    {".com", ".exe", ".bat", ".cmd", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msc"}
)
_GIT_HOOKS: Final = "hooks"
_GIT_CONFIG: Final = "config"
_SAMPLE_SUFFIX: Final = ".sample"


def _inside_git(folded: Sequence[str]) -> bool:
    """``.git`` 底下會被 git 用你的身分執行或讀的：任何深度的 hooks 與 config*（含子模組）。"""
    index = folded.index(GIT_FOLDER)
    rest = folded[index + 1 :]
    return not rest or _GIT_HOOKS in rest or rest[-1].startswith(_GIT_CONFIG)


def is_auto_run_entry(parts: Sequence[str], *, is_dir: bool, pathext: Sequence[str]) -> bool:
    """這一項（資料夾裡的相對路徑）會不會被你的身分自動執行或載入。

    ``pathext`` 是這台電腦的 PATHEXT，和固定清單合併：和常用指令同名的程式不論副檔名大小寫都算。
    """
    folded = [part.casefold() for part in parts]
    name = folded[-1]
    if GIT_FOLDER in folded:
        return _inside_git(folded)
    if any(part in _AUTO_RUN_FOLDERS for part in folded[:-1]):
        return True
    if is_dir:
        return name in _AUTO_RUN_FOLDERS
    if name in _AUTO_RUN_FILES or _extension(name) in _AUTO_RUN_EXTENSIONS:
        return True
    stem, dot, _suffix = name.rpartition(".")
    extensions = _COMMAND_EXTENSIONS | {ext.casefold() for ext in pathext}
    return bool(dot) and stem in COMMON_COMMANDS and _extension(name) in extensions


def auto_run_sort_key(rel: str) -> tuple[bool, int, str]:
    """顯示順序：最上層 repo 的 hooks 與 config 最前，接著任何一層 repo 真的 hook 與 config.

    最上層 repo 自己的 ``.git`` 也排最前；git 範例排最後。其他 git 的與和常用指令同名的
    再其次。一類只列前幾百筆：幾十個 clone 的 ``.git`` 資料夾與 venv 裡的程式也擠不掉
    真的 hook。
    """
    folded = rel.casefold()
    parts = folded.split("\\")
    if GIT_FOLDER in parts:
        rest = parts[parts.index(GIT_FOLDER) + 1 :]
        top = parts[0] == GIT_FOLDER and (not rest or rest[0] in (_GIT_HOOKS, _GIT_CONFIG))
        real = bool(rest) and (rest[-1].startswith(_GIT_CONFIG) or _GIT_HOOKS in rest[:-1])
        tier = 0 if top else 1 if real else 2
    elif parts[-1].rpartition(".")[0] in COMMON_COMMANDS:
        tier = 2
    else:
        tier = 3
    return (folded.endswith(_SAMPLE_SUFFIX), tier, folded)
