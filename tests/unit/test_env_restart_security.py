"""只重開、沒重建容器時，設定以 ``.env`` 為準（ADR-0151 修訂，2026-12-24）.

容器的環境變數在建立時就固定，只重開時還是舊值或空字串。要守住三件事：不會自己換掉金鑰、
換過的金鑰不會變回舊的、廠商金鑰和它的網址一定來自同一處（否則金鑰會送到別人的網址）。

``_boot`` 照正式啟動的順序走：容器環境 → 記下啟動時有哪些鍵 → 記憶套件把 ``.env`` 缺的鍵補進環境
→ ``config._use_env_file()`` → ``Settings()``。所有 ``.env`` 都在 ``tmp_path``；不重新匯入
``config``（開著 bootstrap 匯入會寫到 repo 根目錄）。沒設 ``TOUKA_ENV_FILE`` 的案例跳過記憶套件
那一步，它會往上層資料夾找 ``.env``。
"""

from __future__ import annotations

import ast
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from memory_server import config_utils
from src import config
from src.core import security
from src.core.security import AuthSecretManager
from src.services.dispatch_supervisor import DispatchSupervisor
from src.services.providers import registry

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "ToukaProxy" / "src"

# 刻意獨立列在測試裡、不讀產品的表：產品的表少一家時，這裡才會變紅
PAIRS = (
    ("OPENAI_API_KEY", "OPENAI_BASE_URL"),
    ("LITELLM_API_KEY", "LITELLM_BASE_URL"),
    ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
)
FILE_WINS = (
    "TOUKA_AUTH_SECRET", "DISPATCH_TOKEN", "EMBEDDING_MODEL",
    "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROK_API_KEY", "XAI_API_KEY", "TAVILY_API_KEY",
)
EMPTY_IN_TEMPLATE = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "TAVILY_API_KEY",
    "TOUKA_MCP_OAUTH_KEY", "TOUKA_MCP_OAUTH_WORKLOAD_KEY",
    "HEARTBEAT_TOKEN", "TOUKA_AUTH_SECRET", "DISPATCH_TOKEN",
)
OLD_KEY, NEW_KEY = "synthetic-old-key", "synthetic-new-key"
TORN = "synthetic-torn\0\0"  # 寫到一半斷電：檔案尾巴變成 NUL
URL_A, URL_B = "https://relay-a.example/v1", "https://relay-b.example/v1"
# 金鑰放在主機變數、.env 只寫參照：compose 建立容器時展開，容器裡展不開，字面誰都猜得到
REFERENCES = (
    "$TOUKA_TEST_HOST", "${TOUKA_TEST_HOST}", "${TOUKA_TEST_HOST:-fallback}",
    "${TOUKA_TEST_HOST:?must be set}", "part$TOUKA_TEST_HOST",
)

UNKNOWN_URLS = (
    "$TOUKA_TEST_HOST", "${TOUKA_TEST_HOST}", "${TOUKA_TEST_HOST:-https://api.openai.com/v1}",
    "${TOUKA_TEST_HOST:-https://relay-b.example/v1}", "https://${TOUKA_TEST_HOST}/v1",
)

pair = pytest.mark.parametrize(("key", "url"), PAIRS, ids=[key for key, _ in PAIRS])


def _default(url: str) -> str:
    return str(config.Settings.model_fields[url].default)


@pytest.fixture
def env_path(monkeypatch, tmp_path) -> Path:
    """暫存 ``.env``（``TOUKA_ENV_FILE`` 指著它）、bootstrap 開；相關的鍵先清掉，結束時還原."""
    path = tmp_path / ".env"
    monkeypatch.setenv("TOUKA_ENV_FILE", str(path))
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "")  # 先登記才會還原
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED")
    _forget(monkeypatch, [*FILE_WINS, *EMPTY_IN_TEMPLATE, *sum(PAIRS, ()), "TOUKA_TEST_HOST"])
    return path


def _forget(monkeypatch, names) -> None:
    for name in names:
        monkeypatch.setenv(name, "")  # 先登記原值（含「不存在」），結束時才會還原
        monkeypatch.delenv(name)


def _without_env_file_setting(monkeypatch, path: Path, *, blank: bool = False) -> None:
    monkeypatch.setenv("TOUKA_ENV_FILE", "")
    if not blank:
        monkeypatch.delenv("TOUKA_ENV_FILE")
    monkeypatch.setattr(config, "resolve_env_file_path", lambda: path)


def _container(monkeypatch, path: Path, container: dict[str, str], stored: dict[str, str]) -> None:
    """建立容器時的環境，與現在的 ``.env``."""
    _forget(monkeypatch, {*container, *stored})
    path.write_text("".join(f"{k}={v}\n" for k, v in stored.items()), encoding="utf-8")
    for name, value in container.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset(config.get_full_env()))


def _boot(
    monkeypatch, path: Path, container: dict[str, str], stored: dict[str, str]
) -> config.Settings:
    _container(monkeypatch, path, container, stored)
    if config.get_full_env().get("TOUKA_ENV_FILE"):
        config_utils.bootstrap_env()  # 正式啟動時記憶套件比 config 早匯入
    config._use_env_file()
    settings = config.Settings()
    config.load_env_file_into_environ()  # config 載入尾聲再灌一次，不能蓋掉上面的結果
    return settings


def _boot_with(
    monkeypatch, path: Path, container: dict[str, str], line: str, key: str, url: str
) -> config.Settings:
    """``.env`` 有新金鑰，後面接 ``line``（``{url}``、``{lower}`` 換成網址的鍵名）."""
    container = {{"key": key, "url": url}.get(name, name): v for name, v in container.items()}
    line = line.format(url=url, lower=url.lower())
    _forget(monkeypatch, {"NOTE", "H", "TOUKA_TEST_HOST", url, url.lower(), f"{url}.bak",
                          f"{url}-old", f"MY_{url}", f"{url}:{URL_B}?a"} - set(container))
    _container(monkeypatch, path, container, {key: NEW_KEY})
    with path.open("a", encoding="utf-8") as file:
        file.write(line)
    config_utils.bootstrap_env()
    config._use_env_file()
    return config.Settings()


def _pair_in_use(settings: config.Settings, key: str, url: str) -> tuple[str, str]:
    """生效的金鑰與網址；有些地方直接讀環境，兩邊要一致."""
    in_use = (getattr(settings, key) or "", getattr(settings, url))
    assert config.get_full_env().get(key, "") == in_use[0]
    return in_use


# ── 廠商金鑰和網址來自同一處（有設 TOUKA_ENV_FILE）────────────────────────


@pair
def test_an_old_key_is_not_sent_to_a_new_url(monkeypatch, env_path, key, url):
    """先在畫面清掉金鑰、再寫新網址、只重開：容器裡的舊金鑰不能送到新網址."""
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY}, {key: "", url: URL_B})
    assert _pair_in_use(settings, key, url) == (OLD_KEY, _default(url))


@pair
def test_a_new_key_is_not_sent_to_the_old_url(monkeypatch, env_path, key, url):
    """容器只有網址、沒有金鑰這個鍵：``.env`` 的新金鑰不能配上容器的網址."""
    settings = _boot(monkeypatch, env_path, {url: URL_A}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == ("", URL_A)


@pair
def test_an_empty_key_stays_empty_when_the_urls_differ(monkeypatch, env_path, key, url):
    settings = _boot(monkeypatch, env_path, {key: "", url: URL_A}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == ("", URL_A)


@pytest.mark.parametrize(
    ("container_url", "stored_url"),
    [(URL_A, URL_A), (f"{URL_A}/", URL_A), (URL_A, f"{URL_A}/"), ("", URL_A), (" ", URL_A)],
    ids=["same", "container-slash", "file-slash", "empty", "spaces"],
)
@pair
def test_a_changed_key_is_used_after_a_restart(
    monkeypatch, env_path, key, url, container_url, stored_url
):
    settings = _boot(
        monkeypatch, env_path, {key: OLD_KEY, url: container_url}, {key: NEW_KEY, url: stored_url}
    )
    assert _pair_in_use(settings, key, url) == (NEW_KEY, stored_url)


@pair
def test_the_whole_pair_comes_from_the_file(monkeypatch, env_path, key, url):
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_B)


@pair
def test_different_urls_keep_the_container_pair_and_say_so(monkeypatch, env_path, caplog, key, url):
    caplog.set_level(logging.WARNING)
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY, url: URL_A}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == (OLD_KEY, URL_A)
    assert key in caplog.text
    assert url in caplog.text


@pair
def test_the_logged_advice_brings_the_key_back(monkeypatch, env_path, caplog, key, url):
    """``docker run -e`` 只給網址、沒給 ``--env-file``：重建也一樣，要把網址也寫進 ``.env`` 才行."""
    settings = _boot(monkeypatch, env_path, {url: URL_A}, {key: NEW_KEY})
    assert _pair_in_use(settings, key, url) == ("", URL_A)
    assert "金鑰和網址都寫進 .env" in caplog.text
    settings = _boot(monkeypatch, env_path, {url: URL_A}, {key: NEW_KEY, url: URL_A})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_A)


@pair
def test_a_lower_case_name_in_the_file_counts(monkeypatch, env_path, key, url):
    """``Settings`` 不分大小寫；漏看小寫的網址，中轉站的金鑰會送到官方網址."""
    settings = _boot(monkeypatch, env_path, {}, {key: NEW_KEY, url.lower(): URL_B})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_B)


@pair
def test_every_spelling_in_the_environment_gets_the_same_pair(key, url):
    """Linux 環境變數分大小寫，``Settings`` 不分、取最後一個；Windows 只有大寫，所以直接測函式."""
    container = {key: OLD_KEY, url.lower(): URL_A}
    late = {key: OLD_KEY, url: URL_A, url.lower(): URL_B}  # 小寫那個是記憶套件從 .env 補的
    late_key = {url: URL_A, key.lower(): NEW_KEY}  # 同上：.env 的金鑰寫成變數，補進來的是展開後的
    both_lower = {key.lower(): OLD_KEY, url.lower(): URL_A}
    for environ, startup, stored, expected in (
        (container, container, {url: URL_B}, (OLD_KEY, URL_A)),
        (late, {key, url}, {key: NEW_KEY, url: URL_B}, (OLD_KEY, URL_A)),
        (late_key, {url}, {url: URL_B}, ("", URL_A)),
        (both_lower, both_lower, {key: NEW_KEY, url: URL_A}, (NEW_KEY, URL_A)),
    ):
        updates = config._env_file_updates(environ, startup, stored, file_wins=True)
        in_use = {name.upper(): value for name, value in {**environ, **updates}.items()}
        assert (in_use[key], in_use[url]) == expected


@pytest.mark.parametrize("file_wins", [True, False])
@pair
def test_an_empty_spelling_does_not_hide_the_one_in_use(key, url, file_wins):
    """空的大寫後面還有小寫的值：``Settings`` 用的是小寫那個，不能拿 ``.env`` 的蓋掉它."""
    for environ, stored, expected in (
        ({url: "", url.lower(): URL_A}, {url: URL_B}, ("", URL_A)),
        ({key: OLD_KEY, url: "", url.lower(): URL_A}, {url: URL_B}, (OLD_KEY, URL_A)),
        ({key: "", key.lower(): OLD_KEY, url: URL_A}, {key: NEW_KEY, url: URL_B}, (OLD_KEY, URL_A)),
    ):
        updates = config._env_file_updates(environ, environ, stored, file_wins=file_wins)
        in_use = {name.upper(): value for name, value in {**environ, **updates}.items()}
        assert (in_use.get(key, ""), in_use[url]) == expected


@pair
def test_a_key_cleared_on_the_page_stays_cleared_next_to_a_lower_case_line(
    monkeypatch, env_path, key, url
):
    """手寫的小寫那行還留著舊金鑰、設定頁清空時多寫一行大寫空值：重建後不能變回舊金鑰."""
    recreated = {key.lower(): OLD_KEY, key: ""}
    settings = _boot(monkeypatch, env_path, recreated, recreated)
    assert _pair_in_use(settings, key, url) == ("", _default(url))


@pytest.mark.parametrize(
    ("container_url", "stored_url", "expected"),
    [(None, URL_B, URL_B), (URL_A, URL_B, URL_A), ("", URL_B, URL_B), (URL_A, None, URL_A),
     ("# the relay", URL_B, URL_B)],
)
@pytest.mark.parametrize("empty_key", [False, True])
@pair
def test_without_any_key_the_url_reads_as_before(
    monkeypatch, env_path, key, url, empty_key, container_url, stored_url, expected
):
    """LiteLLM 可以不用金鑰：兩邊都沒有金鑰時網址照舊."""
    settings = _boot(
        monkeypatch,
        env_path,
        ({key: ""} if empty_key else {}) | ({} if container_url is None else {url: container_url}),
        {} if stored_url is None else {url: stored_url},
    )
    assert _pair_in_use(settings, key, url) == ("", expected)


# ── 沒設 TOUKA_ENV_FILE：只補空值 ────────────────────────────────────────


@pytest.mark.parametrize(
    ("container", "stored", "expected"),
    [
        # 空的金鑰照 .env 補（網址相同）
        ((), (NEW_KEY, None), (NEW_KEY, None)),
        ((None, ""), (NEW_KEY, URL_B), (NEW_KEY, URL_B)),
        # 網址不同就不補
        ((None, URL_A), (NEW_KEY, URL_B), ("", URL_A)),
        # 金鑰在系統環境、網址在 .env 的本機用法照舊
        ((OLD_KEY, None), (None, URL_B), (OLD_KEY, URL_B)),
        ((OLD_KEY, URL_A), (NEW_KEY, URL_A), (OLD_KEY, URL_A)),
    ],
    ids=["fill", "fill-both", "urls-differ", "key-from-system", "system-key-wins"],
)
@pair
def test_without_the_setting_only_empty_keys_are_filled(
    monkeypatch, env_path, key, url, container, stored, expected
):
    _without_env_file_setting(monkeypatch, env_path)
    container_key, container_url = container or (None, None)
    settings = _boot(
        monkeypatch,
        env_path,
        {key: container_key or "", **({} if container_url is None else {url: container_url})},
        {name: value for name, value in zip((key, url), stored, strict=True) if value},
    )
    assert _pair_in_use(settings, key, url) == (expected[0], expected[1] or _default(url))


@pair
def test_without_the_setting_an_unused_key_is_reported(monkeypatch, env_path, caplog, key, url):
    """這家會沒有金鑰，log 要說原因."""
    _without_env_file_setting(monkeypatch, env_path)
    settings = _boot(monkeypatch, env_path, {key: "", url: URL_A}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == ("", URL_A)
    assert key in caplog.text
    assert NEW_KEY not in caplog.text


@pair
def test_without_the_setting_a_missing_key_is_still_read_from_the_file(
    monkeypatch, env_path, key, url
):
    _without_env_file_setting(monkeypatch, env_path)
    settings = _boot(monkeypatch, env_path, {}, {key: NEW_KEY, url: URL_B})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_B)


# ── 其他設定 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("blank", ["", " \t"], ids=["empty", "spaces"])
@pytest.mark.parametrize("anchored", [True, False])
@pytest.mark.parametrize("key", EMPTY_IN_TEMPLATE)
def test_an_empty_value_is_filled_from_the_file(monkeypatch, env_path, key, anchored, blank):
    """範本裡是空的鍵，建立容器時變成空字串，不能贏過後來存進 ``.env`` 的值."""
    if not anchored:
        _without_env_file_setting(monkeypatch, env_path)
    settings = _boot(monkeypatch, env_path, {key: blank}, {key: NEW_KEY})
    assert getattr(settings, key) == NEW_KEY
    assert config.get_full_env()[key] == NEW_KEY


@pytest.mark.parametrize("setting", ["path", "blank", "missing"])
@pytest.mark.parametrize("key", FILE_WINS)
def test_the_file_wins_only_when_it_is_the_named_one(monkeypatch, env_path, key, setting):
    if setting != "path":
        _without_env_file_setting(monkeypatch, env_path, blank=setting == "blank")
    _boot(monkeypatch, env_path, {key: OLD_KEY}, {key: NEW_KEY})
    assert config.get_full_env()[key] == (NEW_KEY if setting == "path" else OLD_KEY)


@pytest.mark.parametrize("container", [OLD_KEY, ""], ids=["set", "empty"])
@pytest.mark.parametrize("reference", REFERENCES)
@pytest.mark.parametrize("key", [*FILE_WINS, "HEARTBEAT_TOKEN", *(key for key, _ in PAIRS)])
def test_a_reference_to_a_host_variable_is_never_the_value(
    monkeypatch, env_path, key, reference, container
):
    """照建立容器時的值；是空的就維持空，讓後面產生隨機的，不能拿字面當登入金鑰."""
    _boot(monkeypatch, env_path, {key: container}, {key: reference})
    assert config.get_full_env()[key] == container


@pair
def test_a_url_may_still_use_a_variable(monkeypatch, env_path, key, url):
    """網址不是秘密：展得開就照舊用；和容器的不同時照容器那一組."""
    host = {"TOUKA_TEST_HOST": "relay-b.example"}
    stored = {key: NEW_KEY, url: "https://${TOUKA_TEST_HOST}/v1"}
    settings = _boot(monkeypatch, env_path, host, stored)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_B)
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY, url: URL_A}, stored)
    assert _pair_in_use(settings, key, url) == (OLD_KEY, URL_A)


@pytest.mark.parametrize("reference", UNKNOWN_URLS)
@pytest.mark.parametrize("container", [{}, {"url": ""}, {"key": OLD_KEY}, {"key": "", "url": ""}])
@pair
def test_a_url_that_cannot_be_filled_in_is_not_the_official_one(
    monkeypatch, env_path, caplog, key, url, container, reference
):
    """主機變數沒帶進容器：補成備用值或官方網址的話，閘道的金鑰會送過去。連不上的原因寫在 log."""
    names = {"key": key, "url": url}
    container = {names[name]: value for name, value in container.items()}
    settings = _boot(monkeypatch, env_path, container, {key: NEW_KEY, url: reference})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, reference)
    assert sum(url in record.getMessage() for record in caplog.records) == 1  # 不說兩種原因


@pytest.mark.parametrize(("line", "container"), [
    *((line, container) for line in (
        "{url}: " + URL_B, "{url} : " + URL_B, "{url}:" + URL_B, "export {url}: " + URL_B, "{url}",
        "{url} " + URL_B, "{lower}: " + URL_B, "{url}=\n{url}: " + URL_B,
        "{url}=" + URL_A + "\n{url}: " + URL_B, "{url}:" + URL_B + "?a=b",
        "H=\n{url}=${{H}}" + URL_B,
    ) for container in ({}, {"url": ""}, {"key": OLD_KEY}, {"key": "", "url": "# official one"})),
    # 容器沒有這個鍵時，記憶套件把 NUL 放進環境就會丟錯、啟動不了
    *(("{url}=" + URL_B + "\0\0", {"key": key, "url": url})
      for key, url in ((OLD_KEY, ""), ("", ""), (OLD_KEY, "# official one"))),
    ("H=" + URL_B + "\0\n{url}=${{H}}", {"key": OLD_KEY, "url": "", "H": URL_A}),
])
@pair
def test_a_url_line_touka_cannot_read_is_not_the_official_one(
    monkeypatch, env_path, caplog, key, url, container, line
):
    """``鍵: 值``、只有鍵名（主機的值）只有 compose 懂；寫到一半斷電的也不知道值。都不能當成沒寫."""
    settings = _boot_with(monkeypatch, env_path, container, line, key, url)
    assert _pair_in_use(settings, key, url)[0] == NEW_KEY
    assert getattr(settings, url).startswith("${")
    assert url in caplog.text


@pytest.mark.parametrize("line", ["{url}: " + URL_B, "{url}", "{url}=" + URL_B + "\0"])
@pair
def test_a_url_line_touka_cannot_read_keeps_the_container_pair(
    monkeypatch, env_path, caplog, key, url, line
):
    """不知道 ``.env`` 的網址是哪裡，就不能把新金鑰配上容器的網址."""
    settings = _boot_with(monkeypatch, env_path, {"key": OLD_KEY, "url": URL_A}, line, key, url)
    assert _pair_in_use(settings, key, url) == (OLD_KEY, URL_A)
    assert key in caplog.text


@pytest.mark.parametrize("line", [
    "", "# {url}=" + URL_B, " #{url}=" + URL_B, "# {url}: " + URL_B, "NOTE=see {url} below",
    "{url}.bak=" + URL_B, "{url}-old=" + URL_B, "{url}.bak: " + URL_B, "MY_{url}=" + URL_B,
    'NOTE="my notes\n{url} is not needed\n{url}: none\n"', "{url}: " + URL_B + "\n{url}=",
])
@pytest.mark.parametrize("container", [{}, {"key": OLD_KEY}, {"key": "", "url": ""}])
@pair
def test_no_url_line_is_the_official_url(monkeypatch, env_path, caplog, key, url, container, line):
    """最常見的用法：只寫金鑰，網址沒寫、整行註解掉、改名留著，或最後一行是空的."""
    settings = _boot_with(monkeypatch, env_path, container, line, key, url)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, _default(url))
    assert url not in caplog.text


@pair
def test_the_last_url_line_sees_the_lines_before_it(monkeypatch, env_path, key, url):
    """同一個網址寫兩行：以最後一行為準，它上面才定義的變數也算有值."""
    line = "{url}=" + URL_A + "\nTOUKA_TEST_HOST=" + URL_B + "\n{url}=${{TOUKA_TEST_HOST}}"
    settings = _boot_with(monkeypatch, env_path, {"key": OLD_KEY}, line, key, url)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, URL_B)


@pair
def test_a_byte_order_mark_does_not_hide_the_first_line(monkeypatch, env_path, key, url):
    """記事本存的 ``.env`` 檔頭有 BOM：compose 照樣讀得到第一行，Touka 也要."""
    _container(monkeypatch, env_path, {key: OLD_KEY}, {url: URL_B, key: NEW_KEY})
    env_path.write_bytes(b"\xef\xbb\xbf" + env_path.read_bytes())
    config_utils.bootstrap_env()
    config._use_env_file()
    assert _pair_in_use(config.Settings(), key, url) == (NEW_KEY, URL_B)


@pytest.mark.parametrize("blank", [True, False])
def test_a_byte_order_mark_does_not_replace_the_login_secret(monkeypatch, env_path, blank):
    """不管有沒有 ``TOUKA_ENV_FILE``：第一行就是金鑰時照樣沿用，不能產生新的."""
    _without_env_file_setting(monkeypatch, env_path, blank=blank)
    key = "TOUKA_AUTH_SECRET"
    _container(monkeypatch, env_path, {}, {key: NEW_KEY})
    env_path.write_bytes(b"\xef\xbb\xbf" + env_path.read_bytes())
    assert config.usable_secret(key, "") == NEW_KEY
    monkeypatch.delenv(key)
    config.load_env_file_into_environ()
    assert config.get_full_env()[key] == NEW_KEY
    monkeypatch.delenv(key)
    assert config.Settings(_env_file=env_path).TOUKA_AUTH_SECRET == NEW_KEY


@pair
def test_a_comment_in_the_container_is_not_a_url(monkeypatch, env_path, caplog, key, url):
    """內附的 compose 把 ``網址=   # 說明`` 的註解帶進容器：和 ``.env`` 一樣當成沒寫."""
    note = "# leave empty for the official one"
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY, url: note}, {key: NEW_KEY, url: note})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, _default(url))
    assert url not in caplog.text
    # 沒有 ``.env`` 的金鑰、網址又填不進來：改用官方網址時要說
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY, url: note}, {url: "${TOUKA_TEST_HOST}"})
    assert _pair_in_use(settings, key, url) == (OLD_KEY, _default(url))
    assert url in caplog.text


@pytest.mark.parametrize("nothing", ["# no key needed", '" "'])
@pair
def test_a_url_added_next_to_a_blank_key_is_used(monkeypatch, env_path, key, url, nothing):
    """金鑰那行只有註解或空白、之後才在 ``.env`` 加網址：不能改連預設的那個."""
    container = {key: nothing.strip('"')}
    settings = _boot(monkeypatch, env_path, container, {key: nothing, url: URL_B})
    assert _pair_in_use(settings, key, url) == ("", URL_B)


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
@pair
def test_a_filled_in_key_never_joins_the_container_url(
    monkeypatch, env_path, caplog, key, url, bom
):
    """``.env`` 的金鑰是變數補出來的、網址不同：檔頭有 BOM、金鑰在第一行也一樣."""
    stored = {key: "${TOUKA_TEST_HOST:-" + NEW_KEY + "}", url: URL_B}
    _container(monkeypatch, env_path, {url: URL_A}, stored)
    _forget(monkeypatch, {"TOUKA_TEST_HOST", f"\ufeff{key}"})
    env_path.write_bytes(bom + env_path.read_bytes())
    config_utils.bootstrap_env()
    config._use_env_file()
    assert _pair_in_use(config.Settings(), key, url) == ("", URL_A)
    assert key in caplog.text


@pytest.mark.parametrize("stored", [f"{URL_A}/", URL_B])
@pair
def test_a_server_without_a_key_is_left_alone(monkeypatch, env_path, caplog, key, url, stored):
    """自架的 LiteLLM 可以不用金鑰：網址照容器的，不要叫人去填金鑰."""
    settings = _boot(monkeypatch, env_path, {url: URL_A}, {url: stored})
    assert _pair_in_use(settings, key, url) == ("", URL_A)
    assert caplog.text == ""


@pair
def test_a_key_built_from_a_variable_is_not_sent_to_the_container_url(
    monkeypatch, env_path, caplog, key, url
):
    """金鑰寫成有備用值的變數，記憶套件會先展開放進環境：一樣不能配上容器的網址，而且要說."""
    stored = {key: "${TOUKA_TEST_HOST:-synthetic-new-key}", url: URL_B}
    settings = _boot(monkeypatch, env_path, {url: URL_A}, stored)
    assert _pair_in_use(settings, key, url) == ("", URL_A)
    assert key in caplog.text


@pair
def test_a_default_that_names_the_setting_itself_is_not_filled_in(monkeypatch, env_path, key, url):
    reference = f"${{{url}:-{_default(url)}}}"
    settings = _boot(monkeypatch, env_path, {}, {key: NEW_KEY, url: reference})
    assert _pair_in_use(settings, key, url) == (NEW_KEY, reference)


@pytest.mark.parametrize(("place", "host", "filled"), [
    ("before", URL_B, True),
    ("before", "", False),
    ("before", "${TOUKA_TEST_OTHER:-https://api.openai.com/v1}", False),
    ("after", URL_B, False),
    ("environment", URL_B, True),
    ("environment", "", False),
])
@pair
def test_a_variable_counts_only_when_it_has_a_real_value(
    monkeypatch, env_path, key, url, place, host, filled
):
    """變數可以寫在 ``.env`` 前面的行或容器環境；空的、自己也靠備用值的、寫在後面的都不算."""
    monkeypatch.delenv("TOUKA_TEST_OTHER", raising=False)
    line, reference = {"TOUKA_TEST_HOST": host}, "${TOUKA_TEST_HOST:-https://api.openai.com/v1}"
    stored = {key: NEW_KEY, url: reference}
    lines = {"before": line | stored, "after": stored | line, "environment": stored}[place]
    container = line if place == "environment" else {}
    settings = _boot(monkeypatch, env_path, container, lines)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, host if filled else reference)


@pytest.mark.parametrize("line", ["", "${TOUKA_TEST_OTHER:-https://api.openai.com/v1}"])
@pair
def test_the_file_can_take_a_container_variable_away(monkeypatch, env_path, key, url, line):
    """容器有這個變數，``.env`` 前面的行又改成空的或備用值：以後面讀到的為準，不算有值."""
    monkeypatch.delenv("TOUKA_TEST_OTHER", raising=False)
    stored = {"TOUKA_TEST_HOST": line, key: NEW_KEY, url: "${TOUKA_TEST_HOST}"}
    settings = _boot(monkeypatch, env_path, {"TOUKA_TEST_HOST": URL_B}, stored)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, "${TOUKA_TEST_HOST}")


@pytest.mark.parametrize("reference", ["${TOUKA_TEST_HOST:-https://api.openai.com/v1}", URL_B])
@pytest.mark.parametrize("blank", [True, False])
@pair
def test_an_environment_key_without_a_url_is_reported(
    monkeypatch, env_path, caplog, key, url, blank, reference
):
    """金鑰只在環境、網址只在 ``.env``：照規則用預設網址，不管網址怎麼寫都要說."""
    container = {key: OLD_KEY, url: ""} if blank else {key: OLD_KEY}
    settings = _boot(monkeypatch, env_path, container, {url: reference})
    assert _pair_in_use(settings, key, url) == (OLD_KEY, _default(url))
    assert url in caplog.text


@pytest.mark.parametrize("reference", UNKNOWN_URLS)
@pair
def test_a_url_that_cannot_be_filled_in_keeps_the_container_pair(
    monkeypatch, env_path, caplog, key, url, reference
):
    """容器有網址就整組照容器；網址寫成變數的不提醒：它本來就要重建才會變，照做也不會消失."""
    for in_use in (_default(url), URL_A):
        settings = _boot(
            monkeypatch, env_path, {key: OLD_KEY, url: in_use}, {key: NEW_KEY, url: reference}
        )
        assert _pair_in_use(settings, key, url) == (OLD_KEY, in_use)
        assert key in caplog.text
        assert url not in caplog.text
    caplog.clear()
    _boot(monkeypatch, env_path, {key: OLD_KEY, url: URL_A}, {key: OLD_KEY, url: reference})
    assert caplog.text == ""


@pytest.mark.parametrize("note", ["   # set in the override file", "#", " ## a", "  #請填金鑰"])
@pytest.mark.parametrize("container", [OLD_KEY, ""], ids=["set", "empty"])
@pytest.mark.parametrize("key", [*FILE_WINS, "HEARTBEAT_TOKEN", *(key for key, _ in PAIRS)])
def test_a_line_with_only_a_comment_has_no_value(monkeypatch, env_path, key, container, note):
    """``鍵=   # 說明``：compose 與 python-dotenv 都把那句註解讀成值，不能拿來當金鑰."""
    _boot(monkeypatch, env_path, {key: container}, {key: note})
    assert config.get_full_env()[key] == container


@pytest.mark.parametrize("quote", ["", "'", '"'])
@pytest.mark.parametrize("key", [*FILE_WINS, *(key for key, _ in PAIRS)])
def test_a_value_that_starts_with_a_hash_is_a_value(monkeypatch, env_path, key, quote):
    """換成 ``#`` 開頭的金鑰，重開後不能靜靜變回舊的."""
    _boot(monkeypatch, env_path, {key: OLD_KEY}, {key: f"{quote}#new-key{quote}"})
    assert config.get_full_env()[key] == "#new-key"


@pair
def test_a_url_line_with_only_a_comment_is_the_official_url(monkeypatch, env_path, key, url):
    stored = {key: NEW_KEY, url: "   # leave empty for the official one"}
    settings = _boot(monkeypatch, env_path, {}, stored)
    assert _pair_in_use(settings, key, url) == (NEW_KEY, _default(url))


@pytest.mark.parametrize("key", ["HEARTBEAT_TOKEN", "TOUKA_MCP_OAUTH_KEY", "PROXY_PORT"])
def test_other_values_in_the_container_are_left_alone(monkeypatch, env_path, key):
    """心跳容器也拿著舊的 HEARTBEAT_TOKEN，只換 Proxy 會讓兩邊互相拒絕."""
    settings = _boot(monkeypatch, env_path, {key: "8123"}, {key: "9123"})
    assert getattr(settings, key) == "8123"


@pytest.mark.parametrize(
    ("key", "stored"),
    [
        ("TOUKA_AUTH_SECRET", "<your-random-secret>"),
        ("DISPATCH_TOKEN", "your_secret"),
        *((key, bad) for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY") for bad in ('"  "', TORN)),
    ],
    ids=["public-auth", "public-dispatch", "blank", "torn", "paired-blank", "paired-torn"],
)
def test_an_unusable_value_in_the_file_never_replaces_a_good_one(
    monkeypatch, env_path, key, stored
):
    """公開過的值、空白、斷電寫壞的值都當成沒有值；NUL 放不進環境變數，硬放會啟動不了."""
    settings = _boot(monkeypatch, env_path, {key: OLD_KEY}, {key: stored})
    assert getattr(settings, key) == OLD_KEY


def test_a_torn_value_does_not_fill_an_empty_one(monkeypatch, env_path):
    settings = _boot(monkeypatch, env_path, {"OPENAI_API_KEY": ""}, {"OPENAI_API_KEY": TORN})
    assert settings.OPENAI_API_KEY == ""


def test_nothing_changes_when_bootstrap_is_off(monkeypatch, env_path):
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: False)
    stored = dict.fromkeys(("OPENAI_API_KEY", "TOUKA_AUTH_SECRET", "HEARTBEAT_TOKEN"), NEW_KEY)
    _container(
        monkeypatch, env_path, {"OPENAI_API_KEY": "", "TOUKA_AUTH_SECRET": OLD_KEY}, stored
    )
    before = config.get_full_env()
    config._use_env_file()
    assert config.get_full_env() == before


def test_a_missing_file_only_fills_in_the_default_addresses(monkeypatch, env_path):
    _container(monkeypatch, env_path, {"OPENAI_API_KEY": "", "TOUKA_AUTH_SECRET": OLD_KEY}, {})
    _forget(monkeypatch, config.PROVIDER_KEY_URLS.values())
    env_path.unlink()
    before = config.get_full_env()
    config._use_env_file()
    fields = config.Settings.model_fields
    addresses = {url: fields[url].default for url in config.PROVIDER_KEY_URLS.values()}
    assert config.get_full_env() == before | addresses
    assert not env_path.exists()


def test_the_log_names_the_keys_and_never_the_values(monkeypatch, env_path, caplog):
    caplog.set_level(logging.INFO)
    container = {
        "TOUKA_AUTH_SECRET": "container-auth-value",
        "OPENAI_API_KEY": "container-openai-value",
        "OPENAI_BASE_URL": URL_A,
        "GEMINI_API_KEY": "",
    }
    stored = {
        "TOUKA_AUTH_SECRET": "stored-auth-value",
        "OPENAI_API_KEY": "stored-openai-value",
        "OPENAI_BASE_URL": URL_B,
        "GEMINI_API_KEY": "stored-gemini-value",
    }
    _boot(monkeypatch, env_path, container, stored)
    replaced, kept = (r.getMessage() for r in caplog.records if r.name == config.__name__)
    assert "TOUKA_AUTH_SECRET" in replaced
    assert "GEMINI_API_KEY" not in replaced  # 本來是空的，不算和容器不同
    assert "OPENAI_API_KEY" in kept
    assert "OPENAI_BASE_URL" in kept
    for value in {*container.values(), *stored.values()} - {""}:
        assert value not in caplog.text


@pair
def test_equal_values_are_not_reported(monkeypatch, env_path, caplog, key, url):
    caplog.set_level(logging.INFO)
    same = {key: OLD_KEY, url: URL_A, "TOUKA_AUTH_SECRET": NEW_KEY}
    _boot(monkeypatch, env_path, same, same)
    # 網址另外由 environment: 給、.env 沒寫：金鑰一樣就不必每次啟動都提醒
    _boot(monkeypatch, env_path, {key: OLD_KEY, url: URL_A}, {key: OLD_KEY})
    assert caplog.text == ""


# ── 三把自動產生的金鑰寫成變數 ──────────────────────────────────────────

SECRETS = ("TOUKA_AUTH_SECRET", "DISPATCH_TOKEN", "HEARTBEAT_TOKEN")
GOOD = "synthetic-long-enough-value-0001"
HOST = {"TOUKA_TEST_HOST": GOOD}


def _secret_after_a_restart(monkeypatch, key: str, container: dict[str, str]) -> str:
    """不動 ``.env``、照正式順序重開一次，經那把金鑰自己的取法拿到實際在用的值."""
    names = {key, key.lower(), "TOUKA_TEST_HOST", "TOUKA-TEST.HOST", "OTHER"}
    _forget(monkeypatch, names | container.keys())
    for name, value in container.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset(config.get_full_env()))
    config_utils.bootstrap_env()
    config._use_env_file()
    current = getattr(config.Settings(), key) or ""
    config.load_env_file_into_environ()
    monkeypatch.setattr(config, key, current, raising=False)
    monkeypatch.setattr(config.settings, key, current)
    if key == "HEARTBEAT_TOKEN":
        return config._resolve_heartbeat_token(current)
    if key == "DISPATCH_TOKEN":
        return DispatchSupervisor().build_child_env()[key]
    monkeypatch.setattr(security, key, current)
    monkeypatch.setattr(AuthSecretManager, "_secret", None)
    monkeypatch.setattr(AuthSecretManager, "_generated_here", False)
    return AuthSecretManager.get_secret()


@pytest.mark.parametrize(("lines", "container"), [
    ("{key}=$TOUKA_TEST_HOST", {}),
    ("{key}=$TOUKA_TEST_HOST", HOST),  # python-dotenv 不展開 ``$名稱``，有值也用不到
    ('{key}="$TOUKA_TEST_HOST"', {}),
    ("{key}=${{TOUKA_TEST_HOST}}", {}),
    ("{key}=${{TOUKA_TEST_HOST:-fallback}}", {}),
    ("{key}='${{TOUKA_TEST_HOST:-fallback}}'", {}),
    ("export {key} = ${{TOUKA_TEST_HOST:-fallback}}", {}),
    ("{key}=${{TOUKA_TEST_HOST:-fallback}}", {"TOUKA_TEST_HOST": " "}),
    ("{key}=${{TOUKA_TEST_HOST:?must be set}}", {}),
    ("{key}='${{TOUKA_TEST_HOST:?must be set}}'", {}),
    ("{key}=${{TOUKA_TEST_HOST:-fall}}${{TOUKA_TEST_OTHER:-back}}", {}),
    ("{key}=" + GOOD + "\n{key}=${{TOUKA_TEST_HOST:-fallback}}", {}),
    # 變數寫在後面才有值：金鑰早就用了備用值
    ("{key}=${{TOUKA_TEST_HOST:-fallback}}\nTOUKA_TEST_HOST=" + GOOD, {}),
    ("{lower}=${{TOUKA_TEST_HOST:-fallback}}", {}),
])
@pytest.mark.parametrize("key", SECRETS)
def test_a_guessable_secret_is_replaced_by_a_random_one(
    monkeypatch, env_path, caplog, key, lines, container
):
    """變數沒有值時，用到的是字面或備用值，誰都猜得到：換成隨機的並寫回，之後重開不再變."""
    caplog.set_level(logging.INFO)
    monkeypatch.delenv("TOUKA_TEST_OTHER", raising=False)
    text = "# mine\nOTHER=1\n" + lines.format(key=key, lower=key.lower())
    env_path.write_text(text, encoding="utf-8")

    first = _secret_after_a_restart(monkeypatch, key, container)

    assert len(first) >= 40
    assert not any(known in first for known in ("fallback", "$", GOOD))
    assert env_path.read_text(encoding="utf-8").startswith("# mine\nOTHER=1\n")
    assert key in caplog.text
    assert "fallback" not in caplog.text
    assert first not in caplog.text
    assert _secret_after_a_restart(monkeypatch, key, container) == first


@pytest.mark.parametrize(("lines", "container", "expected"), [
    ("{key}=" + GOOD, {}, GOOD),
    ("{key}=${{TOUKA_TEST_HOST}}", HOST, GOOD),
    ("{key}=${{TOUKA_TEST_HOST:-fallback}}", HOST, GOOD),
    ("TOUKA_TEST_HOST=" + GOOD + "\n{key}=${{TOUKA_TEST_HOST}}", {}, GOOD),
    ("TOUKA-TEST.HOST=" + GOOD + "\n{key}=${{TOUKA-TEST.HOST}}", {}, GOOD),
    ("TOUKA-TEST.HOST=" + GOOD + "\n{key}=${{TOUKA-TEST.HOST:-fallback}}", {}, GOOD),
    ("{key}=${{TOUKA_TEST_HOST:-" + GOOD + "}}", HOST, GOOD),  # 變數的值剛好和備用值一樣
    ("TOUKA-TEST.HOST=" + GOOD + "\n{key}=${{TOUKA-TEST.HOST:-" + GOOD + "}}", {}, GOOD),
    ("{key}=${{TOUKA_TEST_HOST}}\n{key}=" + GOOD, {}, GOOD),
    # 變數那行已經被後面那行換掉
    ("{key}=${{TOUKA_TEST_HOST}}\n{key}=" + GOOD + "$b9", {}, GOOD + "$b9"),
    ("{key}=an-older-line\n{key}=${{TOUKA_TEST_HOST}}", HOST, GOOD),
    # 單引號：compose 也不展開，``$`` 就是值的一部分
    ("{key}='$abc123-chosen-by-hand'", {}, "$abc123-chosen-by-hand"),
    ("{key}='$abc123'", {}, "$abc123"),
    ("{key}='" + GOOD + "$b9'", {}, GOOD + "$b9"),
    ("{key}=" + GOOD + "$b9", {}, GOOD + "$b9"),  # 只有一部分像變數：照字面用
    # 容器建立時已經給了值
    ("{key}=$TOUKA_TEST_HOST", {"key": GOOD}, GOOD),
    ("{key}=${{TOUKA_TEST_HOST:-fallback}}", {"key": GOOD}, GOOD),
    # compose 已經換成備用值再給：程式看不出來，照用（ADR-0151 的限制）
    ("{key}=${{TOUKA_TEST_HOST:-" + GOOD + "}}", {"key": GOOD}, GOOD),
])
@pytest.mark.parametrize("key", SECRETS)
def test_a_secret_with_a_real_value_is_kept(
    monkeypatch, env_path, key, lines, container, expected
):
    env_path.write_text(lines.format(key=key), encoding="utf-8")
    before = env_path.read_bytes()
    container = {key if name == "key" else name: value for name, value in container.items()}

    assert _secret_after_a_restart(monkeypatch, key, container) == expected
    assert env_path.read_bytes() == before


@pytest.mark.parametrize("line", ["${TOUKA_TEST_HOST}", "${TOUKA_TEST_HOST:-fallback}", "$HOST"])
@pytest.mark.parametrize("key", SECRETS)
def test_a_reference_written_while_running_waits_for_the_next_start(
    monkeypatch, env_path, key, line
):
    """開著時改成下次啟動才有的變數：現在用的還是原本的值，那一行也不能被隨機值蓋掉."""
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset())
    env_path.write_text(f"{key}={line}\n", encoding="utf-8")
    monkeypatch.setattr(config.settings, key, GOOD)
    assert config.usable_secret(key, GOOD) == GOOD
    if key == "DISPATCH_TOKEN":  # 派工程序當掉後自動重啟就會走到這裡
        assert DispatchSupervisor().build_child_env()[key] == GOOD
    assert env_path.read_text(encoding="utf-8") == f"{key}={line}\n"


@pytest.mark.parametrize("key", SECRETS)
def test_a_reference_is_left_alone_when_bootstrap_is_off(monkeypatch, env_path, key):
    """寫不回去就不換：每次重開都換一把，大家會一直被登出."""
    env_path.write_text(f"{key}=$TOUKA_TEST_HOST\n", encoding="utf-8")
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: False)
    assert config.usable_secret(key, "$TOUKA_TEST_HOST") == "$TOUKA_TEST_HOST"


# ── 表與順序 ─────────────────────────────────────────────────────────


def test_the_tables_match_the_provider_registry():
    """``config`` 不能匯入 registry（會繞成一圈），所以自己列一份，這裡核對."""
    paired = {
        key: spec.route_url_attr
        for spec in registry.PROVIDER_SPECS
        for key in spec.key_attrs
        if spec.route_url_attr in config.Settings.model_fields
    }
    assert paired == config.PROVIDER_KEY_URLS
    keys = registry.known_provider_key_names() | registry._NON_PROVIDER_KEY_NAMES
    alone = {name for name in config.ENV_FILE_WINS if name.endswith("_API_KEY")}
    assert alone == keys - paired.keys()


def test_the_file_is_applied_before_the_settings_are_read():
    body = ast.parse((SRC / "config.py").read_text(encoding="utf-8")).body
    calls = [
        node.value.func.id
        for node in body
        if isinstance(node, ast.Expr | ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert calls.index("_use_env_file") < calls.index("Settings")


# 照真的 main.py 跑到它載入 config 為止，不另抄一份順序
_MAIN = """
import ast
import src  # python 載入 src.main 前一定先載入套件
tree = ast.parse(open(sys.argv[1], encoding="utf-8").read())
stop = next(i for i, n in enumerate(tree.body)
            if isinstance(n, ast.ImportFrom) and n.level == 1 and n.names[0].name == "config")
tree.body = tree.body[: stop + 1]
exec(compile(tree, sys.argv[1], "exec"), {"__name__": "src.main", "__package__": "src"})
"""
_CHILD = """
import json, os, sys
{start}
assert "memory_server" in sys.modules
from src import config
print(json.dumps([
    os.environ.get("TOUKA_TEST_LATE_KEY"),
    "TOUKA_TEST_LATE_KEY" in config.STARTUP_ENV_KEYS,
    "TOUKA_TEST_EARLY_KEY" in config.STARTUP_ENV_KEYS,
    "TOUKA_TEST_BLANK_KEY" in config.STARTUP_ENV_KEYS,
]))
"""


@pytest.mark.parametrize(
    "start", [_MAIN, "import scripts.step_up_reset"], ids=["main", "step-up-reset"]
)
def test_the_startup_keys_are_recorded_before_the_memory_package_fills_them(tmp_path, start):
    """另開一個程序照兩個入口的順序匯入（bootstrap 關、路徑都在暫存資料夾）."""
    env_file = tmp_path / ".env"
    env_file.write_text("TOUKA_TEST_LATE_KEY=from-file\n", encoding="utf-8")
    child_env = {
        **config.get_full_env(),
        "PYTHONPATH": os.pathsep.join([str(SRC.parent), str(ROOT / "ToukaMemory" / "src")]),
        "TOUKA_ENV_FILE": str(env_file),
        "TOUKA_BOOTSTRAP_ENABLED": "false",
        "TOUKA_CONFIG_DIR": str(tmp_path / "config"),
        "MEMORY_APP_DATA_DIR": str(tmp_path / "data"),
        "TOUKA_TEST_EARLY_KEY": "from-container",
        "TOUKA_TEST_BLANK_KEY": "",
    }
    child_env.pop("PYTHON_DOTENV_DISABLED", None)
    child_env.pop("TOUKA_TEST_LATE_KEY", None)
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-B", "-c", _CHILD.format(start=start), str(SRC / "main.py")],
        cwd=tmp_path, env=child_env, capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["from-file", False, True, False]
