"""在設定頁換廠商網址，存好的金鑰不會跟過去；新金鑰等新網址生效才開始用（ADR-0151 修訂）.

走 ``POST /config/env``：``.env`` 在暫存區，金鑰都是編的，對外的請求由替身接住（一個都不真的送）。
重開的樣子借用 ``test_env_restart_security.py`` 的做法：記憶套件先讀 ``.env``，再換成 ``config``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from dotenv import dotenv_values
from dotenv import main as dotenv_main
from fastapi import FastAPI
from fastapi.testclient import TestClient
from memory_server import config_utils
from src import config
from src.models.identity import AgentIdentity
from src.routers import config as config_router
from src.services import embedding_service
from src.services.dispatchers.route_family import ModelRoute, resolve_model_route
from src.services.dispatchers.utils import get_provider_info
from src.services.identity_router import get_verified_identity
from src.services.model_manager import model_manager
from src.utils import env_line
from src.utils.secrets import MASK

from tests.helpers.stream_transport import FakeUpstream, json_reply
from tests.unit.test_env_restart_security import PAIRS, _forget

if TYPE_CHECKING:
    from pathlib import Path

    from httpx import Response

ADMIN = AgentIdentity.for_role(agent_id="AdminUser", role="admin", is_human=True)
K, U = PAIRS[0]
OLD, NEW = "synthetic-old-key", "synthetic-new-key"
OFFICIAL = "https://api.openai.com/v1"
RELAY, OTHER = "https://relay.example/v1", "https://other.example/v1"
E5 = "intfloat/multilingual-e5-base"

# 刻意獨立列在測試裡、不讀產品的名單：設定頁與首次設定的畫面存得到的，加上三家的網址
PROVIDER_KEYS = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROK_API_KEY", "XAI_API_KEY",
    "DEEPSEEK_API_KEY", "LITELLM_API_KEY",
)
WRITABLE = {
    **dict.fromkeys(PROVIDER_KEYS, NEW),
    **{url: RELAY for _, url in PAIRS},
    "TAVILY_API_KEY": NEW,
    "EMBEDDING_MODEL": E5,
}
# 改得到這些，就能換掉下一次啟動的程式、代理伺服器或登入
NOT_WRITABLE = (
    "TOUKA_IMAGE_OWNER", "TOUKA_VERSION", "HTTP_PROXY", "TOUKA_AUTH_SECRET", "WORKSPACE_ROOT",
    "LOG_LEVEL", "openai_api_key", "Openai_Base_Url", "GW",
)

pair = pytest.mark.parametrize(("key", "url"), PAIRS, ids=[key for key, _ in PAIRS])


def _use(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    """執行中的值有三處（環境變數、settings、模組常數）；都登記，結束時才會還原."""
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(config.settings, name, value)
    monkeypatch.setattr(config, name, value)


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """有設 ``TOUKA_ENV_FILE``（Docker 的樣子）；沒有金鑰，網址都是預設值."""
    env = tmp_path / ".env"
    monkeypatch.setenv("TOUKA_ENV_FILE", str(env))
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset())
    monkeypatch.setattr(config_router, "notify_config_change", lambda *_a: None)
    monkeypatch.setattr(model_manager, "_discovery_errors", {})
    for name in PROVIDER_KEYS:
        _use(monkeypatch, name, "")
    for _, url in PAIRS:
        _use(monkeypatch, url, str(config.Settings.model_fields[url].default))
    return env


@pytest.fixture
def native(path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """沒設 ``TOUKA_ENV_FILE``：系統環境變數贏過 ``.env``."""
    monkeypatch.delenv("TOUKA_ENV_FILE")
    monkeypatch.setattr(config, "resolve_env_file_path", lambda: path)
    monkeypatch.setattr(
        config_router, "_env_file_paths", lambda: (path, tmp_path / ".env.example")
    )
    return path


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> FakeUpstream:
    replies = [json_reply({"data": [], "models": []}) for _ in range(4)]
    return FakeUpstream(replies).install(monkeypatch)


@pytest.fixture
def save(upstream: FakeUpstream) -> Any:
    del upstream  # 一定裝上替身：沒想到的請求也送不出去
    app = FastAPI()
    app.include_router(config_router.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    client = TestClient(app, raise_server_exceptions=False)
    return lambda settings: client.post("/config/env", json={"settings": settings})


def _write(path: Path, text: str) -> bytes:
    path.write_bytes(text.encode("utf-8"))
    return path.read_bytes()


def _assert_refused(reply: Response, path: Path, before: bytes, names: str) -> None:
    assert reply.status_code == 409, reply.text
    detail = reply.json()["detail"]
    assert (detail["code"], detail["names"]) == ("SECRET_REENTRY_REQUIRED", names)
    assert path.read_bytes() == before
    assert not [text for text in (OLD, NEW, RELAY, OTHER) if text in reply.text]


# ── 換網址要一起給新金鑰 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "given", [None, MASK, f"{MASK} ", ""], ids=["url-only", "mask", "mask-and-space", "empty-key"]
)
@pair
def test_a_new_address_without_a_new_key_is_refused(path, save, upstream, key, url, given):
    before = _write(path, f"KEPT=1\n{key}={OLD}\n")

    reply = save({url: RELAY} if given is None else {url: RELAY, key: given})

    _assert_refused(reply, path, before, key)
    assert upstream.requests == []


@pair
def test_a_key_that_is_only_in_the_running_process_counts(path, save, monkeypatch, key, url):
    """容器建立時給的、``.env`` 裡沒有：重開後一樣會用."""
    before = _write(path, "KEPT=1\n")
    _use(monkeypatch, key, OLD)

    _assert_refused(save({url: RELAY}), path, before, key)


def test_going_back_to_the_default_address_is_a_change_too(path, save):
    """清空網址＝用官方的：中轉站的金鑰不能送去官方."""
    before = _write(path, f"{K}={OLD}\n{U}={RELAY}\n")

    _assert_refused(save({U: ""}), path, before, K)


def test_every_key_that_would_move_is_named_at_once(path, save):
    before = _write(path, "".join(f"{key}={OLD}\n" for key, _ in PAIRS))

    reply = save({url: RELAY for _, url in PAIRS})

    _assert_refused(reply, path, before, ", ".join(key for key, _ in PAIRS))


def test_the_key_of_another_provider_does_not_count_as_a_new_key(path, save):
    before = _write(path, f"{K}={OLD}\n")

    _assert_refused(save({U: RELAY, "LITELLM_API_KEY": NEW}), path, before, K)


@pytest.mark.parametrize(
    "same", [f"{RELAY}/", "https://RELAY.example/v1", "https://relay.example:443/v1", RELAY]
)
def test_the_same_place_written_differently_keeps_the_key(path, save, same):
    _write(path, f"{K}={OLD}\n{U}={RELAY}\n")

    assert save({U: same, K: MASK}).status_code == 200
    assert dotenv_values(path) == {K: OLD, U: same}


@pytest.mark.parametrize("mask", [MASK, f"{MASK} "], ids=["mask", "mask-and-space"])
def test_a_masked_address_means_no_change(path, save, monkeypatch, mask):
    _write(path, f"{K}={OLD}\n{U}={RELAY}\n")
    _use(monkeypatch, U, RELAY)

    assert save({U: mask, K: NEW}).status_code == 200
    assert dotenv_values(path) == {K: NEW, U: RELAY}


def test_an_address_can_change_when_no_key_is_stored(path, save):
    _write(path, f"{K}=\n")

    assert save({U: RELAY}).status_code == 200
    assert dotenv_values(path)[U] == RELAY


def test_a_key_that_appears_while_waiting_is_refused_too(path, save, monkeypatch):
    """第一次看的時候沒有金鑰，拿到鎖要寫的時候有了：不寫，而且說得出原因（不是系統錯誤）."""
    before = _write(path, "KEPT=1\n")
    texts = iter(["", f"{K}={OLD}\n"])
    monkeypatch.setattr(config_router, "read_env_text", lambda _path: next(texts))

    _assert_refused(save({U: RELAY}), path, before, K)


def test_the_key_is_asked_for_before_the_memories_are_checked(path, save, monkeypatch):
    """同一次又換嵌入模型：反正不會寫，不先花時間看記憶."""
    before = _write(path, f"{K}={OLD}\nEMBEDDING_MODEL=all-MiniLM-L6-v2\n")
    asked: list[object] = []
    monkeypatch.setattr(
        embedding_service, "model_change_requires_confirmation", lambda change: asked.append(change)
    )

    _assert_refused(save({U: RELAY, "EMBEDDING_MODEL": E5}), path, before, K)
    assert asked == []


# ── 只收名單上的鍵（S1）─────────────────────────────────────────────────


@pytest.mark.parametrize("name", NOT_WRITABLE)
def test_other_settings_cannot_be_saved_from_the_page(path, save, name):
    before = _write(path, f"{K}={OLD}\n")

    reply = save({name: "synthetic-other-value"})

    assert reply.status_code == 422
    assert path.read_bytes() == before


@pytest.mark.parametrize("name", WRITABLE)
def test_everything_the_pages_save_can_still_be_saved(path, save, monkeypatch, name):
    monkeypatch.setattr(
        embedding_service, "model_change_requires_confirmation", lambda _change: False
    )
    _write(path, "KEPT=1\n")

    assert save({name: WRITABLE[name]}).status_code == 200
    assert dotenv_values(path) == {"KEPT": "1", name: WRITABLE[name]}


def test_the_list_is_exactly_what_the_pages_save():
    """多一個名字之前要先想：從網頁改得到它，會不會換掉下一次啟動的程式或把金鑰送出去."""
    assert set(WRITABLE) == config_router._WRITABLE_NAMES


# ── 網址寫成變數（S2）───────────────────────────────────────────────────


@pytest.fixture
def referring(path: Path) -> bytes:
    """OpenAI 的網址指到 LiteLLM 的那一行."""
    return _write(path, f"LITELLM_BASE_URL={OTHER}\n{U}=${{LITELLM_BASE_URL}}\n{K}={OLD}\n")


def test_an_address_that_follows_another_line_moves_with_it(path, save, referring):
    _assert_refused(save({"LITELLM_BASE_URL": RELAY}), path, referring, K)


@pytest.mark.usefixtures("referring")
def test_the_new_key_can_be_given_with_the_line_it_follows(path, save):
    assert save({"LITELLM_BASE_URL": RELAY, K: NEW}).status_code == 200
    assert dotenv_values(path) == {"LITELLM_BASE_URL": RELAY, U: RELAY, K: NEW}


@pytest.mark.usefixtures("referring")
@pytest.mark.parametrize("given", [{K: NEW}, {"TAVILY_API_KEY": NEW}], ids=["key", "other"])
def test_saving_only_a_key_is_not_held_up_by_a_variable(save, given):
    assert save(given).status_code == 200


# ── 舊的那行還在後面（S3）───────────────────────────────────────────────


@pytest.mark.parametrize(
    "leftover",
    [
        "{key}={old}\n{lower}={old}\n",
        "{lower}={old}\n{key}={old}\n",
        "{lower}={old}\n",
        "{key}={old}\n\texport\t{key}={old}\n",
        "{key}={old}\n'{key}'={old}\n",
        "{key}={old}\n{key}: {old}\n",
        "{key}={old}\n{key}:{old}=\n",
        "{key}={old}\n{key}\n",
    ],
    ids=[
        "lower-after", "lower-before", "lower-only", "tabs", "quoted-key", "colon",
        "colon-and-equals", "bare",
    ],
)
@pair
def test_a_new_key_that_would_not_be_the_one_in_use_is_refused(path, save, key, url, leftover):
    """寫進去的新金鑰不是重開後生效的那一把（或看不出來）：舊的會被送到新網址."""
    before = _write(path, leftover.format(key=key, lower=key.lower(), old=OLD))

    _assert_refused(save({url: RELAY, key: NEW}), path, before, key)


@pytest.mark.parametrize("typed", [RELAY, ""], ids=["relay", "back-to-default"])
@pytest.mark.parametrize(
    "leftover",
    [
        "{lower}={other}\n", "'{url}'={other}\n", "\texport\t{url}={other}\n", "{url}: {other}\n",
        "{url}\n",
    ],
    ids=["lower", "quoted-name", "tabs", "colon", "bare"],
)
@pair
def test_a_new_address_that_would_not_be_the_one_in_use_is_refused(
    path, save, monkeypatch, upstream, key, url, leftover, typed
):
    """檔案後面還有同一個網址的舊行：重開後仍是舊網址，新金鑰會送到舊的地方."""
    text = "{key}={old}\n{url}={other}\n" + leftover
    before = _write(
        path, text.format(key=key, url=url, lower=url.lower(), old=OLD, other=OTHER)
    )
    _use(monkeypatch, key, OLD)
    _use(monkeypatch, url, OTHER)

    _assert_refused(save({url: typed, key: NEW}), path, before, key)
    assert getattr(config, key) == OLD
    assert upstream.requests == []


@pytest.mark.parametrize(
    "stored",
    [
        "", "{key}={old}\n", "{key}={old}\n{key}={old}\n", "export {key}={old}\n",
        "  {key} = {old}\n", "\texport\t{key}={old}\n", "'{key}'={old}\n", "# {key}={old}\n",
        "{key}={old}\n{url}={other}\n", "{key}={old}\n{url}={other}\n{url}={other}\n",
    ],
)
@pair
def test_what_is_saved_is_what_a_restart_uses(path, save, monkeypatch, key, url, stored):
    """收下的，重開後一定是新金鑰配新網址."""
    _write(path, stored.format(key=key, url=url, old=OLD, other=OTHER))

    assert save({url: RELAY, key: NEW}).status_code == 200

    settings = _restart(monkeypatch)
    assert (getattr(settings, key), getattr(settings, url)) == (NEW, RELAY)


def _record_startup_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """同 ``core/bootstrap.py``：空的不算；真的那一行由 ``test_env_restart_security`` 的子程序測."""
    given = frozenset(k for k, v in config.get_full_env().items() if v.strip())
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", given)


def _restart(monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    """重建容器：環境裡沒有這些鍵，全部從 ``.env`` 來."""
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "")
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED")
    names = sum(PAIRS, ())
    _forget(monkeypatch, [*names, *(name.lower() for name in names), "KEPT"])
    _record_startup_keys(monkeypatch)
    config_utils.bootstrap_env()
    config._use_env_file()
    return config.Settings()


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("", ("", OFFICIAL)),
        ("{key}={old}\n{url}=\n", (OLD, OFFICIAL)),
        ("{key}={old}\n{url}=# note\n", (OLD, OFFICIAL)),
        ("{key}={old}\n{key}={new}\n{url}={relay}\n{url}={other}\n", (NEW, OTHER)),
        ("{key}={old}\nexport {url} = '{relay}'\n", (OLD, RELAY)),
        ("{key}={old} # note\n{url}=\"{relay}\"\n", (OLD, RELAY)),
        ("\ufeff{key}={old}\n{url}={relay}\n", (OLD, RELAY)),
        ("{lower}={old}\n{url}={relay}\n", (OLD, RELAY)),
        ("{lower}={old}\n{key}={old}\n{url}={relay}\n", (OLD, RELAY)),
        ("'{key}'={old}\n{url}={relay}\n", (OLD, RELAY)),
    ],
)
def test_the_check_reads_the_file_like_a_restart_does(path, monkeypatch, text, want):
    given = {"key": K, "lower": K.lower(), "url": U, "old": OLD, "new": NEW}
    _write(path, text.format(**given, relay=RELAY, other=OTHER))

    values = env_line.effective_values(config_router.read_env_text(path))
    assert (values.get(K, ""), env_line.provider_urls(values)[U]) == want

    settings = _restart(monkeypatch)
    assert (settings.OPENAI_API_KEY or "", settings.OPENAI_BASE_URL) == want


@pytest.mark.parametrize(
    "text",
    [
        f"{K}: {OLD}\n", f"{K}:{OLD}=\n", f"{K}\n", f"{K}={OLD}\0\0\n",
        f"{K}={OLD}\n{K.lower()}={NEW}\n",
    ],
    ids=["colon", "colon-and-equals", "bare", "torn", "two-spellings"],
)
def test_a_line_it_cannot_be_sure_about_is_not_guessed(text):
    assert env_line.effective_values(text)[K] == "$"


# ── 系統環境變數那一把換不掉（S4）───────────────────────────────────────


@pytest.fixture
def key_outside(native: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """金鑰是系統環境變數給的：重開後還是它，``.env`` 寫什麼都一樣."""
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({K}))
    _use(monkeypatch, K, OLD)
    return native


def test_clearing_the_key_first_does_not_open_the_way(key_outside, save):
    """在畫面清掉、執行中也沒有了，再換網址：重開後舊金鑰又回來，會送到新網址."""
    _write(key_outside, "KEPT=1\n")

    assert save({K: ""}).status_code == 200
    assert config.OPENAI_API_KEY == ""
    before = key_outside.read_bytes()

    _assert_refused(save({U: RELAY}), key_outside, before, K)


def test_a_new_key_in_the_file_does_not_replace_the_one_outside(key_outside, save):
    before = _write(key_outside, "KEPT=1\n")

    _assert_refused(save({U: RELAY, K: NEW}), key_outside, before, K)


def test_a_lower_case_name_outside_counts_too(key_outside, save, monkeypatch):
    before = _write(key_outside, "KEPT=1\n")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({K.lower()}))

    _assert_refused(save({U: RELAY, K: NEW}), key_outside, before, K)


def test_an_address_outside_cannot_be_changed_here(native, save, monkeypatch, upstream):
    """網址是系統環境變數給的：寫進 ``.env`` 也不生效，給新網址的新金鑰會送到原來那個."""
    before = _write(native, "KEPT=1\n")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({U}))

    _assert_refused(save({U: RELAY, K: NEW}), native, before, K)
    assert upstream.requests == []


@pytest.fixture
def first_file(native: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """直接在電腦上跑時，記憶套件先往上找到根目錄那個 ``.env``：它給的值贏過設定頁寫的那個檔."""
    del native
    assert config.get_full_env()["MEMORY_APP_DATA_DIR"]  # 沒有的話會再往上層找，找到真的
    first = tmp_path / "root" / ".env"
    first.parent.mkdir()
    for module in (dotenv_main, config_utils):  # 一定要換掉，不然會找到真的
        monkeypatch.setattr(module, "find_dotenv", lambda *_a, **_k: str(first))
    monkeypatch.setattr(config_utils, "FIRST_ENV_FILES", set())
    return first


@pytest.mark.parametrize("own", ["KEPT=1\n", f"{K}={OLD}\n"], ids=["only-there", "in-both"])
@pytest.mark.parametrize(
    "steps", [[{U: RELAY, K: NEW}], [{K: ""}, {U: RELAY}]], ids=["with-new-key", "clear-first"]
)
def test_a_key_from_another_settings_file_counts_as_outside(
    native, first_file, save, monkeypatch, steps, own
):
    """設定頁換不掉那個檔裡的金鑰：重開後它又回來，會送到新網址."""
    first_file.write_text(f"{K}={OLD}\n", encoding="utf-8")
    _write(native, own)
    _use(monkeypatch, K, _restart(monkeypatch).OPENAI_API_KEY)
    assert config.OPENAI_API_KEY == OLD

    for step in steps[:-1]:
        assert save(step).status_code == 200
    before = native.read_bytes()

    _assert_refused(save(steps[-1]), native, before, K)


def test_an_address_from_another_settings_file_counts_too(native, first_file, save, monkeypatch):
    first_file.write_text(f"{U}={OTHER}\n", encoding="utf-8")
    before = _write(native, f"{K}={OLD}\n")
    _restart(monkeypatch)

    _assert_refused(save({U: RELAY, K: NEW}), native, before, K)


@pytest.mark.parametrize("text", [f"{K}=\n{U}=\n", f"{K}=   # note\n", "KEPT=1\n"])
def test_a_blank_line_in_another_settings_file_is_not_in_the_way(
    native, first_file, save, monkeypatch, text
):
    first_file.write_text(text, encoding="utf-8")
    _write(native, f"{K}={OLD}\n")
    _use(monkeypatch, K, _restart(monkeypatch).OPENAI_API_KEY)

    assert save({U: RELAY, K: NEW}).status_code == 200

    settings = _restart(monkeypatch)
    assert (settings.OPENAI_API_KEY, settings.OPENAI_BASE_URL) == (NEW, RELAY)


def test_the_page_can_change_its_own_file_when_it_is_the_first_one(
    native, first_file, save, monkeypatch
):
    """只有一個 ``.env`` 時，記憶套件先讀到的就是設定頁寫的那個."""
    del first_file
    for module in (dotenv_main, config_utils):
        monkeypatch.setattr(module, "find_dotenv", lambda *_a, **_k: str(native))
    _write(native, f"{K}={OLD}\n")
    _use(monkeypatch, K, _restart(monkeypatch).OPENAI_API_KEY)

    assert save({U: RELAY, K: NEW}).status_code == 200

    settings = _restart(monkeypatch)
    assert (settings.OPENAI_API_KEY, settings.OPENAI_BASE_URL) == (NEW, RELAY)


def test_with_a_settings_file_the_new_key_replaces_the_one_outside(path, save, monkeypatch):
    """有設 ``TOUKA_ENV_FILE`` 時以 ``.env`` 為準：容器裡那一把換得掉."""
    _write(path, "KEPT=1\n")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({K}))
    _use(monkeypatch, K, OLD)

    assert save({U: RELAY, K: NEW}).status_code == 200


# ── 新金鑰等新網址生效（重開）────────────────────────────────────────────


@pair
def test_a_key_saved_with_its_new_address_waits_for_the_restart(path, save, upstream, key, url):
    """現在還在用舊網址：馬上套用會把新金鑰送去舊的地方."""
    _write(path, f"{key}={OLD}\n")

    reply = save({url: RELAY, key: NEW})

    assert (reply.status_code, reply.json()["key_probe"]) == (200, {key: "pending_restart"})
    assert dotenv_values(path) == {key: NEW, url: RELAY}
    assert (getattr(config, key), config.get_full_env()[key]) == ("", "")
    assert upstream.requests == []


def test_a_key_saved_after_the_address_waits_too(path, save, upstream):
    """上次換了網址還沒重開，這次只存金鑰."""
    _write(path, f"{U}={RELAY}\n")

    assert save({K: NEW}).json()["key_probe"] == {K: "pending_restart"}
    assert config.OPENAI_API_KEY == ""
    assert upstream.requests == []


def test_only_the_key_that_has_to_wait_waits(path, save, upstream):
    _write(path, "")

    reply = save({U: RELAY, K: NEW, "GEMINI_API_KEY": NEW})

    assert reply.json()["key_probe"] == {K: "pending_restart", "GEMINI_API_KEY": "valid"}
    assert (config.OPENAI_API_KEY, config.GEMINI_API_KEY) == ("", NEW)
    assert [request.url.host for request in upstream.requests] == [
        "generativelanguage.googleapis.com"
    ]


def test_clearing_a_key_never_waits(path, save, monkeypatch, upstream):
    _write(path, f"{K}={OLD}\n{U}={RELAY}\n")
    _use(monkeypatch, K, OLD)

    assert save({K: ""}).json()["key_probe"] == {K: "cleared"}
    assert config.OPENAI_API_KEY == ""
    assert upstream.requests == []


def test_a_key_for_the_address_in_use_works_at_once(path, save, upstream):
    _write(path, f"{K}={OLD}\n{U}={OFFICIAL}/\n")

    assert save({K: NEW}).json()["key_probe"] == {K: "valid"}
    assert config.OPENAI_API_KEY == NEW
    assert [request.headers["authorization"] for request in upstream.requests] == [f"Bearer {NEW}"]


def test_an_address_from_outside_does_not_change_on_restart(native, save, monkeypatch, upstream):
    """網址是系統環境變數給的：``.env`` 那一行重開後也不生效，金鑰不用等."""
    _write(native, f"{U}={RELAY}\n")
    monkeypatch.setattr(config, "STARTUP_ENV_KEYS", frozenset({U}))

    assert save({K: NEW}).json()["key_probe"] == {K: "valid"}
    assert config.OPENAI_API_KEY == NEW
    assert [request.url.host for request in upstream.requests] == ["api.openai.com"]


@pytest.mark.parametrize("before", ["KEPT=1\n", "", "# note\n"], ids=["used", "empty", "note"])
@pytest.mark.parametrize(("added", "probe"), [(RELAY, "pending_restart"), (OFFICIAL, "valid")])
def test_an_address_added_to_another_settings_file_waits_as_well(
    native, first_file, save, monkeypatch, upstream, added, probe, before
):
    """Touka 開著時才把網址寫進根目錄那個 ``.env``：重開後才用它，新金鑰不能先送去現在的網址."""
    first_file.write_text(before, encoding="utf-8")
    _write(native, f"{K}={OLD}\n")
    _restart(monkeypatch)
    first_file.write_text(f"{U}={added}\n", encoding="utf-8")

    assert save({K: NEW}).json()["key_probe"] == {K: probe}
    assert len(upstream.requests) == (probe == "valid")


@pytest.mark.parametrize("own", ["", f"{U}={OTHER}\n"], ids=["only-there", "another-here"])
def test_a_key_for_the_address_in_use_from_another_settings_file_does_not_wait(
    native, first_file, save, monkeypatch, upstream, own
):
    """正在用的就是根目錄那個 ``.env`` 的網址，重開後也是它：新金鑰馬上用、只送那裡."""
    first_file.write_text(f"{U}={RELAY}\n", encoding="utf-8")
    _write(native, f"{K}={OLD}\n{own}")
    _use(monkeypatch, U, _restart(monkeypatch).OPENAI_BASE_URL)

    assert save({K: NEW}).json()["key_probe"] == {K: "valid"}
    assert [str(sent.url) for sent in upstream.requests] == [f"{RELAY}/models"]


def test_a_blank_address_given_at_start_is_decided_by_the_settings_file(
    native, save, monkeypatch, upstream
):
    """系統給的是空的：用的是 ``.env`` 的網址，改了就要等重開，從這裡也換得掉."""
    _write(native, f"{K}={OLD}\n{U}={OTHER}\n")
    _use(monkeypatch, U, _start_without_the_memory_package(monkeypatch, U, ""))
    assert config.OPENAI_BASE_URL == OTHER

    _write(native, f"{K}={OLD}\n{U}={RELAY}\n")
    assert save({K: NEW}).json()["key_probe"] == {K: "pending_restart"}
    assert save({U: OFFICIAL, K: NEW}).json()["key_probe"] == {K: "pending_restart"}
    assert upstream.requests == []


@pytest.mark.parametrize("broken", ["big5", "folder", "gone"])
def test_another_settings_file_that_cannot_be_read_does_not_break_saving(
    native, first_file, save, monkeypatch, broken
):
    """Touka 開著時根目錄那個 ``.env`` 被換成別的編碼、變成資料夾或刪掉：存檔照樣有正常的回應."""
    first_file.write_text("KEPT=1\n", encoding="utf-8")
    _write(native, f"{K}={OLD}\n")
    _restart(monkeypatch)
    first_file.unlink()
    if broken == "big5":
        first_file.write_bytes(f"# 中轉站\n{U}={RELAY}\n".encode("big5"))
    elif broken == "folder":
        first_file.mkdir()

    probe = "pending_restart" if broken == "big5" else "valid"
    assert save({K: NEW}).json()["key_probe"] == {K: probe}
    assert save({"GEMINI_API_KEY": NEW}).status_code == 200


def _start_without_the_memory_package(
    monkeypatch: pytest.MonkeyPatch, url: str, given: str | None
) -> str:
    """執行中的網址；記憶套件沒讀設定頁那個檔（它先找到別的，或找不到）."""
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    _forget(monkeypatch, [url])
    if given is not None:
        monkeypatch.setenv(url, given)
    _record_startup_keys(monkeypatch)
    config._use_env_file()
    return str(getattr(config.Settings(), url))


@pair
def test_an_address_that_cannot_be_filled_in_is_not_the_default_one(native, monkeypatch, url, key):
    """變數沒有值不等於沒寫：補成官方網址，中轉站的金鑰就送去官方了."""
    _write(native, f"{key}={OLD}\n{url}=${{TOUKA_TEST_HOST}}\n")
    monkeypatch.delenv("TOUKA_TEST_HOST", raising=False)

    in_use = _start_without_the_memory_package(monkeypatch, url, None)

    assert in_use != str(config.Settings.model_fields[url].default)


@pytest.mark.parametrize(
    ("first", "written"),
    [
        ("KEPT=1\n", "${TOUKA_TEST_HOST:-https://relay.example/v1}"),
        ("KEPT=1\n", "https://${TOUKA_TEST_HOST:-relay.example}/v1"),
        ("TOUKA_TEST_HOST=https://relay.example/v1\n", "${TOUKA_TEST_HOST}"),
    ],
    ids=["fallback", "part-fallback", "in-another-file"],
)
@pair
def test_an_address_that_can_be_filled_in_still_works_after_a_restart(
    native, first_file, monkeypatch, url, key, first, written
):
    """啟動時補空白網址的那一步，不能把還沒展開的原文寫進環境，蓋掉讀得到的值."""
    first_file.write_text(first, encoding="utf-8")
    _write(native, f"{key}={OLD}\n{url}={written}\n")
    _forget(monkeypatch, ["TOUKA_TEST_HOST"])

    assert str(getattr(_restart(monkeypatch), url)) == RELAY


@pytest.mark.parametrize("own", ["{key}={old}\n", "{url}=\n"], ids=["not-written", "blank-here"])
@pytest.mark.parametrize("first", ["${TOUKA_TEST_HOST}", "${TOUKA_TEST_HOST:-}"])
@pair
def test_an_unfilled_address_in_another_settings_file_is_not_the_default_one(
    native, first_file, monkeypatch, url, key, first, own
):
    """根目錄那個 ``.env`` 的變數沒有值：環境裡是空的，但不是沒寫，不能補成官方網址."""
    first_file.write_text(f"{key}={OLD}\n{url}={first}\n", encoding="utf-8")
    _write(native, own.format(key="KEPT", old=OLD, url=url))
    _forget(monkeypatch, ["TOUKA_TEST_HOST"])

    settings = _restart(monkeypatch)

    assert getattr(settings, key) == OLD
    assert getattr(settings, url) != config.Settings.model_fields[url].default


@pair
def test_the_address_written_here_fills_in_for_an_unfilled_one_elsewhere(
    native, first_file, monkeypatch, url, key
):
    """根目錄那個 ``.env`` 的變數沒有值，設定頁這個檔寫了網址：用這裡寫的."""
    first_file.write_text(f"{url}=${{TOUKA_TEST_HOST}}\n", encoding="utf-8")
    _write(native, f"{key}={OLD}\n{url}={RELAY}\n")
    _forget(monkeypatch, ["TOUKA_TEST_HOST"])

    assert getattr(_restart(monkeypatch), url) == RELAY


@pair
def test_a_fallback_is_not_used_when_the_environment_has_a_blank_address(
    native, first_file, monkeypatch, url, key
):
    """環境裡有這個名稱但是空的：變數沒有值就不猜，不用備用值（ADR-0151，12-24 修訂第 5 點）."""
    first_file.write_text(f"{url}=\n", encoding="utf-8")
    _write(native, f"{key}={OLD}\n{url}=${{TOUKA_TEST_HOST:-{RELAY}}}\n")
    _forget(monkeypatch, ["TOUKA_TEST_HOST"])

    in_use = getattr(_restart(monkeypatch), url)

    assert in_use not in (RELAY, config.Settings.model_fields[url].default)


@pair
def test_a_value_written_below_the_address_still_counts(native, first_file, monkeypatch, url, key):
    """變數寫在網址下面、根目錄那個 ``.env`` 又有它的空白行：照樣連得上."""
    first_file.write_text("TOUKA_TEST_HOST=\n", encoding="utf-8")
    text = f"{key}={OLD}\n{url}=${{TOUKA_TEST_HOST}}\nTOUKA_TEST_HOST={RELAY}\n"
    _write(native, text)
    _forget(monkeypatch, ["TOUKA_TEST_HOST"])

    assert getattr(_restart(monkeypatch), url) == RELAY


@pytest.mark.parametrize("line", ["", "{url}=\n"], ids=["not-written", "blank"])
@pytest.mark.parametrize("fixture", ["path", "native"])
def test_an_address_that_follows_another_one_does_not_go_to_its_default(
    request, monkeypatch, fixture, line
):
    """DeepSeek 的網址寫成跟著 OpenAI 的，OpenAI 的又沒寫：補了官方網址，金鑰就送去別家."""
    deepseek, follows = "DEEPSEEK_BASE_URL", f"${{{U}}}"
    text = f"DEEPSEEK_API_KEY={OLD}\n{deepseek}={follows}\n" + line.format(url=U)
    _write(request.getfixturevalue(fixture), text)
    _forget(monkeypatch, [U])

    in_use = _start_without_the_memory_package(monkeypatch, deepseek, None)

    assert in_use != OFFICIAL


@pytest.mark.parametrize("blank", ["", "# note"])
@pair
def test_a_blank_address_is_the_default_one_without_a_settings_file(
    native, first_file, monkeypatch, url, key, blank
):
    """設定頁那個 ``.env`` 還沒建立：空白照樣等於沒寫，不管是根目錄的檔還是系統給的."""
    first_file.write_text(f"{key}={OLD}\n{url}={blank}\n", encoding="utf-8")
    default = config.Settings.model_fields[url].default

    settings = _restart(monkeypatch)
    assert (getattr(settings, key), getattr(settings, url)) == (OLD, default)

    assert _start_without_the_memory_package(monkeypatch, url, blank) == default
    assert not native.exists()


def test_a_lower_case_address_given_at_start_is_kept(native, monkeypatch):
    """Linux 的環境變數分大小寫：系統給的是小寫的名稱，不能再用大寫的蓋掉它."""
    _write(native, f"{K}={OLD}\n{U}=${{TOUKA_TEST_HOST:-{OTHER}}}\n")
    _forget(monkeypatch, [U, U.lower(), "TOUKA_TEST_HOST"])
    monkeypatch.setattr(config, "is_bootstrap_enabled", lambda: True)
    monkeypatch.setenv(U.lower(), RELAY)
    _record_startup_keys(monkeypatch)

    config._use_env_file()

    assert config.Settings().OPENAI_BASE_URL == RELAY


@pair
def test_a_blank_address_line_in_another_settings_file_is_the_default_address(
    native, first_file, monkeypatch, url, key
):
    first_file.write_text(f"{url}=\n", encoding="utf-8")
    _write(native, f"{key}={OLD}\n")

    assert getattr(_restart(monkeypatch), url) == config.Settings.model_fields[url].default


@pytest.mark.parametrize("fixture", ["path", "native"])
@pair
def test_an_address_given_at_start_is_not_replaced_by_the_default_one(
    request, monkeypatch, key, url, fixture
):
    """``.env`` 沒寫網址、啟動時的環境有給：補成官方網址，中轉站的金鑰就送去官方了."""
    _write(request.getfixturevalue(fixture), "KEPT=1\n")

    assert _start_without_the_memory_package(monkeypatch, url, RELAY) == RELAY


@pytest.mark.parametrize("blank", ["{url}=", '{url}=""', "{url}=   # note"])
@pytest.mark.parametrize("given", [None, "", "# note"], ids=["absent", "empty", "note"])
@pytest.mark.parametrize("fixture", ["path", "native"])
@pair
def test_a_blank_address_line_is_the_default_address(
    request, monkeypatch, save, key, url, blank, fixture, given
):
    """``.env.example`` 那一行只拿掉井號：等於沒寫，新金鑰馬上能用，官方型號照舊走 Responses.

    ``given``：啟動時環境裡的樣子（compose 會把空的那一行帶進容器）。
    """
    path = request.getfixturevalue(fixture)
    _write(path, blank.format(url=url) + "\n")
    in_use = _start_without_the_memory_package(monkeypatch, url, given)
    assert in_use == str(config.Settings.model_fields[url].default)
    _use(monkeypatch, url, in_use)

    reply = save({key: NEW})

    assert (reply.status_code, getattr(config, key)) == (200, NEW)
    assert "pending_restart" not in reply.json()["key_probe"].values()
    if key == K:
        assert resolve_model_route(
            "gpt-6-astra", manager=model_manager, provider_info=get_provider_info
        ) == ModelRoute("responses", api_key=NEW, url=OFFICIAL, provider="OpenAI")


@pytest.mark.parametrize("mask", [MASK, f"{MASK} "], ids=["mask", "mask-and-space"])
def test_a_mask_is_never_saved_or_used(path, save, monkeypatch, upstream, mask):
    _write(path, f"{K}={OLD}\n")
    _use(monkeypatch, K, OLD)

    reply = save({K: mask, "GROK_API_KEY": mask})

    assert reply.status_code == 200 and "key_probe" not in reply.json()
    assert dotenv_values(path) == {K: OLD}
    assert config.OPENAI_API_KEY == OLD
    assert upstream.requests == []
