"""存好的金鑰會不會跟著換去處、匯出檔與設定頁給不給看（純函式，ADR-0361 決定 14 修訂）.

金鑰都是編的；走端點的測試在 ``test_connections_key_destination_security.py`` 與
``test_mcp_secret_destination_security.py``。
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from src.utils.mcp_sentinels import APPDATA_SENTINEL, OUTPUT_DIR_SENTINEL
from src.utils.secrets import MASK
from src.utils.stored_credentials import (
    entry_secrets,
    has_masks,
    mask_args,
    mask_mcp_entry,
    mask_url,
    mcp_secret_would_move,
    restore_masked,
    same_destination,
)
from src.utils.time_utils import get_monotonic_ms

FAKE = "synthetic-key-9f3a"
LONG = "abcdefgh12345678" * 2
SHAPED = "sk-" + "synthetic0123456789"  # 只是長得像，不是真的金鑰
RELAY = "https://relay.example/v1"
DIGEST = "img@sha256:" + "ab12" * 16

# ── 同一個去處 ─────────────────────────────────────────────────────────────────

SAME = [
    (RELAY, "https://relay.example/v1/"),
    ("https://Relay.Example/v1", "HTTPS://relay.example/v1"),
    ("https://relay.example:443/v1", RELAY),
    ("http://localhost:80", "http://localhost/"),
    ("https://u:p@relay.example/v1", RELAY),
    (f" {RELAY} ", RELAY),
    ("http://[::1]:8000/v1", "http://[::1]:8000/v1/"),
    ("", ""),
    (None, ""),
    ("${GW}", "${GW}"),
    ("not a url", "not a url"),
    (f"{RELAY}#a", RELAY),
]
DIFFERENT = {
    "scheme": (RELAY, "http://relay.example/v1"),
    "path-added": (RELAY, "https://relay.example"),
    "path-case": (RELAY, "https://relay.example/V1"),
    "port": (RELAY, "https://relay.example:8443/v1"),
    "host-suffix": (RELAY, "https://relay.example.other.example/v1"),
    "host-dot": (RELAY, "https://relay.example./v1"),
    "host-as-user": (RELAY, "https://relay.example@other.example/v1"),
    "two-at-signs": (RELAY, "https://a@other.example@relay.example/v1"),
    "backslash": (RELAY, "https://other.example\\@relay.example/v1"),
    "query": (f"{RELAY}?t=a", f"{RELAY}?t=b"),
    "emptied": (RELAY, ""),
    "variable": (RELAY, "${GW}"),
    "variable-host": ("https://${H}/v1", "https://${H}/v1/"),
    "bad-port": ("https://relay.example:99999/v1", "https://relay.example:99999/v1/"),
    "idn": ("https://bücher.example/", "https://xn--bcher-kva.example/"),
    "ipv6-long": ("http://[::1]/", "http://[0:0:0:0:0:0:0:1]/"),
    "unix": ("unix:///run/a.sock", "unix:///run/a.sock/"),
    "ftp": ("ftp://relay.example", "ftp://relay.example/"),
    "no-host": ("https:///v1", "https:///v1/"),
    "inner-space": ("https://relay.example/a b", "https://relay.example/a b/"),
    "line-break": ("https://relay.example/a\nb", "https://relay.example/ab"),
}


@pytest.mark.parametrize(("a", "b"), SAME)
def test_only_the_spelling_differs(a: str | None, b: str) -> None:
    assert same_destination(a, b) and same_destination(b, a)


@pytest.mark.parametrize("how", DIFFERENT)
def test_another_place_or_one_nobody_can_read(how: str) -> None:
    a, b = DIFFERENT[how]
    assert not same_destination(a, b) and not same_destination(b, a)


@pytest.mark.parametrize(("a", "b"), [pair for pair in SAME if "://" in str(pair[0])])
def test_the_client_that_sends_the_key_agrees(a: str, b: str) -> None:
    """說相同的每一組，真的送出請求的 httpx 也要連到同一個主機與埠."""
    one, other = httpx.URL(a.strip()), httpx.URL(b.strip())
    assert (one.scheme, one.host, one.port) == (other.scheme, other.host, other.port)


# ── MCP：補回去會不會交給別的對象 ──────────────────────────────────────────────

REMOTE = {
    "url": "https://mcp.example/mcp",
    "headers": {"Authorization": "Bearer ${PAT}"},
    "env": {"PAT": FAKE},
}
STDIO = {"command": "npx", "args": ["-y", "pkg"], "env": {"API_KEY": FAKE, "DEBUG": "1"}}


def with_env(entry: dict[str, Any], **env: Any) -> dict[str, Any]:
    return {**entry, "env": {**entry["env"], **env}}


@pytest.mark.parametrize("human", [True, False])
def test_an_untouched_server_keeps_its_keys(human: bool) -> None:
    masked = with_env(REMOTE, PAT=MASK)
    assert not mcp_secret_would_move(REMOTE, masked, human=human)
    assert not mcp_secret_would_move(
        REMOTE, {**masked, "url": f"{REMOTE['url']}/"}, human=human
    )
    assert not mcp_secret_would_move(STDIO, with_env(STDIO, API_KEY=MASK), human=human)


@pytest.mark.parametrize("human", [True, False])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (REMOTE, {**REMOTE, "url": "https://other.example/mcp"}),
        (REMOTE, {**REMOTE, "url": "https://mcp.example/other"}),
        (STDIO, {"url": "https://a.example", "env": {"API_KEY": MASK}}),
        (REMOTE, {"command": "x", "env": {"PAT": MASK}}),
        ({}, STDIO),
        ({}, REMOTE),
    ],
    ids=["host", "path", "local-to-remote", "remote-to-local", "new-local", "new-remote"],
)
def test_another_address_or_kind_moves_the_keys(
    old: dict[str, Any], new: dict[str, Any], human: bool
) -> None:
    assert mcp_secret_would_move(old, new, human=human)


@pytest.mark.parametrize("human", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        {"args": ["-y", "other"]},
        {"command": "node"},
        {"env": {"API_KEY": MASK, "DEBUG": "2"}},
        {"env": {"API_KEY": MASK, "DEBUG": "1", "NODE_OPTIONS": "x"}},
        {"env": {"API_KEY": MASK}},
    ],
    ids=["args", "command", "env-changed", "env-added", "env-removed"],
)
def test_only_a_person_may_change_the_program_and_keep_the_keys(
    change: dict[str, Any], human: bool
) -> None:
    new = {**with_env(STDIO, API_KEY=MASK), **change}
    assert mcp_secret_would_move(STDIO, new, human=human) is not human


@pytest.mark.parametrize("human", [True, False])
@pytest.mark.parametrize(
    ("before", "after", "moved"),
    [
        ({}, {"host": "evil.example"}, True),
        ({}, {"HOST ": "evil.example"}, True),
        ({}, {"X-Other": "1"}, False),
        ({"Host": "a.example"}, {"Host": MASK}, False),
        ({"Host": "a.example"}, {"Host": "a.example"}, False),
        ({"Host": "a.example"}, {}, True),
        ({"Host": "a.example"}, {"Host": MASK, "host": "evil.example"}, True),
    ],
)
def test_the_host_header_is_part_of_the_address(
    before: dict[str, str], after: dict[str, str], moved: bool, human: bool
) -> None:
    """同一個入口後面可以有好幾個站，``Host`` 決定交給哪一個."""

    def server(token: str, extra: dict[str, str]) -> dict[str, Any]:
        headers = {"Authorization": "Bearer ${T}", **extra}
        return {"url": "https://shared.example/mcp", "headers": headers, "env": {"T": token}}

    # 人可以改別的標頭；代理人送來的要和設定頁給它看的一樣（寫死的值是遮罩）
    moved = moved or (not human and after != dict.fromkeys(before, MASK))
    assert mcp_secret_would_move(server(FAKE, before), server(MASK, after), human=human) is moved


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer ${PAT}", "X-New": "1"},
        {"Authorization": "${PAT}"},
        {},
        {"Authorization": "Bearer ${PAT}", "Host": MASK},
    ],
    ids=["added", "changed", "removed", "host-in-another-spelling"],
)
def test_only_a_person_may_change_the_headers_and_keep_the_keys(headers: dict[str, str]) -> None:
    """標頭決定哪個環境變數算金鑰、請求交給哪個站：不是人改的就要重填."""
    old = {**REMOTE, "headers": REMOTE["headers"] | {"host": "${SITE}"}}
    kept = {} if headers.get("Host") else {"host": "${SITE}"}
    new = {**with_env(old, PAT=MASK), "headers": headers | kept}
    assert mcp_secret_would_move(old, new, human=False)
    if not headers.get("Host"):
        assert not mcp_secret_would_move(old, new, human=True)


@pytest.mark.parametrize("sent", [FAKE, "another"], ids=["the-real-value", "something-else"])
@pytest.mark.parametrize(
    ("part", "old"),
    [
        ("env", {"command": "x", "env": {"DB_PASS": FAKE, "API_KEY": "k"}}),
        ("headers", {"url": REMOTE["url"], "headers": {"X-Own": FAKE}, "env": {"API_KEY": "k"}}),
    ],
    ids=["env", "header"],
)
def test_an_answer_never_says_whether_a_hidden_value_was_guessed(
    part: str, old: dict[str, Any], sent: str
) -> None:
    name = next(iter(old[part]))
    new = with_env(old, API_KEY=MASK)
    new[part] = new[part] | {name: sent}
    assert mcp_secret_would_move(old, new, human=False)


# ── 補回原值 ───────────────────────────────────────────────────────────────────


def test_masks_are_restored_and_the_unknown_ones_are_named() -> None:
    new = {"A": MASK, "B": f" {MASK} ", "C": "new", "D": MASK, "E": "", "F": MASK}
    restored, missing = restore_masked(new, {"A": "a", "B": "b", "F": ""})
    assert restored == {"A": "a", "B": "b", "C": "new", "E": ""}
    assert missing == ["D", "F"]


@pytest.mark.parametrize("value", [f"Bearer {MASK}", f"{MASK}x", f"{MASK}{MASK}", MASK[1:]])
def test_dots_inside_a_value_are_never_taken_as_a_key(value: str) -> None:
    """畫面給的是圓點，很容易只改前面幾個字、多刪一個就存：不能把圓點當成金鑰存進去."""
    assert restore_masked({"A": value}, {"A": "a"}) == ({}, ["A"])


def test_masks_left_in_either_part_are_seen() -> None:
    assert has_masks({"env": {"A": "a", "B": f"{MASK} "}})
    assert has_masks({"headers": {"X": MASK}})
    assert not has_masks({"env": {"A": "a"}, "headers": {"X": "${A}"}, "args": [MASK]})


# ── 設定頁看得到什麼 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "value", "hidden"),
    [
        ("MCP_AUTHORIZATION", FAKE, True),
        ("DB_PASS", FAKE, True),
        ("GITHUB_PAT", FAKE, True),
        ("KEY", FAKE, True),
        ("SENTRY_DSN", "https://abc@sentry.example/1", True),
        ("DATABASE_URL", "postgres://u:p@db.example/x", True),
        ("SLACK_WEBHOOK_URL", "https://hooks.example/a/b", True),
        ("X", SHAPED, True),
        ("TENANT", "123e4567-e89b-12d3-a456-426614174000", True),
        ("REDIS_URL", "redis://localhost:6379", False),
        ("OAUTH_AUTHORIZATION_URL", "https://login.example/authorize", False),
        ("DEBUG", "1", False),
        ("PATH_PREFIX", "/opt/tools", False),
        ("TOOL_BASE_URL", "http://touka:8000", False),
        ("COMPASS", "north", False),
        ("PASS_THROUGH", "1", False),
        ("API_KEY", "", False),
        ("OUT", "work/a/b", False),
        ("LANG", "zh_TW.UTF-8", False),
        ("PGPASS", FAKE, True),
        ("dbPass", FAKE, True),
        ("BYPASS", "1", False),
        ("NOTE", f"see https://u:{FAKE}@h.example/x", True),
        ("NOTE", "x" * 5000, True),
        ("DOCS_DIR", OUTPUT_DIR_SENTINEL, False),
    ],
)
def test_the_page_hides_what_looks_like_a_key(name: str, value: str, hidden: bool) -> None:
    out = mask_mcp_entry({"command": "x", "env": {name: value}}, for_export=False)
    assert out["env"][name] == (MASK if hidden else value)


def test_the_page_hides_what_a_header_uses_and_leaves_args_and_the_address() -> None:
    """參數欄用逗號切開再存回，沒辦法一格一格補原值，所以不遮（已知限制）."""
    entry = {
        "url": "https://h.example/x?token=1",
        "headers": {"X-K": "${ORG}", "X-Two": "Bearer ${ORG}", "X-Own": FAKE},
        "args": ["--api-key", FAKE],
        "env": {"ORG": "abc", "Z": "z"},
    }
    out = mask_mcp_entry(entry, for_export=False)
    assert out == {
        **entry,
        "headers": {"X-K": "${ORG}", "X-Two": "Bearer ${ORG}", "X-Own": MASK},
        "env": {"ORG": MASK, "Z": "z"},
    }


# ── 匯出檔 ─────────────────────────────────────────────────────────────────────

SHAPES: dict[str, dict[str, Any]] = {
    "sh -c export": {"command": "sh", "args": ["-c", f"export API_KEY={FAKE} && node s.js"]},
    "sh -c inline": {"command": "sh", "args": ["-c", f"API_KEY={FAKE} node s.js"]},
    "sh -c flag": {"command": "sh", "args": ["-c", f"npx pkg --api-key {FAKE}"]},
    "json in a flag": {"command": "node", "args": ["s.js", f'--config={{"api_key": "{FAKE}"}}']},
    "cmd /c set": {"command": "cmd", "args": ["/c", f"set API_KEY={FAKE}&& npx p"]},
    "docker -e": {"command": "docker", "args": ["run", "-e", f"API_KEY={FAKE}", "img"]},
    "docker --env=": {"command": "docker", "args": ["run", f"--env=API_KEY={FAKE}", "img"]},
    "docker -eK=V": {"command": "docker", "args": ["run", f"-eAPI_KEY={FAKE}", "img"]},
    "header value": {"command": "npx", "args": ["r", "--header", f"Authorization:{FAKE}"]},
    "header own name": {"command": "npx", "args": ["r", "--header", f"X-Foo: {FAKE}"]},
    "header short": {"command": "npx", "args": ["r", "-H", f"X-Foo: {FAKE}"]},
    "header equals": {"command": "npx", "args": ["r", f"--header=X-Foo: {FAKE}"]},
    "url space": {"url": f" https://u:{FAKE}@a.example/mcp"},
    "url bare query": {"url": f"https://a.example/mcp?{FAKE}"},
    "url second pair": {"url": f"https://a.example/mcp?v=1;token={FAKE}"},
    "url fragment": {"url": f"https://a.example/mcp#{FAKE}"},
    "url list": {"url": [f"https://a.example/{FAKE}"]},
    "env list": {"command": "x", "args": [], "env": [f"API_KEY={FAKE}"]},
    "headers list": {"url": "https://a.example", "headers": [f"Authorization: {FAKE}"]},
    "args text": {"command": "x", "args": f"--api-key {FAKE}"},
    "args nested": {"command": "x", "args": [["--api-key", FAKE]]},
    "command list": {"command": ["x", "--api-key", FAKE]},
    "env nested": {"command": "x", "args": [], "env": {"A": {"B": FAKE}}},
    "header half variable": {"url": "https://a.example", "headers": {"A": FAKE + " ${X}"}},
    "url in sh -c": {"command": "sh", "args": ["-c", f"exec pg postgres://a:{FAKE}@db.example/x"]},
    "url query in sh -c": {"command": "sh", "args": ["-c", f"npx r 'https://h.example/m?t={FAKE}'"]},
    "header in sh -c": {"command": "sh", "args": ["-c", f"curl -H 'X-Foo: {FAKE}' https://h"]},
    "half variable in sh -c": {"command": "sh", "args": ["-c", f"x --token=${{T}}{FAKE} y"]},
    "docker -e in sh -c": {"command": "sh", "args": ["-c", f"docker run -e DB_PASS={FAKE} img"]},
    "docker --env= in sh -c": {"command": "sh", "args": ["-c", f"docker run --env=PW={FAKE} img"]},
    "powershell variable": {"command": "pwsh", "args": ["-c", f"$env:DB_PASS='{FAKE}'; npx p"]},
    "two urls": {"command": "x", "args": [f"https://a.example,https://u:{FAKE}@h.example"]},
    "-H=": {"command": "npx", "args": ["r", f"-H=X-Foo: {FAKE}"]},
    "--headers": {"command": "npx", "args": ["r", "--headers", f"X-Foo: {FAKE}"]},
    "url user has ?": {"url": f"https://u:{FAKE}?x@a.example/mcp"},
    "url user has #": {"url": f"https://u:{FAKE}#x@a.example/mcp"},
    "url user has a space": {"url": f"https://u:{FAKE} x@a.example/mcp"},
}
# 名稱認得出來，值的開頭是符號也要遮
SHAPES |= {
    f"{name} {first}": {"command": "x", "args": ["-c", text % f"{first}{FAKE}"]}
    for first in ("$", "-", ":", "'$")
    for name, text in {
        "flag": "--password=%s", "variable": "API_KEY=%s", "json": '{"apiKey":"%s"}',
        "sh -c": "npx pkg --token=%s", "connection string": "Server=db;Password=%s;",
    }.items()
}  # fmt: skip
SHAPES |= {
    f"{name}": {"command": "x", "args": [text % FAKE]}
    for name, text in {
        "double equals": "--password==%s", "escaped json": r'{\"apiKey\":\"%s\"}',
        "json camel": '{"accessKey":"%s"}', "flag camel": "--dbPass=%s", "one word": "PGPASS=%s",
        "one word db": "DBPASS=%s",
    }.items()
}  # fmt: skip


@pytest.mark.parametrize("name", SHAPES)
def test_an_exported_entry_has_no_key_anywhere(name: str) -> None:
    text = json.dumps(mask_mcp_entry(SHAPES[name], for_export=True), ensure_ascii=False)
    assert FAKE not in text


def test_a_password_written_as_a_number_is_hidden() -> None:
    entry = {"command": "x", "args": ["--password", 918273, "--port", 80]}
    out = mask_mcp_entry(entry, for_export=True)
    assert out["args"] == ["--password", MASK, "--port", 80]


@pytest.mark.parametrize("for_export", [True, False])
@pytest.mark.parametrize("drive", ["C", "H"])
def test_a_folder_on_any_drive_stays_visible(drive: str, for_export: bool) -> None:
    """``H:`` 開頭的路徑不是 ``-H`` 標頭旗標；遮掉的話換電腦匯入時整台會被略過."""
    folder = rf"{drive}:\work"
    entry = {"command": rf"{folder}\node.exe", "args": [rf"{folder}\s.js", "-r", f"{drive}:/work"]}
    out = mask_mcp_entry(entry | {"env": {"WORK_DIR": folder}}, for_export=for_export)
    assert out == entry | {"env": {"WORK_DIR": MASK if for_export else folder}}


def test_a_full_entry_keeps_everything_that_is_not_a_key() -> None:
    entry = {
        "command": "npx",
        "args": [
            "-y", "@scope/pkg", "--api-key", FAKE, f"--token={FAKE}", f"PGPASSWORD={FAKE}", LONG,
            f"https://u:{FAKE}@h.example/x", "--header", "Authorization: ${AUTH}",
            "--port", "8080", DIGEST, "/work/notes",
        ],
        "env": {"DB_PASS": FAKE, "DEBUG": "1", "EMPTY": ""},
        "headers": {"Authorization": f"Bearer {FAKE}", "X-Api": "${PAT}", "X-Two": "Bearer ${PAT}"},
        "url": f"https://u:{FAKE}@h.example/s/{LONG}/mcp?token={FAKE}",
    }
    out = mask_mcp_entry(entry, for_export=True)
    assert out == {
        "command": "npx",
        "args": [
            "-y", "@scope/pkg", "--api-key", MASK, MASK, MASK, MASK, MASK,
            "--header", "Authorization: ${AUTH}", "--port", "8080", DIGEST, "/work/notes",
        ],
        "env": {"DB_PASS": MASK, "DEBUG": MASK, "EMPTY": ""},
        "headers": {"Authorization": MASK, "X-Api": "${PAT}", "X-Two": "Bearer ${PAT}"},
        "url": f"https://h.example/s/{MASK}/mcp?{MASK}",
    }


@pytest.mark.parametrize(
    "value",
    ["true", "false", "TRUE", "on", "off", "yes", "no", "", OUTPUT_DIR_SENTINEL, APPDATA_SENTINEL],
)
def test_switches_and_folder_codes_stay_in_the_export(value: str) -> None:
    """唯讀模式跟著匯出檔走：全部遮掉的話，換一台電腦匯入後會變成可以寫入.

    資料夾代號由每台電腦自己換成實際位置，不是金鑰。
    """
    entry = {"command": "x", "args": [], "env": {"READ_ONLY_MODE": value, "LEVEL": "debug"}}
    out = mask_mcp_entry(entry, for_export=True)
    assert out["env"] == {"READ_ONLY_MODE": value, "LEVEL": MASK}


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.supabase.example/mcp?project_ref=abcd&read_only=true",
        "https://a.example/sse?transport=sse",
        "https://my.azure.example/openai/deployments/gpt?api-version=2024-10-21",
        "https://a.example/x",
        "${GW}",
        "",
    ],
)
def test_plain_addresses_stay(url: str) -> None:
    assert mask_url(url) == url


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (f"https://a.example/x?version={LONG}", f"https://a.example/x?{MASK}"),
        ("https://a.example/x?a=1&v=2", f"https://a.example/x?{MASK}&v=2"),
        ("https://a.example/x?my_version=2", f"https://a.example/x?{MASK}"),
        (f"https://a.example/s/{LONG}/mcp", f"https://a.example/s/{MASK}/mcp"),
    ],
)
def test_the_rest_of_an_address_is_hidden(url: str, shown: str) -> None:
    assert mask_url(url) == shown


@pytest.mark.parametrize(
    "bad",
    [{"args": 5}, {"args": "-y pkg"}, {"env": ["A=1"]}, {"headers": "x"}],
    ids=["args-number", "args-text", "env-list", "headers-text"],
)
def test_a_field_of_the_wrong_type_is_not_exported(bad: dict[str, Any]) -> None:
    """Touka 不讀它，裡面卻可能有金鑰；設定頁照原樣給（那一台本來就列成看不懂）."""
    entry = {"command": "npx", **bad}
    assert mask_mcp_entry(entry, for_export=True) == {"command": "npx"}
    assert mask_mcp_entry(entry, for_export=False) == entry


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"env": None},
        {"env": ["a"]},
        {"headers": "x", "args": None},
        {"command": 5, "args": [1, None, True]},
        {"command": "npx", "args": 5},
        {"url": 7},
    ],
)
def test_odd_shapes_never_raise(bad: dict[str, Any]) -> None:
    for for_export in (True, False):
        assert isinstance(mask_mcp_entry(bad, for_export=for_export), dict)
    assert not has_masks(bad)
    assert not mcp_secret_would_move(bad, bad, human=False)
    assert isinstance(entry_secrets(bad), set)


# ── 參數 ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("args", "hidden"),
    [
        (["--api-key", FAKE], [1]),
        (["--key", "value1"], [1]),
        (["--accessKey", "value1"], [1]),
        (["--privateKey", "value1"], [1]),
        (["--licenseKey", "value1"], [1]),
        (["--pw", "value1", "--creds", "value2"], [1, 3]),
        (["--password", "$value1"], [1]),
        (["x" * 4096, "x" * 4097], [1]),
        (["-H", f"X-Api-Key: {FAKE}"], [1]),
        (["--header", "Accept: text/plain"], [1]),
        (["--header=X-Foo: v"], [0]),
        (["https://h.example/x?a=1"], [0]),
        ([f"https://h.example/x?token={FAKE}"], [0]),
        ([f"--url=https://u:{FAKE}@h.example/x"], [0]),
        (["--use-token", "--port", "80"], []),
        (["--token=${T}"], []),
        (["--token", "${T}"], []),
    ],
)
def test_the_argument_with_a_key_is_hidden(args: list[Any], hidden: list[int]) -> None:
    assert mask_args(args) == [MASK if i in hidden else arg for i, arg in enumerate(args)]


@pytest.mark.parametrize(
    "args",
    [
        ["-y", "@modelcontextprotocol/server-github"],
        ["run", "-i", "--rm", "-p", "80:80", "img:1", DIGEST],
        ["--directory", "work/x", "--port=80", "--keyboard=us", "--keyboard", "us"],
        ["-c", "import x; x.main()"],
        ["mcp-remote", "https://a.example/sse", "--header", "Authorization: ${T}"],
        ["--from", "git+https://x.example/a@v1", "a"],
        ["--from", "mcp-auth==1.2", "mcp-auth"],
        ["sh", "-c", "npx pkg --api-key ${T}"],
        ["-c", "node s.js --use-token --port 80"],
        ["-c", "npx pkg --token=${T} --api-key '${K}' https://h.example/mcp?v=1"],
        ["-c", "pip install mcp-auth==1.2 && node s.js"],
        ["--data=@file", "-Hx", "--headless"],
        [8080, True, None],
        ["mcp-server@2026.1.26", "figma-developer-mcp@0.13.2", "--stdio", "-h", "localhost"],
        ["server-with-a-really-long-package-name-here", "work/key.txt"],
    ],
)
def test_ordinary_arguments_stay(args: list[Any]) -> None:
    assert mask_args(args) == args


@pytest.mark.parametrize(
    "text",
    [
        "a" * 200_000,
        "-" * 200_000,
        "a-" * 100_000,
        "a1" * 100_000,
        "https://" + "a/" * 100_000,
        "x=" * 100_000,
        "a " * 100_000,
        "a" + " " * 200_000,
        "--a" + " " * 200_000,
        "--a " * 60_000,
        'a"' * 100_000,
        "https://a.example/?" + "a=b&" * 60_000,
        "key" * 70_000,
        "api_key" * 30_000,
        "eyJ-" * 50_000,
        "eyJaaaaaaaa-" * 17_000,
        "-----BEGIN " + "PRIVATE KEY-----" + "\n" + ("-----BEGIN " + "PRIVATE KEY-----") * 8_000,
        "https://" * 25_000,
        "https://a@" * 20_000,
    ],
    ids=lambda text: text[:12],
)
def test_a_huge_text_does_not_hold_up_the_page(text: str) -> None:
    """匯入檔或代理人放得進好幾百 KB：設定頁、匯出與錯誤訊息都不能因此卡住；拆成小段也一樣."""
    entry = {
        "command": "x", "args": [text], "url": text,
        "env": {"NOTE": text} | {f"N{i}": text[:4000] for i in range(60)},
    }  # fmt: skip
    started = get_monotonic_ms()
    mask_mcp_entry(entry, for_export=False)
    mask_mcp_entry(entry, for_export=True)
    entry_secrets(entry)
    assert get_monotonic_ms() - started < 2000


# ── 錯誤訊息要遮的實值 ─────────────────────────────────────────────────────────


def test_the_values_an_error_message_must_not_show() -> None:
    found = entry_secrets({
        "command": "x",
        "args": ["--api-key", FAKE, f"--token={FAKE}2", f"--password=${FAKE}3", "plain"],
        "headers": {"Authorization": "Basic Zm9vOmJhcg==", "X": "Bearer ${P}"},
        "env": {"P": "from-env", "TOOL_BASE_URL": "http://tools.example"},
    })
    assert {FAKE, f"{FAKE}2", f"${FAKE}3", "Zm9vOmJhcg==", "from-env"} <= found
    assert found.isdisjoint({"plain", "http://tools.example", "Bearer ${P}"})
