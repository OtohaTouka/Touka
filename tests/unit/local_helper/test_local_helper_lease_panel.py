"""主視窗的租約區（ADR-0353 PR 3c-2）：系統匣叫出的確認框、收回、租約列。

要真的 Tk，只在 Windows 跑（和 test_local_helper_real_windows.py 一樣）。
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest
from touka_local.display import DisplayScale
from touka_local.lease import (
    LEASE_EXPOSED,
    LEASE_FILE,
    LEASE_NO_CONTACT,
    REASON_STOPPED,
    START_TICKET_SECONDS,
    AccountUnknown,
    LeaseBook,
    LeaseSources,
)
from touka_local.presence import NativeDialogs
from touka_local.touka_folder import FOLDER_OPEN, FOLDER_UNCHECKED
from touka_local.view import (
    LEASE_CONFIRM_TITLE,
    TRAY_LEASE_LABEL,
    lease_confirm_text,
    lease_revoke_pending_text,
    lease_status_text,
    refusal_text,
)

if sys.platform == "win32":
    import tkinter
    from tkinter import ttk

    from touka_local import lease_panel as panel_module
    from touka_local.lease_panel import LeasePanel

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

T0 = 1_800_000_000


class Clock:
    def __init__(self) -> None:
        self.wall = float(T0)
        self.mono = 100.0

    def tick(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds


class Panel:
    """租約區和它用到的東西，加上一個假的確認框。"""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.said: list[str] = []
        # 停程式的那一刻，租約是不是還開著；畫面上說的程式狀況
        self.steps: list[bool] = []
        self.programs = ""
        self.dialogs = NativeDialogs()
        self.problem: str | None = None
        self.mark: str | None = "a" * 64
        self.unknown: str | None = None
        self.folders: list[tuple[str, bool]] = []
        self.names: list[str] | None = ["OPENAI_API_KEY"]
        # 按「開始租約」當場看 Touka 資料夾的結果
        self.seen: str | None = None
        self.looks = 0
        # 確認框：記下怎麼問的，開著的時候做一件事，再回答
        self.asked: list[tuple[str, str, dict[str, Any]]] = []
        self.meanwhile: Callable[[], object] = lambda: None
        self.answer = True
        self.lease = LeaseBook(
            tmp_path / LEASE_FILE,
            LeaseSources(
                pairing=lambda: "fp", account_of=self._account, problem=lambda: self.problem
            ),
            wall=lambda: self.clock.wall,
            mono=lambda: self.clock.mono,
        )
        self.lease.load()
        self.root = tkinter.Tk()
        frame = ttk.Frame(self.root)
        frame.pack()
        self.panel = LeasePanel(
            frame,
            root=self.root,
            display=DisplayScale(),
            lease=self.lease,
            dialogs=self.dialogs,
            say=self.said.append,
            folders=lambda: self.folders,
            variables=lambda: self.names,
            stop=lambda: self.steps.append(self.lease.status() is not None),
            programs=lambda: self.programs,
            look_now=self._look_now,
            wrap=740,
        )

    def _look_now(self) -> str | None:
        self.looks += 1
        return self.seen

    def _account(self) -> str | None:
        if self.unknown is not None:
            raise AccountUnknown(self.unknown)
        return self.mark

    def ask(self, title: str, text: str, **options: Any) -> bool:
        assert self.dialogs.active, "確認框要記在 NativeDialogs 裡"
        self.asked.append((title, text, options))
        self.meanwhile()
        return self.answer


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    made = Panel(tmp_path)
    monkeypatch.setattr(panel_module.messagebox, "askokcancel", made.ask)
    try:
        yield made
    finally:
        made.root.destroy()


def test_confirming_starts_the_lease(setup) -> None:
    setup.folders = [("Work/run", True, False)]
    setup.panel.ask_to_start()
    assert setup.lease.status() is not None
    title, text, options = setup.asked[0]
    assert title == LEASE_CONFIRM_TITLE
    assert "7 天" in title
    listed = [("Work/run", True, False)]
    assert text == lease_confirm_text(listed, ["OPENAI_API_KEY"], replacing=False)
    assert "OPENAI_API_KEY" in text
    assert options["parent"] is setup.root
    assert "7 天" in setup.said[-1]
    setup.panel.tick()
    assert str(setup.panel._revoke.cget("state")) == "normal"


def test_enter_cancels(setup) -> None:
    """想按「全部停止」點錯一格的人，看到框就按 Enter：不能變成開 7 天（對抗式 DEV-A）。"""
    setup.panel.ask_to_start()
    assert setup.asked[0][2]["default"] == "cancel"


def test_cancelling_never_asks_for_a_lease(setup, monkeypatch) -> None:
    setup.answer = False
    started: list[object] = []
    monkeypatch.setattr(setup.lease, "start_lease", started.append)
    setup.panel.ask_to_start()
    assert len(setup.asked) == 1
    assert started == []
    assert setup.said == []


def test_a_lease_that_cannot_start_says_why_without_asking(setup) -> None:
    setup.problem = LEASE_EXPOSED
    setup.panel.ask_to_start()
    setup.problem = None
    setup.unknown = LEASE_NO_CONTACT
    setup.panel.ask_to_start()
    assert setup.asked == []
    assert refusal_text(LEASE_EXPOSED) in setup.said[0]
    assert refusal_text(LEASE_NO_CONTACT) in setup.said[1]


def test_another_open_dialog_keeps_it_from_stacking(setup) -> None:
    with setup.dialogs.showing():
        setup.panel.ask_to_start()
    assert setup.asked == []
    assert setup.looks == 0


def test_the_touka_folder_is_checked_on_the_spot(setup) -> None:
    """存著的結果還是「沒問題」，當場看到太寬（或讀不到）就不問、不開（ADR-0353 PR 4a）。"""
    setup.seen = FOLDER_OPEN
    setup.panel.ask_to_start()
    assert setup.asked == []
    assert setup.lease.status() is None
    assert refusal_text(FOLDER_OPEN) in setup.said[0]
    setup.seen = None
    setup.panel.ask_to_start()
    assert setup.lease.status() is not None


def test_other_reasons_are_said_before_the_folder(setup) -> None:
    # 沒連上 Touka 時還不知道資料在哪裡，「還在檢查」會讓人白等
    setup.seen = FOLDER_UNCHECKED
    setup.problem = LEASE_NO_CONTACT
    setup.panel.ask_to_start()
    assert refusal_text(LEASE_NO_CONTACT) in setup.said[0]


@pytest.mark.parametrize(
    ("meanwhile", "code"),
    [
        (lambda made: made.lease.end_now(REASON_STOPPED), "lease_changed"),
        (lambda made: setattr(made, "mark", "b" * 64), "lease_changed"),
        (lambda made: setattr(made, "problem", LEASE_EXPOSED), LEASE_EXPOSED),
        (lambda made: made.clock.tick(START_TICKET_SECONDS + 1), "lease_late"),
    ],
)
def test_what_happens_while_it_is_open_counts(setup, meanwhile, code) -> None:
    setup.meanwhile = lambda: meanwhile(setup)
    setup.panel.ask_to_start()
    assert setup.lease.status() is None
    assert refusal_text(code) in setup.said[-1]


def test_starting_again_says_it_replaces_the_old_one(setup) -> None:
    setup.panel.ask_to_start()
    first = setup.lease.report()
    setup.clock.tick(60)
    setup.panel.ask_to_start()
    second = setup.lease.report()
    assert setup.asked[1][1] == lease_confirm_text([], ["OPENAI_API_KEY"], replacing=True)
    assert first is not None
    assert second is not None
    assert second[0] != first[0]


def test_revoking_works_with_a_dialog_open(setup) -> None:
    setup.panel.ask_to_start()
    setup.panel.tick()
    with setup.dialogs.showing():
        setup.panel._revoke.invoke()
    assert setup.lease.status() is None
    assert setup.said[-1] == "租約收回了。"


def test_revoking_stops_the_programs_first(setup) -> None:
    """收回要寫檔、可能要等：停程式不等它（ADR-0353 PR 4c-2）。"""
    setup.panel.ask_to_start()
    setup.panel.tick()
    setup.panel._revoke.invoke()
    assert setup.steps == [True]
    assert setup.lease.status() is None


def test_what_runs_is_said_next_to_the_lease(setup) -> None:
    setup.programs = "靈魂的程式正在跑：2 個。"
    setup.panel.tick()
    text = setup.panel._lease_label.cget("text")
    assert text == f"{lease_status_text(None)}\n靈魂的程式正在跑：2 個。"


def test_without_a_lease_there_is_nothing_to_revoke(setup) -> None:
    setup.panel.tick()
    text = setup.panel._lease_label.cget("text")
    assert text == lease_status_text(None)
    assert f"「{TRAY_LEASE_LABEL}」" in text, "說得出在哪裡開"
    assert str(setup.panel._revoke.cget("state")) == "disabled"


def test_an_unreadable_lease_file_is_named_and_can_be_revoked(setup, monkeypatch) -> None:
    """讀不到租約檔：說「讀不到」不是「存不進去」；收回可以按，刪不掉就照實說（DEV-B 第 2 輪）。"""
    monkeypatch.setattr(setup.lease, "unreadable", lambda: True)
    monkeypatch.setattr(setup.lease, "write_problem", lambda: "where-the-lease-file-is")
    setup.panel.tick()
    text = setup.panel._lease_label.cget("text")
    assert "租約檔讀不到" in text
    assert TRAY_LEASE_LABEL not in text, "這時開不了"
    assert "where-the-lease-file-is" in text
    assert str(setup.panel._revoke.cget("state")) == "normal"
    setup.panel._revoke.invoke()
    assert setup.said[-1] == lease_revoke_pending_text("where-the-lease-file-is", unreadable=True)


def test_a_revoke_whose_end_record_is_not_saved_says_so(setup, monkeypatch) -> None:
    """讀得到租約檔、但結束紀錄存不進去也刪不掉：說「存不進去」不是「讀不到」（DEV-B 第 3 輪）。"""
    setup.panel.ask_to_start()
    setup.panel.tick()
    monkeypatch.setattr(setup.lease, "unreadable", lambda: False)
    monkeypatch.setattr(setup.lease, "write_problem", lambda: "where-the-lease-file-is")
    setup.panel._revoke.invoke()
    assert setup.said[-1] == lease_revoke_pending_text("where-the-lease-file-is", unreadable=False)
