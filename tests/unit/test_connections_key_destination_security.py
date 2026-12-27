"""連線的網址換了去處，存好的金鑰不會跟過去；沒換就和以前一樣（ADR-0361 決定 14 修訂）.

走 ``POST /ui/connections``；設定檔在暫存區，金鑰都是編的。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.models.identity import AgentIdentity
from src.routers import connections
from src.services.identity_router import get_verified_identity
from src.utils.secrets import MASK

if TYPE_CHECKING:
    from pathlib import Path

ADMIN = AgentIdentity.for_role(agent_id="AdminUser", role="admin", is_human=True)
KEY = "synthetic-connection-key-1"
OTHER_KEY = "synthetic-connection-key-2"
NEW_KEY = "synthetic-connection-key-3"
RELAY = "https://relay.example/v1"

MOVED = {
    "host": "https://other.example/v1",
    "path": "https://relay.example/v2",
    "scheme": "http://relay.example/v1",
    "port": "https://relay.example:8443/v1",
}
SAME_PLACE = {
    "slash": f"{RELAY}/",
    "case": "https://RELAY.example/v1",
    "default-port": "https://relay.example:443/v1",
    "spaces": f" {RELAY} ",
}


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "connections.json"
    monkeypatch.setattr(connections, "CONFIG_PATH", str(config))
    monkeypatch.setattr(connections, "notify_config_change", lambda *_a: None)
    monkeypatch.setattr(connections.model_manager, "invalidate_custom_routes", lambda _c: None)
    return config


@pytest.fixture
def client(path: Path) -> TestClient:
    del path
    app = FastAPI()
    app.include_router(connections.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    return TestClient(app, raise_server_exceptions=False)


def conn(cid: str, key: str | None, **over: Any) -> dict[str, Any]:
    entry = {
        "id": cid, "name": f"Relay {cid}", "url": RELAY, "apiKey": key,
        "provider": "custom", "protocol": "openai", "enabled": True,
    }
    return entry | over


def seed(path: Path, *stored: dict[str, Any]) -> bytes:
    path.write_text(json.dumps({"connections": list(stored)}), encoding="utf-8")
    return path.read_bytes()


def saved(path: Path) -> dict[str, dict[str, Any]]:
    stored = json.loads(path.read_text(encoding="utf-8"))["connections"]
    return {item["id"]: item for item in stored}


@pytest.mark.parametrize("mask", [MASK, f"{MASK} "], ids=["mask", "mask-and-space"])
@pytest.mark.parametrize("how", MOVED)
def test_a_new_address_with_the_old_key_is_refused(
    path: Path, client: TestClient, how: str, mask: str
) -> None:
    before = seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[conn("a", mask, url=MOVED[how])])

    detail = reply.json()["detail"]
    assert (reply.status_code, detail["code"]) == (409, "SECRET_REENTRY_REQUIRED")
    assert detail["names"] == "Relay a"
    assert path.read_bytes() == before
    assert KEY not in reply.text and MOVED[how] not in reply.text


def test_every_moved_connection_is_named_at_once(path: Path, client: TestClient) -> None:
    """一次說完；沒有名稱的用代號。沒換的那條不列."""
    stay = conn("stay", NEW_KEY, url="https://stay.example/v1")
    unnamed = conn("b", OTHER_KEY, name="", url="https://b.example/v1")
    before = seed(path, conn("a", KEY), unnamed, stay)

    reply = client.post("/ui/connections", json=[
        conn("a", MASK, url="https://a2.example/v1"),
        {**unnamed, "apiKey": MASK, "url": "https://b2.example/v1"},
        {**stay, "apiKey": MASK},
    ])

    assert reply.status_code == 409
    assert reply.json()["detail"]["names"] == "Relay a, b"
    assert path.read_bytes() == before


def test_a_mask_this_computer_never_stored_is_saved_without_a_key_and_named(
    path: Path, client: TestClient
) -> None:
    """拒絕存檔的話，兩條以上缺金鑰的人永遠存不了檔（換過後端就會這樣）."""
    seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[
        conn("a", MASK),
        conn("b", MASK, url="https://b.example/v1"),
        conn("c", MASK, url="https://c.example/v1"),
    ])

    assert (reply.status_code, reply.json()) == (
        200, {"status": "success", "keys_missing": ["Relay b", "Relay c"]},
    )
    after = saved(path)
    assert after["a"]["apiKey"] == KEY
    assert after["b"]["apiKey"] is None and after["c"]["apiKey"] is None
    assert MASK not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("empty", ["", None, "  "], ids=["empty", "null", "blank"])
def test_a_new_address_without_a_key_is_saved_and_named(
    path: Path, client: TestClient, empty: str | None
) -> None:
    """網址換了、金鑰留空：照存成沒有金鑰，但不無聲清掉."""
    seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[conn("a", empty, url=MOVED["host"])])

    assert (reply.status_code, reply.json()["keys_missing"]) == (200, ["Relay a"])
    assert (saved(path)["a"]["url"], saved(path)["a"]["apiKey"]) == (MOVED["host"], "")


@pytest.mark.parametrize(
    "new_key", [MASK, "", None, NEW_KEY], ids=["untouched", "not-known", "null", "typed"]
)
@pytest.mark.parametrize("id_", ["local-default", "proxy"])
def test_the_touka_entry_of_another_device_does_not_block_saving(
    path: Path, client: TestClient, new_key: str | None, id_: str
) -> None:
    """Proxy 那一筆是「這個瀏覽器用哪個網址連 Touka」，每台裝置不同，存檔時整份送來.

    沒重填金鑰（含那台裝置不知道後來填過金鑰）：存的網址與金鑰都不動。重填了就照送來的。
    """
    touka = conn(id_, KEY, provider="proxy", url="http://localhost:8000")
    seed(path, touka, conn("a", OTHER_KEY))
    seen = touka | {"url": "http://192.168.1.5:8000", "apiKey": new_key, "name": "Renamed"}

    reply = client.post("/ui/connections", json=[seen, conn("a", MASK, enabled=False)])

    assert (reply.status_code, reply.json().get("keys_missing")) == (200, []), reply.text
    kept = {} if new_key == NEW_KEY else {"url": touka["url"], "apiKey": KEY}
    assert saved(path) == {id_: seen | kept, "a": conn("a", OTHER_KEY, enabled=False)}


@pytest.mark.parametrize(("key", "status"), [(MASK, 409), ("", 200)], ids=["masked", "empty"])
@pytest.mark.parametrize("id_", ["a", "proxy"])
def test_a_touka_entry_turned_into_another_provider_follows_the_general_rule(
    path: Path, client: TestClient, key: str, status: int, id_: str
) -> None:
    """新增表單的供應商預設就是 Proxy，之後才回來改的人：不能說存好了卻留著舊網址與舊金鑰."""
    old = conn(id_, KEY, provider="proxy", url="http://localhost:8000")
    seed(path, old)
    sent = conn(id_, key, provider="litellm", url="http://litellm.lan:4000")

    reply = client.post("/ui/connections", json=[sent])

    assert reply.status_code == status, reply.text
    assert saved(path) == {id_: old if status == 409 else sent}
    assert status == 409 or reply.json()["keys_missing"] == [sent["name"]]


@pytest.mark.parametrize("old", [{}, {"provider": "custom"}], ids=["no-provider", "custom"])
def test_an_old_entry_only_called_proxy_keeps_its_address_and_key(
    path: Path, client: TestClient, old: dict[str, str]
) -> None:
    """舊資料只有 id 是 proxy；讀回來的供應商是預設值，原樣送回不算改供應商."""
    touka = conn("proxy", KEY, url="http://localhost:8000")
    del touka["provider"]
    seed(path, touka | old)
    (seen,) = client.get("/ui/connections").json()
    assert (seen["provider"], seen["apiKey"]) == ("custom", MASK)

    reply = client.post("/ui/connections", json=[seen | {"url": "http://192.168.1.5:8000"}])

    assert (reply.status_code, reply.json().get("keys_missing")) == (200, []), reply.text
    assert saved(path) == {"proxy": touka | {"provider": "custom"}}


def test_calling_an_entry_proxy_does_not_carry_its_key(path: Path, client: TestClient) -> None:
    """看的是存著的那一筆是不是 Proxy，不是送來的說法."""
    seed(path, conn("a", KEY))
    sent = conn("a", MASK, provider="proxy", url="https://other.example/v1")

    assert client.post("/ui/connections", json=[sent]).status_code == 409
    assert saved(path) == {"a": conn("a", KEY)}


# ── 對照：這些和以前一樣 ───────────────────────────────────────────────────────


@pytest.mark.parametrize("how", SAME_PLACE)
def test_another_spelling_of_the_same_address_keeps_the_key(
    path: Path, client: TestClient, how: str
) -> None:
    seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[conn("a", MASK, url=SAME_PLACE[how])])

    assert reply.status_code == 200, reply.text
    assert not reply.json().get("keys_missing")
    assert (saved(path)["a"]["apiKey"], saved(path)["a"]["url"]) == (KEY, SAME_PLACE[how])


@pytest.mark.parametrize("change", [{"name": "Renamed"}, {"enabled": False}, {}], ids=str)
def test_other_changes_keep_the_key(
    path: Path, client: TestClient, change: dict[str, Any]
) -> None:
    seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[conn("a", MASK, **change)])

    assert reply.status_code == 200, reply.text
    assert not reply.json().get("keys_missing")
    assert saved(path)["a"] == conn("a", KEY, **change)


def test_a_new_address_with_a_new_key_is_saved(path: Path, client: TestClient) -> None:
    seed(path, conn("a", KEY))

    reply = client.post("/ui/connections", json=[conn("a", NEW_KEY, url=MOVED["host"])])

    assert reply.status_code == 200, reply.text
    assert not reply.json().get("keys_missing")
    assert saved(path)["a"] == conn("a", NEW_KEY, url=MOVED["host"])


@pytest.mark.parametrize("empty", ["", None], ids=["empty", "null"])
def test_moving_a_connection_that_never_had_a_key_says_nothing(
    path: Path, client: TestClient, empty: str | None
) -> None:
    seed(path, conn("a", empty))

    reply = client.post("/ui/connections", json=[conn("a", empty, url=MOVED["host"])])

    assert reply.status_code == 200, reply.text
    assert not reply.json().get("keys_missing")


@pytest.mark.parametrize("empty", ["", None, "  "], ids=["empty", "null", "blank"])
@pytest.mark.parametrize("provider", ["custom", "proxy"])
def test_clearing_the_key_at_the_same_address_is_saved_and_named_once(
    path: Path, client: TestClient, provider: str, empty: str | None
) -> None:
    """開著的舊頁面會把別處後來填的金鑰清掉：照存，但說出是哪一條；之後不再提."""
    seed(path, conn("a", KEY, provider=provider))
    sent = conn("a", empty, provider=provider)

    replies = [client.post("/ui/connections", json=[sent]) for _ in range(2)]

    assert [(r.status_code, r.json().get("keys_missing")) for r in replies] == [
        (200, ["Relay a"]), (200, []),
    ]
    assert not saved(path)["a"]["apiKey"]
