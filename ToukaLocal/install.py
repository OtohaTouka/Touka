"""把小幫手裝到使用者資料夾（ADR-0312、ADR-0358）。

要從 Touka 資料夾以外的 clone 執行，用 repo 外的 Python 加 ``-I -S``。Touka 資料夾有掛進
容器，代理人寫得到，所以這裡拒絕從那裡安裝。

版本清單和指標只有一份讀法（``touka_local.versions``），所以這支腳本會匯入同一個來源裡的兩個檔。
匯入前先確認旁邊只有原始碼；標準函式庫永遠先找到。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


class InstallRefused(Exception):
    """不符合安裝條件。"""


class OlderVersion(InstallRefused):
    """要裝的是比較舊、可能讀不懂現在紀錄的版本。"""


def check_flags(*, isolated: int, no_site: int) -> None:
    """要用 ``-I -S`` 執行，環境變數和 site 才影響不到安裝。"""
    if not isolated or not no_site:
        msg = "請用 python -I -S 執行"
        raise InstallRefused(msg)


def check_source(source: Path) -> None:
    """``touka_local`` 裡只能有原始碼：編譯過的檔會先被匯入，``git status`` 又看不到。"""
    package = source / "touka_local"
    found = sorted(e.name for e in package.iterdir() if e.suffix != ".py" or not e.is_file())
    if found:
        msg = f"{package} 裡有不是原始碼的東西，請刪掉再安裝：{'、'.join(found)}"
        raise InstallRefused(msg)


if __name__ == "__main__":
    try:
        check_flags(isolated=sys.flags.isolated, no_site=sys.flags.no_site)
        check_source(Path(__file__).resolve().parent)
    except (InstallRefused, OSError) as exc:
        sys.stderr.write(f"沒有安裝：{exc}\n")
        raise SystemExit(1) from exc
    sys.dont_write_bytecode = True
    sys.path.append(str(Path(__file__).resolve().parent))

from touka_local import fsops, versions

_HELPER_FOLDER: Final = "ToukaLocal"
_LAUNCHER_NAME: Final = "ToukaLocal.cmd"
_SETTINGS_NAME: Final = "settings.json"
# 設定檔讀不到時隔多久、試幾次（防毒掃一下、小幫手正在換檔）
_RETRY_SECONDS: Final = 0.1
_READ_TRIES: Final = 30
# 和 settings.py 的 DECISION_KEY_FILE 相同（同下，測試釘住）
_KEY_FILE_NAME: Final = "decision_key"
_KEY_HEX: Final = re.compile(r"[0-9a-f]{64}")
_OLD_PAIRING_NOTE: Final = (
    "原本的配對是舊版的、沒有鑰匙，新版小幫手確認不了對方是不是 Touka："
    "裝好後請到 Touka 設定頁重新產生配對碼，貼到小幫手的主視窗。\n"
)
# 和 settings.py 的 STARTUP_FOLDER 相同（安裝程式載入不到那裡，測試釘住）
_STARTUP_FOLDER: Final = ("Microsoft", "Windows", "Start Menu", "Programs", "Startup")
# 和 presence.py 的 BACKGROUND_FLAG 相同（同上，測試釘住）
_BACKGROUND_FLAG: Final = "--background"
_DRIVE: Final = re.compile(r"[A-Za-z]:")
_UNQUOTABLE: Final = re.compile(r'["%&^!\r\n]')
# 清理只認這幾種名稱
_LEFTOVER: Final = re.compile(r"app-[0-9a-f]{64}(?:\.new|\.old)?|app\.new|app\.old")


@dataclass(frozen=True)
class InstallPlan:
    """安裝會用到的位置。"""

    helper_dir: str
    app_dir: str
    pythonw: str
    launcher: str
    touka_folder: str


@dataclass(frozen=True)
class Package:
    """核對過的一個版本：要放進版本資料夾與啟動檔資料夾的內容。"""

    digest: str
    files: Mapping[str, bytes]
    launcher: Mapping[str, bytes]


def _is_plain_absolute(path: str) -> bool:
    if not path or "\0" in path:
        return False
    pure = PureWindowsPath(path)
    return _DRIVE.fullmatch(pure.drive) is not None and pure.root == "\\"


def _inside(path: str, folder: str) -> bool:
    return PureWindowsPath(path.casefold()).is_relative_to(PureWindowsPath(folder.casefold()))


def plan_install(
    *,
    source: str,
    local_app_data: str,
    python: str,
    touka_folder: str,
) -> InstallPlan:
    """算出安裝位置；來源或 Python 在 Touka 資料夾裡就拒絕。"""
    if not _is_plain_absolute(touka_folder) or not _is_plain_absolute(local_app_data):
        msg = "需要完整的本機路徑"
        raise InstallRefused(msg)
    if _inside(source, touka_folder) or _inside(python, touka_folder):
        msg = "不能從 Touka 資料夾安裝，也不能用裡面的 Python；那裡有掛進容器"
        raise InstallRefused(msg)
    helper_dir = str(PureWindowsPath(local_app_data, _HELPER_FOLDER))
    plan = InstallPlan(
        helper_dir=helper_dir,
        app_dir=str(PureWindowsPath(helper_dir, "app")),
        pythonw=str(PureWindowsPath(python).with_name("pythonw.exe")),
        launcher=str(PureWindowsPath(helper_dir, _LAUNCHER_NAME)),
        touka_folder=str(PureWindowsPath(touka_folder)),
    )
    if _UNQUOTABLE.search(plan.app_dir) or _UNQUOTABLE.search(plan.pythonw):
        msg = "路徑裡有啟動檔無法安全引用的字元"
        raise InstallRefused(msg)
    return plan


def launcher_text(plan: InstallPlan, *, background: bool = False) -> str:
    """啟動檔的內容：絕對路徑、隔離模式。開機啟動的那份帶旗標，已配對時不顯示主視窗。"""
    flag = f" {_BACKGROUND_FLAG}" if background else ""
    return f'@echo off\r\nstart "" "{plan.pythonw}" -I -S "{plan.app_dir}"{flag}\r\n'


def launcher_bytes(plan: InstallPlan, encoding: str = "oem", *, background: bool = False) -> bytes:
    """``cmd`` 用主控台字碼頁讀啟動檔；路徑寫不進去就不裝，避免產生打不開的啟動檔。"""
    try:
        return launcher_text(plan, background=background).encode(encoding)
    except UnicodeEncodeError as exc:
        msg = "路徑裡有這台電腦的主控台字碼頁寫不出來的字元"
        raise InstallRefused(msg) from exc


def check_touka_folder(folder: Path) -> None:
    """打錯路徑的話，小幫手之後會擋錯地方。"""
    if not folder.is_dir():
        msg = "找不到這個 Touka 資料夾，請確認路徑"
        raise InstallRefused(msg)


def finish_message(launcher: str, *, on_desktop: bool) -> str:
    """裝完要告訴人的話。"""
    note = "" if on_desktop else "找不到桌面資料夾，桌面上沒有捷徑，請直接開啟上面的啟動檔。\n"
    return f"已安裝。啟動檔：{launcher}\n{note}"


def _read_source(file: Path) -> bytes:
    """指紋照 GitHub 上的 LF 算；Windows 的 clone 可能是 CRLF。"""
    try:
        return file.read_bytes().replace(b"\r\n", b"\n")
    except FileNotFoundError as exc:
        msg = f"缺少檔案：{file.name}"
        raise InstallRefused(msg) from exc


def read_package(source: Path) -> Package:
    """讀來源並逐檔比對清單；缺檔或不符就不裝。"""
    data = _read_source(source / versions.MANIFEST_FILE)
    try:
        manifest = versions.parse_manifest(data)
    except versions.VersionUnusable as exc:
        raise InstallRefused(str(exc)) from exc
    contents = {}
    wanted = {versions.LAUNCHER_FILE: manifest.launcher_sha256, **manifest.files}
    for name, sha256 in wanted.items():
        contents[name] = _read_source(source / name)
        if versions.digest_of(contents[name]) != sha256:
            msg = f"檔案和清單不符：{name}"
            raise InstallRefused(msg)
    launcher = {
        versions.LAUNCHER_FILE: contents.pop(versions.LAUNCHER_FILE),
        **{name: contents[f"{versions.PACKAGE}/{name}"] for name in ("versions.py", "fsops.py")},
    }
    files = {versions.MANIFEST_FILE: data, **contents}
    return Package(versions.digest_of(data), files, launcher)


def is_installed(helper: Path, app: Path, package: Package) -> bool:
    """看磁碟上的樣子：指標指到這一版，啟動檔也是這一版帶的。"""
    try:
        return versions.read_pointer(helper).current == package.digest and all(
            (app / name).read_bytes() == data for name, data in package.launcher.items()
        )
    except (versions.VersionUnusable, OSError):
        return False


def opens_new(helper: Path, app: Path, digest: str) -> bool | None:
    """下次打開會是這一版嗎；None 是打不開。"""
    if not (app / versions.LAUNCHER_FILE).is_file():
        return None
    if not (app / "versions.py").is_file():
        # 0.8.x 的版面：程式就在 app 裡
        return False
    try:
        return versions.open_current(helper).name == versions.folder_name(digest)
    except versions.VersionUnusable:
        return None


def _next_pointer(before: str, digest: str) -> versions.Pointer:
    """原本的目前版本變成上一版；重裝同一版時上一版不變。"""
    try:
        old = versions.parse_pointer(before.encode())
    except versions.VersionUnusable:
        return versions.Pointer(digest, None)
    return versions.Pointer(digest, old.previous if old.current == digest else old.current)


def _other_manifest(pointer_file: Path, before: str, digest: str) -> versions.Manifest | None:
    """裝好的不是 ``digest`` 時，那一版的清單；同一版不用比，檔案不見或讀不懂比不出來，都是 None。

    不核對那一版的檔：需要重裝時多半就是檔案壞了。
    """
    problem: OSError | None = None
    try:
        installed = versions.parse_pointer(before.encode()).current
        if installed == digest:
            return None
        file = pointer_file.parent / versions.folder_name(installed) / versions.MANIFEST_FILE
        for attempt in range(_READ_TRIES):
            if attempt:
                time.sleep(_RETRY_SECONDS)
            try:
                return versions.parse_manifest(file.read_bytes())
            except FileNotFoundError:
                return None
            except OSError as exc:
                problem = exc
    except versions.VersionUnusable:
        return None
    msg = (
        f"讀不到裝好的那一版（{problem}），看不出能不能裝，可能被防毒或備份程式占住。"
        "請等一下再安裝一次；一直這樣，而且這一行不是比較舊的版本，"
        f"就刪掉 {pointer_file} 再安裝。"
    )
    raise InstallRefused(msg)


def _refuse_older_records(pointer_file: Path, before: str, package: Package) -> None:
    """要裝的舊版可能讀不懂現在的紀錄：什麼都還沒動就停下來。"""
    mine = _other_manifest(pointer_file, before, package.digest)
    new = versions.parse_manifest(package.files[versions.MANIFEST_FILE])
    if mine is not None and new.state_format < mine.state_format:
        msg = (
            f"要裝的 {new.version} 比裝好的 {mine.version} 舊，可能讀不懂現在的紀錄；"
            "裝了的話，開放過的資料夾可能要全部重新設定。\n"
            f"請改用 {mine.version} 或更新的那一行。真的要裝 {new.version}：小幫手打得開的話，"
            "先在主視窗拿掉可以跑程式的資料夾，等「還沒整理完」消失再結束小幫手；"
            f"然後刪掉 {pointer_file} 重裝。"
        )
        raise OlderVersion(msg)


def install_version(helper: Path, app: Path, package: Package) -> None:
    """放好版本資料夾、寫指標、換上啟動檔。

    新的啟動檔就位那一刻才算裝好。之前中斷（含 Ctrl+C）就還原；之後不還原，
    因為新的啟動檔要有指標才打得開。
    """
    file = helper / versions.POINTER_FILE
    try:
        # 讀不到（被鎖住）就還不能動手：分不出上一版是誰，失敗時也還原不了
        before = fsops.read_durable_text(file)
    except (FileNotFoundError, UnicodeDecodeError):
        before = None
    _refuse_older_records(file, before or "", package)
    try:
        versions.verify(helper, package.digest)
    except versions.VersionUnusable:
        # 已經有的要核對過才留用：名稱就是內容的指紋，過了內容就一定相同
        fsops.place_files(helper / versions.folder_name(package.digest), package.files)
        versions.verify(helper, package.digest)
    try:
        pointer = _next_pointer(before or "", package.digest)
        fsops.durable_replace_text(file, versions.pointer_text(pointer))
        fsops.place_files(app, package.launcher)
    except BaseException:
        if not is_installed(helper, app, package):
            if before is None:
                fsops.remove_official(file)
            else:
                fsops.durable_write_text(file, before)
        raise


def clean_up(helper: Path) -> str:
    """刪掉目前與上一版以外的版本；回傳要告訴人的話。指標讀不懂就不刪。"""
    try:
        pointer = versions.read_pointer(helper)
    except versions.VersionUnusable:
        return ""
    keep = {versions.folder_name(d) for d in (pointer.current, pointer.previous) if d}
    note = ""
    for entry in sorted(helper.iterdir()):
        if _LEFTOVER.fullmatch(entry.name) and entry.name not in keep:
            try:
                fsops.clear(entry)
            except OSError:
                note += f"舊的程式刪不掉，留在 {entry}。請自己刪掉，不然下次可能裝不了。\n"
    return note


def _read_settings(file: Path) -> object:
    """小幫手當機在換檔中途時，設定只留在暫存檔。

    防毒會短暫占住檔案，正在跑的小幫手可能剛好在換檔：等一下再試。一直讀不到就不裝，拿空的去蓋會清掉
    配對；一直讀不懂的，小幫手自己也讀不懂，當成沒有。
    """
    problem: Exception | None = None
    missing = 0
    for attempt in range(_READ_TRIES):
        if attempt:
            time.sleep(_RETRY_SECONDS)
        for candidate in (file, file.with_name(f"{file.name}.new")):
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                problem = exc
                break
        else:
            # 換檔的那一瞬間兩個都看不到：再看一次才當成沒有
            missing += 1
            if missing > 1:
                return {}
    if isinstance(problem, OSError):
        msg = (
            f"讀不到設定檔 {file}（{problem}），可能被防毒或備份程式占住。配對沒有動，"
            "請等一下再安裝一次；一直這樣的話，刪掉這個檔再安裝，之後要重新配對。"
        )
        raise InstallRefused(msg)
    return {}


def current_touka_folder(file: Path) -> str | None:
    """上次安裝記下的 Touka 資料夾；重裝時按 Enter 沿用。"""
    current = _read_settings(file)
    folder = current.get("touka_folder") if isinstance(current, dict) else None
    return folder if isinstance(folder, str) and folder else None


def clean_folder_input(raw: str) -> str:
    """去掉前後空白，以及檔案總管「複製為路徑」會帶的一組前後雙引號（和設定頁相同）。"""
    trimmed = raw.strip()
    quoted = len(trimmed) >= 2 and trimmed.startswith('"') and trimmed.endswith('"')
    return (trimmed[1:-1] if quoted else trimmed).strip()


def resolve_touka_folder(
    given: str | None, current: str | None, ask: Callable[[str], str] | None
) -> str:
    """有指定就用指定的；能問就問（Enter 沿用上次）；不能問就沿用上次，沒有上次就不裝。"""
    if given is not None:
        return clean_folder_input(given)
    if ask is None:
        if current:
            return current
        msg = "請用 --touka-folder 指定 Touka 資料夾"
        raise InstallRefused(msg)
    hint = f"（直接按 Enter 沿用 {current}）" if current else ""
    answer = clean_folder_input(ask(f"Touka 資料夾在哪？{hint}："))
    if answer:
        return answer
    if current:
        return current
    msg = "沒有輸入 Touka 資料夾"
    raise InstallRefused(msg)


def startup_launcher(app_data: str) -> str:
    """開機自動啟動的啟動檔放在使用者自己的「啟動」資料夾。"""
    return str(PureWindowsPath(app_data, *_STARTUP_FOLDER, _LAUNCHER_NAME))


def is_our_launcher(data: bytes, app_dir: str, encoding: str = "oem") -> bool:
    """整份內容要是我們產生的樣子、啟動這次的 app 資料夾；Python 的位置可以不同（舊版）。

    帶不帶開機啟動旗標都算（0.3.0 以前的沒有），其他參數不算。
    """
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return False
    pattern = (
        r'@echo off\r\nstart "" "[^"\r\n]+\\pythonw\.exe" -I -S "'
        + re.escape(app_dir)
        + r'"(?: '
        + re.escape(_BACKGROUND_FLAG)
        + r")?\r\n"
    )
    return re.fullmatch(pattern, text) is not None


def has_our_launcher(path: Path, app_dir: str, encoding: str = "oem") -> bool:
    """開機啟動目前開著嗎：那裡有我們的啟動檔才算。"""
    if fsops.is_link(path) or not path.is_file():
        return False
    return is_our_launcher(path.read_bytes(), app_dir, encoding)


def decide_autostart(
    flag: bool | None, *, currently_on: bool, ask: Callable[[str], str] | None
) -> bool:
    """有指定就照指定；不能問就維持原狀；問的時候預設也是維持原狀（升級一路按 Enter 不會改掉）。"""
    if flag is not None:
        return flag
    if ask is None:
        return currently_on
    choices = "(Y/n)" if currently_on else "(y/N)"
    answer = ask(f"要開機自動啟動小幫手嗎？{choices}：").strip().casefold()
    if answer in {"y", "yes"}:
        return True
    if answer in {"n", "no"}:
        return False
    return currently_on


def apply_autostart(
    path: Path, *, want: bool, data: bytes, app_dir: str, encoding: str = "oem"
) -> str:
    """寫入或移除開機啟動檔；別人的同名檔不蓋也不刪。回傳要告訴人的話。"""
    ours = has_our_launcher(path, app_dir, encoding)
    taken = (fsops.is_link(path) or path.exists()) and not ours
    if want:
        if taken:
            return f"開機啟動資料夾裡已經有別的 {_LAUNCHER_NAME}，沒有覆蓋，請自己確認：{path}\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return "已設定開機自動啟動。\n"
    if ours:
        path.unlink()
        return "已取消開機自動啟動。\n"
    return ""


def old_pairing_note(helper_dir: Path) -> str:
    """沿用的配對沒有鑰匙時，提醒重新產生配對碼。

    協議第 5 版靠鑰匙確認對方是 Touka，沒有鑰匙的舊配對連不上；安裝程式不收配對碼，只提醒。
    """
    current = _read_settings(helper_dir / _SETTINGS_NAME)
    if not isinstance(current, dict) or not isinstance(current.get("token"), str):
        return ""
    key_file = helper_dir / _KEY_FILE_NAME
    for candidate in (key_file, key_file.with_name(f"{key_file.name}.new")):
        try:
            text = candidate.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            break
        if _KEY_HEX.fullmatch(text):
            return ""
        break
    return _OLD_PAIRING_NOTE


def update_settings(file: Path, touka_folder: str) -> None:
    """記下 Touka 資料夾，保留已有的配對和連接埠。"""
    current = _read_settings(file)
    if not isinstance(current, dict):
        current = {}
    payload = {
        "port": current.get("port", 8000),
        "token": current.get("token"),
        "touka_folder": touka_folder,
    }
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _source() -> Path:
    return Path(__file__).resolve().parent


def _plan(touka_folder: str, environ: Mapping[str, str]) -> InstallPlan:
    plan = plan_install(
        source=str(_source()),
        local_app_data=environ["LOCALAPPDATA"],
        python=str(Path(sys.executable).resolve()),
        touka_folder=touka_folder,
    )
    check_touka_folder(Path(plan.touka_folder))
    if not Path(plan.pythonw).is_file():
        msg = "找不到 pythonw.exe"
        raise InstallRefused(msg)
    launcher_bytes(plan)
    return plan


def _console_ask() -> Callable[[str], str] | None:
    """在主控台裡才問；被別的程式呼叫（沒有終端機）時不問，免得卡住。"""
    return input if sys.stdin is not None and sys.stdin.isatty() else None


def _finish(plan: InstallPlan, environ: Mapping[str, str], startup: Path, *, want: bool) -> str:
    """新版已經裝好之後的事：設定、啟動檔的捷徑、清掉舊版。回傳要告訴人的話。"""
    helper = Path(plan.helper_dir)
    update_settings(helper / _SETTINGS_NAME, plan.touka_folder)
    note = old_pairing_note(helper)
    data = launcher_bytes(plan)
    Path(plan.launcher).write_bytes(data)
    desktop = Path(environ["USERPROFILE"]) / "Desktop"
    on_desktop = desktop.is_dir()
    # 桌面與開機啟動檔寫不進去（例如受控資料夾存取）只說明，不算失敗
    if on_desktop:
        try:
            (desktop / _LAUNCHER_NAME).write_bytes(data)
        except OSError as exc:
            note += f"桌面的啟動檔寫不進去（{exc}），請直接開啟上面的啟動檔。\n"
    try:
        startup_data = launcher_bytes(plan, background=True)
        note += apply_autostart(startup, want=want, data=startup_data, app_dir=plan.app_dir)
    except OSError as exc:
        note += f"開機自動啟動沒有改成功：{exc}\n"
    note += clean_up(helper)
    return finish_message(plan.launcher, on_desktop=on_desktop) + note


def _report_failure(reason: str, installing: tuple[Path, Path, Package] | None) -> int:
    """照下次打開會怎樣說話，不照做到哪一步說。"""
    prefix = "沒有安裝："
    if installing is not None:
        helper, app, package = installing
        new = opens_new(helper, app, package.digest)
        if new:
            prefix = "新版已經裝好，但後面的步驟沒有做完，請再安裝一次補上："
        elif new is None:
            prefix = "沒有裝好，小幫手現在可能打不開，請再安裝一次："
    sys.stderr.write(f"{prefix}{reason}\n")
    return 1


def run(argv: list[str]) -> int:
    """安裝。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--touka-folder")
    autostart = parser.add_mutually_exclusive_group()
    autostart.add_argument("--autostart", dest="autostart", action="store_const", const=True)
    autostart.add_argument("--no-autostart", dest="autostart", action="store_const", const=False)
    arguments = parser.parse_args(argv)
    if sys.platform != "win32":
        sys.stderr.write("小幫手只支援 Windows\n")
        return 1
    environ = os.environ  # noqa: ENV_SSOT_VIOLATION
    ask = _console_ask()
    installing: tuple[Path, Path, Package] | None = None
    try:
        settings_file = Path(environ["LOCALAPPDATA"]) / _HELPER_FOLDER / _SETTINGS_NAME
        startup = Path(startup_launcher(environ["APPDATA"]))
        touka_folder = resolve_touka_folder(
            arguments.touka_folder, current_touka_folder(settings_file), ask
        )
        plan = _plan(touka_folder, environ)
        want = decide_autostart(
            arguments.autostart, currently_on=has_our_launcher(startup, plan.app_dir), ask=ask
        )
        installing = (Path(plan.helper_dir), Path(plan.app_dir), read_package(_source()))
        install_version(*installing)
        message = _finish(plan, environ, startup, want=want)
    except OlderVersion as exc:
        # 裝好的那一版可能打不開，但叫人「再安裝一次」會再貼同一行
        return _report_failure(str(exc), None)
    except (InstallRefused, versions.VersionUnusable, KeyError, OSError) as exc:
        return _report_failure(str(exc), installing)
    except EOFError:
        return _report_failure("沒有收到回答", installing)
    except KeyboardInterrupt:
        return _report_failure("已取消", installing)
    sys.stdout.write(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
