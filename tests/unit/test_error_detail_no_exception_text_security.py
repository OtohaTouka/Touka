"""錯誤回應不帶程式的例外原文（第 4 批，禁令 23）：原文只進伺服器的紀錄.

例外原文裡可能有絕對路徑、設定內容或像金鑰的字串。前半用語法樹看整個 ``ToukaProxy/src``：
``except … as e`` 裡丟出的錯誤，參數不能用到 ``e``（含 f-string、``str(e)``、先存進變數再用）；
直接回傳、加進清單、經小函式組的掃不到。後半實際呼叫幾處，確認回應沒有原文、紀錄裡有。
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import src.routers.debug as debug_router
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import bots, group_settings, observability
from src.services import proxy_service
from src.services.identity_router import get_verified_identity

SRC = Path(__file__).resolve().parents[2] / "ToukaProxy" / "src"
RAISERS = {"ToukaException", "raise_error", "HTTPException"}
# 帶的是我們自己寫的固定代碼或說明，不是例外原文；加一條要寫理由
ALLOWED = {
    # 圖片來源、專案檔案與 git 的失敗原因：我們自己的例外類別上的固定代碼
    ("routers/avatar.py", "reason=exc.reason"),
    ("routers/project_files.py", "reason=exc.reason"),
    ("routers/project_git.py", "reason=exc.reason"),
    ("routers/project_git.py", "state=exc.state"),
    # 網址安全檢查的說明：utils/ssrf_guard 寫的固定句子
    (
        "routers/connections.py",
        "detail_override=f\"連線 '{c.name or c.id}' 的網址未通過安全檢查：{exc}\"",
    ),
    # 設定精靈的欄位說明：setup_service 寫的，只有欄位名、沒有值
    ("routers/setup.py", "detail_override=str(e)"),
}
LEAK = "leak-sanctuary/data/vault/core_memory.db"


def _uses(node: ast.AST, names: set[str]) -> bool:
    return any(isinstance(part, ast.Name) and part.id in names for part in ast.walk(node))


def _exception_text_in_errors(source: str) -> list[str]:
    """``except … as e`` 裡丟出的錯誤，哪幾個參數用到 ``e`` 或由它組成的變數."""
    found: list[str] = []
    for handler in ast.walk(ast.parse(source)):
        if not (isinstance(handler, ast.ExceptHandler) and handler.name):
            continue
        names = {handler.name}
        for node in ast.walk(handler):
            if isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr) and node.value:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if _uses(node.value, names):
                    names |= {t.id for t in targets if isinstance(t, ast.Name)}
        for call in ast.walk(handler):
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in RAISERS:
                parts = [*call.args, *call.keywords]
                found += [ast.unparse(part) for part in parts if _uses(part, names)]
    return found


@pytest.mark.parametrize("use", [
    "raise ToukaException(C, error_output=str(e)) from e",
    "raise ToukaException(C, renamed=str(e)) from e",
    "raise ToukaException(C, detail_override=f'failed: {e!s}') from e",
    "raise ToukaException(C, info={'why': e.args}) from e",
    "raise_error(C, repr(e))",
    "raise exceptions.HTTPException(500, str(e))",
    "text = f'failed: {e}'\n    raise ToukaException(C, text)",
    "if (text := str(e)):\n        raise ToukaException(C, text)",
])
def test_the_check_itself_finds_every_way_to_write_it(use):
    assert _exception_text_in_errors(f"try:\n    f()\nexcept Exception as e:\n    {use}\n")


def test_the_check_itself_allows_a_plain_error_code():
    source = "try:\n    f()\nexcept OSError as e:\n    log(e)\n    raise ToukaException(C) from e\n"
    assert _exception_text_in_errors(source) == []


def test_no_error_response_carries_the_text_of_an_exception():
    found = {
        (path.relative_to(SRC).as_posix(), part)
        for path in SRC.rglob("*.py")
        for part in _exception_text_in_errors(path.read_text(encoding="utf-8-sig"))
    }
    assert found - ALLOWED == set()
    assert ALLOWED - found == set(), "用不到的允許項目要拿掉"


def test_the_old_field_name_is_gone():
    """前端沒有任何地方讀 ``error_output``；留著名字，下次又會有人把原文放進去."""
    users = [
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "error_output=" in path.read_text(encoding="utf-8-sig")
    ]
    assert users == []


# ── 實際呼叫：回應沒有原文，紀錄裡有 ─────────────────────────────────────


@pytest.fixture
def client(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING)
    app.dependency_overrides[get_verified_identity] = lambda: AgentIdentity.for_role(
        agent_id="Admin", role="admin", is_human=True
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _broken(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError(LEAK)


def test_saving_bots_reports_a_code_and_logs_the_reason(client, monkeypatch, caplog):
    monkeypatch.setattr(bots.bot_service, "read_for_page", _broken)
    resp = client.post("/v1/bots", json={"discord": [], "telegram": []})
    assert resp.json()["detail"]["code"] == ErrorCode.SYSTEM_ERROR.value
    assert LEAK not in resp.text
    assert LEAK in caplog.text


def test_saving_the_group_list_reports_a_code_and_logs_the_reason(
    client, monkeypatch, caplog, tmp_path
):
    monkeypatch.setattr(group_settings, "_get_whitelist_path", lambda: tmp_path / "list.json")
    monkeypatch.setattr(group_settings.resource_manager, "write_json", _broken)
    resp = client.post("/v1/group/whitelist", json={"ToukaSoul": {}})
    assert resp.json()["detail"]["code"] == ErrorCode.CONFIG_SAVE_FAILED.value
    assert LEAK not in resp.text
    assert LEAK in caplog.text


async def test_a_failed_chat_request_reports_a_code_and_logs_the_reason(monkeypatch, caplog):
    monkeypatch.setattr(proxy_service, "_refuse_old_home", AsyncMock())
    monkeypatch.setattr(proxy_service.pipeline, "execute", AsyncMock())
    monkeypatch.setattr(proxy_service, "dispatch_request", AsyncMock(side_effect=ValueError(LEAK)))
    with pytest.raises(ToukaException) as caught:
        await proxy_service._run_request("a request", {"incognito": True}, False)
    assert LEAK not in str(caught.value.detail)
    assert LEAK in caplog.text


def test_unreadable_system_logs_say_so_without_the_reason(
    client, monkeypatch, caplog, zone_data_root
):
    logs = zone_data_root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "system_status.log").write_text("x", encoding="utf-8")
    monkeypatch.setattr(observability.resource_manager, "read_file_text", _broken)
    resp = client.get("/v1/logs/recent")
    assert resp.json()["logs"] == ["Error reading logs."]
    assert LEAK in caplog.text


def test_a_failed_scorecard_reports_the_fixed_message(client, monkeypatch, caplog):
    monkeypatch.setattr(debug_router, "_scorecard_runner", AsyncMock())
    monkeypatch.setattr(debug_router, "run_scorecard", AsyncMock(side_effect=OSError(LEAK)))
    with client:  # 背景工作要和串流在同一個事件迴圈
        run = client.post("/v1/debug/scorecard/run", json={"model": "deepseek-chat"})
        stream = client.get(f"/v1/debug/scorecard/stream/{run.json()['job_id']}")
    assert ToukaException(ErrorCode.SYSTEM_ERROR).detail["message"] in stream.text
    assert LEAK not in stream.text
    assert LEAK in caplog.text
