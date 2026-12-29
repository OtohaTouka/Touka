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
from src.models.safety import AuthPoliciesConfig
from src.sandbox_kernel.spec import EXECUTOR_ENV_ALLOWED
from src.utils import hard_floor, readonly_command
from src.utils.command_safety import dynamic_shell_kind
from src.utils.git_command import (
    BLOCKED_COMMIT_NAMES,
    CREDENTIAL_FILE_SUFFIXES,
    PRIVATE_KEY_SUFFIXES,
)
from src.utils.hard_floor import classify_hard_floor, is_secret_path, may_match_secret
from src.utils.presence import RELAXABLE_TURN
from src.utils.readonly_command import (
    READONLY_COMMANDS,
    READONLY_PROGRAMS,
    SOURCE_KINDS,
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
    "rg -g '*.ts' -g '*.tsx' --type=js foo",
    "rg -g '*.java' foo",
    "sort -t , -k 2 a.csv",
    "sort -t, -k2 a.csv",
    "head -n 5 -- *.csv",
    "cat logs/*.log src/*.txt",
    # 名字裡有 key、env 但不是金鑰檔的
    "cat src/keys.py src/monkey.keys src/environment.ts prod.environment",
    "cat src/grid_rsa.py",
    "cut -d '=' -f 2 a.txt",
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
    # 沒給路徑就搜現在的資料夾：一般資料夾照樣免審，只列檔名的不看
    'rg ""',
    "cd sub && rg foo",
    "cd sub && grep -rn foo",
    "cd sub/deep && ls | grep foo | wc -l",
    "cd .github && ls",
    "cd .git && pwd",
    "cd .github && find -name '*.yml'",
    # bash 的 echo 只把 -n、-e、-E 當旗標，其他 - 開頭的字照印：常拿來當分隔線
    'ls; echo "---"; cat a.txt',
    "echo ---",
    'echo "--- a.py ---" && head -n 5 a.py',
    'echo "-- done"',
    "echo -n --- -x --help",
    "echo -neE a",
    "echo -- ---",
    "echo -- *",
    # 沒加引號的 --include=*.py：bash 只會展開成 --include= 開頭、.py 結尾的檔名，還是這個旗標
    "grep -rn foo --include=*.py .",
    'grep -rn "foo" src --include=*.ts --include=*.tsx',
    "rg foo --glob=*.py --iglob=*.md src",
    # 心跳、小幫手資料夾以外的同名檔不是金鑰
    "cat config.json.bak",
    "cat sub/config.json.old ToukaHeartbeat/README.md",
    "ls ToukaHeartbeat/config.json.bak",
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
    # 只列檔名的程式照樣再看一次底線：遞迴列放金鑰的資料夾是 F2，拆開寫、先 cd 進去也一樣
    'find "Touka"Heartbeat -type f',
    "cd ToukaHeartbeat && find . -type f",
    "cd local_bridge; find -type f",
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
    # 萬用字元展開後可能是私鑰或帳密檔；最後一段沒有寫明副檔名的一律不算
    "cat id_rs?",
    "cat ./id_*",
    "cat certs/server.ke?",
    "cat certs/server.*",
    "cat ./*.pe?",
    "head -- *.p??",
    "cat keys/*_ed25519",
    "cat store.kdb?",
    "cat secring.gp?",
    "cat sec*.gpg",
    'grep -h "" certs/*.ke?',
    "cd certs && cat s*",
    "cat README*",
    "cat -- *.bak",
    "cat certs/*.old",
    "cat certs/*.properties",
    "cat src/*.py*",
    # 金鑰檔的備份、名稱.env、主機的私鑰
    "cat id_rsa.bak",
    "cat certs/server.key.old",
    "cat ssh_host_rsa_key",
    "cat prod.env",
    "cat deploy/PROD.ENV",
    "cat prod.env.local",
    "cat users.json.bak",
    # 看上層資料夾才認得出來的兩個金鑰檔（心跳、小幫手），備份與改名也算
    "cat ToukaHeartbeat/config.json.bak",
    "cat ToukaHeartbeat/config.json.old",
    "cat ToukaHeartbeat/config/config.json.1",
    "cat ToukaHeartbeat/old_config.json",
    "cat TOUKAHEARTBEAT/Config.JSON.txt",
    "cat Touka*/config.json.bak",
    "cat local_bridge/pairing.json.old",
    "cat local_bridge/./pairing.json_1",
    "cd local_bridge && cat pairing.json.old",
    "cd ToukaHeartbeat && grep -f config.json.bak x",
    "grep -f prod.env x",
    "diff prod.env a",
    "grep -f .hidden x",
    # cd 進去之後沒給路徑：預設讀的就是那個資料夾
    'cd .git && rg ""',
    "cd .git && grep -rn url",
    "cd .git && grep -r -e url",
    "cd .git && rg --regexp=url",
    'cd sub/.aws && rg ""',
    'cd sub/.aws && grep -rn ""',
    "cd sub && cd .aws && rg x",
    "cd .git; cd nope; rg url",
    "cd ToukaHeartbeat && rg token",
    "cd ToukaHeartbeat && rg -f README.md",
    "cd local_bridge && grep -r -f README.md",
    # echo 的萬用字元會列出那裡的檔名
    "echo ../*",
    "echo /etc/*",
    "echo a/../../*",
    # - 開頭的字照印，但沒加引號的萬用字元照舊看
    "echo --- *",
    "echo --- /etc/*",
    "echo -*",
    "echo -- -*",
    "echo --- [ab]",
    # 沒加引號的萬用字元只放行「--include=*.程式碼副檔名」這一種
    "grep -rn foo --include=*.json .",
    "grep -rn foo --include=*rc .",
    "grep -rn foo --include=.e*.py .",
    "grep -rn foo --include=*.py* .",
    "grep -rn foo --include=*/*.py .",
    "grep -rn foo --include=[a]*.py .",
    "grep -rn foo --include *.py .",
    "grep -rn foo --inc*=*.py .",
    "grep -rn foo --exclude-from=*.py .",
    "rg foo -g=*.py",
    "rg foo -g*.py",
    "rg foo -g *.py",
    "rg foo --type=p?",
    "ls --sort=*.py",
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
    # 黏在短旗標後面的 =：rg 會拿掉它，其他程式當成值的一部分
    "rg -e '[' -f=/etc/passwd a.txt",
    "rg -oNf=/etc/passwd a.txt",
    "rg -e x -f=../outside.txt a.txt",
    "rg -nf=.npmrc -e x a.txt",
    "rg -e x -f=id_rsa a.txt",
    "rg -g='*' x",
    "rg -g=.npmrc x",
    "rg -ng='.*' x",
    "rg -g='*.py' x",
    "rg -t=py x",
    "cut -d= -f1 a.txt",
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
    # -g、-t 比對到的隱藏檔 rg 也搜：只收「*.程式碼副檔名」與程式碼的類型
    "rg -g '*rc' x",
    "rg -g '*credentials' x",
    "rg --iglob='*pgpass' x",
    "rg -g '*git' -g config x",
    "rg -g '*.git' -g config x",
    "rg -g '*.aws' -g '*.json' x",
    "rg -g '*.npmrc' x",
    "rg -g '?npmrc' x",
    "rg -g '*.p?' x",
    "rg -g '**/*.py' x",
    "rg -t sh x",
    "rg -tall x",
    "rg --type=all x",
    "rg -t config x",
    "rg -t json x",
    "rg -t yaml x",
    # ripgrep 的 java 類型也比對 *.properties（設定檔）
    "rg -t java x",
    "rg -tjava x",
    "rg --type=java x",
    "rg -g '*.properties' x",
    "rg -t '*.py' x",
    "rg -g py x",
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


_OPEN_SKILL = ("/srv/skills/drawing",)  # 這段對話開著的技能（ADR-0388）


@pytest.mark.parametrize("folders", [(), _OPEN_SKILL], ids=["no-skill", "open-skill"])
@pytest.mark.parametrize("command", ALLOWED)
def test_allowed_table(command: str, folders: tuple[str, ...]):
    assert is_readonly_command(command, folders) is True


@pytest.mark.parametrize("folders", [(), _OPEN_SKILL], ids=["no-skill", "open-skill"])
@pytest.mark.parametrize("command", BYPASSES)
def test_bypass_table(command: str, folders: tuple[str, ...]):
    """開著技能只多了讀它附的檔：這張表一格都不能變."""
    assert is_readonly_command(command, folders) is False


def test_without_folders_a_full_path_is_never_readonly():
    """漏傳就是照舊；給了才算。"""
    command = f"cat {_OPEN_SKILL[0]}/references/a.md"
    assert is_readonly_command(command) is False
    assert is_readonly_command(command, _OPEN_SKILL) is True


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
        "cd a;cd b;cd c;cat " + " ".join(f"{i:x}*.py" for i in range(1_200)),
    ],
    ids=["many-statements", "three-cds", "many-paths", "long-cd", "many-globs"],
)
def test_long_commands_are_judged_quickly(command: str):
    """上限內最費工的寫法（很多句、cd 的每種組合）也在幾秒內判完。"""
    assert len(command) <= 10_000
    start = get_monotonic_ms()
    is_readonly_command(command)
    assert get_monotonic_ms() - start < 5_000


_THREE_CDS = "cd a; cd b; cd c; "


@pytest.mark.parametrize(
    "command",
    [
        _THREE_CDS + "grep -e x " + "git " * 2_400,
        _THREE_CDS + "grep -e x " + "gh " * 3_200,
        _THREE_CDS + "cat " + "a=b " * 2_400,
        "cd a; grep -e x " + "gh " * 3_200,
        f"cd {'d' * 3_000}; cat x y z",
        f"cd {'d' * 900};" + "cat x;" * 40 + "ls",
        "cat " + "a/b " * 2_400,
        _THREE_CDS + "grep -rn foo src",
    ],
    ids=["git", "gh", "paths", "one-cd", "long-cd", "long-cd-many", "no-cd", "short"],
)
def test_the_second_look_reads_a_bounded_amount(monkeypatch, command: str):
    """再看一次底線時交出去的字數有上限（``cd`` 的組合會把整條乘上好幾倍），而且不拆 F8.

    判斷在事件迴圈裡同步跑，太多就當作不是只看不改；數字數不看時間，慢的機器上也一樣。
    """
    read: list[int] = []
    look = readonly_command.classify_shell_paths

    def _look(text: str):
        read.append(len(text))
        return look(text)

    f8: list[object] = []
    monkeypatch.setattr(readonly_command, "classify_shell_paths", _look)
    monkeypatch.setattr(hard_floor, "_is_git_floor", f8.append)
    is_readonly_command(command)
    assert (sum(read) <= 40_000, f8) == (True, [])


def test_ordinary_long_commands_stay_inside_the_budget():
    """上限擋的是乘出來的量：一般長度的指令，配上 1～3 個 ``cd`` 都還算只看不改。"""
    names = " ".join(f"src/module_{i}.py" for i in range(110))
    assert len(names) > 1_800
    assert is_readonly_command(f"cd a && cd b && cd c && wc -l {names}") is True
    assert is_readonly_command(f"cd a && wc -l {names} {names} {names}") is True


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


_KEY_FILES = sorted(n for n in BLOCKED_COMMIT_NAMES if not n.startswith(".")) + [
    f"server{suffix}" for suffix in PRIVATE_KEY_SUFFIXES + CREDENTIAL_FILE_SUFFIXES
]


@pytest.mark.parametrize("name", _KEY_FILES)
def test_no_wildcard_spelling_of_a_key_file_is_readonly(name: str):
    """三份名單的每一個檔名：換掉任何一個字、截掉任何一段尾巴或開頭的寫法都不算只看不改。"""
    spellings = {f"{name[:i]}?{name[i + 1 :]}" for i in range(len(name))}
    spellings |= {f"{name[:i]}*" for i in range(len(name))}
    spellings |= {f"*{name[i:]}" for i in range(1, len(name))}
    assert [s for s in spellings if is_readonly_command(f"cat certs/{s}")] == []
    assert [s for s in spellings if is_readonly_command(f"cat -- {s}")] == []


@pytest.mark.parametrize("name", [*_KEY_FILES, "users.json", "connections.json", "hooks.json"])
def test_no_copy_of_a_key_file_is_readonly(name: str):
    """名單的每一個檔名：前後加了別的字（備份、改名）也不免審。"""
    copies = [f"{name}{tail}" for tail in (".bak", ".old.1", "_old", "-2023", "1")]
    copies += [f"{head}{name}" for head in ("old_", "backup-", "prod.")]
    assert [c for c in copies if is_readonly_command(f"cat certs/{c}")] == []


def test_source_kinds_never_name_a_key_or_a_hidden_config():
    """``rg -g '*.X'`` 也比對得到名字就叫 ``.X`` 的隱藏檔與資料夾：名單只能有程式碼的副檔名。"""
    keys = {s.removeprefix(".") for s in PRIVATE_KEY_SUFFIXES + CREDENTIAL_FILE_SUFFIXES}
    hidden = {n.removeprefix(".") for n in BLOCKED_COMMIT_NAMES}
    configs = {"env", "git", "ssh", "aws", "docker", "json", "yaml", "yml", "toml", "sh", "all"}
    assert not SOURCE_KINDS & (keys | hidden | configs)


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
    monkeypatch.setattr(safety, "is_readonly_command", lambda *_args: True)
    decision = _policy().evaluate(_relaxed("Auto", "cat .env"))
    assert decision.effect == "HUMAN_ONLY"
    assert decision.metadata.get("hard_floor") == "F2"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
def test_ls_and_git_push_is_f8(mode: str):
    decision = _policy().evaluate(_relaxed(mode, "ls && git push"))
    assert (decision.effect, decision.metadata.get("hard_floor")) == ("HUMAN_ONLY", "F8")


def test_yolo_chain_with_rm_rf_is_not_allow():
    assert _policy().evaluate(_relaxed("YOLO", "ls; rm -rf /")).effect != "ALLOW"


@pytest.mark.parametrize("mode", ["Auto", "YOLO"])
@pytest.mark.parametrize(
    "command",
    [
        "cat customers.csv",
        "pwd; cat customers.csv",
        "ls | cat 'customers.csv'",
        "ls && ca't' customers.csv",
    ],
)
def test_readonly_chain_checks_the_blacklist_on_every_statement(mode: str, command: str):
    """免審的串接不經審查員：``^cat`` 這種規則比整串只比得到第一句，所以每一句各比一次。"""
    config = _policy()
    assert config.evaluate(_relaxed(mode, command)).effect == "ALLOW"
    config.policies.critical_blacklist.append(r"^cat\s+.*customers")
    decision = config.evaluate(_relaxed(mode, command))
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
    """``do``、``then``、``time {`` 後面那一條也要看得到。"""
    decision = _policy().evaluate(_relaxed(mode, command))
    assert (decision.effect, decision.metadata.get("hard_floor")) == ("HUMAN_ONLY", floor)


@pytest.mark.parametrize(
    ("mode", "changed", "effect"),
    [
        ("YOLO", {}, "ALLOW"),
        ("YOLO", {READONLY_COMMANDS: False}, "ALLOW"),
        ("Auto", {}, "REVIEW"),
        ("Manual", {}, "CONFIRM"),
    ],
)
def test_a_chain_that_is_not_readonly_is_judged_as_before(
    mode: str, changed: dict[str, bool], effect: str
):
    """不是只看不改的：政策層不另外拆句比，和原本一樣（YOLO 的串接由終端那層升級）。"""
    context = _relaxed(mode, "true; kill -9 123")
    context = context.model_copy(update={"environment": {**context.environment, **changed}})
    assert _policy().evaluate(context).effect == effect
