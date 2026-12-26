"""沒登入的人看不到靈魂、群聊與自訂模型的名字（ADR-0034 修訂）.

模型清單要給 OpenAI 相容的外部工具讀，所以留在公開清單裡，但內容照登入卡決定：

- 沒帶卡：200，只有認得是官方供應商的一般模型；問名字時，存在和不存在的回應一模一樣；
  不發首裝卡、不寫 log。
- 帶了卡但無效：401，和其他入口同一個錯誤碼。少回一點會讓登入過期的畫面無聲少掉靈魂。
- 有效的卡：和以前逐欄相同（``_AS_BEFORE`` 是修改前錄下來的）。

用真的 app 與真的驗卡；靈魂與自訂模型放在 ``zone_data_root``（``tmp_path``），設定檔用沙盒的。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src import config
from src.config import get_config_dir
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import models as models_router
from src.services import identity_router
from src.services.auth_service import AuthService
from src.services.identity_service import identity_service
from src.services.models import model_manager
from src.services.permission_service import permission_service
from src.utils import config_utils
from src.utils.rate_limiter import RateLimiter

from tests.helpers.stream_transport import FakeUpstream, json_reply

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

PASSWORD = "Password123!"  # noqa: S105
SOUL, GROUP, CUSTOM = "Alice", "ToukaGroup", "bob-helper"
OFFICIAL = {"claude-general", "gemini-general", "gpt-general"}
# 不是官方供應商一般模型的：靈魂、群聊、自訂模型、連線帶來的、微調過的、認不出來的
HIDDEN = {
    SOUL, GROUP, CUSTOM,
    "relay-model", "ollama/local-model", "litellm-model", "router-model",
    "ft:gpt-general:bobs-team", "unknown-owner", "no-owner",
}
# 問名字時多試的寫法：舊的靈魂前綴、大小寫、一部分、還沒載入的靈魂
ASKED = sorted(HIDDEN | {"ToukaSoulAlice", "alice", "toukasoulalice", "Ali", "bob", "Carol"})
_MODELS = [
    {"id": GROUP, "name": "Group", "owned_by": "proxy"},
    {"id": "ToukaSoulAlice", "name": "Alice the Soul", "owned_by": "touka", "enabled": True},
    {"id": "ToukaSoulCarol", "owned_by": "touka"},
    {"id": "claude-general", "owned_by": "anthropic", "enabled": True, "temperature": 0.5},
    {"id": "gemini-general", "owned_by": "google", "enabled": False, "visibility": "hidden"},
    {"id": "gpt-general", "owned_by": "openai"},
    {"id": "relay-model", "owned_by": "custom"},
    {"id": "ollama/local-model", "owned_by": "ollama"},
    {"id": "litellm-model", "owned_by": "litellm"},
    {"id": "router-model", "owned_by": "openrouter"},
    {"id": "ft:gpt-general:bobs-team", "owned_by": "openai"},
    {"id": "unknown-owner", "owned_by": "unknown"},
    {"id": "no-owner"},
]
_ROW = {
    "object": "model", "created": None, "description": None, "enabled": True,
    "visibility": "visible", "status": "online", "is_agent": False,
    "temperature": None, "top_p": None, "top_k": None,
    "params_editable": False, "supports_top_k": False, "temperature_max": 2.0,
}
_AGENT = {"is_agent": True}
# 沒有設定金鑰的官方供應商一律顯示離線（既有行為）
_OFFLINE = {"status": "offline", "params_editable": True}
_AS_BEFORE = {
    row["id"]: {**_ROW, **row}
    for row in (
        {"id": SOUL, "name": "Alice the Soul", "owned_by": "touka", **_AGENT},
        {"id": GROUP, "name": "Group", "owned_by": "proxy", **_AGENT},
        {"id": "Carol", "name": "Carol", "owned_by": "touka", **_AGENT},
        {"id": CUSTOM, "name": "Bob's helper", "owned_by": "custom", **_AGENT},
        {
            "id": "claude-general", "name": "claude-general", "owned_by": "anthropic",
            "temperature": 0.5, "supports_top_k": True, "temperature_max": 1.0, **_OFFLINE,
        },
        {
            "id": "gemini-general", "name": "gemini-general", "owned_by": "google",
            "enabled": False, "visibility": "hidden", "supports_top_k": True, **_OFFLINE,
        },
        {"id": "gpt-general", "name": "gpt-general", "owned_by": "openai", **_OFFLINE},
        {
            "id": "ft:gpt-general:bobs-team", "name": "ft:gpt-general:bobs-team",
            "owned_by": "openai", **_OFFLINE,
        },
        {"id": "relay-model", "name": "relay-model", "owned_by": "custom"},
        {
            "id": "ollama/local-model", "name": "ollama/local-model", "owned_by": "ollama",
            "params_editable": True,
        },
        {
            "id": "litellm-model", "name": "litellm-model", "owned_by": "litellm",
            "params_editable": True,
        },
        {"id": "router-model", "name": "router-model", "owned_by": "openrouter"},
        {"id": "unknown-owner", "name": "unknown-owner", "owned_by": "unknown"},
        {"id": "no-owner", "name": "no-owner", "owned_by": "unknown"},
    )
}

PREFIXES = ["", "/v1"]
# 三個入口；問的都是真的有的靈魂，帶壞卡時不能因為名字存在就有不同的回應
ENTRIES = ["/models", "/models/search?q=a", f"/models/{SOUL}", "/models/nobody-here"]
URLS = [prefix + entry for prefix in PREFIXES for entry in ENTRIES]

RELAY = "https://relay.example/v1"
CONNECTION = {"id": "c1", "url": "http://127.0.0.1:9", "provider": "openai", "enabled": True}


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """設定檔、使用者清單、官方金鑰從空的開始，測完放回去."""
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setattr(f"src.config.{name}", "")
    for provider in ("openai", "deepseek"):
        address = f"https://api.{provider}.com/v1"
        monkeypatch.setattr(config, f"{provider.upper()}_BASE_URL", address)
    files = [Path(get_config_dir()) / n for n in ("models.json", "connections.json")]
    before = {f: f.read_bytes() if f.exists() else None for f in files}
    _wipe_users()
    _load([], [])
    yield
    for file, content in before.items():
        if content is None:
            file.unlink(missing_ok=True)
        else:
            file.write_bytes(content)
    _wipe_users()


def _wipe_users() -> None:
    AuthService()._atomic_users_write(lambda users: users.clear())


def _load(models: list[dict[str, Any]], connections: list[dict[str, Any]]) -> None:
    """和重開後端一樣：清單與連線都從設定檔讀."""
    config_utils.save_config_json("models.json", {"models": models})
    config_utils.save_config_json("connections.json", {"connections": connections})
    model_manager.reset_for_test()


@pytest.fixture
def populate(zone_data_root: Path) -> Callable[[], None]:
    """放進一個靈魂、一個自訂模型與整份清單；分開呼叫才比得出「放進去之前」."""

    def _populate() -> None:
        soul = zone_data_root / "soul" / SOUL
        soul.mkdir(parents=True)
        (soul / "config.json").write_text('{"is_toukasoul": true}', encoding="utf-8")
        custom = zone_data_root / "custom" / CUSTOM
        custom.mkdir(parents=True)
        (custom / "config.json").write_text(
            '{"id": "bob-helper", "name": "Bob\'s helper"}', encoding="utf-8"
        )
        _load(_MODELS, [])

    return _populate


@pytest.fixture
def world(populate: Callable[[], None]) -> None:
    populate()


def _get(url: str, headers: dict[str, str] | None = None) -> Any:
    return TestClient(app, raise_server_exceptions=False).get(url, headers=headers or {})


def _rows(url: str, headers: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    resp = _get(url, headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    rows = body["data"] if "data" in body else body["models"]
    assert len({row["id"] for row in rows}) == len(rows)
    return {row["id"]: row for row in rows}


def _bearer(card: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {card}"}


def _user(role: str = "normal", email: str = "alice@test.io") -> AuthService:
    auth = AuthService()
    auth.create_user(email, PASSWORD, role=role)
    return auth


def _human_card(role: str = "normal") -> str:
    return _user(role).authenticate_user("alice@test.io", PASSWORD)["access_token"]


# ── 沒帶卡 ───────────────────────────────────────────────────────────────

# 沒有 Authorization 就是沒登入；這些都不能當成身分（禁令 16）。
# ``{card}``、``{refresh}`` 換成真的有效的卡：放錯地方的卡也不算
NOT_A_CARD: dict[str, tuple[dict[str, str], str]] = {
    "nothing": ({}, ""),
    "says-it-is-a-soul": ({"X-Agent-ID": SOUL}, ""),
    "says-it-is-the-debugger": ({"X-Agent-ID": "DebugAgent"}, ""),
    "card-in-a-cookie": ({"Cookie": "access_token={card}; refresh_token={refresh}"}, ""),
    "card-in-the-address": ({}, "token={card}&access_token={card}"),
}


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("case", NOT_A_CARD)
def test_without_a_card_only_the_provider_models_are_listed(prefix: str, case: str) -> None:
    cards = _user().authenticate_user("alice@test.io", PASSWORD)
    real = {"card": cards["access_token"], "refresh": cards["refresh_token"]}
    template, address = NOT_A_CARD[case]
    headers = {name: value.format(**real) for name, value in template.items()}
    extra = address.format(**real)

    listed = _rows(f"{prefix}/models?{extra}", headers)
    assert listed == {name: _AS_BEFORE[name] for name in OFFICIAL}
    # 每一筆都有字母 e 或 o；搜尋看到的不能比清單多
    for query in ("e", "o", "general", "a"):
        found = _rows(f"{prefix}/models/search?q={query}&{extra}", headers)
        assert set(found) == {name for name in OFFICIAL if query in name}
    single = _get(f"{prefix}/models/ToukaSoulAlice?{extra}", headers).json()
    assert single["id"] == "ToukaSoulAlice"


@pytest.mark.usefixtures("world")
def test_the_shadowed_list_route_hides_them_too() -> None:
    """``models.py`` 自己的清單端點在正式 app 被前面的同名入口蓋住；換了順序也不能漏."""
    alone = FastAPI()
    alone.include_router(models_router.router)
    rows = TestClient(alone).get("/models").json()["data"]
    assert {row["id"] for row in rows} == OFFICIAL


@pytest.mark.parametrize("prefix", PREFIXES)
def test_asking_for_a_hidden_name_answers_like_a_missing_one(
    prefix: str, populate: Callable[[], None]
) -> None:
    """同一個名字，放進去之前（不存在）和之後的回應要一模一樣，連標頭都是."""

    def _answers() -> dict[str, tuple[Any, ...]]:
        found = {}
        for name in ASKED:
            for url in (f"{prefix}/models/{name}", f"{prefix}/models/search?q={name}"):
                resp = _get(url)
                headers = {k: v for k, v in resp.headers.items() if k.lower() != "date"}
                found[url] = (resp.status_code, resp.json(), headers)
        return found

    # 一般模型先放好，兩次之間只差有沒有靈魂、群聊與自訂模型
    official = [row for row in _MODELS if row["id"] in OFFICIAL]
    _load(official, [])
    missing = _answers()
    populate()
    assert _answers() == missing
    single = missing[f"{prefix}/models/ToukaSoulAlice"][1]
    assert single["id"] == "ToukaSoulAlice", "舊前綴被糾正成正式編號，就知道有這個靈魂"


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_provider_model_can_still_be_looked_up_without_a_card(prefix: str) -> None:
    assert _get(f"{prefix}/models/claude-general").json() == _AS_BEFORE["claude-general"]


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("connection", [
    CONNECTION, {**CONNECTION, "provider": " OpenAI ", "enabled": False},
])
def test_a_connection_of_the_same_provider_hides_that_provider(
    connection: dict[str, Any],
) -> None:
    """以前存下的沒有記號，和官方的分不出來：重開後、還沒探測、停用都一樣."""
    _load(_MODELS, [connection])
    assert set(_rows("/v1/models")) == OFFICIAL - {"gpt-general"}
    assert _get("/v1/models/gpt-general").json()["status"] == "online", "看得出清單裡有它"


def _upstream_lists(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """下一次向供應商、中轉站或連線問清單，得到這些名字."""
    rows = [{"id": name, "unofficial": False} for name in names]
    FakeUpstream([json_reply({"data": rows})]).install(monkeypatch)


def _anyone_and_a_user() -> tuple[set[str], set[str]]:
    """（沒登入看得到的，登入後看得到的）."""
    _wipe_users()
    return set(_rows("/v1/models")), set(_rows("/v1/models", _bearer(_human_card())))


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("noticed_by", ["saving", "refreshing"])
async def test_a_connection_added_while_running_counts_at_once(
    noticed_by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不用等重開；刪掉後，沒有連線帶來過的那幾個又看得到."""
    for connections, shown in (([CONNECTION], OFFICIAL - {"gpt-general"}), ([], OFFICIAL)):
        config_utils.save_config_json("connections.json", {"connections": connections})
        if noticed_by == "saving":
            model_manager.reload_connections()
        else:
            _upstream_lists(monkeypatch, "in-house-model")
            await model_manager.fetch_custom_connections_models()
        assert _anyone_and_a_user()[0] == shown


# 連線帶來模型之後，設定檔變成什麼樣子
AFTERWARDS = {
    "still-there": {"connections": [CONNECTION]},
    "deleted": {"connections": []},
    "another-type": {"connections": [{**CONNECTION, "provider": "litellm"}]},
    "not-readable": '{"connections": [',
    "wrong-shape": [CONNECTION],
}


@pytest.mark.parametrize("afterwards", AFTERWARDS)
async def test_a_name_a_connection_brought_stays_hidden(
    afterwards: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """連線刪了、改了型別、設定檔讀不出來，重開後都還認得它是連線帶來的."""
    _load([{"id": "gpt-saved-earlier", "owned_by": "openai"}], [CONNECTION])
    names = {"in-house-model", "gpt-saved-earlier"}
    _upstream_lists(monkeypatch, *names)
    await model_manager.fetch_custom_connections_models()
    content = AFTERWARDS[afterwards]
    text = content if isinstance(content, str) else json.dumps(content)
    (Path(get_config_dir()) / "connections.json").write_text(text, encoding="utf-8")

    for restarted in (False, True):
        model_manager.reload_connections()
        if restarted:
            model_manager.reset_for_test()
        anyone, user = _anyone_and_a_user()
        assert (anyone & names, user & names) == (set(), names), f"{restarted=}"


@pytest.mark.parametrize("provider", ["openai", "deepseek"])
async def test_names_from_a_relay_are_not_official(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """網址改成中轉站時，那一家的清單是中轉站回的；改回官方後，官方也有的名字才算."""
    address, official = f"{provider.upper()}_BASE_URL", f"https://api.{provider}.com/v1"
    monkeypatch.setattr(config, f"{provider.upper()}_API_KEY", "synthetic-key")
    ask = getattr(model_manager, f"fetch_latest_{provider}_models")
    names = {"gpt-public", "in-house-gpt-model"}

    monkeypatch.setattr(config, address, RELAY)
    # 以前存下的沒有記號
    _load([{"id": "gpt-saved-earlier", "owned_by": provider}], [])
    assert _anyone_and_a_user()[0] == set()
    _upstream_lists(monkeypatch, *names)
    await ask()
    anyone, user = _anyone_and_a_user()
    assert (anyone, user & names) == (set(), names)

    monkeypatch.setattr(config, address, official)
    model_manager.reset_for_test()
    assert _anyone_and_a_user()[0] & names == set()
    _upstream_lists(monkeypatch, "gpt-public")
    await ask()
    for restarted in (False, True):
        if restarted:
            model_manager.reset_for_test()
        anyone, user = _anyone_and_a_user()
        assert (anyone & names, user & names) == ({"gpt-public"}, names), f"{restarted=}"


@pytest.mark.parametrize(("connection_type", "official_first"), [
    ("openai", True), ("openai", False), ("openrouter", True),
])
async def test_a_name_the_provider_itself_lists_stays_official(
    connection_type: str, official_first: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """連線也轉送同一個模型：兩份清單同時抓，誰先回來都一樣；連線刪掉後照樣列得出來."""
    monkeypatch.setattr(config, "OPENAI_API_KEY", "synthetic-key")
    _load([], [{**CONNECTION, "provider": connection_type}])
    steps = [
        model_manager.fetch_latest_openai_models, model_manager.fetch_custom_connections_models
    ]
    for step in steps if official_first else reversed(steps):
        _upstream_lists(monkeypatch, "gpt-public")
        await step()
    config_utils.save_config_json("connections.json", {"connections": []})
    model_manager.reset_for_test()
    assert _anyone_and_a_user()[0] == {"gpt-public"}


@pytest.mark.usefixtures("world")
def test_an_agent_named_like_a_provider_model_is_still_hidden(zone_data_root: Path) -> None:
    (zone_data_root / "soul" / "claude-general").mkdir()
    assert set(_rows("/v1/models")) == OFFICIAL - {"claude-general"}
    assert _rows("/v1/models", _bearer(_human_card()))["claude-general"]["is_agent"] is True


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("claimed", [False, True], ids=["first-install", "has-accounts"])
@pytest.mark.parametrize("url", URLS)
def test_reading_without_a_card_never_hands_one_out(
    url: str, claimed: bool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還沒有帳號時，其他入口會發首裝卡；讀清單不發，也不為每一次讀取寫 log."""
    monkeypatch.setattr(identity_router, "_ldh_limiter", RateLimiter(30, 60))
    if claimed:
        _user()
    with caplog.at_level(logging.INFO):
        resp = _get(url)
    assert resp.status_code == 200, resp.text
    assert "X-New-Auth-Token" not in resp.headers
    ours = ("src.services.identity", "src.routers.models", "src.routers.proxy")
    assert [r.message for r in caplog.records if r.name.startswith(ours)] == []
    assert ("X-New-Auth-Token" in _get("/v1/souls").headers) is not claimed, "對照組"


# ── 帶了卡但無效 ──────────────────────────────────────────────────────────


def _expired() -> dict[str, str]:
    return _bearer(identity_service.issue_token(AgentIdentity(agent_id=SOUL), -60))


def _forged() -> dict[str, str]:
    head, body, sign = identity_service.issue_token(AgentIdentity(agent_id=SOUL)).split(".")
    return _bearer(f"{head}.{body}.{sign[::-1]}")


def _logged_out() -> dict[str, str]:
    auth = _user()
    cards = auth.authenticate_user("alice@test.io", PASSWORD)
    assert auth.logout_with_refresh_token(cards["refresh_token"], everywhere=True)
    return _bearer(cards["access_token"])


def _refresh_card() -> dict[str, str]:
    return _bearer(_user().authenticate_user("alice@test.io", PASSWORD)["refresh_token"])


def _first_install_card_after_setup() -> dict[str, str]:
    card = identity_service.issue_token(AgentIdentity(agent_id="DebugAgent"), ldh=True)
    _user()
    return _bearer(card)


BAD_CARDS: dict[str, Callable[[], dict[str, str]]] = {
    "expired": _expired,
    "forged": _forged,
    "logged-out": _logged_out,
    "refresh-card": _refresh_card,
    "first-install-card-after-setup": _first_install_card_after_setup,
    "not-a-token": lambda: _bearer("sk-anything"),
    "basic": lambda: {"Authorization": "Basic YWxpY2U6cHc="},
    "no-scheme": lambda: {
        "Authorization": identity_service.issue_token(AgentIdentity(agent_id=SOUL))
    },
    "bearer-only": lambda: {"Authorization": "Bearer"},
    "bearer-blank": lambda: {"Authorization": "Bearer "},
    "empty": lambda: {"Authorization": ""},
}


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("card", BAD_CARDS)
def test_a_card_that_does_not_work_is_refused_everywhere(card: str) -> None:
    """不能「卡無效就少回一點」：畫面會以為讀到了，靈魂無聲消失."""
    headers = BAD_CARDS[card]()
    elsewhere = _get("/v1/souls", _bearer("sk-anything"))
    assert elsewhere.status_code == 401
    for url in URLS:
        resp = _get(url, headers)
        assert (resp.status_code, resp.json()) == (401, elsewhere.json()), url
        assert "X-New-Auth-Token" not in resp.headers


# ── 有效的卡：和以前一樣 ───────────────────────────────────────────────────


def _agent_card(agent_id: str) -> dict[str, str]:
    return _bearer(identity_service.issue_token(AgentIdentity(agent_id=agent_id)))


GOOD_CARDS: dict[str, Callable[[], dict[str, str]]] = {
    "user": lambda: _bearer(_human_card()),
    "admin": lambda: _bearer(_human_card("admin")),
    "soul": lambda: _agent_card(SOUL),
    "first-install": lambda: _bearer(
        identity_service.issue_token(AgentIdentity(agent_id="DebugAgent"), ldh=True)
    ),
    # 以前不看這個標頭，所以別人的、不存在的都照樣讀得到
    "user-with-another-agent-header": lambda: {
        **_bearer(_human_card()), "X-Agent-ID": "someone-else"
    },
    "lowercase-scheme": lambda: {"Authorization": f"bearer {_human_card()}"},
}


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("card", GOOD_CARDS)
def test_a_working_card_sees_exactly_what_everyone_saw_before(card: str) -> None:
    permission_service.reload_all()
    headers = GOOD_CARDS[card]()
    everything = {row["id"] for row in model_manager.get_models()}
    assert everything >= set(_AS_BEFORE)
    for prefix in PREFIXES:
        listed = _rows(f"{prefix}/models", headers)
        assert set(listed) == everything
        assert {name: listed[name] for name in _AS_BEFORE} == _AS_BEFORE
        found = _rows(f"{prefix}/models/search?q=ALI", headers)
        assert found == {name: row for name, row in listed.items() if "ali" in name.lower()}
        assert SOUL in found
        # 舊前綴照樣糾正成正式編號
        single = _get(f"{prefix}/models/ToukaSoulAlice", headers).json()
        assert (single["id"], single["name"], single["owned_by"]) == (
            SOUL, "Alice the Soul", "touka"
        )
        missing = _get(f"{prefix}/models/nobody-here", headers).json()
        assert (missing["id"], missing["description"]) == ("nobody-here", "Model: nobody-here")
