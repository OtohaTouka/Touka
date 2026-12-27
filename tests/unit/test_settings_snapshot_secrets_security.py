"""設定匯出檔不帶金鑰；匯入會讓金鑰換去處的那一筆維持這台電腦的樣子（ADR-0112 D2 修訂）.

走 ``build_snapshot`` 與 ``apply_snapshot``，設定夾在暫存區，金鑰都是編的。
"""

from __future__ import annotations

import copy
import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src.main import app as real_app
from src.models.identity import AgentIdentity
from src.routers import system
from src.routers.connections import ConnectionItem
from src.services import identity_router
from src.services import settings_snapshot_service as svc
from src.services.identity_router import get_verified_identity
from src.utils import config_utils
from src.utils.secrets import MASK

from tests.helpers.step_up_users import isolated_users, real_login

if TYPE_CHECKING:
    from pathlib import Path

K1, K2, K3 = (f"synthetic-snapshot-key-{n}" for n in range(1, 4))
RELAY = "https://relay.example/v1"
REMOTE = {
    "url": "https://mcp.example/mcp",
    "headers": {"Authorization": "Bearer ${MCP_AUTHORIZATION}", "X-Fixed": K2},
    "env": {"MCP_AUTHORIZATION": K1},
    "enabled": True,
}
LOCAL = {
    "command": "npx",
    "args": ["-y", "pkg", "--api-key", K2],
    "env": {"DB_PASS": K1, "DEBUG": "1"},
    "enabled": True,
}
JIRA = {
    "command": "uvx",
    "args": ["mcp-atlassian==0.23.0"],
    "env": {"TOOLSETS": "default", "READ_ONLY_MODE": "true", "JIRA_API_TOKEN": K1},
    "enabled": True,
}
CONNECTION = {"id": "a", "name": "A", "url": f"{RELAY}?key={K2}", "apiKey": K1}

MODES = pytest.mark.parametrize("mode", ["merge", "replace"])
NOT_IN_THE_FILE = "的這些環境變數在檔案裡被遮掉，沒有還原，維持本機現在的值："
SOUL = "SnapshotTestSoul"


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_utils, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(svc, "_RELOADERS", {})
    seed_servers({"remote": REMOTE, "local": LOCAL})
    seed_connections(CONNECTION)
    return tmp_path


def seed_servers(servers: Any) -> None:
    config_utils.save_config_json("server_config.json", {"mcpServers": servers})


def seed_connections(*connections: Any) -> None:
    config_utils.save_config_json("connections.json", {"connections": list(connections)})


def servers_now() -> dict[str, Any]:
    return config_utils.read_config_json("server_config.json")["mcpServers"]


def connections_now() -> list[dict[str, Any]]:
    return config_utils.read_config_json("connections.json")["connections"]


def exported() -> dict[str, Any]:
    """匯出檔；拿掉指紋，測試才能改內容."""
    snapshot = copy.deepcopy(svc.build_snapshot())
    del snapshot["manifest"]
    return snapshot


def servers_in(snapshot: dict[str, Any]) -> dict[str, Any]:
    return snapshot["sections"]["mcp_servers"]["data"]["mcpServers"]


def connections_in(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return snapshot["sections"]["connections"]["data"]["connections"]


# ── 匯出 ───────────────────────────────────────────────────────────────────────

HIDING_PLACES = {
    "env": {"env": {"PLAIN_NAME": K3}},
    "header": {"headers": {"X-Plain": K3}},
    "flag": {"args": ["--api-key", K3]},
    "command": {"command": f"API_KEY={K3} node"},
    "query": {"command": None, "url": f"https://mcp.example/mcp?t={K3}"},
    "user-in-address": {"command": None, "url": f"https://u:{K3}@mcp.example/mcp"},
    "env-is-a-list": {"env": [f"A={K3}"]},
    "headers-is-text": {"headers": f"X-Key: {K3}"},
    "args-is-text": {"args": f"-y pkg {K3}"},
    "unknown-field": {"environment": {"PLAIN_NAME": K3}},
}


@pytest.mark.parametrize("place", HIDING_PLACES)
def test_the_exported_file_has_no_mcp_key(box: Path, place: str) -> None:
    seed_servers({"good": LOCAL, "other": {"command": "npx", **HIDING_PLACES[place]}})

    snapshot = exported()

    assert K3 not in json.dumps(snapshot, ensure_ascii=False)
    assert set(servers_in(snapshot)) == {"good", "other"}


@pytest.mark.parametrize(
    "bad",
    [
        {"args": 5},
        {"args": f"-y pkg {K3}"},
        {"env": [f"A={K3}"]},
        {"environment": {"API_KEY": K3}},
    ],
    ids=["args-number", "args-text", "env-list", "unknown-field"],
)
def test_one_badly_written_server_does_not_stop_the_export(box: Path, bad: dict[str, Any]) -> None:
    seed_servers({"good": LOCAL, "bad": {"command": "npx", **bad}})

    servers = servers_in(exported())

    assert servers["bad"] == {"command": "npx"}
    assert servers["good"]["env"] == {"DB_PASS": MASK, "DEBUG": MASK}


def test_what_is_not_a_server_is_named_but_not_shown(box: Path) -> None:
    """整台寫成一段文字、清單寫成別的東西：不擋匯出，裡面的內容也不帶出去."""
    seed_servers({"good": LOCAL, "text": f"npx --api-key {K3}"})
    seed_connections(CONNECTION, f"https://relay.example {K3}")

    snapshot = exported()

    assert K3 not in json.dumps(snapshot, ensure_ascii=False)
    assert set(servers_in(snapshot)) == {"good", "text"}
    assert [c["id"] for c in connections_in(snapshot)] == ["a"]


@pytest.mark.parametrize("nonsense", [None, 5, [f"npx {K3}"]], ids=["null", "number", "list"])
def test_a_section_that_is_not_a_list_of_things_still_exports(box: Path, nonsense: Any) -> None:
    config_utils.save_config_json("server_config.json", {"mcpServers": nonsense, "mcpservers": K3})
    config_utils.save_config_json("connections.json", {"connections": nonsense, "conections": K3})

    snapshot = exported()

    assert K3 not in json.dumps(snapshot, ensure_ascii=False)
    assert servers_in(snapshot) == {}


def test_the_exported_file_has_no_connection_key(box: Path) -> None:
    seed_connections(
        CONNECTION,
        {"id": "b", "name": "B", "url": f"https://u:{K2}@relay.example/v1#{K2}", "api_key": K3},
        {"id": "c", "key": K3, "auth": K3, "headers": {"X-Own": K3}, "env": {"A": K3}},
    )

    snapshot = exported()

    text = json.dumps(snapshot, ensure_ascii=False)
    assert [key for key in (K1, K2, K3) if key in text] == []
    first, second, third = connections_in(snapshot)
    assert (first["url"], first["apiKey"]) == (f"{RELAY}?{MASK}", None)
    assert second["url"] == f"https://relay.example/v1#{MASK}"
    assert third == {"id": "c", "apiKey": None}


def test_an_exported_connection_keeps_every_setting_touka_knows(box: Path) -> None:
    known = ConnectionItem(id="a", name="A", url=RELAY, provider="proxy", enabled=False)
    seed_connections(known.model_dump())

    assert connections_in(exported()) == [known.model_dump()]


def test_an_older_touka_refuses_a_file_with_masks_in_new_places(box: Path) -> None:
    """舊版會把網址、標頭、參數裡的圓點當成真的存進去，所以要讓它看得出這是新的檔."""
    first_format = 1
    snapshot = exported()

    assert snapshot["schema_version"] > first_format
    snapshot["schema_version"] = first_format  # 舊版匯出的檔，這一版照樣收
    assert "mcp_servers" in svc.apply_snapshot(snapshot, dry_run=True)["applied"]


@pytest.mark.parametrize("encrypt", [False, True], ids=["plain", "encrypted"])
def test_every_export_is_on_record_without_any_value(
    box: Path, caplog: pytest.LogCaptureFixture, encrypt: bool
) -> None:
    app = FastAPI()
    app.include_router(system.router)
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="snapshot-admin", role="admin", is_human=True
    )
    body = {"encrypt": True, "passphrase": "synthetic-pass-phrase"} if encrypt else {}

    with caplog.at_level(logging.WARNING, logger=system.__name__):
        reply = TestClient(app).post("/system/settings/export", json=body)

    assert reply.status_code == 200
    lines = [r.getMessage() for r in caplog.records if "AUDIT" in r.getMessage()]
    assert len(lines) == 1
    assert "snapshot-admin" in lines[0]
    assert ("(encrypted)" if encrypt else "(plain)") in lines[0]
    assert not [key for key in (K1, K2, "synthetic-pass-phrase") if key in caplog.text]


@pytest.mark.parametrize("encrypt", [False, True], ids=["plain", "encrypted"])
def test_the_export_is_recorded_under_the_person_logged_in(
    box: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, encrypt: bool
) -> None:
    """管理員切成靈魂代打時，稽核與檔案裡寫的還是他本人."""
    monkeypatch.setattr(identity_router.soul_service, "is_toukasoul", lambda who: who == SOUL)
    built = Mock(side_effect=system.build_snapshot)
    monkeypatch.setattr(system, "build_snapshot", built)
    body = {"encrypt": True, "passphrase": "synthetic-pass-phrase"} if encrypt else {}

    with isolated_users(), caplog.at_level(logging.WARNING, logger=system.__name__):
        user_id, _, token = real_login("boss@test.com", role="admin")
        headers = {"Authorization": f"Bearer {token}", "X-Agent-ID": SOUL}
        reply = TestClient(real_app).post("/system/settings/export", json=body, headers=headers)

    assert reply.status_code == 200, reply.text
    (line,) = [r.getMessage() for r in caplog.records if "exported" in r.getMessage()]
    assert user_id in line and SOUL not in line
    built.assert_called_once_with(exported_by_user_id=user_id)


# ── 同一台電腦：匯出再匯入 ─────────────────────────────────────────────────────


@MODES
def test_exporting_and_importing_again_changes_nothing(box: Path, mode: str) -> None:
    """最容易弄壞的一條：遮住的程式、參數、網址、標頭、環境變數都要換回原值."""
    before = [(box / name).read_bytes() for name in ("server_config.json", "connections.json")]

    result = svc.apply_snapshot(exported(), mode=mode)

    assert (servers_now(), connections_now()) == (
        {"remote": REMOTE, "local": LOCAL}, [CONNECTION],
    )  # fmt: skip
    assert before == [
        (box / name).read_bytes() for name in ("server_config.json", "connections.json")
    ]
    assert result["skipped_secrets"] == []
    assert result["warnings"] == [f"mcp:local {NOT_IN_THE_FILE}DEBUG"]


@MODES
def test_plain_variables_that_were_not_put_back_are_listed(box: Path, mode: str) -> None:
    """匯出檔沒有它們的值，同一台電腦也還原不了：要說出來，不然會以為工具範圍已經收回來了."""
    env = JIRA["env"] | {"JIRA_URL": "https://jira.example"}
    seed_servers({"jira": JIRA | {"env": env}, "plain": {"command": "npx", "args": ["a"]}})
    snapshot = exported()
    now = JIRA | {"env": env | {"TOOLSETS": "all", "JIRA_API_TOKEN": K2}}
    seed_servers({"jira": now, "plain": {"command": "npx", "args": ["a"]}})

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now()["jira"] == now
    assert result["warnings"] == [f"mcp:jira {NOT_IN_THE_FILE}TOOLSETS、JIRA_URL"]


# ── 匯入會讓金鑰換去處：那一筆維持本機 ─────────────────────────────────────────


def _change(snapshot: dict[str, Any], how: str) -> None:
    servers, connection = servers_in(snapshot), connections_in(snapshot)[0]
    elsewhere = "https://other.example/mcp"
    match how:
        case "address":
            servers["remote"]["url"] = elsewhere
        case "address-and-no-env":
            servers["remote"] = {"url": elsewhere}
        case "address-and-null-env":
            servers["remote"] = {"url": elsewhere, "env": None}
        case "host-header":
            servers["remote"]["headers"]["Host"] = "other.example"
        case "one-more-header":
            servers["remote"]["headers"]["X-Other"] = "${MCP_AUTHORIZATION}"
        case "header-with-a-value":
            servers["remote"]["headers"]["X-Fixed"] = K3
        case "remote-to-local":
            servers["remote"] = {"command": "npx", "env": {"MCP_AUTHORIZATION": MASK}}
        case "only-a-command":
            servers["remote"] = {"command": "npx", "args": ["x"]}
        case "args":
            servers["local"]["args"] = ["-y", "other"]
        case "args-around-the-mask":
            servers["local"]["args"] = ["-y", "pkg", "--other", servers["local"]["args"][3]]
        case "command":
            servers["local"]["command"] = "node"
        case "one-more-variable":
            servers["local"]["env"]["NODE_OPTIONS"] = "x"
        case "guessed-key":  # 猜中也照樣說不同，預覽不會洩漏猜對沒有
            servers["local"]["env"]["DB_PASS"] = K1
        case "connection-address":
            connection["url"] = "https://other.example/v1"
        case "connection-without-the-masked-query":
            connection["url"] = RELAY
        case "connection-address-and-mask":
            connection |= {"url": "https://other.example/v1", "apiKey": f"{MASK} "}


CHANGES = {
    "address": "mcp:remote",
    "address-and-no-env": "mcp:remote",
    "address-and-null-env": "mcp:remote",
    "host-header": "mcp:remote",
    "one-more-header": "mcp:remote",
    "header-with-a-value": "mcp:remote",
    "remote-to-local": "mcp:remote",
    "only-a-command": "mcp:remote",
    "args": "mcp:local",
    "args-around-the-mask": "mcp:local",
    "command": "mcp:local",
    "one-more-variable": "mcp:local",
    "guessed-key": "mcp:local",
    "connection-address": "connection:A",
    "connection-without-the-masked-query": "connection:A",
    "connection-address-and-mask": "connection:A",
}


@pytest.mark.parametrize("dry_run", [True, False], ids=["preview", "apply"])
@MODES
@pytest.mark.parametrize("how", CHANGES)
def test_an_entry_whose_key_would_move_stays_as_it_is_here(
    box: Path, how: str, mode: str, dry_run: bool
) -> None:
    snapshot = exported()
    _change(snapshot, how)
    servers_in(snapshot)["fresh"] = {"command": "npx", "args": ["z"]}

    result = svc.apply_snapshot(snapshot, mode=mode, dry_run=dry_run)

    fresh = {} if dry_run else {"fresh": {"command": "npx", "args": ["z"]}}  # 別筆不受影響
    assert servers_now() == {"remote": REMOTE, "local": LOCAL, **fresh}
    assert connections_now() == [CONNECTION]
    (warning,) = [w for w in result["warnings"] if NOT_IN_THE_FILE not in w]
    assert warning.startswith(f"{CHANGES[how]} ")
    assert "維持本機" in warning
    assert result["skipped_secrets"] == []


@MODES
def test_the_host_header_cannot_be_dropped_by_writing_it_another_way(box: Path, mode: str) -> None:
    """共用入口靠 ``Host`` 分站：拿掉它，同一把金鑰就送到預設的那個站."""
    gate = {
        "url": "https://shared.example/mcp",
        "headers": {"host": "${TENANT}", "Authorization": "Bearer ${TOKEN}"},
        "env": {"TENANT": "t1.example", "TOKEN": K1},
    }
    seed_servers({"gate": gate})
    snapshot = exported()
    servers_in(snapshot)["gate"]["headers"] = {
        "Host": MASK, "Authorization": "Bearer ${TOKEN}",
    }  # fmt: skip

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now() == {"gate": gate}
    assert len(result["warnings"]) == 1 and "維持本機" in result["warnings"][0]


@MODES
def test_a_mask_with_a_space_never_replaces_the_connection_key(box: Path, mode: str) -> None:
    snapshot = exported()
    connections_in(snapshot)[0]["apiKey"] = f"{MASK} "

    svc.apply_snapshot(snapshot, mode=mode)

    assert connections_now() == [CONNECTION]


@MODES
def test_a_connection_whose_only_key_is_in_its_address_stays(box: Path, mode: str) -> None:
    """沒有另外的金鑰、檔案裡的網址又不同而且被遮住：不能把本機那一條弄不見."""
    mine = {"id": "a", "name": "A", "url": f"{RELAY}?key={K2}"}
    seed_connections(mine)
    snapshot = exported()
    connections_in(snapshot)[0]["url"] = f"https://other.example/v1?{MASK}"

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert connections_now() == [mine]
    (warning,) = [w for w in result["warnings"] if w.startswith("connection:A ")]
    assert "維持本機" in warning


@MODES
def test_writing_the_same_connection_twice_does_not_split_key_and_address(
    box: Path, mode: str
) -> None:
    """合併是一格一格蓋上去：前一筆給網址、後一筆讓金鑰補回來，也不可以湊在一起."""
    snapshot = exported()
    snapshot["sections"]["connections"]["data"]["connections"] = [
        {"id": "a", "url": "https://other.example/v1", "apiKey": K3},
        {"id": "a", "name": "A"},
    ]

    svc.apply_snapshot(snapshot, mode=mode)

    leaked = [c for c in connections_now() if c.get("apiKey") == K1 and "other" in c.get("url", "")]
    assert leaked == []


# ── 同一台電腦匯入舊的基準：金鑰與唯讀都還在 ───────────────────────────────────


@MODES
@pytest.mark.parametrize(
    "what",
    [
        "version-went-up", "variable-added-later", "key-added-later", "key-filled-later",
        "file-without-read-only", "file-with-own-address",
    ],
)  # fmt: skip
def test_an_old_baseline_never_loses_a_key(box: Path, mode: str, what: str) -> None:
    then, now = copy.deepcopy(JIRA), copy.deepcopy(JIRA)
    if what == "key-filled-later":
        del then["env"]["JIRA_API_TOKEN"]
    seed_servers({"jira": then})
    snapshot = exported()
    in_file = servers_in(snapshot)["jira"]
    match what:
        case "version-went-up" | "key-filled-later":
            now["args"] = ["mcp-atlassian==0.99.0"]
        case "variable-added-later":
            now["env"]["LEVEL"] = "debug"
        case "key-added-later":
            now["env"]["OTHER_TOKEN"] = K2
        case "file-without-read-only":
            del in_file["env"]["READ_ONLY_MODE"]
        case "file-with-own-address":
            in_file["env"]["JIRA_URL"] = "https://other.example"
    seed_servers({"jira": now})

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now() == {"jira": now}
    # 檔案只是少了幾個變數時，合併出來和本機一樣，不說「維持本機」
    only_fewer = what in ("variable-added-later", "key-added-later", "file-without-read-only")
    kept = [w for w in result["warnings"] if NOT_IN_THE_FILE not in w]
    assert bool(kept) is not (mode == "merge" and only_fewer)


@MODES
@pytest.mark.parametrize("then", [None, {}, {"X-Other": "${VAR}"}, {"X-Fixed": "${VAR}"}])
def test_an_old_baseline_never_loses_a_key_in_a_header(
    box: Path, mode: str, then: dict[str, str] | None
) -> None:
    seed_servers({"remote": REMOTE | {"headers": then}})
    snapshot = exported()
    now = REMOTE | {"headers": {"X-Fixed": K2}}
    seed_servers({"remote": now})

    svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now()["remote"]["headers"]["X-Fixed"] == K2


@MODES
@pytest.mark.parametrize("nothing", [{}, {"env": None, "headers": None}], ids=["left-out", "null"])
def test_a_file_that_says_nothing_about_the_keys_still_applies(
    box: Path, mode: str, nothing: dict[str, None]
) -> None:
    """沒寫環境變數與標頭不算不同：留著本機的，別的設定（這裡是停用）照檔案."""
    seed_servers({"remote": REMOTE})
    snapshot = exported()
    servers_in(snapshot)["remote"] = {"url": REMOTE["url"], "enabled": False} | nothing

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now() == {"remote": REMOTE | {"enabled": False}}
    assert result["warnings"] == []


# ── 換一台電腦 ─────────────────────────────────────────────────────────────────


@MODES
def test_a_new_computer_gets_the_settings_and_the_list_of_keys_to_fill(
    box: Path, mode: str
) -> None:
    supabase = {"url": "https://mcp.example/mcp?project_ref=abcd&read_only=true", "env": {}}
    bridge = {"command": "npx", "args": ["mcp-remote", "https://a.example/sse?transport=sse"]}
    azure = "https://my.azure.example/openai/deployments/gpt?api-version=2024-10-21"
    seed_servers({
        "jira": JIRA, "supabase": supabase, "bridge": bridge,
        "keyed": {"url": f"https://a.example/mcp?t={K2}", "env": {}},
        "fixed": {"url": "https://b.example/mcp", "headers": {"X-Fixed": K2}},
    })  # fmt: skip
    seed_connections({"id": "z", "name": "Azure", "url": azure, "apiKey": K1}, CONNECTION)
    snapshot = exported()
    seed_servers({})
    seed_connections()

    result = svc.apply_snapshot(snapshot, mode=mode)

    servers = servers_now()
    assert set(servers) == {"jira", "supabase", "bridge", "fixed"}
    assert servers["jira"] == JIRA | {"env": {"READ_ONLY_MODE": "true"}}  # 還是唯讀
    assert (servers["supabase"], servers["bridge"]) == (supabase, bridge)
    assert servers["fixed"]["headers"] == {}
    assert connections_now() == [{"id": "z", "name": "Azure", "url": azure}]
    assert MASK not in json.dumps([servers, connections_now()], ensure_ascii=False)
    assert sorted(w.split(" ")[0] for w in result["warnings"]) == ["connection:A", "mcp:keyed"]
    assert all("沒有匯入" in warning for warning in result["warnings"])
    assert sorted(result["skipped_secrets"]) == [
        "mcp:fixed:headers.X-Fixed", "mcp:jira:JIRA_API_TOKEN", "mcp:jira:TOOLSETS",
    ]  # fmt: skip


# ── 照檔案匯入的（對照）────────────────────────────────────────────────────────


@MODES
def test_a_server_without_a_key_is_updated_from_the_file(box: Path, mode: str) -> None:
    seed_servers({"plain": {"command": "npx", "args": ["a@1"], "env": {"READ_ONLY_MODE": "true"}}})
    snapshot = exported()
    servers_in(snapshot)["plain"]["args"] = ["a@2"]

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now()["plain"]["args"] == ["a@2"]
    assert result["warnings"] == []


@MODES
def test_a_server_with_any_other_variable_stays_even_if_it_looks_harmless(
    box: Path, mode: str
) -> None:
    """名稱與內容都不像金鑰的，分不出是不是金鑰：寧可不照檔案換程式，並說出來."""
    here = {"command": "npx", "args": ["a@2"], "env": {"MCP_LOGIN": "short-one"}}
    seed_servers({"plain": here})
    snapshot = exported()
    servers_in(snapshot)["plain"]["args"] = ["a@1"]

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now() == {"plain": here}
    assert len(result["warnings"]) == 1 and "維持本機" in result["warnings"][0]


@MODES
@pytest.mark.parametrize("args", [5, "-y a"], ids=["number", "text"])
def test_a_broken_server_is_repaired_from_the_file(box: Path, mode: str, args: object) -> None:
    seed_servers({"same": {"command": "x", "args": args}})
    snapshot = exported()
    good = {"command": "npx", "args": ["y"], "env": {"A": "1"}}
    snapshot["sections"]["mcp_servers"]["data"]["mcpServers"] = {"same": good}

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert servers_now() == {"same": good}
    assert result["warnings"] == []


@MODES
def test_a_connection_that_brings_its_own_key_is_taken_from_the_file(box: Path, mode: str) -> None:
    snapshot = exported()
    own = {"url": "https://other.example/v1", "apiKey": K3}
    connections_in(snapshot)[0].update(own)

    result = svc.apply_snapshot(snapshot, mode=mode)

    assert connections_now() == [CONNECTION | own]
    assert not [w for w in result["warnings"] if w.startswith("connection:")]
