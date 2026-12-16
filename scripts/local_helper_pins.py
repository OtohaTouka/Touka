"""本機小幫手一行指令安裝的釘住值（ADR-0329）。

產生 ``ToukaLocal/manifest.json``（版本清單，ADR-0358），印出 ``install.ps1`` 該有的雜湊清單與
README 那一行指令。測試對不上時，照這裡的改。跑唯讀的 git；用 AST 讀常數，不匯入小幫手的程式。

    python scripts/local_helper_pins.py --write      寫 manifest.json，再印 install.ps1 的雜湊清單
    python scripts/local_helper_pins.py --commit C   另外印指向 commit C 的那一行
    …… --commit C --release "這版改了什麼"           再寫 release.json：一鍵更新會提供 C 這一版（ADR-0358）
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
LOCAL: Final = ROOT / "ToukaLocal"
LAUNCHER: Final = "__main__.py"
MANIFEST: Final = "manifest.json"
RELEASE: Final = "release.json"
PACKAGE: Final = "touka_local"
BOOTSTRAP: Final = LOCAL / "install.ps1"
BOOTSTRAP_IN_REPO: Final = "ToukaLocal/install.ps1"
RAW_BASE: Final = "https://raw.githubusercontent.com/OtohaTouka/Touka"
# README 那一行的樣板：只有 <C>（40 字 commit）與 <H>（install.ps1 的 sha256）能變
ONE_LINE_TEMPLATE: Final = (
    '$d=Join-Path $env:TEMP ("touka-helper-"+[guid]::NewGuid()); '
    "New-Item -ItemType Directory $d | Out-Null; "
    "$f=Join-Path $d 'install.ps1'; "
    "[Net.ServicePointManager]::SecurityProtocol="
    "[Net.ServicePointManager]::SecurityProtocol -bor 3072; "
    f"Invoke-WebRequest -UseBasicParsing '{RAW_BASE}/<C>/{BOOTSTRAP_IN_REPO}' -OutFile $f; "
    "if ((Get-FileHash $f -Algorithm SHA256).Hash -eq '<H>') "
    "{ powershell -NoProfile -ExecutionPolicy Bypass -File $f -Commit '<C>' -WorkDir $d } "
    "else { Remove-Item -Recurse $d; Write-Error 'install.ps1 does not match' }"
)


def package_files() -> tuple[str, ...]:
    """版本資料夾裡的程式檔。"""
    return tuple(f"{PACKAGE}/{path.name}" for path in sorted((LOCAL / PACKAGE).glob("*.py")))


def bootstrap_files() -> tuple[str, ...]:
    """一行指令要下載的小幫手檔案：啟動檔、清單、程式、安裝程式。"""
    return (LAUNCHER, MANIFEST, *package_files(), "install.py")


def constant(relative: str, name: str) -> Any:
    """小幫手某個檔裡的模組層常數（用 AST 讀，不執行它）。"""
    for node in ast.parse((LOCAL / relative).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Name) and target.id == name:
                return ast.literal_eval(node.value)
    msg = f"{relative} 裡找不到 {name}"
    raise SystemExit(msg)


def bootstrap_constant(name: str) -> str:
    """install.ps1 裡的 ``$名稱 = '值'``。"""
    found = re.search(
        rf"^\${name} = '([^']*)'\r?$", BOOTSTRAP.read_text(encoding="utf-8-sig"), re.M
    )
    if found is None:
        msg = f"install.ps1 找不到 ${name}"
        raise SystemExit(msg)
    return found.group(1)


def manifest_text() -> str:
    """manifest.json 該有的內容。"""
    payload = {
        "layout": constant(f"{PACKAGE}/versions.py", "LAYOUT"),
        "state_format": constant(f"{PACKAGE}/__init__.py", "STATE_FORMAT"),
        "security_level": constant(f"{PACKAGE}/__init__.py", "SECURITY_LEVEL"),
        "protocol": constant(f"{PACKAGE}/protocol.py", "PROTOCOL_VERSION"),
        "version": constant(f"{PACKAGE}/__init__.py", "__version__"),
        "python": bootstrap_constant("PythonVersion"),
        "python_sha256": bootstrap_constant("PythonSha256").lower(),
        "launcher_sha256": file_sha256(LAUNCHER).lower(),
        "files": {name: file_sha256(name).lower() for name in package_files()},
    }
    return json.dumps(payload, indent=2) + "\n"


def lf_sha256(data: bytes) -> str:
    """GitHub 上的檔案是 LF；Windows 的工作目錄可能是 CRLF，先換回 LF 再算。"""
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest().upper()


def file_sha256(relative: str) -> str:
    """ToukaLocal 底下一個檔目前內容的 sha256。"""
    return lf_sha256((LOCAL / relative).read_bytes())


def hash_block() -> str:
    """install.ps1 裡 $HelperFiles 那一段該有的樣子。"""
    lines = ["$HelperFiles = [ordered]@{"]
    lines += [f"    '{relative}' = '{file_sha256(relative)}'" for relative in bootstrap_files()]
    lines.append("}")
    return "\n".join(lines)


def one_line(commit: str, sha256: str) -> str:
    """README 裡的那一行。"""
    return ONE_LINE_TEMPLATE.replace("<C>", commit).replace("<H>", sha256)


def blob_at(commit: str, path: str) -> bytes:
    """某個 commit 上某個檔的內容（git blob，GitHub raw 給的就是它）。"""
    return subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{commit}:{path}"],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


def release_text(commit: str, summary: str) -> str:
    """release.json 該有的內容：建議的版本是 ``commit`` 上的那一份。"""
    manifest = blob_at(commit, f"ToukaLocal/{MANIFEST}")
    payload = {
        "commit": commit,
        "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
        "version": json.loads(manifest)["version"],
        "summary": summary,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    """印出釘住值。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", help="README 要指向的 40 字 commit")
    parser.add_argument("--release", metavar="這版改了什麼", help="寫 release.json")
    parser.add_argument("--write", action="store_true", help="先寫 manifest.json")
    arguments = parser.parse_args(argv)
    if arguments.write:
        (LOCAL / MANIFEST).write_text(manifest_text(), encoding="utf-8", newline="\n")
    print(hash_block())
    if arguments.commit:
        sha256 = hashlib.sha256(blob_at(arguments.commit, BOOTSTRAP_IN_REPO)).hexdigest().upper()
        print()
        print(one_line(arguments.commit, sha256))
        if arguments.release:
            init = blob_at(arguments.commit, f"ToukaLocal/{PACKAGE}/__init__.py")
            if b"\nRELEASABLE = True" not in init:
                parser.error("這個 commit 標成還不能發布（RELEASABLE）")
            last = json.loads((LOCAL / RELEASE).read_text(encoding="utf-8"))["commit"]
            print(f"發布前看一次：git diff {last} {arguments.commit} -- ToukaLocal")
            text = release_text(arguments.commit, arguments.release)
            (LOCAL / RELEASE).write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
