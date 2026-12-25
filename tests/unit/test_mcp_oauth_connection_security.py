"""使用者的 MCP 授權：網路斷一下不用重連、中斷會通知對方、再按一次拿新網址（ADR-0206 修訂）."""

from __future__ import annotations

import httpx2
import pytest
from src.protocols.mcp.oauth import service
from src.protocols.mcp.oauth.keyring import OAuthKeyUnavailableError
from src.protocols.mcp.oauth.outbound import OAuthHttpClient, OAuthUpstreamError

from tests.support.mcp_oauth_home import ISSUER
from tests.support.mcp_oauth_stack import (
    ACCOUNT,
    ADMIN,
    CLIENT_PASSWORD,
    PROFILE,
    UserSide,
    user_profile,
)


async def test_a_failed_renewal_is_tried_again_next_time(tmp_path, monkeypatch):
    touka = await UserSide(tmp_path).start(monkeypatch)
    await touka.connect()
    touka.now += 3700  # 存取憑證已過期
    touka.server.down = True
    with pytest.raises(OAuthUpstreamError):
        await touka.bearer()
    assert await touka.grants() == ["active"]
    touka.server.down = False
    assert await touka.bearer() == "Bearer access-2"


async def test_without_a_renewal_token_it_still_expires(tmp_path, monkeypatch):
    touka = await UserSide(tmp_path, renews=False).start(monkeypatch)
    await touka.connect()
    touka.now += 3700
    await touka.store.cleanup(now=touka.now)
    assert await touka.grants() == ["expired"]


async def test_disconnecting_a_registered_client_sends_its_password(tmp_path, monkeypatch):
    touka = await UserSide(tmp_path, registers=True).start(monkeypatch)
    await touka.connect()
    assert await touka.disconnect() == 200
    [sent] = touka.server.forms("/revoke")
    assert sent["client_secret"] == [CLIENT_PASSWORD]


@pytest.mark.parametrize("trouble", ["down", "silent"])
async def test_disconnecting_says_when_the_other_side_did_not_answer(
    tmp_path, monkeypatch, trouble
):
    """回錯誤和一直不回答一樣：本機已經作廢，也要說對方沒有收到."""
    monkeypatch.setattr(service, "OAUTH_DISCONNECT_REVOCATION_TIMEOUT_SECONDS", 0.05)
    touka = await UserSide(tmp_path).start(monkeypatch)
    await touka.connect()
    setattr(touka.server, trouble, True)
    response = await touka.http.delete(ACCOUNT)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "MCP_OAUTH_UPSTREAM_ERROR"
    assert await touka.grants() == ["tombstoned"]


@pytest.mark.parametrize("method", ["none", "client_secret_post", "client_secret_basic"])
async def test_each_way_of_sending_the_password(method):
    requests = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json={})

    outbound = OAuthHttpClient(client=httpx2.AsyncClient(transport=httpx2.MockTransport(answer)))
    await outbound.revoke_token(
        revocation_endpoint=f"{ISSUER}/revoke",
        token="token-to-revoke",
        client_id="client-a",
        client_secret=None if method == "none" else CLIENT_PASSWORD,
        token_endpoint_auth_method=method,
    )
    body = requests[0].content.decode()
    assert "token=token-to-revoke" in body
    assert ("client_secret=" in body) == (method == "client_secret_post")
    assert ("authorization" in requests[0].headers) == (method == "client_secret_basic")


async def test_pressing_connect_again_gives_a_new_address(tmp_path, monkeypatch):
    touka = await UserSide(tmp_path).start(monkeypatch)
    first, second = await touka.press_connect(), await touka.press_connect()
    assert second["operation_id"] != first["operation_id"]
    assert second["reused"] is False
    assert await touka.come_back(first) == 422
    assert await touka.come_back(second) == 200


async def test_a_wrong_profile_number_freezes_nobody(tmp_path, monkeypatch):
    touka = await UserSide(tmp_path).start(monkeypatch)
    await touka.connect()
    human, identity = touka.who.human, touka.who.identity
    touka.be("admin-1", ADMIN)
    same = user_profile(generation=1).model_dump(mode="json")
    assert (await touka.http.put(PROFILE, json=same)).status_code == 409
    missing = PROFILE.replace("profile-a", "not-there")
    assert (await touka.http.delete(missing)).status_code == 409
    assert await touka.store.list_updating_profile_fences() == []
    touka.be(human, identity)
    assert (await touka.http.get(f"{ACCOUNT}/status")).json()["status"] == "connected"
    touka.be("admin-1", ADMIN)
    following = user_profile(generation=2).model_dump(mode="json")
    assert (await touka.http.put(PROFILE, json=following)).status_code == 200


async def test_a_key_that_cannot_be_changed_is_not_a_crash(tmp_path, monkeypatch):
    class Rotation:
        async def start(self, *, now: float) -> None:
            raise OAuthKeyUnavailableError(now)

    touka = await UserSide(tmp_path).start(monkeypatch)
    touka.app.state.context["mcp_oauth_rotation"] = Rotation()
    touka.be("admin-1", ADMIN)
    response = await touka.http.post("/admin/mcp/oauth/keys/rotation")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "MCP_OAUTH_KEY_ROTATION_UNAVAILABLE"
