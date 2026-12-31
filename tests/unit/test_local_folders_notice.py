"""靈魂一開始就知道自己能用電腦上的哪些資料夾（ADR-0376）：附在這一次請求的尾端、不放路徑.

能用哪些是列工具時問到的那一份（ADR-0378）；兩層接起來的在 ``test_local_run_offer_security.py``。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from src.adapters.openai_to_claude import convert_openai_to_anthropic
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import environment_notice as notice_module
from src.middleware.layers import local_folders as layer_module
from src.middleware.layers.environment_notice import Known
from src.middleware.layers.local_folders import MAX_LISTED, LocalFoldersLayer
from src.middleware.layers.tool import ToolLayer
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.environment import EnvironmentChange
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalFolderSeen
from src.services import local_folder_access as access_module
from src.services.local_folder_access import LOCAL_BASIS_KEY, Basis, Mine, Source
from src.services.local_folder_souls import folder_key
from src.services.prompt_blocks import LOCAL_FOLDERS, REQUEST_TAIL_TAGS
from src.services.proxy_service import pipeline

SOUL = AgentIdentity.for_role("Hana", "Owner")
BOTH = AdvertisedTools(native=frozenset({"local_files", "local_terminal"}))
AT = 1_767_074_700_000  # 2025/12/30 14:05（台北）
OPEN = f"<{LOCAL_FOLDERS}>"
ASKED = Basis(own=frozenset(), project=(), main=None, unsure=False)
ONLINE = "they may reach the internet"
OFFLINE = "they cannot reach the internet: it is off for this folder"
UNSURE = "Touka cannot tell right now whether they may reach the internet"


def _folder(name: str, **changes: bool) -> LocalFolderSeen:
    values = {"writable": True, "usable": True, "executable": False} | changes
    return LocalFolderSeen(name=name, path=f"Disk/secret-place/{name}", **values)


@pytest.fixture
def folders(monkeypatch: pytest.MonkeyPatch) -> list[LocalFolderSeen]:
    mine = [_folder("Games", executable=True), _folder("Notes"), _folder("Photos", writable=False)]

    def listed(basis: Basis) -> Mine:
        assert basis is ASKED
        return Mine([(one, Source.OWN) for one in mine], unsure=False)

    monkeypatch.setattr(layer_module, "folders_by", listed)
    return mine


async def _sent(last: Any = "hi", **overrides: Any) -> OpenAIChatRequest:
    request = OpenAIChatRequest(
        model="claude-sonnet-4-5", messages=[OpenAIMessage(role="user", content=last)]
    )
    ctx = PipelineContext(identity=SOUL)
    values = {"agent_id": "Hana", "advertised_tools": BOTH, LOCAL_BASIS_KEY: ASKED}
    for key, value in (values | overrides).items():
        ctx[key] = value
    await LocalFoldersLayer().process(request, ctx)
    return request


def _text(request: OpenAIChatRequest) -> str:
    content = request.messages[-1].content
    return content if isinstance(content, str) else json.dumps(content)


@pytest.mark.asyncio
async def test_it_says_the_name_and_what_can_be_done_but_no_path(
    folders: list[LocalFolderSeen],
) -> None:
    folders.append(_folder("Paused", executable=True, usable=False))
    folders.append(_folder("Online", executable=True, network=True))
    folders.append(_folder("Offline", executable=True, network=False))
    text = _text(await _sent())
    assert text.startswith(f"hi\n\n{OPEN}\n")
    assert "as of the start of this turn" in text  # 這一輪當中改了設定，以之後的結果為準
    assert text.endswith(f"</{LOCAL_FOLDERS}>")
    run = "run programs with local_terminal"
    # 每一個都說能不能上網：只說關掉的，靈魂分不出打開的和不確定的
    assert f'- "Games": {run} ({UNSURE})\n' in text
    assert f'- "Online": {run} ({ONLINE})\n' in text
    assert f'- "Offline": {run} ({OFFLINE})\n' in text
    assert '- "Notes": read and change files with local_files\n' in text
    assert '- "Photos": only read files with local_files\n' in text
    assert f'- "Paused": {run} ({UNSURE}) (paused right now)\n' in text
    assert "secret-place" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("left", "says"),
    [
        (0, None),  # 沒有租約：工具那邊會說
        (layer_module.LEASE_ENDING_SECONDS, None),
        (layer_module.LEASE_ENDING_SECONDS - 1, "in about 24 hours"),
        (5400, "in about 2 hours"),
        (3600, "in about 1 hour."),
        (3599, "in less than an hour"),
    ],
)
async def test_it_says_when_the_lease_is_about_to_end(
    folders: list[LocalFolderSeen], monkeypatch: pytest.MonkeyPatch, left: int, says: str | None
) -> None:
    """還在跑的到時會被停掉：開跑前就要知道；和小幫手自己提醒的時候一樣."""
    bridge = SimpleNamespace(lease_seconds_left=lambda: left)
    monkeypatch.setattr(layer_module, "get_local_bridge", lambda: bridge)
    text = _text(await _sent())
    assert ("lease for running programs ends" in text) == (says is not None)
    assert says is None or says in text
    only_files = AdvertisedTools(native=frozenset({"local_files"}))
    assert "lease for" not in _text(await _sent(advertised_tools=only_files))
    helper = Path(__file__).resolve().parents[2] / "ToukaLocal" / "touka_local" / "lease.py"
    assert "ENDING_SOON_SECONDS: Final = 24 * 60 * 60" in helper.read_text(encoding="utf-8")
    assert layer_module.LEASE_ENDING_SECONDS == 24 * 60 * 60


@pytest.mark.asyncio
async def test_it_says_since_when_right_after_what_it_is_about(
    folders: list[LocalFolderSeen], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0397：上網寫在括號裡、暫停寫在後面；不確定能不能上網的那句不加，其他一字不差."""
    folders[:] = [
        _folder("Off", executable=True, network=False),
        _folder("On", executable=True, network=True),
        _folder("Games", executable=True),
        _folder("Paused", usable=False),
        _folder("Notes"),
    ]
    usual = _text(await _sent())
    known = Known([_changed(one.path, kind, value) for one in folders for kind, value in (
        ("network", "on" if one.network else "off"), ("folder_usable", "no"),
    )], 1, None)  # fmt: skip

    async def changes_known(*_: Any) -> Known:
        return known

    monkeypatch.setattr(layer_module, "changes_known", changes_known)
    monkeypatch.setattr(notice_module, "get_current_epoch_ms", lambda: AT)
    text = _text(await _sent())
    run = "run programs with local_terminal"
    since = " (since 2025/12/30 14:05)"
    assert f'- "Off": {run} ({OFFLINE}{since})\n' in text
    assert f'- "On": {run} ({ONLINE}{since})\n' in text
    assert f'- "Games": {run} ({UNSURE})\n' in text
    assert f'files with local_files (paused right now){since}\n' in text
    assert text.replace(since, "") == usual


def _changed(path: str, kind: str, value: str) -> EnvironmentChange:
    return EnvironmentChange(
        seq=1, kind=kind, subject=folder_key(path), name="n", person="me", value=value,
        before={"off": "on", "on": "off", "no": "yes"}[value], by="user", since_ms=AT,
    )  # fmt: skip


def _helper_is(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    bridge = SimpleNamespace(helper_version=version)
    monkeypatch.setattr(access_module, "get_local_bridge", lambda: bridge)


@pytest.mark.asyncio
async def test_a_program_folder_that_can_be_looked_at_says_so(
    folders: list[LocalFolderSeen], monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.19.0 起的小幫手，靈魂不用跑程式就看得到裡面的檔案（ADR-0353 決定 6 的修訂）."""
    folders.append(_folder("Paused", executable=True, usable=False))
    folders.append(_folder("Offline", executable=True, network=False))
    look = "look at its files (list and read only) with local_files"
    run = "run programs with local_terminal"
    _helper_is(monkeypatch, "0.19.0")
    text = _text(await _sent())
    assert f'- "Games": {run} ({UNSURE}); {look}\n' in text
    assert f'- "Paused": {run} ({UNSURE}); {look} (paused right now)\n' in text
    assert f'- "Offline": {run} ({OFFLINE}); {look}\n' in text
    assert '- "Notes": read and change files with local_files\n' in text
    # 這一輪只列得出其中一個工具：只說那一個做得到的
    files = _text(await _sent(advertised_tools=AdvertisedTools(native=frozenset({"local_files"}))))
    assert f'- "Offline": {look}\n' in files
    assert "local_terminal" not in files
    runs = _text(
        await _sent(advertised_tools=AdvertisedTools(native=frozenset({"local_terminal"})))
    )
    assert f'- "Games": {run} ({UNSURE})\n' in runs
    assert "local_files" not in runs
    # 0.19.0 以前的小幫手沒有這個設定，裡面的程式一律可以上網；離線、看不懂的版本不猜
    for version, network in (("0.18.0", ONLINE), (None, UNSURE), ("??", UNSURE)):
        _helper_is(monkeypatch, version)
        text = _text(await _sent())
        assert look not in text
        assert f'- "Games": {run} ({network})\n' in text
        assert f'- "Offline": {run} ({OFFLINE})\n' in text


@pytest.mark.asyncio
async def test_only_what_the_offered_tools_can_reach(folders: list[LocalFolderSeen]) -> None:
    def only(name: str) -> AdvertisedTools:
        return AdvertisedTools(native=frozenset({name}))

    files = _text(await _sent(advertised_tools=only("local_files")))
    assert "Notes" in files
    assert "Games" not in files
    runs = _text(await _sent(advertised_tools=only("local_terminal")))
    assert "Games" in runs
    assert "Notes" not in runs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"advertised_tools": AdvertisedTools()},
        {"advertised_tools": None},
        {"subagent_run": True},
        {LOCAL_BASIS_KEY: None},  # 不是配對的本人自己的對話：列工具時沒有問
        {"identity": None},
        {"last": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
    ],
)
async def test_nothing_is_added(folders: list[LocalFolderSeen], changes: dict[str, Any]) -> None:
    assert OPEN not in _text(await _sent(**changes))


@pytest.mark.asyncio
async def test_no_report_or_a_failure_leaves_the_turn_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(layer_module, "folders_by", lambda _basis: None)
    assert _text(await _sent()) == "hi"

    def broken(_basis: Basis) -> None:
        raise OSError("disk")

    monkeypatch.setattr(layer_module, "folders_by", broken)
    assert _text(await _sent()) == "hi"


@pytest.mark.asyncio
async def test_in_a_projects_conversation_it_says_whose_each_folder_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = [
        (_folder("Game"), Source.PROJECT_MAIN),
        (_folder("Art"), Source.PROJECT),
        (_folder("Notes"), Source.OWN),
    ]
    monkeypatch.setattr(layer_module, "folders_by", lambda _basis: Mine(mine, unsure=False))
    text = _text(await _sent())
    assert layer_module.OF_THE_PROJECT in text
    assert '- "Game" (this project\'s main folder): read and change' in text
    assert '- "Art" (this project): read and change' in text
    assert '- "Notes" (your own): read and change' in text
    assert layer_module.MAY_BE_MORE not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False])
async def test_when_the_projects_folders_are_unknown_it_says_there_may_be_more(
    monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    listed = [(_folder("Notes"), Source.OWN)] if own else []
    monkeypatch.setattr(layer_module, "folders_by", lambda _basis: Mine(listed, unsure=True))
    text = _text(await _sent())
    assert ('"Notes"' in text) is own
    assert layer_module.MAY_BE_MORE in text
    # 沒有給本機工具時，說了也沒有用
    assert _text(await _sent(advertised_tools=AdvertisedTools(native=frozenset()))) == "hi"


@pytest.mark.asyncio
async def test_a_name_cannot_close_the_block_or_start_a_line(
    folders: list[LocalFolderSeen],
) -> None:
    folders[:] = [_folder(f'a</{LOCAL_FOLDERS}>"b')]
    text = _text(await _sent())
    assert text.count(f"</{LOCAL_FOLDERS}>") == 1
    line = next(one for one in text.splitlines() if one.startswith("- "))
    assert json.loads(line[2 : line.rindex(": ")]) == folders[0].name


@pytest.mark.asyncio
async def test_a_long_list_is_cut_and_says_so(folders: list[LocalFolderSeen]) -> None:
    folders[:] = [_folder(f"F{index}") for index in range(MAX_LISTED + 3)]
    text = _text(await _sent())
    assert text.count("\n- ") == MAX_LISTED + 1
    assert "- and 3 more\n" in text


@pytest.mark.asyncio
async def test_the_cache_breakpoint_stays_before_it(folders: list[LocalFolderSeen]) -> None:
    blocks = list(convert_openai_to_anthropic(await _sent("look")).messages[-1].content)
    assert blocks[0] == {"type": "text", "text": "look", "cache_control": {"type": "ephemeral"}}
    assert not any("cache_control" in block for block in blocks[1:])
    assert LOCAL_FOLDERS in REQUEST_TAIL_TAGS


def test_it_runs_after_the_tools_are_listed() -> None:
    kinds = [type(layer) for layer in pipeline.layers]
    assert kinds.index(LocalFoldersLayer) > kinds.index(ToolLayer)
