"""路由驗證等級表的守衛（ADR-0352 PR 2a）.

列舉正式 app 的路由：會改東西的都要列在 ``step_up_routes.ROUTE_LEVELS``；表裡沒有對不到的鍵；
每個 API 路由與 WebSocket 的第一個依賴是驗證閘；當下驗證的路由不能收表單；公開的路由不收人類
的登入卡；端點裡升級的五個確實呼叫 ``require_fresh_now``。
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

import pytest
from fastapi import params
from fastapi.routing import APIRoute, APIWebSocketRoute
from src.main import app
from src.routers.auth import get_current_user, get_current_user_session
from src.services.authorization_gateway import require_fresh_verification, step_up_gate
from src.services.identity_router import (
    get_optional_identity,
    get_presented_identity,
    get_verified_identity,
)
from src.utils.step_up_routes import (
    MUTATING_METHODS,
    ROUTE_LEVELS,
    SELF_ONLY_ROUTES,
    UPGRADES_IN_ENDPOINT,
    StepUpLevel,
    level_for,
    route_key,
)

if TYPE_CHECKING:
    from fastapi.dependencies.models import Dependant

# Starlette 自己的文件路由，不是 APIRoute，不經閘道
_DOC_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
_HUMAN_AUTH = {
    get_verified_identity, get_optional_identity, get_current_user, get_current_user_session,
}


def _api_routes() -> list[APIRoute | APIWebSocketRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute | APIWebSocketRoute)]


def _endpoints_by_key() -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    for route in _api_routes():
        found.setdefault(route_key(route.endpoint), set()).add(id(route.endpoint))
    return found


def _calls(dependant: Dependant) -> list[object]:
    out: list[object] = []
    for dep in dependant.dependencies:
        out.append(dep.call)
        out.extend(_calls(dep))
    return out


def _has_form(dependant: Dependant) -> bool:
    if any(isinstance(f.field_info, params.Form | params.File) for f in dependant.body_params):
        return True
    return any(_has_form(dep) for dep in dependant.dependencies)


def test_every_mutating_route_is_listed():
    missing = sorted(
        f"{method} {route.path} → {route_key(route.endpoint)}"
        for route in _api_routes()
        if isinstance(route, APIRoute)
        for method in route.methods & MUTATING_METHODS
        if route_key(route.endpoint) not in ROUTE_LEVELS
    )
    assert missing == []


def test_every_listed_key_matches_exactly_one_endpoint():
    found = _endpoints_by_key()
    assert sorted(set(ROUTE_LEVELS) - set(found)) == []
    assert sorted(k for k, ids in found.items() if len(ids) > 1) == []
    assert set(ROUTE_LEVELS) >= UPGRADES_IN_ENDPOINT
    assert set(ROUTE_LEVELS) >= SELF_ONLY_ROUTES


def test_self_only_routes_are_exactly_the_ones_that_touch_only_the_caller():
    """「只影響自己」不受 D6 限制；多放一個就讓沒打開的帳號繞過（PR 2a D6）。"""
    assert {key.removeprefix("src.routers.") for key in SELF_ONLY_ROUTES} == {
        "auth.change_password", "auth.export_my_data", "auth.clear_my_data",
        "auth.update_me", "auth.upload_avatar", "auth.remove_avatar",
    }


def test_self_is_only_used_by_the_step_up_router():
    for key, level in ROUTE_LEVELS.items():
        if level is StepUpLevel.SELF:
            assert key.startswith("src.routers.step_up."), key
    step_up_keys = {k for k in _endpoints_by_key() if k.startswith("src.routers.step_up.")}
    assert step_up_keys
    assert all(ROUTE_LEVELS.get(k) is StepUpLevel.SELF for k in step_up_keys)


def test_upgrades_are_action_in_the_table_and_call_require_fresh_now():
    for key in UPGRADES_IN_ENDPOINT:
        assert ROUTE_LEVELS[key] is StepUpLevel.ACTION, key
        route = next(r for r in _api_routes() if route_key(r.endpoint) == key)
        assert "require_fresh_now(" in inspect.getsource(route.endpoint), key


def test_only_upgrade_endpoints_verify_again_inside():
    """閘道已經用掉 ``FRESH`` 路由的票；端點自己再驗一次會找不到票（PR 2a D7）。"""
    offenders = []
    for route in _api_routes():
        key = route_key(route.endpoint)
        if key in UPGRADES_IN_ENDPOINT or ROUTE_LEVELS.get(key) is StepUpLevel.SELF:
            continue
        source = inspect.getsource(route.endpoint)
        in_deps = isinstance(route, APIRoute) and require_fresh_verification in _calls(
            route.dependant
        )
        if in_deps or "require_fresh_now(" in source or "require_fresh_verification" in source:
            offenders.append(key)
    assert offenders == []


def test_fresh_routes_take_no_form_or_file():
    offenders = [
        route.path
        for route in _api_routes()
        if isinstance(route, APIRoute)
        and ROUTE_LEVELS.get(route_key(route.endpoint)) is StepUpLevel.FRESH
        and _has_form(route.dependant)
    ]
    assert offenders == []


def test_public_routes_do_not_take_a_human_login():
    offenders = [
        route.path
        for route in _api_routes()
        if ROUTE_LEVELS.get(route_key(route.endpoint)) is StepUpLevel.PUBLIC
        and _HUMAN_AUTH & set(_calls(route.dependant))
    ]
    assert offenders == []


def test_only_the_model_list_reads_a_card_that_may_be_missing():
    """這個依賴沒帶卡也放行：用在別的端點就等於公開，要先在公開清單登記（ADR-0034 修訂）."""
    users = {
        (route.path.removeprefix("/v1"), ROUTE_LEVELS.get(route_key(route.endpoint)))
        for route in _api_routes()
        if get_presented_identity in _calls(route.dependant)
    }
    # ``models.py`` 自己的清單端點和 ``proxy.py`` 的同路徑，不在等級表裡
    assert {path for path, _ in users} == {"/models", "/models/search", "/models/{model_id}"}
    assert {level for _, level in users} == {StepUpLevel.PUBLIC, None}


def test_every_api_route_runs_the_gate_first():
    for route in _api_routes():
        assert route.dependant.dependencies, route.path
        assert route.dependant.dependencies[0].call is step_up_gate, route.path
    others = {getattr(r, "path", None) for r in app.routes if r not in _api_routes()}
    assert others == _DOC_PATHS


def _key_for(method: str, path: str) -> str:
    for route in _api_routes():
        if route.path == path and (
            isinstance(route, APIWebSocketRoute) or method in route.methods
        ):
            return route_key(route.endpoint)
    pytest.fail(f"no route {method} {path}")


@pytest.mark.parametrize(
    ("method", "path", "level"),
    [
        ("POST", "/messages", StepUpLevel.ACTION),
        ("POST", "/v1/chat/completions", StepUpLevel.ACTION),
        ("POST", "/autonomy", StepUpLevel.FRESH),
        ("PUT", "/hooks", StepUpLevel.FRESH),
        ("POST", "/terminal/approve/{exec_id}", StepUpLevel.FRESH),
        ("POST", "/ui/sessions/{session_id}/stop", StepUpLevel.NONE),
        ("POST", "/ui/sessions/{session_id}/commands/{execution_id}/stop", StepUpLevel.NONE),
        ("GET", "/ui/sessions/{session_id}/commands", StepUpLevel.VIEW),
        ("GET", "/ui/sessions/{session_id}/waiting", StepUpLevel.VIEW),  # ADR-0374
        # 刪對話也會刪掉這份清單：兩條路要一樣新
        ("DELETE", "/ui/sessions/{session_id}/waiting", StepUpLevel.ACTION),
        ("GET", "/ui/sessions/{session_id}/earlier-messages", StepUpLevel.VIEW),  # ADR-0302 修訂
        ("GET", "/ui/sessions/{session_id}/photos/{message_ref}", StepUpLevel.VIEW),  # ADR-0277
        ("GET", "/ui/sessions/{session_id}/away-permit", StepUpLevel.VIEW),
        ("POST", "/ui/sessions/{session_id}/away-permit", StepUpLevel.FRESH),
        ("DELETE", "/ui/sessions/{session_id}/away-permit", StepUpLevel.NONE),
        ("POST", "/ui/sessions/{session_id}/manual", StepUpLevel.NONE),
        ("POST", "/local-bridge/folders/souls", StepUpLevel.FRESH),
        ("POST", "/local-bridge/folders/souls/remove", StepUpLevel.NONE),
        # ADR-0357：刪授權是往嚴的方向，不必驗證；看照預設
        ("DELETE", "/ui/projects/{project_id}/review-grants/{grant_id}", StepUpLevel.NONE),
        ("GET", "/ui/projects/{project_id}/review-grants", StepUpLevel.VIEW),
        # ADR-0403：收起來、放回之後回的是整頁筆記，和看那一頁同一級
        ("GET", "/ui/soul-notes/{soul}", StepUpLevel.VIEW),
        ("POST", "/ui/soul-notes/{soul}/{fact_id}", StepUpLevel.VIEW),
        ("GET", "/auth/me", StepUpLevel.NONE),
        ("GET", "/v1/system/restore/status", StepUpLevel.NONE),
        ("GET", "/models", StepUpLevel.PUBLIC),
        ("GET", "/v1/users/{user_id}/avatar", StepUpLevel.PUBLIC),
        ("POST", "/v1/internal/dispatch/callback", StepUpLevel.PUBLIC),
        ("GET", "/auth/step-up/status", StepUpLevel.SELF),
        ("POST", "/ui/sessions/{session_id}", StepUpLevel.ACTION),
        # ADR-0367：按「繼續」會開始一輪，和送聊天同級
        ("POST", "/ui/sessions/{session_id}/continue", StepUpLevel.ACTION),
        ("POST", "/heartbeat/schedules", StepUpLevel.FRESH),
        ("POST", "/heartbeat/schedules/confirm", StepUpLevel.FRESH),
        ("GET", "/ui/sessions", StepUpLevel.VIEW),
        ("GET", "/v1/stats/approvals", StepUpLevel.VIEW),  # ADR-0355：只讀統計，預設等級
    ],
)
def test_real_app_paths_map_to_the_expected_level(method, path, level):
    assert level_for(method, _key_for(method, path)) is level


def test_unlisted_get_is_view_and_unlisted_mutation_is_none():
    assert level_for("GET", "src.nowhere.f") is StepUpLevel.VIEW
    assert level_for("post", "src.nowhere.f") is None
