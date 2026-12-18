"""找程式用的系統呼叫，在真的 Windows 上跑（ADR-0353 PR 4c-2）。

只有測試自己開的一個普通子程序會被結束；其他的只看。
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from touka_local.cage_sweep_api import WindowsSweepApi

if TYPE_CHECKING:
    from collections.abc import Iterator

    from touka_local.cage_sweep import Seen


@pytest.fixture(scope="module")
def api() -> WindowsSweepApi:
    return WindowsSweepApi()


@pytest.fixture
def child() -> Iterator[subprocess.Popen[bytes]]:
    running = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        yield running
    finally:
        running.kill()
        running.wait()


def _find(api: WindowsSweepApi, pid: int) -> Seen:
    (found,) = [seen for seen in api.processes() if seen.pid == pid]
    return found


def test_every_process_is_listed_with_its_name(api: WindowsSweepApi) -> None:
    me = _find(api, os.getpid())
    assert me.name.casefold().startswith("python")
    assert len(api.processes()) > 20


def test_an_ordinary_program_is_not_in_a_cage(api: WindowsSweepApi) -> None:
    assert api.container_of(_find(api, os.getpid())) == ""


def test_a_number_that_was_used_again_is_not_touched(
    api: WindowsSweepApi, child: subprocess.Popen[bytes]
) -> None:
    seen = _find(api, child.pid)
    other = seen._replace(started=seen.started + 1)
    assert api.container_of(other) is None
    api.end(other)
    assert child.poll() is None


def test_a_program_is_ended(api: WindowsSweepApi, child: subprocess.Popen[bytes]) -> None:
    seen = _find(api, child.pid)
    api.end(seen)
    assert child.wait(timeout=30) == 1


def test_a_cage_that_never_ran_leaves_no_trace(api: WindowsSweepApi) -> None:
    assert api.trace("S-1-15-2-1-2-3-4-5-6-7") is False


def test_what_windows_cannot_answer_is_not_a_no(api: WindowsSweepApi) -> None:
    """名稱不對、上層不存在：不能當成「都沒了」。"""
    assert api.trace("no\\such\\place") is None
    assert api.trace("") is not False


def test_a_cage_that_is_running_leaves_one(api: WindowsSweepApi) -> None:
    """開始功能表、搜尋這些本來就在籠子裡跑：看得到權杖的，一定看得到資料夾。"""
    running = {sid for seen in api.processes() if (sid := api.container_of(seen))}
    assert all(sid.startswith("S-1-15-2-") for sid in running)
    missing = [sid for sid in running if api.trace(sid) is not True]
    # 剛好在中間結束的，再看一次就不在清單上
    again = {sid for seen in api.processes() if (sid := api.container_of(seen))}
    assert not [sid for sid in missing if sid in again]
