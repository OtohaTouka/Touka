"""子代理完整結果的存放（ADR-0359）：位置、誰讀得到、無痕、上限與清理.

結果欄只放最後 4000 字，全文另外存，派它的靈魂用編號一段段讀。全在 sandbox，不讀 data/。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from src import main as main_module
from src.models.identity import AgentIdentity
from src.services import subagent_outputs as so
from src.services.agent_reset.primitives import RETAINED_STORES
from src.services.gdpr_export_service import EXPORT_EXCLUDED
from src.services.resource_manager import resource_manager

if TYPE_CHECKING:
    from collections.abc import Iterator

_DAY = 24 * 3600
TEXT = "子代理的完整結果"


@pytest.fixture(autouse=True)
def _fresh_store() -> Iterator[None]:
    """測試沙盒整個 session 共用：每個測試前後都清空."""
    resource_manager.remove_dir(so._outputs_dir(), missing_ok=True)
    so.reset_for_test()
    yield
    resource_manager.remove_dir(so._outputs_dir(), missing_ok=True)
    so.reset_for_test()


def _soul(agent_id: str = "DebugAgent") -> AgentIdentity:
    return AgentIdentity.for_role(agent_id=agent_id, role="Debugger")


def _files() -> list[str]:
    return [rel for rel, _size, _mtime in resource_manager.stat_files(so._outputs_dir())]


def _later(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    now = so.get_current_epoch()
    monkeypatch.setattr(so, "get_current_epoch", lambda: now + seconds)


# --- 位置與誰讀得到 ---------------------------------------------------------- #


async def test_the_file_is_in_system_temp_and_its_name_hides_the_id() -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=False)

    folder = so._outputs_dir().as_posix()
    assert folder == resource_manager.get_temp_path("subagent_outputs").replace("\\", "/")
    drive = resource_manager.agent_drive(_soul())
    assert drive is not None
    (name,) = _files()
    assert output_id not in name
    assert len(name) == len("0" * 64 + ".json")


async def test_only_the_soul_that_dispatched_it_can_read_it() -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=False)
    hidden_id = await so.save_output(_soul(), TEXT, incognito=True)

    for one in (output_id, hidden_id):
        assert await so.load_output(_soul("OtherAgent"), one) is None
        found = await so.load_output(_soul("debugagent"), one)  # 靈魂編號不分大小寫（ADR-0324）
        assert found is not None
        assert found.text == TEXT
    assert await so.load_output(_soul(), output_id.swapcase()) is None


async def test_every_save_gets_its_own_unguessable_id() -> None:
    ids = {await so.save_output(_soul(), TEXT, incognito=True) for _ in range(5)}
    assert len(ids) == 5
    assert all(len(one) >= 20 for one in ids)


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "..\\x", "x" * 300, "\0"])
async def test_odd_ids_find_nothing_and_never_leave_the_folder(bad: str) -> None:
    await so.save_output(_soul(), TEXT, incognito=False)
    assert await so.load_output(_soul(), bad) is None
    assert so._output_path(_soul(), bad).parent == so._outputs_dir()


@pytest.mark.parametrize("content", ["{", "[]", '{"text": 3, "total_chars": 1}', '{"text": "x"}'])
async def test_a_file_that_makes_no_sense_counts_as_missing(content: str) -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=False)
    resource_manager.write_file_text(so._output_path(_soul(), output_id), content)
    assert await so.load_output(_soul(), output_id) is None


# --- 無痕：只放記憶體 -------------------------------------------------------- #


async def test_incognito_never_touches_the_disk() -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=True)
    assert not resource_manager.exists(so._outputs_dir())
    found = await so.load_output(_soul(), output_id)
    assert found is not None
    assert found.text == TEXT


async def test_incognito_is_forgotten_after_two_hours(monkeypatch: pytest.MonkeyPatch) -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=True)
    _later(monkeypatch, so.MEMORY_KEEP_SECONDS - 60)
    assert await so.load_output(_soul(), output_id) is not None
    _later(monkeypatch, 120)
    assert await so.load_output(_soul(), output_id) is None
    assert so._memory == {}


async def test_only_the_newest_incognito_outputs_stay_in_memory() -> None:
    ids = [
        await so.save_output(_soul(), f"{TEXT}{n}", incognito=True)
        for n in range(so.MEMORY_KEEP + 2)
    ]
    found = [await so.load_output(_soul(), one) is not None for one in ids]
    assert found == [False, False] + [True] * so.MEMORY_KEEP


# --- 上限 -------------------------------------------------------------------- #


@pytest.mark.parametrize("incognito", [False, True])
async def test_a_huge_text_keeps_both_ends_and_says_what_was_left_out(incognito: bool) -> None:
    text = "頭" * so.MAX_OUTPUT_CHARS + "尾" * 10
    output_id = await so.save_output(_soul(), text, incognito=incognito)

    found = await so.load_output(_soul(), output_id)
    assert found is not None
    half = so.MAX_OUTPUT_CHARS // 2
    assert found.total_chars == len(text)
    assert found.text.startswith(text[:half])
    assert found.text.endswith(text[-half:])
    middle = found.text[half:-half]
    assert 0 < len(middle) < 100
    assert str(len(text) - so.MAX_OUTPUT_CHARS) in middle


async def test_a_text_at_the_limit_is_kept_as_is() -> None:
    text = "字" * so.MAX_OUTPUT_CHARS
    output_id = await so.save_output(_soul(), text, incognito=False)
    found = await so.load_output(_soul(), output_id)
    assert found is not None
    assert (found.text, found.total_chars) == (text, len(text))


# --- 保留 7 天：啟動、存、讀時清 --------------------------------------------- #


async def test_files_are_kept_for_seven_days(monkeypatch: pytest.MonkeyPatch) -> None:
    output_id = await so.save_output(_soul(), TEXT, incognito=False)
    _later(monkeypatch, 6 * _DAY)
    assert so.prune_expired_outputs() == 0
    assert await so.load_output(_soul(), output_id) is not None
    _later(monkeypatch, 2 * _DAY)
    assert so.prune_expired_outputs() == 1
    assert _files() == []


async def test_saving_and_reading_prune_on_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    await so.save_output(_soul(), TEXT, incognito=False)
    (stale,) = _files()
    _later(monkeypatch, 8 * _DAY)
    await so.save_output(_soul(), TEXT, incognito=False)
    (fresh,) = _files()
    assert fresh != stale  # 存的時候清掉舊的

    assert await so.load_output(_soul(), "missing") is None  # 假時鐘已經往後撥：剛寫的也過期
    assert _files() == []


def test_prune_only_looks_at_the_top_level_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert so.prune_expired_outputs() == 0
    assert not resource_manager.exists(so._outputs_dir())
    resource_manager.write_json(so._outputs_dir() / "keep" / "nested.json", {})
    _later(monkeypatch, 8 * _DAY)
    assert so.prune_expired_outputs() == 0
    assert _files() == ["keep/nested.json"]


async def test_a_failing_prune_does_not_lose_the_output(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: Any, **_kw: Any) -> list[Any]:
        raise OSError

    monkeypatch.setattr(resource_manager, "stat_files", _boom)
    output_id = await so.save_output(_soul(), TEXT, incognito=False)
    assert await so.load_output(_soul(), output_id) is not None


STARTUP_PRUNES = ["prune_expired_results", "prune_expired_outputs", "prune_expired_runs"]


@pytest.mark.parametrize("failing", STARTUP_PRUNES)
def test_startup_prunes_all_even_if_one_fails(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    calls: list[str] = []

    def _record(name: str) -> int:
        calls.append(name)
        if name == failing:
            raise OSError
        return 0

    for name in STARTUP_PRUNES:
        monkeypatch.setattr(main_module, name, lambda name=name: _record(name))
    with TestClient(main_module.app):
        pass
    assert calls == STARTUP_PRUNES


# --- 重置與匯出照實列出 ------------------------------------------------------ #


@pytest.mark.parametrize("store", ["subagent_outputs", "subagent_runs"])
def test_reset_and_export_say_the_records_are_kept(store: str) -> None:
    assert "7" in dict(RETAINED_STORES)[store]
    assert any(item.startswith(store) for item in EXPORT_EXCLUDED)
