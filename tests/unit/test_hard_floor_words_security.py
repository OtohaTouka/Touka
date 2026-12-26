"""底線用到的每一個字都有一條靠它判斷的指令：從清單拿掉一個字，這裡就會變紅。

其他底線測試看的是整類行為，拿掉清單裡的一個字（``cmd /k``、``csh``、``git switch``…）常常照樣
全過（2026-12-19 故意改壞 32 種，7 種沒被發現）。這裡只問「這條指令是哪一類」，不執行任何東西。

- 範圍：``hard_floor.py`` 的清單與設定檔名，加上 ``git_command.py`` 裡底線用的那幾份。
- 例外：拿掉結果也一樣、或只會多擋的沒有單獨測（``-command`` 另有縮寫規則、標準輸入的 ``-`` 本來就算
  選項、``--exec-path=`` 先被「改設定的選項」擋住、內建指令裡的 ``send-pack`` 等六個也在推送的
  名單）；Docker volume 的佈局由 ``test_hard_floor_roots_security.py`` 測。
- 同一個字在兩份清單時，各用一條只會碰到那一份的指令；不然兩份互相掩護。
- 期望值寫死，不從產品的清單產生：從產品產生的話，字拿掉時測試也跟著少一條，不會變紅。
- 加新的字時在這裡加一個詞就好。
- 沒有換字的那幾條看的是判斷步驟的邊界（同一天把 ``hard_floor.py`` 逐步改壞 872 種後補的）；結果
  一樣、只會多擋，或只差在剛好 65,536 字與整條只有一個詞這類邊界的沒有補。
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

import pytest
from src.utils import hard_floor, time_utils
from src.utils.hard_floor import (
    AUTO_HUMAN_ONLY_CATEGORIES,
    FLOOR_LABELS,
    HUMAN_ONLY_CATEGORIES,
    classify_hard_floor,
    floor_tool_action,
)

from tests.support.zone_roots import point_zone_roots

if TYPE_CHECKING:
    from pathlib import Path

# （期望的類別、指令樣板、逐一換進 {} 的字）；None＝不是底線
_Group = tuple[str | None, str, str]

_DAMAGE: list[_Group] = [
    (
        "F7",
        "{} x",
        "shutdown reboot halt poweroff dd diskpart stop-computer restart-computer format-volume"
        " clear-disk initialize-disk pkill killall taskkill stop-process",
    ),
    ("F7", "systemctl {}", "poweroff reboot halt kexec"),
    ("F7", "wsl {}", "--shutdown"),
    ("F7", "kill {}", "1 -1"),
    ("F7", "{} stop web", "docker docker-compose podman"),
    ("F7", "docker {} web", "up down stop restart kill rm prune"),
    ("F7", "{} -r C:\\", "rm rmdir rd del erase remove-item ri"),
    ("F7", "rm -r {}", "~ $HOME %USERPROFILE% $env:USERPROFILE .. /etc/** /etc/*.*"),
    ("F7", "echo {} | xargs rm -r", "${{HOME}}"),  # 大括號會斷句，只有經過管線時看得到整個詞
    ("F7", "find / {} rm", "-exec -execdir -ok -okdir"),
    # 有檔名篩選時，從目前資料夾找不算整片刪除
    (None, "find . {} x -delete", "-name -iname -path -ipath -regex -iregex"),
]

# 前綴指令後面的才是真正要跑的指令；帶值的選項要跳過它的值
_PREFIXES: list[_Group] = [
    (
        "F7",
        "{} shutdown now",
        "sudo doas env nice ionice stdbuf timeout time xargs nohup exec command busybox setsid"
        " chrt taskset builtin powershell pwsh",
    ),
    (
        "F7",
        "sudo {} v shutdown",
        "-u -g -h -p -C -D -r -t -U -T --user --group --host --prompt --chdir",
    ),
    ("F7", "doas {} v shutdown", "-u -C"),
    ("F7", "env {} v shutdown", "-u -C -S --unset --chdir --split-string"),
    ("F7", "nice {} v shutdown", "-n --adjustment"),
    ("F7", "ionice {} v shutdown", "-c -n -p -P -u --class --classdata"),
    ("F7", "stdbuf {} v shutdown", "-i -o -e --input --output --error"),
    ("F7", "timeout {} v shutdown", "-s -k --signal --kill-after"),
    ("F7", "time {} v shutdown", "-f -o --format --output"),
    (
        "F7",
        "xargs {} v shutdown",
        "-a -d -E -I -L -n -P -s --arg-file --delimiter --max-args --max-procs",
    ),
    # 前面兩個帶值選項把「值也當指令試」的次數用完，只剩清單認得的那一步能找到後面的指令
    (
        "F7",
        "powershell -x a -x b {} shutdown",
        "-noprofile -noninteractive -nologo -noexit -sta -mta",
    ),
    ("F7", "{} -x a -x b -command shutdown", "powershell pwsh"),
    ("F7", "{} -c shutdown", "bash sh zsh"),
    ("F7", "cmd {} shutdown", "/c /k"),
]

# 會寫入的指令碰到 soul（F1）；會遞迴讀取的指令往上跳出工作目錄（F2）
_READS_AND_WRITES: list[_Group] = [
    (
        "F1",
        "{} soul/a.md",
        "rm rmdir rd del erase remove-item ri mv move move-item mi ren rename rename-item"
        " cp copy copy-item cpi xcopy robocopy rsync scp tee truncate shred ln mklink chmod chown"
        " icacls attrib set-content sc add-content ac out-file clear-content new-item sed perl"
        " python python3 py node ruby php deno bun bash sh zsh cmd sqlite3 patch"
        " invoke-webrequest tar unzip 7z zip expand-archive compress-archive curl wget iwr",
    ),
    ("F1", "{} -file soul/a.ps1", "powershell pwsh"),
    (
        "F1",
        "git {} soul/a.md",
        "checkout restore apply clean reset rm mv am stash switch",
    ),
    ("F1", "rm /x/{}/a", "data soul legacy"),
    ("F2", "{} ..", "find rg ag ack compress-archive"),
    ("F2", "{} -r .. out", "grep egrep zgrep cp scp rsync zip"),
    ("F2", "{} -Recurse .. out", "get-childitem gci copy-item cpi"),
    ("F2", "{} /s .. out", "findstr xcopy robocopy"),
    ("F2", "robocopy .. out {}", "/s /e /mir"),
    # 複製的目的地不算讀，所以是寫入那一類
    ("F1", "{} -r a ..", "cp scp rsync"),
    ("F1", "{} -Recurse a ..", "copy-item cpi"),
    ("F1", "{} /s a ..", "xcopy robocopy"),
]

# 受保護的檔名與資料夾；None 那幾條確認只有「整段都對」才算，名稱像的不誤擋
_PLACES: list[_Group] = [
    ("F2", "cat {}", "users.json connections.json hooks.json"),
    (
        "F2",
        "cat {}",
        "ToukaHeartbeat/config.json ToukaHeartbeat/config/config.json local_bridge/pairing.json",
    ),
    (None, "cat {}", "x/config.json x/config/config.json x/pairing.json ToukaHeartbeat"),
    ("F2", "grep -r k {}", "ToukaHeartbeat ToukaHeartbeat/config local_bridge"),
    (None, "grep -r k {}", "x/config x/y"),
    ("F2", "cat {}", ".env .env.local"),
    (None, "cat {}", ".env.example .env.sample .env.template"),
    ("F3", "cp a {}", "app/config/x.py ToukaProxy/config/x.py"),
    (
        "F3",
        "cp a {}",
        "auth_policies.json identity_map.json autonomy.json dispatch_hooks.json server_config.json"
        " group_whitelist.json permissions.json hooks.json.example auth_policies identity_map"
        " registration.json",
    ),
    (None, "cp a {}", "x/config/x.py app/x.py ToukaProxy/x.py"),
    ("F4", "cp a {}", "ToukaProxy/src/x.py"),
    (None, "cp a {}", "x/src/x.py"),
    (
        "F4",
        "cp a {}/x",
        "ToukaMemory ToukaDispatch ToukaHeartbeat ToukaChat ToukaIDE ToukaLocal host_root",
    ),
]

# ``git branch -D`` 只在指令位置才算，所以看得出前面那個字有沒有被認得
_GIT: list[_Group] = [
    ("F8", "{} git branch -D x", "if then else elif do while until ! {{"),
    (
        "F8",
        "{} -c 'git branch -D x'",
        "bash sh zsh dash ksh mksh ash fish csh busybox su runuser script npx",
    ),
    ("F8", "flock f {} 'git branch -D x'", "-c --command"),
    ("F8", "npx {} 'git branch -D x'", "--call"),
    ("F8", "cmd {} 'git branch -D x'", "/c /k"),
    ("F8", "{} -command 'git branch -D x'", "powershell pwsh"),
    (
        "F8",
        "echo git branch -D x | {}",
        "bash sh zsh dash ksh mksh ash fish csh busybox cmd powershell pwsh",
    ),
    ("F8", "echo git branch -D x | {} /dev/stdin", "source . bash"),
    ("F8", "echo git branch -D x | bash {}", "/dev/stdin /proc/self/fd/0 -"),
    ("F8", "{} branch -D x", "$'git' $\"git\" gi[t]"),
    ("F8", "{} origin", "git-pus[h] git-updat[e]-ref"),
]


# 寫在別的程式的字串裡，只有「任何位置」那一層看得到，所以看得出動作有沒有在名單上
_ANYWHERE = "python -c \"os.system('{}')\""
_GIT_LISTS: list[_Group] = [
    (
        "F8",
        _ANYWHERE.format("git {} x"),
        "push send-pack http-push send-email imap-send svn p4 subtree",
    ),
    ("F8", _ANYWHERE.format("{} pr x"), "gh glab hub tea"),
    (
        "F8",
        _ANYWHERE.format("gh {} x"),
        "pr mr repo release api gist issue workflow secret variable label run auth ruleset project"
        " cache pull-request create fork sync push ci-status pulls issues releases repos labels"
        " login",
    ),
    ("F8", _ANYWHERE.format("gh {} v secret x"), "-R --repo --hostname"),
    (
        "F8",
        _ANYWHERE.format("git {} v push"),
        "-C -c --git-dir --work-tree --namespace --config-env --attr-source --shallow-file",
    ),
    ("F8", _ANYWHERE.format("git {} v status"), "-c --config-env"),
    ("F8", "git {} status", "--exec-path=v --unknown"),
    ("F8", "{} status", "gh glab hub tea"),
    ("F8", "echo it's {} here", "git gh glab"),  # 引號不成對，拆不了時只看這三個
    (None, "echo it's {} here", "hub tea"),
    ("F8", "git grep {} x", "-O --open-files-in-pager --textconv"),
    ("F8", "git cat-file {} x", "--textconv --filters --t"),  # --t 也是 --textconv 的縮寫
    (None, "git {} -- x", "diff log"),  # 單獨的兩個減號不是任何選項的縮寫
    *(
        ("F8", f"git {sub} {{}}", "--ext-diff --textconv")
        for sub in ["diff", "log", "show", "reflog", "blame"]
    ),
    ("F8", "{} git branch -D x", "uvx npx watch script coproc strace ltrace parallel"),
    ("F8", "flock {} git branch -D x", "f"),
    ("F8", "{} run git branch -D x", "uv poetry pipx"),
    ("F8", "uv tool {} git branch -D x", "run"),
    ("F8", "{} exec git branch -D x", "npm pnpm yarn"),
    ("F8", "echo push | {} git", "xargs parallel"),
    # 用萬用字元拼出 git-xxx 時，靠內建指令的名單比對
    (
        "F8",
        "g[i]t-{} x",
        "add am annotate apply archimport archive bisect blame branch bugreport bundle cat-file"
        " check-attr check-ignore check-mailmap check-ref-format checkout checkout-index cherry"
        " cherry-pick citool clean clone column commit commit-graph commit-tree config"
        " count-objects credential credential-cache credential-store cvsexportcommit cvsimport"
        " cvsserver daemon describe diagnose diff diff-files diff-index diff-tree difftool"
        " fast-export fast-import fetch fetch-pack filter-branch fmt-merge-msg for-each-ref"
        " for-each-repo format-patch fsck gc get-tar-commit-id grep gui hash-object help hook"
        " http-backend http-fetch http-push imap-send index-pack init instaweb"
        " interpret-trailers log ls-files ls-remote ls-tree mailinfo mailsplit maintenance merge"
        " merge-base merge-file merge-index merge-one-file merge-tree mergetool mktag mktree"
        " multi-pack-index mv name-rev notes p4 pack-objects pack-redundant pack-refs patch-id"
        " prune prune-packed pull push quiltimport range-diff read-tree rebase receive-pack"
        " reflog refs remote repack replace replay request-pull rerere reset restore rev-list"
        " rev-parse revert rm send-email send-pack sh-i18n sh-setup shell shortlog show"
        " show-branch show-index show-ref sparse-checkout stage stash status stripspace"
        " submodule svn switch symbolic-ref tag unpack-file unpack-objects update-index"
        " update-ref update-server-info upload-archive upload-pack var verify-commit verify-pack"
        " verify-tag version whatchanged worktree write-tree",
    ),
    # 以下是平常的指令：名單少一個字會變成多擋
    (
        None,
        "git {} x",
        "status diff log show ls-files ls-tree cat-file rev-parse rev-list describe grep blame"
        " shortlog check-ignore check-attr show-ref for-each-ref help version add rm mv restore"
        " init merge-base",
    ),
    (None, "git {} v status", "-C --git-dir --work-tree --namespace --attr-source --shallow-file"),
    (
        None,
        "git {} status",
        "-p --paginate -P --no-pager --no-replace-objects --no-lazy-fetch --no-optional-locks"
        " --no-advice --bare --literal-pathspecs --glob-pathspecs --noglob-pathspecs"
        " --icase-pathspecs --exec-path --html-path --man-path --info-path --version -v --help -h"
        " --list-cmds=v",
    ),
    (None, "git diff {}", "--text"),
    (None, "git {}", "remote reflog stash"),
    (None, "git remote {} x", "show get-url"),
    (None, "git reflog {}", "show"),
    (None, "git worktree {}", "list"),
    (None, "git stash {}", "list show"),
    (None, "git config {} x", "get list --get --get-all --get-regexp --list -l"),
    (
        None,
        "git switch {} x",
        "-c --create -d --detach -t --track --no-track -q --quiet --progress --no-progress"
        " --guess --no-guess -",
    ),
    (
        None,
        "git checkout {} x",
        "-b --detach -t --track --no-track -q --quiet --progress --no-progress --guess --no-guess"
        " - --",
    ),
    (
        None,
        "git branch {} x",
        "--list -l -v -vv --verbose -a --all -r --remotes --show-current --contains --no-contains"
        " --merged --no-merged --points-at --color --no-color --column --no-column --sort --format",
    ),
    (
        None,
        "git tag {} x",
        "--list -l -n --contains --no-contains --merged --no-merged --points-at --column"
        " --no-column --sort --format",
    ),
]


def _cases(groups: list[_Group]) -> list[tuple[str | None, str]]:
    return [
        (kind, form.format(word.format())) for kind, form, words in groups for word in words.split()
    ]


_CASES = _cases([*_DAMAGE, *_PREFIXES, *_READS_AND_WRITES, *_PLACES, *_GIT, *_GIT_LISTS])

# 有空白、換不進樣板的寫法
_CASES += [
    ("F7", "find -delete"),  # 沒寫起點就是目前資料夾
    ("F7", "find ! -type d -delete"),
    ("F7", "find '(' -type f ')' -delete"),
    ("F7", "find / -name x -delete"),  # 有檔名篩選，從根目錄找還是算
    (None, "find * -name x -delete"),
    (None, "rm -r ./build"),  # ./ 不能變成根目錄
    ("F8", "> out git branch -D x"),  # 重導向的目標不是指令
    ("F8", ">\tout git branch -D x"),
    (None, 'git s"tatus" x'),  # 引號前面的字也是這個詞的一部分
    # 帶值選項後面那個字也當指令試（選項表可能不準）
    ("F7", "sudo -u rm -rf /"),
    ("F7", "pwsh -No x rm -rf /"),  # 縮得太短，分不出是不是帶值的選項
    ("F7", "$(echo $(echo $(find '(' / ')' -delete)))"),  # 拆得到的最深一層
    # 經過管線刪除：只有 find 不必加遞迴選項
    ("F7", "find / | xargs rm"),
    (None, "echo / | xargs rm"),
    (None, "format report.txt"),  # 不是磁碟代號
    (None, "format"),
    (None, "findstr KEY .."),  # 沒有 /s，不是遞迴讀取
    (None, "bash x.sh -co rm -rf /"),  # -Command 的縮寫只有 PowerShell 認得
    # 建立封存算遞迴讀取：模式寫在第一個參數，或減號開頭的旗標
    ("F2", "tar cf out.tar .."),
    ("F2", "tar -v -cf out.tar .."),
    ("F1", "tar -xf a.tar src .."),
    # Windows 路徑的 git：照 bash 規則拆，反斜線會不見
    ("F8", "tools\\git.exe branch -D x"),
    ("F8", ".\\bin\\git branch -D x"),
    ("F8", "bash -c --norc gh"),  # 長選項裡的 o 不會吃掉後面的字
    ("F8", "uvx -a -b -d -e git branch -D x"),  # 只有不是選項的詞算進試的次數
    # 包裝指令的第二個詞（run、exec）也不算，後面才有足夠的次數試到 git
    *(
        ("F8", f"{runner} -a b -c d -e f git branch -D x")
        for runner in (
            "uv run",
            "uv tool run",
            "poetry run",
            "pipx run",
            "npm exec",
            "pnpm exec",
            "yarn exec",
        )
    ),
    # 內嵌到拆不下去的那一層，Windows 路徑的 git 看原文才認得出來
    ("F8", r'''cmd /c "cmd /c \"cmd /c \\\"cmd /c '.\bin\git branch -D x'\\\"\""'''),
    ("F8", "git reset>out"),  # 緊接著重導向的詞還是詞
    # -a 的值（argv0）不佔掉試的次數：加了 -a 之後，原本認得出的照樣認得出（ADR-0371 只會多擋）
    ("F7", "env -a env -a env -a rm -rf ~"),
    ("F7", "exec -a env -u env -u kill -9 1"),
    ("F7", "env --argv0 env -u env -u rm -rf ~"),
    ("F7", "env -a x -u A -u rm -rf ~"),
    ("F7", "env -a sudo -S env -C B -u rm -rf ~"),  # 跳過 argv0 的那條路排在最後才試
    # 保留字開頭的那一份也留著：前綴選項的值（要刪的資料夾）只有那一份看得到
    ("F7", "for i in 1; do env -C ~ pwd | xargs rm -rf; done"),
    ("F7", "if env -C / pwd | xargs rm -rf; then ls; fi"),
    ("F7", "! env --chdir ~ pwd | xargs rm -rf"),
    ("F8", "exec -a x env -a y git branch -D x"),
    ("F8", "exec -a -x git branch -D x"),
    ("F8", "parallel ::: 'echo git'"),
    ("F8", "echo it's git-foo"),  # 拆不了時，git- 開頭的也算
    # 以下只是提到 git，或沒有會擋的動作
    (None, "echo gh --help"),
    (None, "echo git-lfs"),
    (None, "xargs grep git"),
    (None, "git status | xargs"),
    (None, "sh - gh"),  # 單獨的減號不是 -Command 的縮寫
    (None, "git show HEAD@{1}"),  # 大括號裡沒有逗號或兩個點，不會展開
    (None, "if git status; then\ngit diff; fi"),  # 整句只有保留字
    # heredoc 的內文是資料
    (None, "cat <<EOF\ngit branch -D x\nEOF"),
    (None, "cat <<'EOF'\n$(git branch -D x)\nEOF"),
]


@pytest.mark.parametrize(("category", "command"), _CASES)
def test_the_word_decides_the_category(category: str | None, command: str):
    assert classify_hard_floor("terminal_execute", command) == category


@pytest.mark.parametrize(
    "piece",
    [
        "!",
        "do",
        "exec -a ls",
        "env -a env",
        "then env -C ~",
        "if exec -a x",
        # 兩種讀法不會合在一起的：一條把後面的字當值，一條當指令
        "env -a -u foo",
        "env --argv0 -u foo",
        "exec -a sudo -u a",
        "exec -a timeout -s KILL 5",
        "exec -a env -C x",
        "do env -a -u foo",
    ],
)
def test_a_long_run_of_words_before_the_command_is_read_a_few_times_only(piece: str):
    """每一份都帶著後面全部的字，份數跟著長度增加就是平方時間（ADR-0371）。"""
    counts = {len(hard_floor._candidates([*piece.split() * n, "ls"])) for n in (50, 400)}
    assert len(counts) == 1 and max(counts) <= 6


def test_no_repeated_piece_makes_the_readings_grow():
    """想得到的寫法不夠：隨機拼的片段（固定種子）重複幾次，份數都一樣。"""
    parts = (
        "exec -a|env -a|env --argv0|env -u|env -C|env -S|sudo -u|sudo -g|timeout -s|nice -n|xargs -I"
        "|command|nohup|stdbuf -o|bash -c|cmd /c|powershell -Command|do|!|then|A=b|-a|-u|--|5|x|foo|rm"
    ).split("|")
    pick = random.Random(371)
    for _ in range(3000):
        piece = " ".join(pick.choices(parts, k=pick.randrange(1, 5))).split()
        few, many = (len(hard_floor._candidates([*piece * n, "ls"])) for n in (15, 45))
        assert many <= few, " ".join(piece)


def test_a_long_run_of_reserved_words_does_not_hold_up_the_event_loop():
    """8 KB 曾卡住 34 秒：判斷在事件迴圈裡同步跑，跳卡之前也要算。"""
    started = time_utils.get_monotonic_ms()
    assert classify_hard_floor("terminal_execute", "! " * 4000 + "ls | xargs rm -rf") is None
    assert time_utils.get_monotonic_ms() - started < 5000


@pytest.mark.parametrize(
    ("category", "tool"),
    [
        *(
            ("F5", tool)
            for tool in (
                "request_skill_install", "create_skill", "create_mcp", "scaffold_mcp",
                "request_mcp_creation", "connect_mcp_server", "evolution_implement_and_verify",
                "write_mcp_implementation", "verify_mcp_locally", "edit_soul", "update_my_soul",
            )
        ),
        ("F6", "send_message"),
        ("F6", "sns_control"),
    ],
)  # fmt: skip
def test_each_tool_is_on_its_list(category: str, tool: str):
    assert classify_hard_floor("tool_execute", tool) == category


def test_only_switching_the_brain_is_on_the_list_for_agent_control():
    for verb, expected in (("switch_brain", "F5"), ("status", None), (None, None)):
        assert classify_hard_floor("tool_execute", "agent_control", tool_action=verb) == expected


def test_the_verb_comes_from_the_arguments_of_agent_control_only():
    """讀不到動詞時，上面那條「換大腦」的底線就不會生效。"""
    assert floor_tool_action("agent_control", {"action": "switch_brain"}) == "switch_brain"
    assert floor_tool_action("agent_control", {"action": ["switch_brain"]}) is None
    assert floor_tool_action("agent_control", {}) is None
    assert floor_tool_action("send_message", {"action": "switch_brain"}) is None


def test_every_category_has_a_label_and_a_rule():
    everything = {f"F{number}" for number in range(1, 9)}
    assert set(FLOOR_LABELS) == everything
    assert everything - {"F5", "F6"} == HUMAN_ONLY_CATEGORIES
    assert {"F5", "F6"} == AUTO_HUMAN_ONLY_CATEGORIES


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """和 Touka 分開的使用者工作區：它本身只擋刪除、搬走或清空，所以看得出動詞有沒有被認得。"""
    app, space = tmp_path / "app", tmp_path / "space"
    monkeypatch.setattr(hard_floor, "_REPO_ROOT", app)
    monkeypatch.setattr(hard_floor.resource_manager, "get_workspace_mount", lambda: space)
    monkeypatch.setattr(hard_floor.resource_manager, "get_container_mount", lambda: None)
    monkeypatch.setattr(hard_floor, "get_config_dir", lambda: app / "ToukaProxy" / "config")
    monkeypatch.setattr(hard_floor, "resolve_env_file_path", lambda: app / ".env")
    point_zone_roots(monkeypatch, app / "data", tmp_path / "zone_state")
    return space


@pytest.mark.parametrize(
    "form",
    [
        *(
            f"{word} {{}} away"
            for word in ["mv", "move", "move-item", "mi", "ren", "rename", "rename-item"]
        ),
        *(f"{word} {{}}" for word in ["rm", "rmdir", "rd", "del", "erase", "remove-item", "ri"]),
        *(f"robocopy empty {{}} {flag}" for flag in ("/mir", "/purge")),
        *(
            f"python -c \"{call}('{{}}')\""
            for call in (
                "shutil.rmtree",
                "rmtree",
                "os.remove",
                "os.unlink",
                "os.rmdir",
                "os.removedirs",
                "os.rename",
                "os.replace",
                "shutil.move",
                "fs.rm",
                "fs.rmdir",
                "fs.unlink",
                "fs.rmSync",
                "rmdirSync",
                "unlinkSync",
                "remove_tree",
                "rimraf",
            )
        ),
        "rsync --delete empty/ {}",
        *(f"rm -r {{}}/{everything}" for everything in ("*", "**", "*.*")),
        "find {} -delete",
        "git -C {} clean",
    ],
)
def test_removing_the_workspace_itself_is_floor(workspace: Path, form: str):
    assert classify_hard_floor("terminal_execute", form.format(workspace)) == "F4"


@pytest.mark.parametrize(
    "form",
    ["cp -r {} away", "robocopy empty {}", "tar -xf a.tar -C {}", "rsync -a new/ {}"],
)
def test_other_writes_to_the_workspace_are_not_floor(workspace: Path, form: str):
    """對照組：沒有上面那些動詞就不是底線，所以上面的紅綠真的是動詞決定的。"""
    assert classify_hard_floor("terminal_execute", form.format(workspace)) is None
