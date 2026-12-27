"""Auto 動態 shell 的測試共用（ADR-0375）：試用時真的出現的兩條指令，以及和真的 bash 對照的隨機指令.

對照的做法：``plain_forms`` 說看得懂的指令，原文和它的平常寫法各跑一次（同樣的假指令、各自的
新資料夾），原文實際收到的參數要都在平常寫法的紀錄裡、寫出的檔要都是平常寫法列出的目標。
"""

from __future__ import annotations

import random
import re
from typing import Final

from src.utils import dynamic_shell

# 2026-12-22 試用第 3 則：heredoc 寫一支畫長條圖的程式再執行（逐字）
TRIAL_3: Final = r"""cat > make_chart.py <<'EOF'
import zlib, struct
W, H = 600, 400
data = [120, 150, 210, 180, 160]   # 1~5月銷售（自訂）
px = [[(255,255,255)]*W for _ in range(H)]
L, R, T, B = 50, 570, 30, 360
vmax = 250
def rect(x0,y0,x1,y1,c):
    for y in range(max(0,y0),min(H,y1)):
        for x in range(max(0,x0),min(W,x1)): px[y][x]=c
# gridlines
for v in range(0,vmax+1,50):
    y = B - int((B-T)*v/vmax); rect(L,y,R,y+1,(220,220,220))
rect(L,T,L+2,B+2,(0,0,0)); rect(L,B,R,B+2,(0,0,0))
cols=[(74,144,217)]*5
bw, gap = 60, 28
for i,v in enumerate(data):
    x0 = L+gap+i*(bw+gap); h=int((B-T)*v/vmax)
    rect(x0,B-h,x0+bw,B,cols[i])
def chunk(t,d):
    c=struct.pack('>I',len(d))+t+d
    return c+struct.pack('>I',zlib.crc32(t+d)&0xffffffff)
raw=b''.join(b'\x00'+bytes(v for p in row for v in p) for row in px)
png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',W,H,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(raw))+chunk(b'IEND',b'')
open('sales_chart.png','wb').write(png)
print('ok',len(png))
EOF
python3 make_chart.py"""
# 第 6 則：背景開伺服器、確認打得開、停掉；紀錄檔寫在 /tmp
_TRIAL_6: Final = (
    r"python3 server.py > TMP/server.log 2>&1 & PID=$!; "
    r"sleep 1.5; "
    r'echo "PID=$PID"; '
    r'curl -s -o TMP/out.html -w "HTTP %{http_code}\n" http://localhost:8765/; '
    r"head -c 200 TMP/out.html; "
    r"echo; "
    r"kill $PID; "
    r"sleep 0.5; "
    r"if kill -0 $PID 2>/dev/null; "
    r'then echo "STILL RUNNING"; '
    r'else echo "stopped"; '
    r"fi; "
    r'curl -s -m 2 -o /dev/null -w "after stop: %{http_code}\n" http://localhost:8765/ '
    r'|| echo "connection refused (expected)"; '
    r"cat TMP/server.log"
)
TRIAL_6: Final = _TRIAL_6.replace("TMP/", "/" + "tmp/")  # 逐字原文
TRIAL_6_IN_PROJECT: Final = _TRIAL_6.replace("TMP/", "")  # 紀錄檔與下載檔改寫在專案裡


# --- 和真的 bash 對照 ------------------------------------------------------------------------

BASH_CASES: Final = 300
# 沒有 * 與 ?：指令自己會建檔，兩邊展開的結果不同；加了引號的平常寫法會寫成沒加引號（底線看得到）
_ATOMS: Final = (
    "$X", '"$X"', "${X}", "$Y", '"$Y"', "$XY", '"${Y}"', "$?", '"$?"', "a", "nv", "b.c", "2", "35",
    "'b c'", '"d"', "'s\\t'", '"q\\"r"', '"p\\z"', '""', "''", "=", "+=", "-", "\\", "\\\n", "~",
    "{", "}", "{a,b}", ",", "#", "$", "%", "!", "^", "@", "/", ":", "\n", "[x]", "'\x01'",
    '"\x7f"', "é", "'é\x01\x7f'", " ", "  ", ";", "&&", "||", "\t", "'\n'", '"\n"', "(", ">", "<",
    "&", "2>", "\\ ", "'$X'", '"`"', "]",
)  # fmt: skip
_ENDINGS: Final = (
    "", "", "", "", " > f1", ">f2", " 1>f3", " 2>f4", ">'f5'", " 2>&1", " # $X '", " > d/f6",
    " &> f7", " >> f8", "2>f9", " >&-", " 2>/dev/null", " < f0", " > f1 > f2",
)  # fmt: skip
_STARTS: Final = (
    "", "", "", "false && X=zz; ", "false; ", "export Y=k; ", "for X in a c; do :; done; ",
    "if false; then X=w; fi; ", "true && Y=; ", "cd d; ", "cd m; ", "false && cd d; ",
    "cd d/e && ", "! args q && Y=q; ", "until true; do X=b; done; ", "X=b args z; ",
    "set -u; ", "set -uo pipefail; ",
    # 執行器給值的名字當成一句來設：不會改變後面怎麼讀
    "export HOME=d; ", "PATH=d; ", "TMPDIR=zz; ", "PYTHONPATH=q; ", "TERM=q; ", "TZ=q; ",
    "XDG_CACHE_HOME=q; ", "TOUKA_Q=q; ", "NO_COLOR=1; ", "GIT_CEILING_DIRECTORIES=q; ",
    "PIP_NO_INPUT=1; ", "PYTEST_ADDOPTS=q; ", "UV_PYTHON_DOWNLOADS=q; ",
)  # fmt: skip
_OPENERS: Final = (
    "<<'E'", '<<"E"', "<< 'E'", "<<-'E'", "<<E", "<<'E'x", "<<\\E", "<<'E' ",
)  # fmt: skip
_CLOSERS: Final = ("E", "E", "E", "\tE", "E ", " E", "Ex")
_BODY_LINES: Final = (
    "args BODY", "$X `args BODY`", "it's", '"', "E ", " E", "\tE", "F", "$(args BODY)", "", "\\",
)  # fmt: skip
# ``args`` 記下收到的參數，``body`` 記下標準輸入或 ``-c`` 後面的文字；跑的時候 PATH 是空資料夾
COMPARE_SCRIPT: Final = r"""
args() { printf '%s\0' "$#" "$@" >> "$ARGS_LOG"; return 1; }
body() {
  local text=
  if [ "$1" = -c ]; then text=$2; else IFS= read -r -d '' text; fi
  # 平常寫法不留內文結尾的換行
  printf '%s\0' 2 BODY "${text%"${text##*[!$'\n']}"}" >> "$ARGS_LOG"
}
export -f args body
mkdir runs logs empty
for case in cases/*; do
  name=${case##*/}
  mkdir -p "runs/$name/d/e/d/e" "runs/$name/d/d/e"
  echo zero > "runs/$name/f0"
  : > "logs/$name"
  text=$(cat "$case"; echo .)  # 句點保住結尾的換行
  (export ARGS_LOG="$PWD/logs/$name" TOP="$PWD/runs/$name" EMPTY="$PWD/empty"; cd "$TOP" &&
    PATH=$EMPTY /bin/bash -c "${text%.}
wait") </dev/null >/dev/null 2>&1
done
echo "compared"
"""
# 引號裡的先吃掉：heredoc 內文裡的 ``> f1`` 是文字
_REDIRECT_RE: Final = re.compile(
    r"'[^']*'|\"[^\"]*\"|(?<!\S)(?:&>>?|[0-9]?>>?|<) (?!&)(\S+)|(?<!\S)cd (?P<folder>\S+)"
    r"|(?<!\S)(?P<job>&)(?!\S)"
)
# 假指令只會有這幾種結束代碼（找不到指令是 127，拿資料夾當指令是 126）；沒有背景工作時 $! 是空的
REAL_NUMBERS: Final = {"?": ("0", "1", "126", "127", "2"), "!": ("",)}


def bash_cases(count: int = BASH_CASES, seed: int = 20261223) -> list[tuple[str, str]]:
    """用小文法隨機產生（種子固定）、``plain_forms`` 說看得懂的指令，和它的整條平常寫法.

    呼叫端要先把 ``$?`` 的值換成真的會出現的那幾個（``REAL_NUMBERS``），兩邊才比得起來。
    """
    rng = random.Random(seed)  # noqa: S311
    found: list[tuple[str, str]] = []
    while len(found) < count:
        command = _heredoc_case(rng) if rng.random() < 0.3 else _word_case(rng)
        if (forms := dynamic_shell.plain_forms(command)) is not None:
            found.append((command, forms[0]))
    return found


def runnable(plain: str) -> str:
    """平常寫法拿來跑的樣子：寫入目標只比文字（資料夾可能不存在），所以重導向改成不寫檔.

    每一組值接著跑：``cd`` 每次都從開頭的資料夾算（``$TOP``），背景的先等它結束（紀錄不會交錯）。
    """
    return _REDIRECT_RE.sub(_harmless, plain)


def _harmless(found: re.Match[str]) -> str:
    if found["folder"]:
        return f"cd $TOP/{found['folder']}"
    if found["job"]:
        return "& wait;"
    return ">&1" if found[1] else found[0]


def _word(rng: random.Random) -> str:
    return "".join(rng.choices(_ATOMS, k=rng.randint(1, 4)))


def _args(rng: random.Random) -> str:
    words = " ".join(_word(rng) for _ in range(rng.randint(1, 3)))
    return f"args {words}{rng.choice(_ENDINGS)}"


def _assignments(rng: random.Random) -> str:
    return "".join(
        f"{rng.choice(('X', 'Y', 'XY', 'Xnv'))}{rng.choice(('=', '=', '=', '+='))}{_word(rng)}"
        f"{rng.choice(('; ', '; ', ' ; ', chr(10), ' && '))}"
        for _ in range(rng.randint(1, 3))
    )


def _word_case(rng: random.Random) -> str:
    call = _args(rng)
    if rng.random() < 0.2:
        call = f"for X in a 'nv' {rng.choice(('1', '$?', ''))}; do {call}\ndone"
    return _assignments(rng) + rng.choice(_STARTS) + call


def _heredoc_case(rng: random.Random) -> str:
    body = "\n".join(rng.choices(_BODY_LINES, k=rng.randint(0, 3)))
    same_line = rng.choice(("", f"; {_args(rng)}", " # it's", " && args same", " 'x\ny'", " | :"))
    first = f"body{rng.choice((' > f6', ''))} {rng.choice(_OPENERS)}{same_line}"
    return f"{_assignments(rng)}{first}\n{body}\n{rng.choice(_CLOSERS)}\n{_args(rng)}"


def misread(plain: str, original: bytes, reading: bytes, files: set[str]) -> str | None:
    """Bash 真的收到的參數、寫出的檔，有沒有哪個不在平常寫法裡；有就回說明."""
    known = _calls(reading)
    if strange := [call for call in _calls(original) if call not in known]:
        return f"bash got {strange}, the plain form gives {known}"
    targets = {found[1] for found in _REDIRECT_RE.finditer(plain)}
    return None if files <= targets else f"bash wrote {files - targets}, not in {targets}"


def _calls(log: bytes) -> list[list[str]]:
    calls: list[list[str]] = []
    fields = log.decode("utf-8", "replace").split("\0")[:-1]
    while fields:
        size = int(fields[0])
        calls.append(fields[1 : size + 1])
        fields = fields[size + 1 :]
    return calls
