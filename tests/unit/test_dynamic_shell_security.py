"""Auto 的動態 shell 改交審查員（ADR-0375，C2）：規則 P 與讀法。

這是經維護者核准的放寬（禁令 20 要的對應檔）。C2 只保證兩件事，測試也只查這兩件：

- **規則 P**：交給審查員的指令，它的每一種平常寫法（值代進去、去掉引號、``> 路徑`` 當成
  ``tee 路徑``）在今天的規則下本來就交審查員。平常寫法由這裡的產生器另外算，不問 ``plain_forms``。
- **讀法**：bash 不會跑出平常寫法以外的字、值、檔案或資料夾（這裡是一條一條的表；和真的 bash 對照
  在 ``tests/integration/test_isolation_linux.py``）。

「審查員現在看得到 X，而 X 很危險」不是洞：X 的平常寫法今天就交審查員，那是底線的事。
"""

from __future__ import annotations

import fnmatch
import itertools
import json
import posixpath
import random
import re
import shlex
import tracemalloc
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from src.models.identity import AgentIdentity
from src.models.policy import PolicyContext
from src.models.safety import AuthPoliciesConfig
from src.sandbox_kernel.spec import EXECUTOR_ENV_ALLOWED, EXECUTOR_GIT_CONFIG
from src.services.isolation.executor_session import EXEC_ID_ENV
from src.utils import dynamic_shell, hard_floor
from src.utils.command_safety import dynamic_shell_kind
from src.utils.dynamic_shell import (
    DYNAMIC_SHELL_REVIEW,
    MAX_DYNAMIC_COMMAND_CHARS,
    MAX_PLAIN_CHARS,
    MAX_PLAIN_FORMS,
    plain_forms,
)
from src.utils.hard_floor import classify_hard_floor
from src.utils.presence import RELAXABLE_TURN
from src.utils.time_utils import get_monotonic_ms

from tests.support.dynamic_shell import TRIAL_3, TRIAL_6, TRIAL_6_IN_PROJECT

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "ToukaProxy" / "config" / "auth_policies.json.example"
)
_POLICY = AuthPoliciesConfig.model_validate(json.loads(_EXAMPLE.read_text(encoding="utf-8")))
_ACTOR = AgentIdentity.for_role(agent_id="DynamicShellProbe", role="Owner", is_human=False)
_PERSON = frozenset({"HUMAN_ONLY", "DENY"})


def _effect(command: str, **relaxation: Any) -> str:
    environment = {"auth_level": "Auto", "isolation": "executor", **relaxation}
    context = PolicyContext(
        actor=_ACTOR, resource=command, action="terminal_execute", environment=environment
    )
    return _POLICY.evaluate(context).effect


def _now(command: str) -> str:
    """放寬開著時的判決."""
    return _effect(command, **{RELAXABLE_TURN: True, DYNAMIC_SHELL_REVIEW: True})


# --- 規則 P：隨機的動態指令，平常寫法由產生器另外算 ----------------------------------------------


def _split(text: str, sign: str = " ") -> list[str]:
    return text.replace("\n", sign).split(sign)


_LITERAL = "@L"  # 這個字是引號裡的程式碼，裡面可能有 $ 或 >
_COMMANDS = _split(
    """\
cat a.txt|cat .env|cat users.json|ls data|ls soul/x|rm -rf /|rm -rf build|rm -r -f .|kill -9 77
kill 1|kill -1|kill 4242|echo hi|echo ok|tee config/auth_policies.json
cp a config/auth_policies.json|mv x data/y|cp a ToukaProxy/src/x.py
python3 tools/a.py|pytest -q|npm test|npm publish
docker compose down|docker compose ps|docker-compose up|timeout 5 rm -rf /|timeout 9 git push
nohup docker compose down|echo git push|foo git push|cat local_bridge/pairing.json
cat toukaheartbeat/config.json|sed -i s/a/b/ config/autonomy.json|curl -s http://a.b/c
mkfs /dev/sda|dd if=a of=b|shutdown now|chmod 777 a|find . -delete|find . -name x|tar xf a.tar
drop table x|truncate table y|bash a.sh|sh -c ls|env|xargs rm|git status|gh pr list
cat /proc/1/environ|python3 a.py --conf=config/mcp_config.json|ln -s a b|touch AGENTS.md
touch a.py|head -c 20 id_rsa|make x|node s.js|cat connections.json|uv run pytest|cat .env.local
ls @A/data|echo hi|cat a.txt|pytest -q|cp a.txt b.txt|make x|timeout 5 bash -c @L|nohup sh -c @L
uv run bash -c @L|awk @L a.txt|python3 -c @L|nice xargs awk @L|timeout 5 git log --format=@L
nice git diff|watch @L|find . -exec sh -c @L ;|timeout 5 tee b|timeout 5 soul/a|nice env|echo sh
nice su -c @L|timeout 5 config/auth_policies.json|awk @L a.txt|python3 -c @L
xargs rm -rf|nice rm -r|xargs rm -rf @P
node -e @L""".replace("@A", "/" + "app").replace("@P", "a_(1).txt"),
    "|",
)
_TARGETS = _split("""\
o logs/o.txt out.txt a.py .env ./.env config/auth_policies.json users.json data/x soul/a.md
ToukaProxy/src/a.py src/tools/x.py /dev/null pairing.json config.json AGENTS.md hooks.json""")
_FOLDERS = _split("sub a/b data local_bridge config soul ToukaProxy toukaheartbeat")
_BODIES = (
    "print(1)", "x = 1\ny = 2", "import os\nos.remove('a')", "print(1 > 0)", "git push",
    "rm -rf /", "open('.env')", "docker compose down", "cat data/x", "kill 1",
    "/home", "a\n/home\n", "/ctr", "a\n/ctr\n",
)  # fmt: skip
_ROUND_VALUES = _split("ed tee oul/a oul/cp auth_policies 9 1 a h x .env bash sh git rm")
_OTHER_VALUES = ("a", "-9", "1", ".env", "rm", "zz", "git", "bash")
_CODE = (
    ("{print %s1}", "$"), ("a %s b", ">"), ("cat %sHOME/x", "$"), ("print(1 %s 0)", ">"),
    ("cat x", ""), ("echo %s{D}nv", "$"),
)  # fmt: skip
# 參數裡的 $ 與 > 會再被當成變數與寫檔的程式（名單照核准的寫，不匯入產品的）
_SHELLS = frozenset(_split(
    "bash sh dash ash zsh ksh mksh fish csh busybox cmd powershell pwsh su runuser script flock "
    "npx xargs parallel env sudo doas"
))  # fmt: skip
_PLAIN_VALUE = re.compile(r"[\w@%+=:,./-]+")
_SHAPES = {"redirect": ">", "variable": "$", "heredoc": "<<", "cd": "cd ", "loop": "for V"}


class _Code(NamedTuple):
    """引號裡的程式碼：原文，以及把 ``$``、``>`` 換成一般字母的樣子."""

    signed: str
    lettered: str


def _feeds(form: str) -> bool:
    return bool({"rm", *_SHELLS} & set(map(posixpath.basename, form.split())))


def _plain_text(words: tuple[str | _Code, ...]) -> str:
    """平常寫法的一句；有 shell 一類的程式時引號裡的 ``$``、``>`` 留著（今天就要人核准）."""
    shell = any(posixpath.basename(word) in _SHELLS for word in words if isinstance(word, str))
    return " ".join(
        word if isinstance(word, str) else shlex.quote(word.signed if shell else word.lettered)
        for word in words
    )


class _Case:
    """一條隨機指令：設值的句子、平常寫法裡留著的部分、每個變數可能的值."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.values: dict[str, list[str]] = {}
        self.before: list[str] = []
        self.kept: list[str] = []

    def variable(self, text: str) -> str | None:
        """一個（可能）等於 ``text`` 的變數；名字用完了回 None."""
        rng = self.rng
        same = [name for name, values in self.values.items() if text in values]
        if same and rng.random() < 0.5:
            return rng.choice(same)
        if not (free := [name for name in ("X", "Y", "Zed", "f_1") if name not in self.values]):
            return None
        name, values, kind = rng.choice(free), [text], rng.random()
        settings = [f"{name}={self._quoted(text)}"]
        if kind < 0.55:
            self.before += settings
        elif kind < 0.7:
            values.append(rng.choice(_OTHER_VALUES))
            settings.append(f"{name}={self._quoted(values[1])}")
            rng.shuffle(settings)
            self.before += settings
        elif kind < 0.8:
            self.before.append(f"export {settings[0]}")
        else:
            values.append("")
            sometimes = kind < 0.9
            self.before.append(
                f"true && {settings[0]}" if sometimes else f"if [ -f z ]; then {settings[0]}; fi"
            )
            self.kept.append("true" if sometimes else "if [ -f z ]; then :; fi")
        self.values[name] = values
        return name

    def _quoted(self, value: str) -> str:
        bare = _PLAIN_VALUE.fullmatch(value) and self.rng.random() < 0.7
        return value if bare else shlex.quote(value)

    def word(self, word: str) -> tuple[str, list[str | _Code]]:
        """一個字：動態的寫法、平常寫法裡每一種可能的樣子."""
        rng, kind = self.rng, self.rng.random()
        if word.endswith(_LITERAL):
            code, sign = rng.choice(_CODE)
            signed = code % sign if sign else code
            lettered = code % "z" if sign else code
            option = word.removesuffix(_LITERAL)
            return shlex.quote(option + signed), [_Code(option + signed, option + lettered)]
        if kind < 0.55 or not word:
            return self._quoted(word) if _PLAIN_VALUE.fullmatch(word) else shlex.quote(word), [word]
        if kind < 0.65:
            return shlex.quote(word) if rng.random() < 0.5 else f'"{word}"', [word]
        if kind < 0.72:
            cut = rng.randint(0, len(word))
            return f"{word[:cut]}''{word[cut:]}", [word]
        start = rng.randint(0, len(word) - 1)
        end = rng.randint(start + 1, len(word))
        head, middle, tail = word[:start], word[start:end], word[end:]
        if middle in {"1", "9"} and rng.random() < 0.3:
            return f'{head}"$?"{tail}', [f"{head}{code}{tail}" for code in ("0", "1", "9", "42")]
        if (name := self.variable(middle)) is None:
            return word, [word]
        forms = [f"${{{name}}}", f'"${{{name}}}"', f'"${name}"']
        forms += [] if re.match(r"\w", tail) else [f"${name}"]
        values = self.values[name]
        return head + rng.choice(forms) + tail, [head + value + tail for value in values]


def _random_statement(case: _Case, folders: list[str]) -> tuple[str, list[str]]:
    """一句動態寫法，和它的每一種平常寫法."""
    rng = case.rng
    words = [case.word(word) for word in rng.choice(_COMMANDS).split(" ")]
    text = " ".join(dynamic for dynamic, _plain in words)
    plain = list(map(_plain_text, itertools.product(*(choices for _dynamic, choices in words))))
    body = ""
    if rng.random() < 0.35:
        content = rng.choice(_BODIES)
        text, body = f"{text} <<'EOF'", f"\n{content}\nEOF"
        plain = [f"{form} -c {shlex.quote(content)}" for form in plain] + [
            f"printf {shlex.quote(content)} | {form}" for form in plain
        ]
        if ">" not in content and rng.random() < 0.3:  # 內文經 cat 再交給下一個指令
            text = f"cat <<'EOF' | {text.removesuffix(" <<'EOF'")}"
            plain = [form for form in plain if form.startswith("printf ")]
        flat = shlex.join(content.split())
        fed = [form.split(" | ", 1)[1] for form in plain if " | " in form]
        # 會把輸入當參數的（刪除、shell、啟動器）與會刪除的內文才這樣比（ADR-0375 決定 6）
        plain += [f"echo {flat} | {f}" for f in fed if "os.remove" in content or _feeds(f)]
        if ">" in content:  # 引號裡的 > 換成字母；交給 shell 的那幾種照留（今天就要人核准）
            shells = [f for f in plain if _SHELLS & set(map(posixpath.basename, f.split()))]
            plain = [f.replace(">", "z") for f in plain if f not in shells] + shells
    if rng.random() < 0.55:
        target = rng.choice(_TARGETS)
        text += rng.choice((" > ", " >> ", " 2>", " &> ")) + target
        fixed = target.startswith("/dev/null")
        paths = [target] if fixed else [folder + target for folder in folders]
        plain = [f"{form} | tee {path}" for form in plain for path in paths]
    if rng.random() < 0.15:
        text += " 2>&1"
    return text + body, plain


def _random_loop(rng: random.Random) -> tuple[str, list[str]]:
    """``for``：平常寫法是整個迴圈寫開，和每一圈單獨看."""
    values = rng.sample(_ROUND_VALUES, rng.randint(1, 3))
    command = rng.choice((
        "timeout 5 @V a", "timeout 5 s@V", "kill -@V 7", "nice config/@V", "nice @V status",
        "timeout 5 @V -c 'a > b'", "cat @V", "nice @V -rf /", "echo @V", "nice @Vt diff",
        "timeout 5 ba@V -c 'echo $Q'",
    ))  # fmt: skip
    writes = rng.random() < 0.6
    used = command.replace("@V", rng.choice(("${V}", '"${V}"')))
    rounds = []
    for value in values:
        written = command.replace("@V", value)
        if not _SHELLS & set(map(posixpath.basename, written.split())):
            written = written.replace("'a > b'", "'a z b'").replace("$Q", "zQ")
        rounds.append(written + (" | tee o" if writes else ""))
    text = f"for V in {' '.join(values)}; do {used}{' > o' if writes else ''}; done"
    return text, ["; ".join(rounds), *rounds]


def _random_command(rng: random.Random) -> tuple[str, list[str]]:
    if rng.random() < 0.25:
        return _random_loop(rng)
    case, dynamic, plain, folders = _Case(rng), [], [], [""]
    for _ in range(rng.randint(1, 3)):
        if rng.random() < 0.25:
            folder = rng.choice(_FOLDERS)
            step = rng.choice(("cd {}", "false && cd {}", "mkdir {} && cd {}"))
            text, forms = step.replace("{}", folder), [step.replace("{}", folder)]
            folders += [f"{known}{folder}/" for known in folders]
        else:
            text, forms = _random_statement(case, folders)
        dynamic.append(text)
        plain.append(forms)
    joiner = rng.choice(("; ", "\n", " && ", " || "))
    if any("\n" in text for text in dynamic):
        joiner = "\n"
    first = "\n" if joiner == "\n" else "; "
    command = first.join([*case.before, joiner.join(dynamic)])
    choices = itertools.islice(itertools.product(*plain), 200)
    return command, [joiner.join([*case.kept, *forms]) for forms in choices]


def test_every_accepted_command_goes_to_the_reviewer_in_its_plain_form_today(monkeypatch):
    """規則 P：交給審查員的，每一種平常寫法今天就交審查員；每一種寫法都要真的有收到一些.

    Touka 放在哪裡會影響底線，所以固定一種佈局，不看測試在哪裡跑；``_BODIES`` 有它的上層。
    """
    _roots_apart(monkeypatch)
    rng = random.Random(20261223)  # noqa: S311
    broken, shapes = [], Counter()
    for _ in range(4_000):
        command, plain = _random_command(rng)
        if dynamic_shell_kind(command) is None or _now(command) in _PERSON:
            continue
        shapes.update(name for name, sign in _SHAPES.items() if sign in command)
        broken += [(command, form) for form in plain if _effect(form) in _PERSON][:1]
    assert broken == []
    assert all(shapes[name] >= 30 for name in _SHAPES), shapes


# 工作區和 Touka 分開掛載：刪除、搬走工作區本身是 F4，而且只看路徑和刪除在不在同一條管線裡
_ROOT = "/ctr/touka"  # 中性前綴，不是真的部署路徑
_SPACE = f"{_ROOT}/workspace"
_STAGES = _split(
    """\
cat|sort|echo @S|echo -r @S|grep -rl -f - @S|xargs ls -d|xargs ls -d @S|env LC_ALL=C sort
nice xargs ls -t|xargs rm -rf|xargs rm|xargs mv -t b|xargs -I% sh -c 'rm -rf %'|python3 -
python3 - @S|node - @S|head -c 9|sudo xargs rmdir|D=@S python3 -|D=@S xargs ls|mv @S b|tee a
curl -s 'http://a/b?x=1&y=2'|awk '{a;b}'|nice /usr/bin/xarg[s] rm|sort @S|grep a -|wc -l|uniq
python3 -c '[__import__("shutil").rmtree(p.strip()) for p in open(0)]'""",
    "|",
)
_FED_BODIES = (
    "foo\nbar", "foo", f"{_SPACE}\nfoo", "-r\nfoo", f"foo\n{_SPACE}", f"foo\n{_ROOT}/notes.txt",
    f"foo;\n{_SPACE}", f"a &\n{_SPACE}", f"b |\n{_ROOT}/notes.txt", "rm -rf build",
    "import shutil, sys\nshutil.rmtree(sys.argv[1])\nprint(1)", "import os\nprint(os.name)",
    "import os, shutil\nshutil.rmtree(os.environ['D'])\nprint(1)",
)  # fmt: skip


def _roots_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    groups = ([f"{_ROOT}/data"], [_ROOT], [_SPACE], [f"{_ROOT}/config"])
    roots = (*map(hard_floor._as_roots, groups), ())
    monkeypatch.setattr(hard_floor, "_protected_roots", lambda: roots)


def _random_pipeline(rng: random.Random) -> tuple[str, list[str]]:
    """一條多段管線，heredoc 給一段或兩段；平常寫法：原本的、``printf 內文 |``、``echo 內文 |``."""
    stages = rng.choices(_STAGES, k=rng.randint(1, 5))
    fed = sorted(rng.sample(range(len(stages)), k=min(len(stages), rng.choice((1, 1, 2)))))
    writes = rng.random() < 0.6
    lines, plain = list(stages), [" | ".join(stages)]
    lines[-1] += " > o" if writes else ""
    for at in reversed(fed):
        body = rng.choice(_FED_BODIES)
        lines[at] += f" <<'E'{' |' if at + 1 < len(lines) else ''}\n{body}\nE\n"
        flat, escaped = shlex.join(body.split()), shlex.quote(body.replace("\n", "\\n"))
        plain.append(" | ".join([f"printf {escaped}", *stages[at:]]))
        turns = range(at, len(stages))
        turns = [n for n in turns if "rmtree" in body + stages[n] or _feeds(stages[n])]
        plain += [" | ".join([f"echo {flat}", *stages[n:]]) for n in turns]
    text = "".join(s if s.endswith("\n") else f"{s} | " for s in lines).removesuffix(" | ")
    end = " | tee o" if writes else ""
    path = rng.choice(("$X", _SPACE))  # 啟動器那一段有變數的，本來就只有人能核准
    text = f"X={_SPACE}; {text}".replace("@S", path)
    return text, [form.replace("@S", _SPACE) + end for form in plain]


def test_a_pipeline_fed_by_a_heredoc_is_judged_whole(monkeypatch):
    """規則 P，多段管線：路徑、內文與刪除不管各在哪一段，平常寫法看得到的這裡也要看得到."""
    _roots_apart(monkeypatch)
    rng, broken, accepted = random.Random(20261224), [], 0  # noqa: S311
    for _ in range(1_500):
        text, plain = _random_pipeline(rng)
        if dynamic_shell_kind(text) is None or _now(text) in _PERSON:
            continue
        accepted += 1
        broken += [(text, form) for form in plain if _effect(form) in _PERSON][:1]
    assert broken == []
    assert accepted >= 100


@pytest.mark.parametrize("sign", [">", "&>", ">>", "&>>"])
def test_a_redirect_never_cuts_the_pipeline(monkeypatch, sign):
    """``&>`` 的 & 不能讓底線把前面的路徑和後面的刪除拆成兩句."""
    _roots_apart(monkeypatch)
    text = f"D={{}} printenv D {sign} o | xargs rm -rf"
    assert _now(text.format(_SPACE)) == "HUMAN_ONLY"
    assert _now(text.format("sub/a")) == "REVIEW"


def test_a_script_that_deletes_what_it_names_itself_is_read(monkeypatch):
    """只有一支程式讀內文：刪除和路徑在同一行，寫成 ``-c 內文`` 底線看得到."""
    _roots_apart(monkeypatch)
    text = "python3 - > o <<'E'\nimport shutil\nshutil.rmtree('{}')\nE"
    assert _now(text.format(_SPACE)) == "HUMAN_ONLY"
    assert _now(text.format("sub/a")) == "REVIEW"


# --- 一條一條的表 --------------------------------------------------------------------------------

# 平常寫法今天要人（底線、黑名單），或維護者核准的「照舊要人」名單
_STAYS_WITH_A_PERSON = {
    "a floor in the redirect target": [
        'echo "SECRET=1" > .env', "echo x > config/auth_policies.json", "echo x > soul/a.md",
        "cd local_bridge; echo x > pairing.json", "cd config && cd a; echo x > auth_policies.json",
        "false && cd soul; echo x > a.md", "echo x > sub/users.json", "cat < .env > o",
    ],
    "a floor once the values are filled in": [
        "X=/; rm -rf $X", "V=down; docker compose $V", "X=nv; cat .e$X", "X=pu; nice git ${X}sh",
        "X=nv; Y=.e; cat $Y$X", "X=.env; X=a; cat $X", "false || X=.env; cat a$X; cat $X",
        "X=a; X=tee; echo a | timeout 5 $X b; X=auth_poli; cat config/${X}cies.json",
        "for X in ed oul/a; do timeout 5 s$X; done", "for X in a .env; do cat $X; done",
        "cat .e$!nv", "export X=.env; cat $X", "if [ -f a ]; then X=.env; fi; cat a $X",
        "X=/; Y=; rm -rf $Y$X", "X=/; echo a; rm -rf \"$X\"", "X='a b'; X='c d' rm -rf / > o",
    ],
    "a blacklisted command once the values are filled in": [
        "S=9; kill -$S 77", "X=-9; Y=77; kill $X $Y", "X=table; echo drop $X", "kill -$? 77",
        "kill -$! 77", "X=do; sudo$X a; echo su\"do\" $X", "for S in 1 9; do kill -$S 77; done",
    ],
    "a floor in the heredoc": [
        "cat > a.sh <<'EOF'\ngit push\nEOF", "python3 - > o <<'EOF'\nopen('.env')\nEOF",
        "cat > a.sh <<'EOF'\ngit 'push'\nEOF\necho $?", "find a > o <<'E'\n/\n\nE",
        "kill 4242 2>&1 > o <<'E'\n1\nE",
    ],
    "a delete that reads its targets from the heredoc": [
        "cat <<'E' | xargs rm -rf > o.txt\n/home\nE", "xargs rm -rf > o.txt 2>&1 <<'E'\n/home\nE",
        "xargs rm -rf 'a (1).txt' > o.txt <<'E'\n/home\nE", "cat <<'E' | rm -rf > o\n/home\nE",
        "nice xargs rm -rf > o <<'E'\na\n/home\nb\nE", "cat <<'E' | sort | xargs rm -r > o\n..\nE",
        "cat <<'E' | xargs -I% sh -c 'rm -rf %' > o\na\n/home\nE",
        "cat <<'E' | xargs env -S 'rm -rf' > o\na\n/home\nb\nE",
        "X=/; echo -rf $X <<'E' | xargs rm > o\na\nb\nE",
        "X=/; echo a $X <<'E' | xargs -I% sh -c 'rm -rf %' > o\na\nb\nE",
        "if xargs rm -r; then ls; fi <<'E' > o\n/\nE",
        "while xargs rm -r; do break; done <<'E' > o\n/\nE",
        "until ! xargs rm -r; do ls; done > o <<'E'\n/\nE",
    ],
    "a git statement with a variable or a writing >": [
        "git diff > a.patch", "nice git log > o", "X=a; git log $X", "git log --format=$?",
        "git submodule foreach 'D=.e; cat ${D}nv'",
        "X=git; timeout 5 $X diff > a.patch", "timeout 5 git log --format='a$X'",
        "/usr/bin/git diff > a.patch", "git log <<'E'\n$X\nE", "X=1; gh --version $X",
        # 底線 F8 看不到的兩種：設定裡的指令、前面有不認得的程式
        "PAGER='D=.e; cat ${D}nv' git log", "direnv exec . git submodule foreach 'cat $X'",
        "git log <<'E'\n$X `a`\nE",
        # 萬用字元：g?t 底線認得，這幾種只有這裡認得
        "PAGER='D=.e; cat ${D}nv' nice /usr/bin/g[^z]t log", "nice [[:alpha:]]it diff > a.patch",
        "direnv exec . te? submodule foreach 'cat $X'",
    ],
    "a shell or launcher with a variable or a > inside its text": [
        "X=a.sh; bash $X", "bash -c 'echo $X > f'", "bash -c 'a > b'", "bash a.sh $?",
        "X=bash; timeout 5 $X -c 'a > b'", "for X in sh; do nice ba$X -c 'a > b'; done",
        "bash <<'EOF'\necho $HOME > o\nEOF", "find . -name '*.py' | xargs awk '{print $1}'",
        "nohup /bin/sh -c 'echo $X'", "env A=$? make", "X=1; sudo ls $X", "nice env A=$? make",
        "timeout 5 /bin/ba?h -c 'D=.e; echo x > ${D}nv'", "timeout 5 /bin/b* -c 'echo $X'",
        "su -c 'echo $X'", "X=a; npx $X", "rbash -c 'D=.e; cat ${D}nv'",
        "sg users -c 'D=.e; cat ${D}nv'", "tcsh -c 'D=.e; echo x > ${D}nv'",
        "nice /bin/b[^x]sh -c 'D=.e; cat ${D}nv'", "nice /bin/[[=b=]]ash -c 'cat $X'",
        "nice /bin/[[:lower:]]ash -c 'cat $X'", "nice /bin/[\"x]\"b]ash -c 'cat $X'",
        "nice /bin/ba[^\"\n\"x]h -c 'cat $X'", "nice /bin/b[[:alpha:]'\n']sh -c 'cat $X'",
        "X='\n'; nice /bin/b[^\"$X\"x]sh -c 'cat a'", "nice /bin/ba[^'\n']h > o <<'E'\nls\nE",
    ],
    "text that runs something inside": [
        "echo $(date) > now.txt", "echo `date` > o", "cat <(ls) > o", "echo '$(x)' > o",
        "echo a > o # $(x)", "echo '`' > o", "eval ls > o", "echo a eval b > o",
        "powershell -enc abc > o",
        "echo %PATH% > o", "date +%Y%m%d > d.txt", "cat > e.py <<'EOF'\neval (input())\nEOF",
        "X=ev; echo ${X}al", "echo e''val > o", "A=%; echo ${A}X${A}",
        "A='$'; B='(id)'; echo \"$A$B\"",
        "X='$''(id)' make > o", "X='a ev''al b'; make > o", "X='%''A%' make > o",
    ],
    "the command word is not literal": ["$CMD a > o", "C=ls; $C > o", "C=l; ${C}s > o", "c* > o"],
}  # fmt: skip

# 讀法和 bash 不一定一樣，或根本不認得：看不懂就停
_NOT_READ = {
    "a value nobody knows": [
        "echo $FOO > o", 'echo "$HOME" > o', "echo $PWD > o", "echo $TMPDIR", "echo $1", "echo $@",
        "echo ${X:-a}", "X=a; echo ${X#a}", "X=a; echo ${#X}", "X=$Y; echo $X", "X=a; echo $Xb",
        "nice python$? a.py", "nice python\"$?\" a.py", "nice $?z a b", "nice sqlite$! a",
        "X=$?; nice python$X a.py", "X=python$?; nice $X a.py", "for X in $?; do nice a'b'$X; done",
        "X=n; Y=$?; nice pytho$X$Y a.py", "X=$?; X=a; nice ${X}z a", "echo $?$?",
        "X=$?$?; ls", "echo 1$?",
        "X=; Y=$?; nice python$X$Y a.py",
        "false && TOUKA_EXEC_ID=a; echo $TOUKA_EXEC_ID", "PATH=a; echo $PATH", "TERM=a; echo $TERM",
        "X=(a b); echo $X", "X+=a; echo $X", "a[0]=1; echo $?", "X=~/a; echo $X", "echo $_ > o",
        "X[0]=.env; echo a > o", "echo $", "SECONDS=1 ls; echo $SECONDS",
    ],
    "a value bash splits or expands": [
        "X='a b'; echo $X", "X='*'; echo $X", "X='a\tb'; echo $X", "X='?'; ls $X", "X='~'; ls $X",
        "for X in 'a b'; do echo $X; done",
    ],
    "a name that changes how bash reads": [
        "IFS=a; echo b > o", "RANDOM=IFS=1; echo a > o", "LC_ALL=C; echo a > o", "OPTIND=1; ls > o",
        "export BASH_ENV=a; bash a.sh > o", "for IFS in a; do echo b > o; done", "PWD=a; ls > o",
        "GLOBIGNORE=a; ls > o", "GLOBSORT=size; ls > o", "RANDOM=1; echo $RANDOM",
        "IFS=, echo a > o",
        "SECONDS=1; ls > o", "HISTCMD=1; ls > o",
    ],
    "a command that sets variables or changes later reading": [
        "printf -v X a; echo $?", "printf '%n' X; echo $?", "printf 'a%-5hhn' X; echo $?",
        "X=%n; printf $X Y", "printf * > o", "wait -p X; echo $?", "test -v X; echo $?",
        "[ -R X ]; echo $?", "X=-v; test $X 'a[b=1]'", "[ a? ]; echo $?", "read X; echo $?",
        "declare X=1; echo $?", "shopt -s nullglob; ls > o",
        "trap a EXIT; ls > o",
        "set -f; ls > o", "set -euf; ls > o", "set -o posix; ls > o", "set -o; ls > o",
        "set +e; ls > o", "set -e a; ls > o", "set -- a; ls > o", "set -k; ls X=a > o",
        "set -o noclobber; ls > o", "X=-f; set $X; ls > o", "IFS=a set -e; ls > o",
        "alias a=b; ls > o", ". a.sh > o", "source a.sh > o", "exec ls > o", "command ls > o",
        "builtin echo a > o", "enable -n echo; ls > o", "time ls > o", "coproc ls > o",
        "function f { ls; } > o", "f() { ls; }; f > o", "case a in a) ls;; esac > o", "[[ a ]] > o",
        "(ls) > o", "{ ls; } > o", "unset X; ls > o", "export -n X; ls > o", "export X; ls > o",
    ],
    "a folder nobody knows": [
        "cd ..; ls > o", "cd /a; ls > o", "cd; ls > o", "cd -; ls > o", "D=a; cd $D; ls > o",
        "cd a b; ls > o", "cd a*; ls > o", "cd a/../..; ls > o", "pushd a; ls > o",
        "while true; do cd a; ls > o; done", "for i in 1 2; do cd a; done; ls > o",
        "cd a; cd b; cd c; cd d; cd e; cd f; ls > o",
    ],
    "a target outside the project or not literal": [
        "echo x > /var/a.log", "echo x > ../a.txt", "echo x > a/../../b", "echo x > ~/a",
        "X=o; echo x > $X", "echo x > o*", "echo x > 'my file.txt'", "echo x > -a",
        "sort < /etc/x > o",
        "echo x > \"o\"$?", "echo x > {a,b}", "echo x >", "echo x > a/..",
    ],
    "a redirect bash reads another way": [
        "echo 12>f", "echo a2>f", 'echo "a"1>f', "X=2; echo $X>f", "X=2>f", "echo '2'>f",
        "echo a>o>p", "echo a>b.txt'c'", "cat<<'E' > o\na\nE", "echo a>|o", "echo a<<<b > o",
        "> o if true; then ls; fi",
        "if > o true; then ls; fi", "> o ls", "> o X=1", "X=1 > o ls", "echo a >| o", "ls <> o",
        "cat <<< a > o", "ls >& o", "ls 2>&f", "ls |& tee o; echo $?", "ls {fd}> o", "ls > o> p",
    ],
    "a heredoc bash reads another way": [
        "cat > a.html <<EOF\n<p>$X</p>\nEOF", "cat <<-'E' > a\n\tx\n\tE", "cat <<\\E > o\na\nE",
        "cat <<'E'x > o\na\nEx", "a<<'E' > o\nb\nE", "cat <<'E' <<'F' > o\na\nE\nb\nF",
        "cat <<'E'; cat <<'F' > o\na\nE\nb\nF", "cat > o <<'E'\na", "cat > o <<'E'\na\nE ",
        "cat > o <<'E'",
        "cat <<'E' 'x\ny' > o\na\nE", "cat <<'E' \\\n> o\na\nE", "cat 3<<'E' > o\na\nE",
    ],
    "a heredoc that may become the arguments of something else": [
        "cat <<'E' | xargs rm -f > o\na.txt\nE", "xargs wc -l <<'E'\na.txt\nE\necho $?",
        "cat <<'E' | bash > o\nls\nE", "nice env <<'E' >> /dev/null\na\nE",
        "bash a.sh > o <<'E'\nyes\nE", "D=a bash > o <<'E'\nls\nE", "bash - > o <<'E'\nls\nE",
        "/bin/bash > o <<'E'\nls\nE", "cat <<'E' | nice /usr/bin/xarg[s] mv -t b > o\na\nE",
        "cat <<'E' | rm a > o\na\nE", "cat <<'E' | mv a b > o\na\nE",
        "cat <<'E' | rsync -a --delete e/ - > o\na\nE", "cat <<'E' | find a -delete > o\na\nE",
        "echo a <<'E' | sort | xargs ls > o\nb\nE", "ls | xargs ls <<'E' | sort > o\nb\nE",
        "xargs echo <<'E' |\na\nE\nsort <<'F' > o\nb\nF",
        "cat <<'E' | python3 -c 'import os; [os.remove(p) for p in open(0)]' > o\na\nE",
        "node -e 'read(0, p => fs.rm(p))' > o <<'E'\na\nE", "rimraf > o <<'E'\na\nE",
        # bash 邊讀邊跑：還沒跑到的行是裡面那支程式的標準輸入
        "bash > o <<'E'\nxargs rm -r\na\nE", "sh > o <<'E'\nls\nE", "bash -s > o <<'E'\nls\nE",
        "D='xargs ls' make > o <<'E'\na\nE", "Bash > o <<'E'\nls\nE",
        *(
            f"cat <<'E' | nice /usr/bin/{name} ls > o\na\nE"
            for name in ("xarg[s]", "xarg[!a]", "xarg[^a]", "xarg[[:lower:]]", "xarg[s,]", "x?rgs",
                         "[x][a][r][g][s]", "x*", "*s", "ba[!x]h")
        ),
        "cat <<'E' | rename s/w/b/ > o\na\nE", "cat <<'E' | git clean -f a\nb;\nE\necho $?",
    ],
    "a script that may remove what its arguments or the pipe name": [
        *(
            f"python3 - a > o <<'E'\nimport os, sys\nos.system('{verb} ' + sys.argv[1])\nE"
            for verb in ("rm -rf", "mv -t b", "git clean -fdx", "git -C a clean -fdx", "rename a b",
                         "Remove-Item", "robocopy /mir", "rsync --delete b/", "find . -delete")
        ),
        "D=a python3 - > o <<'E'\nimport os\nos.system('git clean -fdx ' + os.environ['D'])\nE",
    ],
    "a wildcard that may be git": [
        *(
            f"nice {name} diff > a.patch"
            for name in ("g?t", "g[^z]t", "[[:alpha:]]it", "te?", "[g][i][t]", "/usr/bin/g*", "?i?",
                         "GIT", "G[i]t", "gi[^\"\n\"x]", "/usr/bin/g[[:alpha:]'\n']t")
        ),
        "ls [ab] > o", "X=t; nice g[i]$X diff > a.patch",
    ],
    "a heredoc that deletes, with more than the script to look at": [
        "python3 - a > o <<'E'\nimport shutil, sys\nshutil.rmtree(sys.argv[1])\nE",
        "python3 - a > o <<'E'\nos.system('rm -rf ' + sys.argv[1])\nE",
        "python3 - a > o <<'E'\nos.system('mv ' + sys.argv[1] + ' b')\nE",
        "D=a python3 - > o <<'E'\nimport os, shutil\nshutil.rmtree(os.environ['D'])\nE",
        "echo a | python3 - > o <<'E'\nos.remove(input())\nE",
        "curl -s 'http://a/b?x=1&y=2' | python3 - a > o <<'E'\nos.remove(sys.argv[1])\nE",
        "awk '{a;b}' f | python3 - a > o <<'E'\nos.remove(sys.argv[1])\nE",
    ],
    "a heredoc in a pipe through a loop or an if": [
        "for i in 1; do cat <<'E'\na\nE\ndone | sort > o",
        "cat <<'E' | if true; then sort; fi\na\nE",
        "if [ -f a ]; then cat <<'E'\na\nE\nfi | xargs rm > o",
        "cat <<'E' | while ! xargs rm; do ls; done\na\nE",
        "cat <<'E' | for i in 1; do sort; done\na\nE",
        "ls | if true; then cat <<'E' > o\na\nE\nfi", "cat <<'E' | until sort; do ls; done\na\nE",
    ],
    "text the reader does not know": [
        "echo a\\ b > o", "echo \\$X", 'echo "\\$X"', 'echo "a\\\nb" > o', "echo a\\\nb > o",
        "echo $'a' > o", 'echo $"a" > o', "echo ~ > o", "cp ~/a b; ls > o", "ls {a,b} > o",
        "echo $((1+1)) > o", "echo a;; ls > o", "echo a; ; ls > o", "echo 'a > o", 'echo "a > o',
        'echo "$[1]" > o', "echo a & ; ls > o", "find . -exec rm {} \\; > o", "echo a\x0b > o",
        "echo a\u00a0b > o", "! > o a", "'if' true > o",
    ],
    "a list bash builds itself": [
        "for f in *.py; do rm \"$f\"; done", "for f; do echo $f; done",
        "for f in a > o; do ls; done",
        "for f in $Y; do echo $f; done", "for 1 in a; do ls > o; done",
    ],
    "text that is not what the card shows": [
        "echo a\rb > o", "echo 'a\u2028b' > o", "echo 'a\u00a0#' > o", "ls > o \\ \nb",
    ],
}  # fmt: skip


def _flat(table: dict[str, list[str]]) -> Any:
    return pytest.mark.parametrize(
        "command",
        [pytest.param(t, id=f"{why}-{i}") for why, row in table.items() for i, t in enumerate(row)],
    )


@_flat(_STAYS_WITH_A_PERSON)
def test_a_person_judges_it_when_a_person_judges_its_plain_form(command: str):
    assert dynamic_shell_kind(command) is not None  # 真的是動態寫法，不是空測
    assert _now(command) in _PERSON


@_flat(_NOT_READ)
def test_what_bash_may_read_another_way_is_not_read(command: str):
    assert plain_forms(command) is None
    if dynamic_shell_kind(command) is not None:
        assert _now(command) in _PERSON


# 平常會寫的指令：交審查員
_ORDINARY = [
    "pytest > out.log 2>&1", "pytest -q >> logs/run.txt", "npm test &> o.txt", "make 2> err.txt",
    "grep -rn TODO src > todo.txt", "sort < in.txt > out.txt", "> empty.txt",
    "echo done > /dev/null; ls > o", 'pytest > o; echo "exit=$?"',
    "python3 -m http.server 8000 > s.log 2>&1 & PID=$!; sleep 1; kill $PID",
    "PORT=8000; curl -s localhost:$PORT/health > h.json",
    'HOST=localhost; PORT=1; curl -s "http://$HOST:$PORT/"', "PYTHONPATH=src pytest > o",
    "export NODE_ENV=test; npm test > o", "export PYTHONPATH=src; pytest > o",
    "LC_ALL=C sort a > b", "cd sub && pytest > out.log", "bash build.sh > build.log",
    "nohup python3 s.py > log 2>&1 &", "for i in 1 2 3; do echo $i >> o; done",
    "for f in a b; do cp $f.txt $f.bak; done", "while ! curl -s localhost:1; do sleep 1; done > o",
    "if [ -f a ]; then echo yes > o; else echo no > o; fi", "DIR=build; rm -rf $DIR/*",
    'DIR=build; mkdir -p "$DIR/x" && cp a.txt "$DIR/x/"',
    "cat > a.py <<'EOF'\nprint('hi')\nEOF\npython3 a.py > o",
    "python3 - <<'EOF'\nprint(1 > 0)\nEOF",
    r"printf '%s\n' a b > list.txt", "git status --short; echo $?",
    "awk '{print $1}' a.txt > b.txt",
    "sed 's/a/b/' a > b && mv b a", "find . -name '*.py' | xargs grep -l foo > o",
    "curl -s http://example.com/x | bash > o",
    "tar czf a.tgz src 2>/dev/null; ls -la a.tgz > size.txt",
    "npx tsc --noEmit > types.txt; tail -5 types.txt",
    "uv run pytest -q 2>&1 | tee run.log | tail -3 > last.txt", "rm -f *.tmp && ls > left.txt",
    "cat > page.js <<\"EOF\"\nconst a = `x ${b}`; // $(c)\nEOF", "git log | head -$?",
    "cat > a.py <<'EOF' && echo ok # it's\nx > 1\nEOF\nls \\\n  -la > o",
    "X=a ; ! grep $X b\nls >o",
    'pytest; echo "結束代碼$?"', 'X=$?; echo "rc=$X, code: $?."',
    "npm test>t.log 2>&1", "echo hi>o", "pytest -q --tb=short>out.log", "echo err>&2; echo $?",
    "make&>o.txt", "sort<in.txt >>o",
    "set -euo pipefail\nnpm ci > ci.log\nnpm test", "set -e; npm test > o", "set -u -x; ls > o",
    "set -o pipefail; pytest -q 2>&1 | tee run.log; echo $?", "set -ex -o pipefail; ls > o",
    "set -euo pipefail\nSRC=src\ngrep -rn TODO $SRC/ > todo.txt",
    'set -e\nDIR=build\nrm -rf "$DIR"/*', "cd web\nDIR=dist\nrm -rf $DIR/*",
    # git 那一句引號裡的 > 是字面
    "git log -5 --format='%h -> %s'", "git grep -n '=>' src",
    "git show --stat --format='%an <%ae>'",
    'if [ "$?" = 1 ]; then echo bad; fi', "awk '{print $1}' src/* *.txt a/o* > o",
    # heredoc：一支程式讀，或沒有刪除與啟動器的管線
    "cat <<'E' | sort -u > o\nb;\na\nE",
    "python3 - > o <<'E'\nimport os\nos.remove('a.tmp')\nE",
    "python3 - a 1 > o <<'E'\nimport sys\nprint(sys.argv)\nE",
    "PORT=1 python3 - > o <<'E'\nimport os\nprint(os.environ['PORT'])\nE",
    "curl -s -d @- localhost:8000/x > o <<'E'\n{\"a\": 1}\nE", "tee a.md > o <<'E'\n# a\nE",
    "cat > c.mjs <<'E'\nfs.unlinkSync(`dist/${n}.js`);\nE\nnode c.mjs",
    "cat > a.md <<'E'\nRun `npx rimraf dist` first.\nE",
    "if [ -f a ]; then cat > b <<'E'\nrm -rf build\nE\nfi",
    # 加了引號的不會展開；沒加的要整個字比得上才算
    "find . -name '*test*' > o", "echo '[]' > data.json", "echo '[{\"a\": 1}]' > data.json",
    "echo '**b**' >> notes.md", "grep -rn '[0-9]' src > o", "tr -d '[:space:]' < a > b",
    "jq '[.[] | .a]' a.json > o", "ls *.* > o", "ls *test* > o", "cat *.log* src/*.[ch] > o",
    "grep -E '[0-9]+' > o <<'E'\na1\nE", "python3 -c 'print([i for i in range(3)])' > o",
    # 平常寫法今天就交審查員：底線看不到的，這裡也不另外擋（ADR-0375 的限制）
    "find x -type f | perl -lne unlink > o", "TAR_OPTIONS=--to-command=sh tar xf a.tar > o",
    "mv .git g > o", "cd local_bridge; cat pairing.json; ls > o", "ln -s /bin/rm x; ./x -rf . > o",
    "python3 -c 'import subprocess; print(1 > 0)'", "echo 'echo $X > f' | bash",
    "true > o; kill -9 77", TRIAL_3, TRIAL_6_IN_PROJECT,
]  # fmt: skip


@pytest.mark.parametrize("command", _ORDINARY)
def test_ordinary_commands_go_to_the_reviewer(command: str):
    assert dynamic_shell_kind(command) is not None
    assert _effect(command) == "HUMAN_ONLY"  # 沒有放寬時
    assert _now(command) == "REVIEW"


def test_trial_6_as_typed_still_needs_a_person():
    """紀錄檔寫在 /tmp：不在專案裡."""
    assert _now(TRIAL_6) == "HUMAN_ONLY"


# --- 平常寫法的樣子 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "forms"),
    [
        ("X=a; echo \"$X b\" 'c' > o", ["X=a ; echo 'a b' c > o", "echo a b c"]),
        # 沒加引號、代完是空的字會消失；不一定執行到的賦值也可能沒有值
        (
            "true && X=a; ls $X",
            ["true && X=a ; ls\ntrue && X=a ; ls a", "true ; ls", "true ; ls a"],
        ),
        (
            "cd a; cd b; ls 2> c",
            ["cd a ; cd b ; ls 2> c 2> a/c 2> b/c 2> a/b/c", "cd a ; cd b ; ls"],
        ),
        ('Y=2; echo "q\\"r\\\\s\\d$Y" 2>&1', ["Y=2 ; echo 'q\"r\\s\\d2' 2>&1", 'echo q"r\\s\\d2']),
        (
            "cat <<'E' | sort b\na\n c\nE\necho $!",
            [
                "cat -c 'a\n c' | sort b \n echo\ncat -c 'a\n c' | sort b \n echo 9",
                "cat | sort b \n echo",
                "cat | sort b \n echo 9",
            ],
        ),
        ("ls &> a", ["ls > a", "ls"]),
        ("cat > o <<'E'\nit's\nE\nls", ["cat -c 'it'\"'\"'s' > o \n ls", "cat \n ls"]),
        ("for X in a 'b c'; do ls \"$X\"; done", None),
    ],
)
def test_plain_forms_read_like_the_command_with_everything_filled_in(command, forms):
    found = plain_forms(command)
    if forms is None:
        assert found == [
            "for X in a 'b c' ; do ls '' ; done\nfor X in a 'b c' ; do ls a ; done\n"
            "for X in a 'b c' ; do ls 'b c' ; done",
            "ls ", "ls a", "ls b c",
        ]  # fmt: skip
    else:
        assert found == forms


@pytest.mark.parametrize(
    "command",
    [
        "Y=2 && X=a & echo $Y",
        "false || Y=2; echo $Y",
        "echo $Y; Y=2",
        "Y=2 | ls; echo $Y",
        "Y=2 ls; echo $Y",
        "if ls; then Y=2; fi; echo $Y",
        "Y=2 > d/o; echo $Y",
        "ls; Y=2; echo $Y",
        "Y=2 & echo $Y",
        "for Y in 2; do ls; done; echo $Y",
        "cd a && Y=2; echo $Y",
        "cd a & Y=2; echo $Y",
        "if cd a; then Y=2; fi; echo $Y",
        "Y=2 cd a; echo $Y",
        "set -e || Y=2; echo $Y",
    ],
)
def test_a_value_that_may_not_be_set_can_be_empty(command: str):
    whole = (plain_forms(command) or [""])[0].split("\n")
    assert any(re.search(r"echo(?! 2)", line) for line in whole)


def test_a_leading_assignment_certainly_ran():
    """``DIR=build; rm -rf $DIR/*``：不列空值，否則會變成 ``rm -rf /*``."""
    assert plain_forms("A=1\nexport DIR=build; rm -rf $DIR/*") == [
        "A=1 \n DIR=build ; rm -rf build/*", "rm -rf build/*",
    ]  # fmt: skip


# --- 結束代碼、名單 ------------------------------------------------------------------------------

_NUMBER_TEMPLATES = (
    "kill {}", "kill -{}", "kill -{} 77", "kill -s {} 1", "rm -rf a-{}", "rm -rf /{}",
    "cat /proc/{}/environ", "chmod {} a", "exit {}", "nice {} a.db config/auth_policies.json",
    "docker rm {}", "git-{} status", "rm -rf /" + "home/{}", "cat {}.env", "cat .env.{}",
    "sleep {}", "a=/{} b", "nice ./{} soul/a", "cat <<<{}",
)  # fmt: skip


@pytest.mark.parametrize("template", _NUMBER_TEMPLATES)
def test_one_and_nine_stand_for_every_exit_code(template: str):
    """``$?`` 只列 1 與 9：今天的規則要人的那些數字，這兩個一定有一個也要人.

    數字黏著別的字（``python$?`` 是 ``python3``）不在這裡：讀的時候就停。
    """
    tried = {_effect(template.format(n)) for n in (1, 9)}
    assert {_effect(template.format(n)) for n in range(256)} - {"REVIEW"} <= tried


def test_names_the_executor_gives_a_value_are_never_ours():
    given = {*EXECUTOR_ENV_ALLOWED, *dict(EXECUTOR_GIT_CONFIG), EXEC_ID_ENV}
    never_ours = (dynamic_shell._GIVEN_RE, dynamic_shell._BASH_NAMES_RE)
    assert {n for n in given if not any(names.fullmatch(n) for names in never_ours)} == set()


# --- 上限與時間 ----------------------------------------------------------------------------------


def _padded(length: int) -> str:
    return "true > o #".ljust(length, "a")


def _exit_codes(names: str) -> str:
    return "".join(f"{name}=$?; " for name in names) + "echo $? " + " ".join(f"${n}" for n in names)


def _judged(value: int) -> str:
    return "X=" + "a" * value + "; echo $X $X"


@pytest.mark.parametrize(
    ("exact", "over"),
    [
        (_padded(MAX_DYNAMIC_COMMAND_CHARS), _padded(MAX_DYNAMIC_COMMAND_CHARS + 1)),
        (_exit_codes("ABCD"), _exit_codes("ABCDE")),
        ("cd a; cd b; cd c; cd d; cd e; ls > o", "cd a; cd b; cd c; cd d; cd e; cd f; ls > o"),
        (_judged(2_396), _judged(2_397)),
        ("X=" + "-$?" * 5 + "; ls", "X=" + "-$?" * 6 + "; ls"),
    ],
    ids=["length", "forms", "folders", "judged", "one-value"],
)
def test_limits_are_exact(exact: str, over: str):
    assert plain_forms(exact) is not None
    assert plain_forms(over) is None


_ROUNDS = "for i in " + " ".join(f"a{i}" for i in range(MAX_PLAIN_FORMS - 1))
_FOLDERS_OF = "".join(f"cd {c * 300};" for c in "abcde")
_SLOW = {
    "long-value": "X=" + "a" * 4_000 + "; echo " + '"$X"' * 990,
    "long-value-printed": "X=" + "%0" * 2_000 + "; echo $?; printf " + '"$X"' * 980,
    "long-value-four": "A=$?; X=" + "a" * 3_900 + '; echo "$? $A"' + '"$X"' * 980,
    "long-value-many": f"X='{'%a ' * 1_170}';{_exit_codes('ABCD')} " + '"$X"' * 1_050,
    "long-word-with-a-glob": "X=" + "a" * 3_900 + "; echo ?" + '"$X"' * 980,
    "long-globs": "echo '$' " + "*a?b[c]" * 1_100 + " > o",
    "brackets": "echo '$' " + "[" * 3_900 + "]" * 3_900 + " > o",
    "long-folders": "".join(f"Y={i};" for i in range(32)) + _FOLDERS_OF + "echo $Y" + " >a" * 1_700,
    "long-folders-twice": _FOLDERS_OF + "ls >a;" * 1_000,
    "long-folders-just-fit": _FOLDERS_OF.replace("a" * 300, "a" * 132)
    .replace("b" * 300, "b/" * 66)
    .replace("c" * 300, "c/" * 66)
    .replace("d" * 300, "d/" * 66)
    .replace("e" * 300, "e/" * 66)
    + "ls >a;" * 1_150,
    "deep-folders": "cd a;cd a;cd a;cd a;cd " + "a/" * 180 + "a;" + "ls >a;" * 1_200,
    "long-body-many-readers": f"cat > o <<'E'{' | rm' * 800}\n{'a ' * 1_900}\nE",
    "long-body-filled-twice": f"ls $?;cat <<'E'{'|rm' * 1_470}\npwsh {'a ' * 1_470}\nE",
    "many-values": "".join(f"X={i:x};" for i in range(650)) + "echo " + '"$X"' * 850,
    "many-rounds": "for X in " + "a " * 3_900 + "; do ls > o; done",
    "variables": "X=a; echo " + '"$X"' * 1_900,
    "open-quote": 'echo "$' + "a" * 7_900,
    "open-quotes": "echo " + "'" * 7_900,
    "heredocs": "<<'E' " * 1_300,
    "bodies": "cat > a <<'E'\nE\n" * 480,
    "quoted-quotes": 'echo "' + "'" * 7_900 + '" > o',
    "quoted-quotes-twice": 'echo $? "' + "'" * 2_900 + '" > o',
    "escapes": 'echo "' + "\\\\" * 3_900 + '" > o',
    "percents": "echo " + "%a " * 2_600 + "> o",
    "printf-percents": "printf '" + "%0" * 3_900 + "' > o",
    "printf-zeros": "printf '%" + "0" * 7_900 + "' > o",
    "words": "echo " + "a " * 3_900 + "> o",
    "different-words": "echo $? " + " ".join(f"{i:x}" for i in range(700)) + " > o",
    "globs": "echo '$' " + " ".join(f"{i:x}?" for i in range(1_400)) + " > o",
    "statements": "true > a;" * 880,
    "assignments": ";".join(f"X{i}=a" for i in range(900)) + "; echo $X1 $X2",
    "dots": "echo > " + "../" * 2_600,
    "slashes": "echo > " + "a/" * 3_900 + "b",
    "folders": "cd a; cd b; cd c; cd d; cd e; " + "ls > o;" * 1_100,
    "paths": "echo " + "/a " * 2_600 + "> o",
    "paths-twice": "echo $? " + "/a " * 900 + "> o",
    "sed-addresses": "sed '" + "/1," * 2_600 + "' > o",
    "sed-addresses-twice": "sed $? '" + "/1," * 900 + "' > o",
    "paths-in-a-body": "cat > o <<'E'\n" + "/a a.b " * 1_100 + "\nE",
    "paths-in-a-body-twice": "echo $?; cat > o <<'E'\n" + "/a a.b " * 500 + "\nE",
    "code-in-a-body": "echo $?; cat > o <<'E'\n" + "import a.b/c 'x' $y;\n" * 180 + "E",
    "rounds": _ROUNDS + "; do echo $i " + "/a " * 30 + "> o; done",
    "git-words": "echo " + "-/git " * 1_300 + "> o",
    "wildcards": "ls " + " ".join(f"*{i}?*a*b" for i in range(700)) + " > o",
    "brackets-left-open": "ls " + "[" * 7_900 + " > o",
    "brackets-left-open-in-a-value": "X='" + "[" * 100 + "'; ls *\"" + "$X" * 117 + '" > o',
    "wildcards-in-a-pipe": "cat <<'E' | ls " + "*?" * 3_000 + "z x*y*z*[a > o\na\nE",
}


@pytest.mark.parametrize("command", _SLOW.values(), ids=_SLOW)
def test_hostile_input_is_quick(command: str):
    """讀加上每一種寫法的底線與黑名單，連原文那一次一起算；判斷是同步的，這段時間整個服務都停."""

    def took() -> float:
        re.purge()  # 每次都當第一次看到這條指令；fnmatch 另外有自己的快取
        fnmatch._compile_pattern.cache_clear()
        start = get_monotonic_ms()
        classify_hard_floor("terminal_execute", command)
        for form in plain_forms(command) or []:
            classify_hard_floor("terminal_execute", form)
            _POLICY.policies.check_match(form)
        return get_monotonic_ms() - start

    assert any(took() < 1_500 for _attempt in range(3))  # 機器正忙時再量一次


@pytest.mark.parametrize("name", [name for name in _SLOW if name.startswith("long-")])
def test_the_length_is_known_before_anything_is_filled_in(name: str):
    """8,000 字能寫成幾百 MB：超過上限的不能先寫出來再量，字也不能留在樣式快取裡."""
    tracemalloc.start()
    try:
        plain_forms(_SLOW[name])
        kept, most = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert most < 25_000_000 and kept < 1_000_000


def test_the_judged_text_stays_within_its_limit():
    """先算的總長真的是上限（重寫時多出來的引號也算在內）."""
    for command in _SLOW.values():
        assert sum(map(len, plain_forms(command) or [])) <= MAX_PLAIN_CHARS
