"""跑程式的紀錄（ADR-0353 PR 4c-2）：先落盤才跑，重開後知道還有什麼沒收乾淨、哪些號碼用過。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from touka_local import fsops, run_records
from touka_local.errors import Refused
from touka_local.run_records import CAGE_RUNS_FILE, RUNS_FOLDER, CageRuns, RunLog

if TYPE_CHECKING:
    from pathlib import Path

ONE, TWO = "Touka.Cage." + "1" * 32, "Touka.Cage." + "2" * 32
LEASE, NEXT, LAST = "a" * 22, "b" * 22, "c" * 22


def _broken(*_args: object, **_more: object) -> None:
    raise OSError(28, "disk full")


# --- 還沒收乾淨的籠子 ---


def _runs(tmp_path: Path, *known: str) -> CageRuns:
    return CageRuns(tmp_path / CAGE_RUNS_FILE, lambda: known)


def test_a_cage_is_written_down_before_it_runs(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    assert runs.unsettled == frozenset()
    runs.add(ONE)
    assert runs.unsettled == {ONE}
    # 這時當機：重開還知道
    assert _runs(tmp_path).unsettled == {ONE}


def test_nothing_runs_when_it_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _runs(tmp_path)
    monkeypatch.setattr(run_records, "durable_write_text", _broken)
    with pytest.raises(OSError, match="disk full"):
        runs.add(ONE)
    assert runs.unsettled == frozenset()


def test_a_full_disk_does_not_keep_a_clean_cage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """籠子把磁碟寫滿，也不能讓小幫手一直不能用：記憶體先算數，之後再存。"""
    runs = _runs(tmp_path)
    runs.add(ONE)
    with monkeypatch.context() as patched:
        patched.setattr(run_records, "durable_write_text", _broken)
        runs.settle([ONE])
        assert runs.unsettled == frozenset()
        assert _runs(tmp_path).unsettled == {ONE}
        runs.save_again()
    runs.save_again()
    assert _runs(tmp_path).unsettled == frozenset()


def test_saving_again_only_when_needed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = _runs(tmp_path)
    runs.add(ONE)
    monkeypatch.setattr(run_records, "durable_write_text", _broken)
    runs.save_again()
    assert runs.unsettled == {ONE}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"v":1,"station":false}',
        '{"v":2,"station":false,"cages":[]}',
        '{"v":1,"station":0,"cages":[]}',
        '{"v":1,"station":false,"cages":["Other.App"]}',
        '{"v":1,"station":false,"cages":[1]}',
    ],
)
def test_what_cannot_be_read_means_every_cage(tmp_path: Path, text: str) -> None:
    (tmp_path / CAGE_RUNS_FILE).write_text(text, encoding="utf-8")
    runs = _runs(tmp_path, ONE, TWO)
    assert runs.unsettled == {ONE, TWO}
    # 也不知道那一條是不是我們加的：當成是，不然會一直留到登出
    assert runs.station
    runs.settle([ONE, TWO])
    assert _runs(tmp_path, ONE).unsettled == frozenset()


def test_the_entry_on_the_screen_is_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = _runs(tmp_path)
    runs.note_station(added=True)
    assert _runs(tmp_path).station
    with monkeypatch.context() as patched:
        patched.setattr(run_records, "durable_write_text", _broken)
        runs.note_station(added=False)
        assert not runs.station
        with pytest.raises(OSError, match="disk full"):
            runs.note_station(added=True)
        assert not runs.station
    runs.save_again()
    assert not _runs(tmp_path).station


# --- 跑過什麼 ---


def _start(log: RunLog, number: str, lease: str = LEASE, run: str = "r1") -> None:
    log.start(lease, number, run, {"command": "echo 中文 \U0001f600", "folder": "games"})


def _rows(tmp_path: Path, lease: str = LEASE) -> list[dict[str, object]]:
    file = tmp_path / RUNS_FOLDER / f"{lease}.jsonl"
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


def _log(tmp_path: Path, now: float = 1.8e9) -> RunLog:
    return RunLog(tmp_path / RUNS_FOLDER, wall=lambda: now)


def test_a_run_leaves_two_lines(tmp_path: Path) -> None:
    log = _log(tmp_path)
    _start(log, "n1")
    log.end("r1", code=3, why="ended")
    first, second = _rows(tmp_path)
    assert first == {
        "is": "start",
        "run": "r1",
        "number": "n1",
        "at": 1.8e9,
        "command": "echo 中文 \U0001f600",
        "folder": "games",
    }
    assert second == {"is": "end", "run": "r1", "at": 1.8e9, "code": 3, "why": "ended"}


def test_a_number_works_once_also_after_a_restart(tmp_path: Path) -> None:
    _start(_log(tmp_path), "n1")
    log = _log(tmp_path)
    with pytest.raises(Refused) as caught:
        _start(log, "n1", run="r2")
    assert caught.value.code == "run_repeated"
    _start(log, "n2", run="r2")


def test_a_run_cut_short_by_a_restart_is_closed(tmp_path: Path) -> None:
    _start(_log(tmp_path), "n1")
    _start(_log(tmp_path), "n2", run="r2")
    ends = [row for row in _rows(tmp_path) if row["is"] == "end"]
    assert ends == [{"is": "end", "run": "r1", "at": 1.8e9, "code": None, "why": "restarted"}]


def test_a_run_that_ends_under_the_next_lease_is_closed_in_its_own_log(tmp_path: Path) -> None:
    log = _log(tmp_path)
    _start(log, "n1")
    _start(log, "n1", lease=NEXT, run="r2")
    log.end("r1", code=1, why="paused")
    log.end("r2", code=0, why="ended")
    assert [row["run"] for row in _rows(tmp_path)] == ["r1", "r1"]
    assert [row["run"] for row in _rows(tmp_path, NEXT)] == ["r2", "r2"]


def test_a_run_still_going_is_not_called_cut_short(tmp_path: Path) -> None:
    """同一次啟動裡換過租約又讀回來：還在跑的不是「重開時斷掉」。"""
    log = _log(tmp_path)
    _start(log, "n1")
    _start(log, "n1", lease=NEXT, run="r2")
    _start(log, "n2", run="r3")
    assert [row["is"] for row in _rows(tmp_path)] == ["start", "start"]


def test_half_a_line_does_not_swallow_the_next(tmp_path: Path) -> None:
    """寫到一半就斷電：那一筆沒有跑過。接著寫的那一筆要讀得回來，號碼才擋得住。"""
    _start(_log(tmp_path), "n1")
    file = tmp_path / RUNS_FOLDER / f"{LEASE}.jsonl"
    with file.open("ab") as handle:
        handle.write(b'{"is":"start","run":"r2","num')
    _start(_log(tmp_path), "n3", run="r3")
    log = _log(tmp_path)
    for number in ("n1", "n3"):
        with pytest.raises(Refused, match="run_repeated"):
            _start(log, number, run="r4")


@pytest.mark.parametrize(
    "line", [b"nonsense\n", b"[]\n", b'{"is":"start","run":"r9"}\n', b"\xff\n"]
)
def test_a_broken_line_in_the_middle_stops_this_lease(tmp_path: Path, line: bytes) -> None:
    _start(_log(tmp_path), "n1")
    file = tmp_path / RUNS_FOLDER / f"{LEASE}.jsonl"
    with file.open("ab") as handle:
        handle.write(line)
    log = _log(tmp_path)
    for _ in range(2):
        with pytest.raises(Refused) as caught:
            _start(log, "n2", run="r2")
        assert caught.value.code == "run_log_broken"
    # 重新開租約就有新的一份
    _start(log, "n2", lease=NEXT, run="r3")


def test_a_log_that_cannot_be_read_for_a_moment_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防毒占住一下：這件不跑，下一件再讀，不用重新開租約。"""
    _start(_log(tmp_path), "n1")
    log = _log(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(run_records, "whole_lines", _broken)
        with pytest.raises(OSError, match="disk full"):
            _start(log, "n2", run="r2")
    with pytest.raises(Refused, match="run_repeated"):
        _start(log, "n1", run="r3")
    _start(log, "n2", run="r3")


def test_nothing_runs_when_the_line_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _log(tmp_path)
    monkeypatch.setattr(run_records, "append_line", _broken)
    with pytest.raises(OSError, match="disk full"):
        _start(log, "n1")


def test_an_end_that_cannot_be_written_is_written_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """籠子把磁碟塞滿：真正的原因留著，有空間了再寫，不會變成「小幫手重開」。"""
    log = _log(tmp_path)
    _start(log, "n1")
    with monkeypatch.context() as patch:
        patch.setattr(run_records, "append_line", _broken)
        log.end("r1", code=1, why="stopped")
        log.save_again()
        # 換租約又讀回來，也不會另外補一筆
    _start(log, "n1", lease=NEXT, run="r2")
    assert [row["is"] for row in _rows(tmp_path)] == ["start"]
    _start(log, "n2", run="r3")
    log.save_again()
    log.save_again()
    ends = [row for row in _rows(tmp_path) if row["is"] == "end"]
    assert [(row["run"], row["why"]) for row in ends] == [("r1", "stopped")]


def test_one_file_that_is_taken_does_not_hold_up_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _log(tmp_path)
    _start(log, "n1")
    _start(log, "n1", lease=NEXT, run="r2")
    really = run_records.append_line

    def taken(file: Path, line: bytes) -> None:
        if LEASE in file.name:
            raise OSError(32, "in use")
        really(file, line)

    with monkeypatch.context() as patch:
        patch.setattr(run_records, "append_line", taken)
        log.end("r1", code=1, why="paused")
        log.end("r2", code=0, why="ended")
    assert [row["is"] for row in _rows(tmp_path)] == ["start"]
    assert [row["is"] for row in _rows(tmp_path, NEXT)] == ["start", "end"]
    log.save_again()
    assert [row["is"] for row in _rows(tmp_path)] == ["start", "end"]


def test_the_log_has_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_records, "MAX_LOG_BYTES", 300)
    log = _log(tmp_path)
    _start(log, "n1")
    with pytest.raises(Refused) as caught:
        for at in range(10):
            _start(log, f"m{at}", run=f"r{at + 2}")
    assert caught.value.code == "run_log_full"


def test_only_this_lease_and_the_one_before_are_kept(tmp_path: Path) -> None:
    log = _log(tmp_path)
    for lease in (LEASE, NEXT, LAST):
        _start(log, "n1", lease=lease, run=lease[0])
    assert sorted(p.stem for p in (tmp_path / RUNS_FOLDER).iterdir()) == [NEXT, LAST]


def test_going_back_to_a_lease_keeps_its_own_log(tmp_path: Path) -> None:
    """重開之後讀的是舊一點的那一份：清掉的不能是它自己，號碼才擋得住。"""
    log = _log(tmp_path)
    _start(log, "n1")
    folder = tmp_path / RUNS_FOLDER
    for lease in (NEXT, LAST):
        (folder / f"{lease}.jsonl").write_bytes(b"")
    with pytest.raises(Refused, match="run_repeated"):
        _start(_log(tmp_path), "n1", run="r2")
    with pytest.raises(Refused, match="run_repeated"):
        _start(_log(tmp_path), "n1", run="r3")


def test_an_end_that_cannot_be_written_is_not_the_end_of_the_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """程式已經停了：寫不進去只是少一行，重開時會補。"""
    log = _log(tmp_path)
    _start(log, "n1")
    monkeypatch.setattr(run_records, "append_line", _broken)
    log.end("r1", code=0, why="ended")


def test_the_longest_line_fits(tmp_path: Path) -> None:
    """最長的指令、全部要跳脫：下一行照樣接得上。"""
    log = _log(tmp_path)
    log.start(LEASE, "n1", "r1", {"command": "\U0001f600" * 4096, "path": "\u4e2d" * 1024})
    log.start(LEASE, "n2", "r2", {"command": '"' * 16384})
    assert len(_rows(tmp_path)) == 2
    assert max(map(len, fsops.whole_lines(tmp_path / RUNS_FOLDER / f"{LEASE}.jsonl"))) < 256 * 1024
