"""寫進 .env 的鍵與值，兩個讀者都要讀成同一行、同一個設定（2026-12-09，ADR-0352 PR 1a 審查）。

.env 一行一個設定，讀的有 Proxy 的 python-dotenv 與 Docker compose 的 compose-go。值裡的換行、
值以引號開頭、模型名稱裡的反斜線與引號，都可能在其中一邊多出一行別的設定，例如經
``/admin/setup/apply`` 的 ``dispatch_token`` 夾帶 ``TOUKA_AUTH_SECRET=...``，下次重啟就換成
攻擊者選的認證金鑰。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import config as config_router
from src.routers.config import _require_config_role
from src.routers.setup import get_setup_service, require_admin
from src.services import embedding_service, setup_service
from src.services.setup_service import SetupService
from src.utils.env_line import (
    breaks_env_line,
    merge_env_text,
    safe_env_value,
    safe_model_name,
)
from src.utils.secrets import MASK

from tests.helpers.step_up_users import isolated_users

# str.splitlines 會切的字元與 NUL
BREAKS = [
    "\n", "\r", "\r\n", "\0", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029",
]
# python-dotenv 與 compose 讀法不同，或都會切掉後半段
REREAD = ["abc$def", "x$", "${HOME}/x", "p@ss#1$", "a #b", "a\t#b", " #b"]
# 前後的特殊空白（全形、不換行、em）：讀回來時被去掉，存的和用的就不是同一個值
REREAD += ["\u3000tok", "tok\u3000", "tok\u00a0", "\u2003tok", "tok \u3000"]
QUOTED = ["'tok' X=1", '"tok" X=1', "`tok` X=1", "  'tok' X=1"]
# 孤立的代理字元寫不成 UTF-8：設定頁以前會先清空 .env 再寫，寫到一半丟錯就留下空檔
LONE_SURROGATE = "x" + chr(0xD800) + "y"
SECRET_LINE = "TOUKA_AUTH_SECRET=" + "f" * 64
ORIGINAL = "DISPATCH_TOKEN=keep-me\n"
FIELDS = ["dispatch_token", "auth_secret", "data_path", "workspace_root", "embedding_model"]
BAD_MODEL_NAMES = [
    "x\\' TOUKA_CONFIG_DIR=/attacker/dir #",
    "a b",
    "a#b",
    "a$b",
    "a'b",
    'a"b',
    "a\\b",
    "../x",
    "/x",
    "a/b/c",
    "a/..",
    "",
]


@pytest.fixture(autouse=True)
def _clean():
    with isolated_users():
        yield
    app.dependency_overrides.clear()


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    # 容器模式不檢查路徑存在，才測得到路徑欄位本身
    monkeypatch.setattr(setup_service, "_is_running_in_docker", lambda: True)
    path = tmp_path / ".env"
    path.write_text(ORIGINAL, encoding="utf-8")
    return path


@pytest.fixture
def env_for_config(tmp_path, monkeypatch):
    env, example = tmp_path / ".env", tmp_path / ".env.example"
    env.write_text(ORIGINAL, encoding="utf-8")
    monkeypatch.setattr(config_router, "_env_file_paths", lambda: (env, example))
    return env


def _admin(gate):
    app.dependency_overrides[gate] = lambda: AgentIdentity.for_role(
        agent_id="DebugAgent", role="admin", is_human=True
    )


# ── 純函式 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("ch", BREAKS)
def test_every_line_boundary_is_caught(ch):
    assert breaks_env_line(f"a{ch}b")
    assert not safe_env_value(f"a{ch}b")


@pytest.mark.parametrize("value", QUOTED)
def test_values_starting_with_a_quote_are_refused(value):
    assert not safe_env_value(value)


@pytest.mark.parametrize("value", REREAD)
def test_values_read_back_differently_are_refused(value):
    assert not safe_env_value(value)


@pytest.mark.parametrize("value", ["# a", " # a", "#", "## a", "#\u8aaa\u660e"])
def test_values_read_as_a_comment_are_refused(value):
    """重開時會被當成 ``鍵=  # 說明`` 的註解：存檔成功卻不生效，不如不收."""
    assert not safe_env_value(value)


def test_values_that_cannot_be_written_as_utf8_are_refused():
    assert not safe_env_value(LONE_SURROGATE)


@pytest.mark.parametrize(
    "value",
    ["plain-value with spaces=and equals", "sub\\folder\\name", "ab'c", "p@ss#1", "#abc",
     " spaces around ", "\ttab\t", "a\u3000b", ""],
)
def test_ordinary_values_are_allowed(value):
    assert safe_env_value(value)


@pytest.mark.parametrize(
    "name", ["all-MiniLM-L6-v2", "intfloat/multilingual-e5-base", "BAAI/bge-m3"]
)
def test_model_names_are_allowed(name):
    assert safe_model_name(name)


@pytest.mark.parametrize("name", BAD_MODEL_NAMES)
def test_odd_model_names_are_refused(name):
    assert not safe_model_name(name)


# ── 設定精靈 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize(
    "bad", [*(f"value{ch}{SECRET_LINE}" for ch in BREAKS), *QUOTED, *REREAD]
)
def test_setup_service_refuses_and_writes_nothing(env_file, field, bad):
    values = {"dispatch_token": "fine-token-value", field: bad}
    with pytest.raises(ValueError, match=field):
        SetupService(env_file_path=str(env_file)).apply(**values)
    assert env_file.read_text(encoding="utf-8") == ORIGINAL


@pytest.mark.parametrize("name", [n for n in BAD_MODEL_NAMES if n])
def test_setup_service_refuses_odd_model_names(env_file, name):
    with pytest.raises(ValueError, match="embedding_model"):
        SetupService(env_file_path=str(env_file)).apply(embedding_model=name)
    assert env_file.read_text(encoding="utf-8") == ORIGINAL


@pytest.mark.parametrize(
    "body",
    [
        {"dispatch_token": f"tok-123\n{SECRET_LINE}"},
        {"dispatch_token": f"'tok' {SECRET_LINE}"},
        {"dispatch_token": f"tok\u2028{SECRET_LINE}"},
        {"embedding_model": "x\\' TOUKA_CONFIG_DIR=/attacker/dir #"},
    ],
)
def test_setup_endpoint_refuses_an_injected_setting(env_file, monkeypatch, body):
    """請求模型就擋下：不會先拿去記憶工作者評估換模型。"""
    evaluated: list[str] = []
    monkeypatch.setattr(
        embedding_service, "model_change_requires_confirmation",
        lambda m: evaluated.append(m) or False,
    )
    _admin(require_admin)
    app.dependency_overrides[get_setup_service] = lambda: SetupService(
        env_file_path=str(env_file)
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/admin/setup/apply", json=body)
    assert resp.status_code == 422
    assert evaluated == []
    assert env_file.read_text(encoding="utf-8") == ORIGINAL


# ── 設定頁 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "settings",
    [
        {"TAVILY_API_KEY": f"v\n{SECRET_LINE}"},
        {"TAVILY_API_KEY": "v\rX=1"},
        {"TAVILY_API_KEY": "v\0"},
        {"TAVILY_API_KEY": f"tok\u2028{SECRET_LINE}"},
        {"TAVILY_API_KEY": f"'tok' {SECRET_LINE}"},
        {"TAVILY_API_KEY": "abc$def"},
        {"TAVILY_API_KEY": "a #b"},
        {"TAVILY_API_KEY": "tok\u3000"},
        {"TAVILY_API_KEY": "\u00a0tok"},
        {"TAVILY_API_KEY\nTOUKA_AUTH_SECRET": "v"},
        {"export TAVILY_API_KEY": "v"},
        {"TAVILY_API_KEY ": "v"},
    ],
)
def test_config_env_refuses_unsafe_keys_and_values(env_for_config, settings):
    _admin(_require_config_role)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/config/env", json={"settings": settings})
    assert resp.status_code == 422
    assert env_for_config.read_text(encoding="utf-8") == ORIGINAL


def test_config_env_refuses_a_value_that_cannot_be_written(env_for_config):
    """以前設定頁先清空 .env 再寫，寫到一半丟錯就留下空檔（第 3 輪對抗式審查 S1）.

    請求模型擋下來、檔案不變。回應是 500 不是 422：框架的 422 回應會把收到的值原樣放回去，
    這個字元連回應都寫不出來（所有端點都一樣，不在這裡處理）。
    """
    _admin(_require_config_role)
    # json.dumps 把代理字元寫成跳脫序列送出，伺服器解開後才是那個字元
    body = json.dumps({"settings": {"TAVILY_API_KEY": LONE_SURROGATE}})
    headers = {"Content-Type": "application/json"}
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/config/env", content=body, headers=headers)
    assert resp.status_code in (422, 500)
    assert env_for_config.read_text(encoding="utf-8") == ORIGINAL


@pytest.mark.parametrize("line", ["export SOME_KEY=old", "SOME_KEY = old", "  SOME_KEY=old"])
def test_a_saved_key_replaces_the_line_however_it_was_written(line):
    """兩個讀者都認得的寫法就地換掉，不在檔尾多一行、把舊值留在檔裡."""
    merged = merge_env_text(f"A=1\n{line}\nB=2\n", {"SOME_KEY": "new"})
    assert merged == "A=1\nSOME_KEY=new\nB=2\n"


def test_a_masked_value_is_never_written():
    """畫面把遮罩原樣送回來時，檔案裡有的留著、沒有的也不寫進去."""
    assert merge_env_text("A=real\n", {"A": MASK, "NOT_YET": MASK}) == "A=real\n"


# ── 換嵌入模型 ───────────────────────────────────────────────────────


@pytest.mark.parametrize("name", [n for n in BAD_MODEL_NAMES if n])
def test_embedding_switch_refuses_odd_model_names(monkeypatch, name):
    """``set_key`` 用單引號寫：兩個讀者對引號裡的反斜線讀法不同，只收模型名稱字元。"""
    called: list[str] = []
    monkeypatch.setattr(embedding_service, "switch_model", lambda m, **_k: called.append(m))
    _admin(require_admin)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/admin/setup/embedding/switch", json={"model": name, "force": True})
    assert resp.status_code == 422
    assert called == []


@pytest.mark.parametrize("name", [n for n in BAD_MODEL_NAMES if n])
def test_apply_switch_refuses_odd_model_names_too(monkeypatch, tmp_path, name):
    env = tmp_path / ".env"
    env.write_text(ORIGINAL, encoding="utf-8")
    monkeypatch.setattr(embedding_service, "resolve_env_file_path", lambda: env)
    with pytest.raises(ValueError, match="model name"):
        embedding_service.apply_switch(name)
    assert env.read_text(encoding="utf-8") == ORIGINAL
