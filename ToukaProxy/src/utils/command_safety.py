"""代理人撰寫指令的純函式安全檢查（終端與互審蒐證共用）。"""

from __future__ import annotations

import re
import sys
from typing import Final, Literal

# C5 fix: detect shell chaining/injection metacharacters
# Matches: ; | ` \n \r && || $(...) <(...) >(...)
CHAIN_METACHAR_RE = re.compile(r"[;|`\n\r]|&&|\|\||[$][(]|[<>][(]")

# C5 放寬時（ADR-0371：執行器裡、可放寬的一輪）仍要升級的：嵌入，與拆句器和 bash 可能拆得不同、
# 後面那一句就看不到的寫法
RELAXED_ESCALATION_RE = re.compile(
    r"`|[$][(]|[<>][(]"  # 嵌入
    r"|[^\S \t\n]"  # \r、U+00A0 這類 bash 不當空白的
    r"|(?<!<)<<(?!<)"  # heredoc：內文的引號會蓋住後面的句子
    r"|[$]\{[^{}\"'\\]*[{\"'\\]"  # ${x:-"'"}：大括號裡的引號
    r"|\\\\\n|(?m:^[^\n#]*#[^\n]*\\$)"  # 換行前是兩個反斜線、註解以反斜線結尾：都不接下一行
)
_DOLLAR_QUOTE_RE = re.compile(  # 引號外的 $'…'、$"…"（引號、跳脫、註解先吃掉；'foo$' 不算）
    r"\\.|'[^']*'?|\"(?:[^\"\\]|\\.)*\"?|(?<![^\s;&|()])#[^\n]*|([$]['\"])", re.DOTALL
)

# 指令政策的合法執行結果；其餘（DENY、未知值）一律視為拒絕（fail-closed）。
RUNNABLE_STRATEGIES = frozenset({"ALLOW", "CONFIRM"})
_WINDOWS_SHELLS = frozenset({"powershell", "wsl"})  # Windows 上 execute_command 的 env

# Auto 模式下只有人能核准的動態 shell 寫法（ADR-0246 決定 4）：讓「看到的」和
# 「實際跑的」不一樣的變數、子指令、PowerShell 編碼參數、eval，以及把輸出寫進檔案。
# 引號、簡單管線、萬用字元不在此列（之後交給審查員）。盡力而為、寧嚴勿鬆。
# 分成幾類給統計用（ADR-0355 第二批 A3）；順序就是優先順序，C2 放寬後仍擋的排前面。
# 幾類合起來認得的範圍和拆開前一字不差（測試用舊的整串字面值核對）。
DynamicShellKind = Literal["eval", "substitution", "variable", "write_redirect"]
_DYNAMIC_SHELL_PATTERNS: Final[tuple[tuple[DynamicShellKind, str], ...]] = (
    (
        "eval",
        r"(?:^|[\s;&|(])(?:eval|invoke-expression|iex)(?=$|[\s;&|)])"
        # 只往後看到下一個 pwsh 為止：認得的一樣多，一長串 pwsh 不會變平方時間
        r"|\b(?:powershell|pwsh)(?:\.exe)?\b(?:(?!\b(?:powershell|pwsh)\b).)*?"
        r"\s[-/]{1,2}e(?:c|n[a-z]*)?(?=$|\s)",
    ),
    ("substitution", r"`|\$\(|[<>]\("),  # 反引號、$(cmd)、程序替換 <(cmd) >(cmd)
    ("variable", r"\$[\w{?$@*#!]|%\w+%"),  # $VAR ${VAR} $env:X $? $@ …、cmd 的 %VAR%
    ("write_redirect", r">(?!&|\s*(?:/dev/null|nul)(?:$|[\s;&|)]))"),  # 2>&1、/dev/null 不算
)
_DYNAMIC_SHELL_BY_KIND: Final = tuple(
    (kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _DYNAMIC_SHELL_PATTERNS
)


def effective_shell(env: object = None) -> str:
    """實際跑指令的 shell（terminal 與 Auto 審查員共用）：非 Windows 一律 bash，Windows 照 env。"""
    if sys.platform != "win32":
        return "bash"
    shell = str(env or "powershell")
    return shell if shell in _WINDOWS_SHELLS else f"unsupported:{shell}"


def shell_note(shell: str) -> str:
    """指令工具說明裡的執行環境，照 ``effective_shell`` 給的 shell 寫（開發者通道回報 #1）。"""
    if shell == "bash":
        return (
            "在個人硬碟沙盒中執行 Linux 的 bash 指令（Touka 跑在 Linux，例如 Docker：env 參數"
            "不影響、一律 bash；不要用 PowerShell 語法或 Windows 磁碟路徑）"
        )
    return "在個人硬碟沙盒中執行 PowerShell 或 WSL 指令"


def has_chaining_metacharacters(command: str) -> bool:
    """Return True if `command` contains shell chaining/injection metacharacters.

    These characters allow injecting additional commands after an otherwise
    safe-looking prefix (e.g., `ls; rm -rf /`). Their presence in a command
    that the policy would auto-approve is a prompt-injection red flag.
    """
    return bool(CHAIN_METACHAR_RE.search(command))


def has_embedded_commands(command: str) -> bool:
    """C5 放寬時仍要升級的寫法：``$(…)``、反引號、``<(``、``>(``、heredoc 與 bash 可能拆得不同的.

    串接（``; | && ||``、換行）不算。
    """
    dollar_quoted = any(m[1] for m in _DOLLAR_QUOTE_RE.finditer(command))
    return dollar_quoted or bool(RELAXED_ESCALATION_RE.search(command))


def dynamic_shell_kind(command: str) -> DynamicShellKind | None:
    """Auto 模式下只有人能核准的動態 shell 寫法；好幾種同時出現時取最強的，沒有回 ``None``。

    每一類各自找，不用一個整串的 ``finditer``：整串比對時前面的字元會被別類吃掉
    （``$(eval x)`` 會被當成替換）。
    """
    for kind, pattern in _DYNAMIC_SHELL_BY_KIND:
        if pattern.search(command):
            return kind
    return None
