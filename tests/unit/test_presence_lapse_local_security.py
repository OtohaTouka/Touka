"""降級後在使用者電腦上不開始新程式（ADR-0366）：看輸出、停止照常，小幫手視窗的核准也不算.

用真的通道、真的章、真的執行器（``tests.support.local_turn``）；小幫手是假的外殼，不啟動任何程式。
降級靠把這一輪時鐘的最後一次操作往回撥，不 patch 時間。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from src.services import human_voice
from src.services import local_execution as execution_module
from src.services.hooks.stopping import stop_baseline
from src.services.local_execution import PRESENCE_LAPSED_RUN
from src.services.rhythm_service import rhythm_service
from src.utils.presence import TURN_PRESENCE

from tests.support.local_turn import FOLDER, PLAIN, SESSION, Program, local_rig
from tests.support.presence import lapse

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async def noted(*_which: Any) -> None:
        return None

    monkeypatch.setattr(human_voice, "remember_spoken", noted)
    async with local_rig(tmp_path, monkeypatch) as made:
        made.ctx |= stop_baseline(SESSION)
        yield made
    rhythm_service.reload_all()


def _must_not_read_the_mode(*_args: Any, **_kwargs: Any) -> Any:
    pytest.fail("a run after the hour must be refused before the mode is read")


@pytest.mark.parametrize("mode", ["YOLO", "Auto", "Manual"])
async def test_a_run_after_the_hour_is_refused_before_the_mode_is_read(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(execution_module, "_person_present", _must_not_read_the_mode)
    monkeypatch.setattr(execution_module, "local_review_for", _must_not_read_the_mode)
    lapse(rig.ctx[TURN_PRESENCE])
    assert await rig.run(mode=mode) == PRESENCE_LAPSED_RUN
    assert rig.helper.named("run") == []


async def test_after_the_hour_looking_and_stopping_still_work(rig: LocalRig) -> None:
    rig.helper.program = Program(running=True)
    assert "still running" in await rig.run()
    run = f"run-{len(rig.helper.named('run'))}"
    lapse(rig.ctx[TURN_PRESENCE])
    assert "still running" in await rig.call({"action": "result", "run": run})
    assert "confirmed" in await rig.call({"action": "stop", "run": run})
    assert rig.helper.program.running is False


async def test_a_helper_approval_after_the_hour_does_not_start_it(rig: LocalRig) -> None:
    """要人在小幫手視窗按的：等的時候到了 1 小時，按了也不開始（``_decide`` 回 GONE）."""
    rig.helper.before_confirm = lambda: lapse(rig.ctx[TURN_PRESENCE])
    await rig.call({"action": "run", "folder": FOLDER, "command": PLAIN}, mode="Manual")
    assert rig.helper.answers == [False]


async def test_a_helper_approval_within_the_hour_starts_it(rig: LocalRig) -> None:
    await rig.call({"action": "run", "folder": FOLDER, "command": PLAIN}, mode="Manual")
    assert rig.helper.answers == [True]
