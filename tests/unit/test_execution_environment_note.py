"""靈魂知道自己的指令有哪些程式可用、套件怎麼裝（ADR-0388）.

``<execution_environment>`` 只在這一輪真的有指令工具、這台的執行器能用時出現；內容固定，只講
``execute_command``，提到的程式、Python 版本與等待天數都對到映像（``ToukaProxy/Dockerfile``）。
程式在隔離裡真的能用，由 ``tests/docker/executor_check.py`` 在 CI 的執行器裡驗。全程不連網、
不讀真資料。
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import yaml
from src.middleware.layers.tool import ToolLayer
from src.sandbox_kernel.spec import DEFAULT_BLOCK_PORTS
from src.services.isolation.status import isolation_monitor
from src.services.project_place import PROJECT_ELSEWHERE
from src.services.prompt_blocks import (
    EXECUTION_ENVIRONMENT,
    STABLE_SYSTEM_TAGS,
    VOLATILE_SYSTEM_TAGS,
    build_execution_environment,
)
from src.utils.isolation_policy import LOCAL_TERMINAL_TOOL
from src.utils.token_estimator import estimate_tokens

from tests.support.isolation import pinned_snapshot
from tests.unit.test_approval_context import _layer_ctx, _perm, _system_of
from tests.unit.test_uv_dependency_cooldown import COOLDOWN_DAYS

if TYPE_CHECKING:
    from src.utils.isolation_policy import IsolationLevel

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = (ROOT / "ToukaProxy" / "Dockerfile").read_text(encoding="utf-8")
BLOCK = build_execution_environment()
SAID = " ".join(BLOCK.split())  # 換行換成空白，比對句子用
COMMANDS = ["execute_command", "read"]
# 每一輪都帶（有快取）：加字之前先想值不值得。350 → 470：不能等人打字、網頁開不到、關著的埠，
# 原本都是撞到才知道，一次失敗的指令就超過這些字（第 371 項）
MAX_TOKENS = 470
# 說明裡列的每一樣是映像的哪個套件帶來的；從別的映像複製的寫成 COPY 那一行的來源
CAME_FROM = {
    "git": "git",
    "gcc": "gcc",
    "g++": "g++",
    "make": "make",
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "cairo": "libcairo2",
    "fc-match": "fontconfig",
    "the Noto CJK fonts": "fonts-noto-cjk",
    "uv": "COPY --from=uv-runtime",
    "node": "COPY --from=node-runtime",
    "npm": "COPY --from=node-runtime",
}


async def _round(
    ctx: Any,
    *,
    allowed: list[str] | None = None,
    client_tools: list[dict[str, Any]] | None = None,
    model: str = "some-soul",
) -> SimpleNamespace:
    """跑一次 ToolLayer，回這一輪要送出去的請求."""
    request = SimpleNamespace(
        tools=client_tools, project_id=None, ide_context=None, system=None, model=model,
        messages=[{"role": "user", "content": "hi"}],
    )
    permissions = _perm(COMMANDS if allowed is None else allowed)
    with patch("src.middleware.layers.tool.permission_service", permissions):
        await ToolLayer().process(request, ctx)
    return request


async def _system(ctx: Any, **options: Any) -> str:
    return _system_of(await _round(ctx, **options))


@pytest.fixture
def in_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot("executor"))


# ── 什麼時候出現 ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "fields",
    [
        {"resumable_stream": True, "ui_authorized": True, "is_toukasoul": True},
        {"subagent_run": True, "auth_level": "Auto"},
        {"heartbeat_run": True, "is_toukasoul": True},
        {"resumable_stream": True, "incognito": True},
    ],
    ids=["web", "subagent", "heartbeat", "incognito"],
)
@pytest.mark.usefixtures("in_executor")
async def test_a_turn_that_can_run_commands_is_told_once(fields: dict[str, Any]) -> None:
    allowed = [*COMMANDS, "write"]
    text = await _system(_layer_ctx(subagent_project_commands=True, **fields), allowed=allowed)
    assert text.count(BLOCK) == text.count(f"<{EXECUTION_ENVIRONMENT}>") == 1


@pytest.mark.parametrize("level", ["none", "landlock"])
async def test_without_an_executor_nothing_is_said(
    monkeypatch: pytest.MonkeyPatch, level: IsolationLevel
) -> None:
    """直接在 Windows 上跑、或只有檔案隔離時，指令不在那個容器裡，說了就是錯的."""
    monkeypatch.setattr(isolation_monitor, "snapshot", lambda: pinned_snapshot(level))
    assert EXECUTION_ENVIRONMENT not in await _system(_layer_ctx(resumable_stream=True))


@pytest.mark.usefixtures("in_executor")
async def test_a_turn_without_the_command_tool_is_not_told() -> None:
    text = await _system(_layer_ctx(resumable_stream=True), allowed=["read"])
    assert "<approval_context>" in text  # 正向對照：這一輪有列工具
    assert EXECUTION_ENVIRONMENT not in text


@pytest.mark.usefixtures("in_executor")
async def test_a_client_tool_with_the_same_name_does_not_count() -> None:
    """用戶端自帶的同名工具在它自己那邊跑，不在這個容器裡."""
    schema = {
        "type": "function",
        "function": {"name": "execute_command", "description": "x", "parameters": {}},
    }
    text = await _system(_layer_ctx(resumable_stream=True), client_tools=[schema])
    assert "<approval_context>" in text
    assert EXECUTION_ENVIRONMENT not in text


@pytest.mark.usefixtures("in_executor")
async def test_a_project_on_the_users_computer_is_not_told() -> None:
    """那種專案的程式由小幫手在使用者的電腦上跑（ADR-0378）."""
    here = await _system(_layer_ctx(resumable_stream=True, **{PROJECT_ELSEWHERE: False}))
    elsewhere = await _system(_layer_ctx(resumable_stream=True, **{PROJECT_ELSEWHERE: True}))
    assert BLOCK in here
    assert EXECUTION_ENVIRONMENT not in elsewhere


@pytest.mark.usefixtures("in_executor")
async def test_a_group_round_is_not_told() -> None:
    text = await _system(_layer_ctx(resumable_stream=True), model="ToukaGroup")
    assert EXECUTION_ENVIRONMENT not in text


@pytest.mark.usefixtures("in_executor")
async def test_it_speaks_only_for_the_command_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一輪還有在使用者電腦上跑程式的工具時，不能讓靈魂以為那邊也有這些程式."""
    offered = "src.middleware.layers.tool.local_availability"
    monkeypatch.setattr(offered, lambda *_a, **_k: "offered")
    request = await _round(
        _layer_ctx(resumable_stream=True), allowed=[*COMMANDS, LOCAL_TERMINAL_TOOL]
    )
    listed = {tool["function"]["name"] for tool in request.tools}
    assert {"execute_command", LOCAL_TERMINAL_TOOL} <= listed
    assert BLOCK in _system_of(request)
    assert "This is about execute_command only: it runs in Touka's Linux container" in SAID
    assert "run programs on the user's own computer have none of this" in SAID
    # 內容固定，那個工具不一定有列：不寫名字，免得它去叫一個這一輪沒有的工具
    assert LOCAL_TERMINAL_TOOL not in BLOCK


# ── 說的和映像一致 ─────────────────────────────────────────────────────────────


def test_the_block_is_short_plain_english() -> None:
    assert BLOCK.isascii()
    assert estimate_tokens(BLOCK, "claude-opus-4-8") <= MAX_TOKENS


def test_every_program_it_names_is_in_the_image() -> None:
    named = re.search(r"Already there: Python (\d+\.\d+),\s+(.+?)\.\n", BLOCK, re.DOTALL)
    assert named is not None
    version, listed = named.groups()
    assert re.search(rf"(?m)^FROM python:{re.escape(version)}-slim", DOCKERFILE)
    programs = re.split(r",\s+|\s+and\s+", " ".join(listed.split()))
    assert set(programs) == set(CAME_FROM)
    joined = re.sub(r"\\\r?\n\s*", " ", DOCKERFILE)
    installed = {
        package
        for packages in re.findall(r"apt-get install -y --no-install-recommends (.+?) &&", joined)
        for package in packages.split()
    }
    for source in CAME_FROM.values():
        assert source in installed or f"\n{source} " in DOCKERFILE, source


def test_the_closed_ports_are_the_real_ones() -> None:
    named = re.search(r"Ports ([\d, ]+), and a few more", SAID)
    assert named is not None
    ports = {int(port) for port in named.group(1).split(", ")}
    assert ports == set(DEFAULT_BLOCK_PORTS)
    suggested = re.search(r"for example (\d+)", SAID)
    assert suggested is not None and int(suggested.group(1)) not in ports


def test_what_it_says_is_missing_is_missing() -> None:
    """沒有 pytest（測試工具不進映像）；執行器沒有對外開埠，使用者的瀏覽器連不到."""
    assert "pytest is not installed" in SAID and "pytest" not in CAME_FROM
    assert "uv sync --locked --no-dev" in DOCKERFILE
    dev = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(one.startswith("pytest~") for one in dev["dependency-groups"]["dev"])
    assert not any(one.startswith("pytest") for one in dev["project"].get("dependencies", ()))
    assert "The user's browser cannot open a web server you start here" in SAID
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "ports" not in compose["services"]["touka-executor"]


def test_the_waiting_days_match_the_image() -> None:
    assert re.findall(r"(\d+) days", BLOCK) == [str(COOLDOWN_DAYS)] * 2
    assert f'exclude-newer = "{COOLDOWN_DAYS} days"' in BLOCK


def test_it_leads_to_the_way_that_waits() -> None:
    """``python -m venv`` 帶的 pip 沒有 3 天的預設：教的裝法是 uv，也照實說那個 pip 沒有."""
    assert "uv venv, then uv pip install <packages>, then .venv/bin/python." in SAID
    assert "The pip that python -m venv makes does not, so prefer uv." in SAID


def test_it_teaches_both_uv_commands_to_leave_a_lock_file_alone() -> None:
    """別人的 ``uv.lock`` 沒寫天數：``uv sync``、``uv run`` 不加旗標都會改寫它，版本也會換."""
    assert "add --frozen to uv sync and uv run" in SAID
    assert "under [tool.uv] in pyproject.toml" in SAID  # 真的要改鎖檔時，兩邊寫同一個數字


def test_it_says_a_lock_file_does_not_wait() -> None:
    """照鎖檔裝的不等 3 天：剛上架的版本照裝，不能讓靈魂以為有保護."""
    assert "installs exactly what the lock says, however new" in SAID


def test_the_video_sheet_is_a_jpg() -> None:
    """實拍的畫面拼成 PNG 容易超過 ``read`` 一張的上限."""
    assert "one .jpg sheet" in SAID


def test_the_note_never_changes_between_turns() -> None:
    """歸「會變」組會讓 Claude 多切一個快取斷點（ADR-0316）."""
    assert EXECUTION_ENVIRONMENT in STABLE_SYSTEM_TAGS
    assert EXECUTION_ENVIRONMENT not in VOLATILE_SYSTEM_TAGS
