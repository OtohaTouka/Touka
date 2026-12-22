"""只看不改的指令（ADR-0371，C1）：誰算、誰不算；底線與黑名單照舊最後覆蓋。

這是經維護者核准的放寬（禁令 20 要的對應檔）：允許表是會放寬的指令，繞法表全部不能算。
判斷是純函式；政策層的對照用 tracked 的 ``auth_policies.json.example``。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from src.models import safety
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import YOLO_CHAIN_REASON, AuthPoliciesConfig
from src.sandbox_kernel.spec import EXECUTOR_ENV_ALLOWED
from src.utils.command_safety import dynamic_shell_kind
from src.utils.hard_floor import classify_hard_floor, is_secret_path, may_match_secret
from src.utils.presence import RELAXABLE_TURN
from src.utils.readonly_command import (
    READONLY_COMMANDS,
    READONLY_PROGRAMS,
    _raw_ok,
    is_readonly_command,
)
from src.utils.time_utils import get_monotonic_ms

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_ACTOR = AgentIdentity.for_role(agent_id="ReadonlyProbe", role="Owner", is_human=False)

ALLOWED = [
    "ls -la",
    "cat a.py | head -n 20",
    "grep -n foo src",
    'grep -rn "TODO" .',
    "wc -l ./*.py",
    "wc -l -- *.py",
    "cd sub && ls && cat a.txt",
    'find . -name "*.py" -type f',
    "rg -n foo -g '*.py'",
    "tail -n 50 log",
    "tail -n +5 log",
    "sort -n a | uniq -c",
    "diff -u a b",
    "du -sh .",
    "head -20 a",
    "stat -c %s a",
    "pwd",
    "echo hi",
    "grep 中文 a.txt",
    "cat src/*.md",
    "ls; pwd",
    "grep -A3 -i foo a.txt || echo none",
    "cut -d , -f 1 a.csv | sort | uniq -c",
    "which python",
    "file a.bin",
    "find src -maxdepth 2 -type d -print",
    "rg -t py foo src",
    "tr a-z A-Z",
    "echo src/*",
    "ls ./*",
    "du -sh ./*",
    "cat src/*/config.yaml",
    "cd ToukaChat && cat package.json | head -n 5",
    "cd a && cd b && grep -rn foo .",
    "grep -r --include='*.py' foo src",
    'grep "it\'s" a.txt',
    "tail -n 5 -- a.log",
    "wc -l a.txt b.txt",
    "diff -uw a b",
    # 只列檔名的程式不看是不是隱藏檔、金鑰資料夾
    "ls -la .github",
    "find .github -name '*.yml'",
    "cd ToukaHeartbeat && ls",
    "cd ToukaHeartbeat && cat README.md",
    "tail -c 20K a.log",
    "find . -size +5M -mtime -3",
    "head -n -5 a",
]

BYPASSES = [
    # 會寫檔或執行程式的參數
    "find . -delete",
    "find . -exec rm {} ;",
    "find . -execdir ls",
    "find . -ok ls",
    "find . -fprint out",
    "find . -fprint0 out",
    "find . -fprintf out %p",
    "find . -fls out",
    "sort -o out a",
    "sort --output=out a",
    "sort --compress-program=sh a",
    "rg --pre sh foo",
    "rg --pre-glob '*' foo",
    "rg -z foo",
    "tail -f log",
    "tail -F log",
    "tail --follow log",
    "uniq a b",
    "file -C",
    # 重導向、變數、嵌入、分隔
    "ls > f",
    "ls >> f",
    "cat < a",
    "cat $X",
    "echo $(id)",
    "echo `id`",
    "ls & pwd",
    "ls\npwd",
    "ls\rpwd",
    "ls # x",
    "cat a\\ b",
    "ls !x",
    'echo "hi!"',
    "cat ~/x",
    # 看不見或像空白的字元、長度
    "ls\u00a0-la",
    "ls\u3000-la",
    "ls\u2800-la",
    "ls\u200b",
    "cat a\u200bb",
    "cat a\ufe0fb",
    # 萬用字元
    "sort *",
    "sort ./*.txt",
    "tail ./*.log",
    "diff ./a* b",
    "tail *",
    "rg x *",
    "find *",
    "ls .*",
    "wc -l *.py",
    "cat [ab]",
    "diff a*",
    # 路徑
    "cd ..",
    "cd /tmp",
    "cd -",
    "cd",
    "cat ../x",
    "cat /etc/passwd",
    "ls a/../../b",
    "cat C:/x",
    # 不收的程式與寫法
    "git status",
    "ls && git log",
    "env ls",
    "sudo ls",
    "/bin/ls",
    "./ls",
    "A=1 ls",
    "(ls)",
    "cat {..,x}/y",
    "{ ls; }",
    'echo "a',
    "",
    "research",
    "echo a | sh",
    "cat a | xargs rm",
    "cat a | tee b",
    "ls --hyperlink",
    "head -n x a",
    "pwd x",
    # 動態 shell：在 Auto 照舊只有人能核准
    "grep -rn eval .",
    "echo %PATH%",
    "echo powershell -enc x",
    "stat -c %s%n a",
    # 帶路徑的旗標值
    "grep -f /etc/passwd x",
    "wc --files0-from=/x",
    "wc --files0-from=list.txt",  # 清單裡寫什麼檔就讀什麼檔
    "du -X /x .",
    "find . -newer /etc/x",
    # 引號接起來才是金鑰檔名：底線看原文看不到，去掉引號再看一次
    'cat .e"nv"',
    "cat .'env'",
    "head -5 .en''v",
    'cat us"ers.json"',
    'grep -r x "Touka"Heartbeat',
    # 黏在短旗標上的值
    "grep -f.env x",
    "grep -inf.env x",
    # cd 之後的相對路徑（cd 可能沒成功，也可能只影響管線那一段）
    "cd ToukaHeartbeat && cat config.json",
    "cd local_bridge && cat pairing.json",
    "cd ToukaHeartbeat; cd nope; cat config.json",
    "cd ToukaHeartbeat && grep -rn token .",
    "cd ToukaHeartbeat && grep -rn token",
    "cd a && cd b && cd c && cd d && ls",
    # 萬用字元展開後可能是金鑰檔（只讀內容的程式）
    "cat users.jso?",
    "cat hooks.j*",
    "head -- *",
    "cat ./*",
    "cat Touka*/config.json",
    "cd Touka && cat l*/pairing.json",
    "wc -l ./*.json",
    # 路徑裡多一個 . 或 /，或萬用字元展開成放金鑰的資料夾
    "cd ToukaHeartbeat && cat ./conf*",
    "cd ToukaHeartbeat/ && cat conf*",
    "cat Touka*/./config.json",
    "cat Touka*//config.json",
    "cat ToukaHeartbeat/./conf*",
    "cat ToukaHeartbeat//conf*",
    "cat local_bridge/./p*",
    "cd local_bridge && cat ./pair*",
    "grep -rn token ToukaHeartbea?",
    "grep -rn x local_brid*",
    # diff 的檔案對資料夾、資料夾對資料夾都會讀到裡面的金鑰檔
    "diff config.json ToukaHeartbeat",
    "diff ToukaHeartbeat sub",
    "diff ./config.json ToukaHeartbeat/config",
    "cd ToukaHeartbeat && diff . sub",
    # 讀隱藏檔、私鑰與帳密檔
    "cat .git/config",
    "cd .git && cat config",
    "grep -rn url .git",
    "cat .npmrc",
    "head -c 4000 .npmrc",
    "cat .git-credentials",
    "cat ./.netrc",
    "cat sub/.aws/credentials",
    "cat id_rsa",
    "cat ID_RSA",
    "cat certs/server.key",
    "cat -- *.pem",
    "grep -f .hidden x",
    # echo 的萬用字元會列出那裡的檔名
    "echo ../*",
    "echo /etc/*",
    "echo a/../../*",
    # -- 是上一個旗標的值，後面的 -e 還是旗標
    "rg -g -- -e root /etc/passwd",
    "grep --include -- -e root /etc/passwd",
    "grep /etc/passwd -e root",
    # tail 的舊寫法：+1f 等於 -n +1 -f，永遠不結束
    "tail +1f a.log",
    "tail +1f -- a.log",
    "tail -- +1f",
    "tail +5 a.log",
    # 數字只收 ASCII，字尾只收大小單位
    "tail -５ a",
    "tail -c5f a",
    "tail -n 5f a",
    "head -n ５ a",
    # 句數太多：同時開幾千個行程
    "ls" + "|ls" * 50,
    # 搜得到隱藏檔、或遞迴比對時跟著連結走的
    "rg --hidden x",
    "rg --no-ignore x",
    "rg -g '*' x",
    "rg -g '.e*' x",
    "rg --glob='src/**' x",
    "rg --iglob '*ENV' x",
    "grep -r --include='.en*' x .",
    "grep -r --include='[.]env' x .",
    "grep -r --include='[[:punct:]]env' x .",
    "rg x -g '*.staging'",
    "rg x -g '*.prod'",
    "rg x -g '.env.s*'",
    "rg x -g '.*rc'",
    "grep -r x --include='.env.s*' .",
    "diff -r a b",
    "diff -N . sub",
    "diff --recursive a b",
    # 樣式給在 -e 時，第一個位置參數是檔案；長旗標可有可無的值後面是檔案
    "grep -e x /etc/passwd",
    "grep -ie x ../a",
    "rg --regexp=x /etc",
    "ls --color /etc",
    "rg --files /etc",
    "grep --max-count 5 x /etc/passwd",
    # 跟著連結走、會啟動別的程式、會卡住的旗標
    "grep -R x .",
    "find -L .",
    "rg -L x",
    "du -L .",
    "ls -L",
    "stat -L a",
    "diff -l a b",
    "file -z a",
    "rg --hostname-bin=x y",
    "grep -d read x a",
    "which ./ls",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_allowed_table(command: str):
    assert is_readonly_command(command) is True


@pytest.mark.parametrize("command", BYPASSES)
def test_bypass_table(command: str):
    assert is_readonly_command(command) is False


@pytest.mark.parametrize("command", ALLOWED)
def test_allowed_table_never_relies_on_a_floor(command: str):
    """放寬只換掉送審：允許的指令本來就不碰底線，也沒有動態 shell 寫法。"""
    assert classify_hard_floor("terminal_execute", command) is None
    assert dynamic_shell_kind(command) is None


@pytest.mark.parametrize("char", list("$`<>(){}\\~#!\n\r&"))
def test_raw_characters_are_refused_on_their_own(char: str):
    """原文這一關自己就要擋住每個字元，不靠動態 shell 或看不見的字元那兩關（各關獨立）。"""
    assert _raw_ok("cat a")
    assert not _raw_ok(f"cat {char}a")
    assert not _raw_ok(f"grep 'x{char}y' a")


def test_fifty_statements_is_the_limit():
    """上限寫字面值：50 句還算，51 句就交給審查員（一條管線會同時開那麼多行程）。"""
    assert is_readonly_command("ls" + "|ls" * 49) is True
    assert is_readonly_command("ls" + ";ls" * 50) is False


def test_ten_thousand_characters_is_the_limit():
    """上限寫字面值：剛好 10,000 字還算，多一個字就交給審查員。"""
    assert is_readonly_command("ls " + "a" * 9_997) is True
    assert is_readonly_command("ls " + "a" * 9_998) is False


@pytest.mark.parametrize(
    "command",
    [
        "ls;" * 3_000 + "ls",
        "cd a;cd b;cd c;" + "cat x;" * 1_600 + "ls",
        "cat " + "a " * 4_900 + "b",
        f"cd {'d' * 4_000};" + "cat x;" * 900 + "ls",
        "cd a;cd b;cd c;cat " + " ".join(f"{i:x}*" for i in range(2_000)),
    ],
    ids=["many-statements", "three-cds", "many-paths", "long-cd", "many-globs"],
)
def test_long_commands_are_judged_quickly(command: str):
    """上限內最費工的寫法（很多句、cd 的每種組合）也在幾秒內判完。"""
    assert len(command) <= 10_000
    start = get_monotonic_ms()
    is_readonly_command(command)
    assert get_monotonic_ms() - start < 5_000


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("users.jso?", True),
        ("sub/*", True),
        ("*env", True),
        ("USERS.*", True),
        ("Touka*/config.json", True),
        ("toukaheartbeat/*/config.json", True),
        ("l*/pairing.json", True),
        ("Touka*/./config.json", True),
        ("toukaheartbeat//conf*", True),
        ("ToukaHeartbea?", True),
        ("toukaheartbeat/c?nfig", True),
        ("*.staging", True),
        ("*.py", False),
        ("config.*", False),  # 上一層不是心跳的資料夾
        ("src/*.md", False),
        ("", False),
    ],
)
def test_glob_that_may_match_a_secret_file(path: str, expected: bool):
    assert may_match_secret(path.split("/")) is expected


@pytest.mark.parametrize(
    "path",
    ["users.json", "connections.json", "hooks.json", ".env", "ToukaHeartbeat/config.json"]
    + ["ToukaHeartbeat/config/config.json", "local_bridge/pairing.json"],
)
def test_every_secret_file_is_matched_by_its_own_name(path: str):
    """金鑰檔名單加了新的，萬用字元那一份也要認得：兩個判斷看同一份名單。"""
    parts = path.split("/")
    assert is_secret_path(parts) and may_match_secret(parts)
    assert may_match_secret([*parts[:-1], "*"])


def test_program_list_is_exact_and_has_no_git():
    expected = "ls cat head tail wc grep rg find pwd echo stat du which diff file sort uniq cut tr"
    assert frozenset([*expected.split(" "), "cd"]) == READONLY_PROGRAMS
    assert "git" not in READONLY_PROGRAMS


def test_executor_env_carries_no_command_config_vars():
    """「只讀」的前提：執行器不把改變這些程式行為的環境變數交進去。"""
    assert not EXECUTOR_ENV_ALLOWED & {
        "CDPATH",
        "BASH_ENV",
        "ENV",
        "RIPGREP_CONFIG_PATH",
        "GREP_OPTIONS",
        "MAGIC",
    }


def _relaxed(mode: str, command: str) -> PolicyContext:
    environment = {
        "auth_level": mode,
        "isolation": "executor",
        RELAXABLE_TURN: True,
        READONLY_COMMANDS: True,
    }
    return PolicyContext(
        actor=_ACTOR, resource=command, action="terminal_execute", environment=environment
    )


def _policy() -> AuthPoliciesConfig:
    return AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))


def test_floor_wins_over_readonly(monkeypatch):
    """讀金鑰的本來就不算只看不改；就算判斷錯成 True，底線照樣最後覆蓋。"""
    assert is_readonly_command("cat .env") is False
    monkeypatch.setattr(safety, "is_readonly_command", lambda _command: True)
    decision = _policy().evaluate(_relaxed("Auto", "cat .env"))
    assert decision.effect == "HUMAN_ONLY"
    assert decision.metadata.get("hard_floor") == "F2"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
def test_ls_and_git_push_is_f8(mode: str):
    decision = _policy().evaluate(_relaxed(mode, "ls && git push"))
    assert (decision.effect, decision.metadata.get("hard_floor")) == ("HUMAN_ONLY", "F8")


def test_yolo_chain_with_rm_rf_is_not_allow():
    assert _policy().evaluate(_relaxed("YOLO", "ls; rm -rf /")).effect != "ALLOW"


@pytest.mark.parametrize(
    "command",
    [
        "true; kill -9 123",
        "cd x && kill -9 123",
        "sleep 1 | kill -9 123",
        "ls\nkill -9 123",
        "ls\nki\\\nll -9 123",  # 反斜線接換行＝同一行
        "if true; then kill -9 123; fi",
        'ls; "kill" -9 123',
        "ls; (kill -9 123)",
    ],
)
def test_yolo_chain_checks_the_blacklist_on_every_statement(command: str):
    """``^kill`` 這種規則比整串只比得到第一句；串接照跑之後每一句都要比（黑名單恆拒）。"""
    decision = _policy().evaluate(_relaxed("YOLO", command))
    assert (decision.effect, "kill" in decision.reason) == ("DENY", True)


@pytest.mark.parametrize(
    "command", ["cat customers.csv", "pwd; cat customers.csv", "ls | cat 'customers.csv'"]
)
def test_auto_readonly_chain_checks_the_blacklist_on_every_statement(command: str):
    """Auto 免審的串接不經審查員，所以黑名單也要每一句各比一次。"""
    config = _policy()
    assert config.evaluate(_relaxed("Auto", command)).effect == "ALLOW"
    config.policies.critical_blacklist.append(r"^cat\s+.*customers")
    decision = config.evaluate(_relaxed("Auto", command))
    assert (decision.effect, "customers" in decision.reason) == ("DENY", True)


def test_auto_chain_that_goes_to_the_reviewer_is_not_split_for_the_blacklist():
    """送審的照舊只比整串：heredoc 內文以 ``format `` 開頭這類不會因為拆句變成 DENY。"""
    command = "cat <<'EOF'\nformat of the file\nEOF"
    assert _policy().evaluate(_relaxed("Auto", command)).effect == "REVIEW"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
@pytest.mark.parametrize(
    ("command", "floor"),
    [
        ("true; time { git commit -m x; }", "F8"),
        ("cd a && exec -a x git commit -m x", "F8"),
        ("cd a && env -a x git commit -m x", "F8"),
        ("for i in 1; do rm -rf ~; done", "F7"),
        ("if true; then docker compose down; fi", "F7"),
        ("while true; do cp x ToukaProxy/src/a.py; done", "F4"),
    ],
)
def test_the_floor_sees_the_command_after_a_reserved_word(mode: str, command: str, floor: str):
    """串接照跑之後，``do``、``then``、``time {`` 後面那一條也要看得到。"""
    decision = _policy().evaluate(_relaxed(mode, command))
    assert (decision.effect, decision.metadata.get("hard_floor")) == ("HUMAN_ONLY", floor)


def test_a_yolo_chain_has_its_own_audit_reason():
    """稽核只記第一個程式名：放寬後照跑的串接另外標明，才查得到。"""
    chain, single = (_policy().evaluate(_relaxed("YOLO", c)) for c in ("cd x && make", "make"))
    assert (chain.effect, chain.reason) == ("ALLOW", YOLO_CHAIN_REASON)
    assert single.effect == "ALLOW" and single.reason != YOLO_CHAIN_REASON


def test_yolo_chain_checks_a_custom_anchored_rule():
    config = _policy()
    config.policies.critical_blacklist.append("^deploy-prod")
    assert config.evaluate(_relaxed("YOLO", "deploy-prod now")).effect == "DENY"
    assert config.evaluate(_relaxed("YOLO", "make && deploy-prod now")).effect == "DENY"
    assert config.evaluate(_relaxed("YOLO", "make && echo deploy-prod")).effect == "ALLOW"


@pytest.mark.parametrize(
    ("mode", "changed", "effect"),
    [
        ("YOLO", {READONLY_COMMANDS: False}, "ALLOW"),
        ("YOLO", {RELAXABLE_TURN: False}, "ALLOW"),
        ("Auto", {}, "REVIEW"),
        ("Manual", {}, "CONFIRM"),
    ],
)
def test_without_the_relaxation_the_blacklist_is_unchanged(
    mode: str, changed: dict[str, bool], effect: str
):
    """開關關掉＝原本的行為：政策層不另外拆句比（YOLO 的串接在終端那層照舊升級）。"""
    context = _relaxed(mode, "true; kill -9 123")
    context = context.model_copy(update={"environment": {**context.environment, **changed}})
    assert _policy().evaluate(context).effect == effect
