"""主視窗的租約區（ADR-0353 PR 3c-1）：驗證欄位怎麼展開與收起、開租約、登記、移除、重設。

要真的 Tk，只在 Windows 跑（和 test_local_helper_real_windows.py 一樣）。
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest
from touka_local.display import DisplayScale
from touka_local.helper_stepup import STEP_UP_FILE, STEP_UP_NEWER, HelperStepUp
from touka_local.lease import LEASE_FILE, LeaseBook, LeaseSources
from touka_local.presence import NativeDialogs
from touka_local.totp import TOTP_PERIOD_SECONDS, code_at, time_step
from touka_local.view import (
    LEASE_VERIFY_INTRO,
    STEP_UP_RESET_TEXT,
    lease_revoke_pending_text,
    refusal_text,
)

if sys.platform == "win32":
    import tkinter
    from tkinter import ttk

    from touka_local import lease_panel as panel_module
    from touka_local.lease_panel import (
        IDLE_COLLAPSE_SECONDS,
        MODE_LEASE,
        MODE_REGISTER,
        MODE_REMOVE,
        REGISTER_IDLE_SECONDS,
        LeasePanel,
    )

if TYPE_CHECKING:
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


class FakeProtector:
    def protect(self, data: bytes) -> bytes:
        return b"P" + data

    def unprotect(self, data: bytes) -> bytes:
        return data[1:]


class Panel:
    """租約區和它用到的東西。"""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.said: list[str] = []
        self.notified: list[str] = []
        self.dialogs = NativeDialogs()
        self.allowed = True
        self.stepup = HelperStepUp(
            tmp_path / STEP_UP_FILE,
            FakeProtector(),
            wall=lambda: self.clock.wall,
            mono=lambda: self.clock.mono,
        )
        self.stepup.load()
        self.lease = LeaseBook(
            tmp_path / LEASE_FILE,
            LeaseSources(
                pairing=lambda: "fp",
                enrollment_of=self.stepup.enrollment,
                allowed=lambda: self.allowed,
                consume=self.stepup.consume_proof,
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
            stepup=self.stepup,
            dialogs=self.dialogs,
            say=self.said.append,
            notify=self.notified.append,
            wall=lambda: self.clock.wall,
            mono=lambda: self.clock.mono,
            wrap=740,
        )
        self.secret = b""

    def type_code(self, code: str) -> None:
        self.panel._code.set(code)
        self.panel._confirm()

    def code(self, steps: int = 0) -> str:
        return code_at(self.secret, time_step(self.clock.wall) + steps)

    def register(self) -> None:
        self.panel._begin_register()
        assert self.panel._pending is not None
        self.secret = self.panel._pending.secret
        self.type_code(self.code())
        self.clock.tick(TOTP_PERIOD_SECONDS)


@pytest.fixture
def setup(tmp_path: Path):
    made = Panel(tmp_path)
    try:
        yield made
    finally:
        made.root.destroy()


def test_the_verify_field_starts_collapsed(setup) -> None:
    setup.panel.tick(hidden=False)
    setup.root.update()
    assert setup.panel.mode is None
    assert not setup.panel._code_area.winfo_ismapped()


def test_expanding_for_a_lease_shows_the_fixed_explanation(setup) -> None:
    setup.panel.expand_for_lease()
    setup.root.update()
    assert setup.panel.mode == MODE_LEASE
    assert setup.panel._code_area.winfo_ismapped()
    assert setup.panel._intro.cget("text") == LEASE_VERIFY_INTRO


def test_registering_shows_the_secret_once(setup) -> None:
    setup.panel._begin_register()
    setup.root.update()
    assert setup.panel.mode == MODE_REGISTER
    pending = setup.panel._pending
    assert pending is not None
    assert setup.panel._secret_text.get() == pending.shown
    setup.secret = pending.secret
    setup.type_code(setup.code())
    assert setup.stepup.status().registered is True
    assert setup.panel.mode is None
    assert setup.panel._secret_text.get() == ""
    assert setup.said[-1] == "已登記驗證碼 App。"


def test_a_lease_starts_after_the_code(setup) -> None:
    setup.register()
    setup.panel.expand_for_lease()
    setup.type_code(setup.code())
    status = setup.lease.status()
    assert status is not None
    assert setup.panel.mode is None
    setup.panel.tick(hidden=False)
    assert str(setup.panel._revoke.cget("state")) == "normal"


def test_a_wrong_code_keeps_the_field_open_and_empty(setup) -> None:
    setup.register()
    setup.panel.expand_for_lease()
    wrong = f"{(int(setup.code()) + 1) % 1_000_000:06d}"
    setup.type_code(wrong)
    assert setup.panel.mode == MODE_LEASE
    assert setup.panel._code.get() == ""
    assert setup.said[-1] == refusal_text("stepup_wrong")
    assert setup.lease.status() is None


def test_an_idle_field_collapses_and_forgets_the_secret(setup) -> None:
    setup.panel._begin_register()
    pending = setup.panel._pending
    assert pending is not None
    setup.clock.mono += IDLE_COLLAPSE_SECONDS
    setup.panel.tick(hidden=False)
    assert setup.panel.mode == "register", "登記時要在手機打金鑰，2 分鐘不收"
    setup.clock.mono += REGISTER_IDLE_SECONDS - IDLE_COLLAPSE_SECONDS
    setup.panel.tick(hidden=False)
    assert setup.panel.mode is None
    with pytest.raises(Exception, match="stepup_pending"):
        setup.stepup.register_totp(pending, code_at(pending.secret, time_step(setup.clock.wall)))


def test_the_lease_field_collapses_after_two_idle_minutes_but_typing_counts(setup) -> None:
    setup.panel.expand_for_lease()
    setup.clock.mono += IDLE_COLLAPSE_SECONDS - 1
    setup.root.deiconify()
    setup.panel._entry.focus_force()
    setup.root.update()
    setup.panel._entry.event_generate("<Key>", keysym="1", when="now")
    setup.clock.mono += 2
    setup.panel.tick(hidden=False)
    assert setup.panel.mode == "lease"
    setup.clock.mono += IDLE_COLLAPSE_SECONDS
    setup.panel.tick(hidden=False)
    assert setup.panel.mode is None


def test_registering_twice_still_registers(setup) -> None:
    """再按一次「登記」：畫面上的金鑰就是要登記的那一把（對抗式 DEV-B LOW-4）。"""
    setup.panel._begin_register()
    setup.panel._begin_register()
    pending = setup.panel._pending
    assert pending is not None
    assert setup.panel._secret_text.get() == pending.shown
    setup.type_code(code_at(pending.secret, time_step(setup.clock.wall)))
    assert setup.stepup.status().registered


def test_a_lease_that_cannot_start_does_not_use_up_the_code(setup) -> None:
    """開不了（例如被看見）時先擋下，這組碼還能用（對抗式 DEV-B LOW-5）。"""
    setup.register()
    setup.allowed = False
    setup.panel.expand_for_lease()
    code = setup.code()
    setup.type_code(code)
    assert setup.said[-1] == refusal_text("lease_unavailable")
    setup.allowed = True
    setup.panel.expand_for_lease()
    setup.type_code(code)
    assert setup.lease.status() is not None


def test_hiding_the_window_collapses_the_field(setup) -> None:
    setup.panel.expand_for_lease()
    setup.panel._code.set("12")
    setup.panel.tick(hidden=True)
    assert setup.panel.mode is None
    assert setup.panel._code.get() == ""


def test_revoking_needs_no_code_even_with_a_dialog_open(setup) -> None:
    setup.register()
    setup.panel.expand_for_lease()
    setup.type_code(setup.code())
    with setup.dialogs.showing():
        setup.panel._revoke.invoke()
    assert setup.lease.status() is None


def test_an_unreadable_lease_file_is_named_and_can_be_revoked(setup, monkeypatch) -> None:
    """讀不到租約檔：說「讀不到」不是「存不進去」；收回可以按，刪不掉就照實說（DEV-B 第 2 輪）。"""
    monkeypatch.setattr(setup.lease, "unreadable", lambda: True)
    monkeypatch.setattr(setup.lease, "write_problem", lambda: "where-the-lease-file-is")
    setup.panel.tick(hidden=False)
    text = setup.panel._lease_label.cget("text")
    assert "讀不到租約檔" in text
    assert "where-the-lease-file-is" in text
    assert str(setup.panel._revoke.cget("state")) == "normal"
    setup.panel._revoke.invoke()
    assert setup.said[-1] == lease_revoke_pending_text("where-the-lease-file-is", unreadable=True)


def test_a_revoke_whose_end_record_is_not_saved_says_so(setup, monkeypatch) -> None:
    """讀得到租約檔、但結束紀錄存不進去也刪不掉：說「存不進去」不是「讀不到」（DEV-B 第 3 輪）。"""
    setup.register()
    setup.panel.expand_for_lease()
    setup.type_code(setup.code())
    monkeypatch.setattr(setup.lease, "unreadable", lambda: False)
    monkeypatch.setattr(setup.lease, "write_problem", lambda: "where-the-lease-file-is")
    setup.panel._revoke.invoke()
    assert setup.said[-1] == lease_revoke_pending_text("where-the-lease-file-is", unreadable=False)


def test_removing_needs_a_code_and_ends_the_lease(setup) -> None:
    setup.register()
    setup.panel.expand_for_lease()
    setup.type_code(setup.code())
    setup.clock.tick(TOTP_PERIOD_SECONDS)
    setup.panel._begin_remove()
    assert setup.panel.mode == MODE_REMOVE
    setup.type_code(setup.code())
    assert setup.stepup.status().registered is False
    assert setup.lease.status() is None


def test_resetting_asks_first_and_leaves_a_trace(setup, monkeypatch) -> None:
    setup.register()
    seen_active: list[bool] = []

    def ask(*_args: object, **_kwargs: object) -> bool:
        seen_active.append(setup.dialogs.active)
        return True

    monkeypatch.setattr(panel_module.messagebox, "askokcancel", ask)
    setup.panel.tick(hidden=False)
    setup.panel._reset()
    assert seen_active == [True]
    assert setup.stepup.status().registered is False
    assert setup.stepup.status().reset_at == T0 + TOTP_PERIOD_SECONDS
    assert setup.notified == [STEP_UP_RESET_TEXT]
    setup.panel.tick(hidden=False)
    assert "被重設過" in setup.panel._step_label.cget("text")


def test_a_newer_step_up_file_cannot_be_reset_here(tmp_path) -> None:
    """新版小幫手寫的驗證檔：重設按鈕停用，請人更新（Gemini 審查）。"""
    (tmp_path / STEP_UP_FILE).write_text(
        json.dumps({"v": 2, "enrollment": "e" * 22, "totp": None, "reset_at": None}),
        encoding="utf-8",
    )
    newer = Panel(tmp_path)
    try:
        assert newer.stepup.status().state == STEP_UP_NEWER
        newer.panel.tick(hidden=False)
        assert str(newer.panel._reset_button.cget("state")) == "disabled"
    finally:
        newer.root.destroy()


def test_cancelling_the_reset_changes_nothing(setup, monkeypatch) -> None:
    setup.register()
    monkeypatch.setattr(panel_module.messagebox, "askokcancel", lambda *_a, **_k: False)
    setup.panel._reset()
    assert setup.stepup.status().registered is True


def test_the_buttons_follow_the_registration(setup) -> None:
    setup.panel.tick(hidden=False)
    assert str(setup.panel._register_button.cget("state")) == "normal"
    assert str(setup.panel._remove_button.cget("state")) == "disabled"
    assert str(setup.panel._revoke.cget("state")) == "disabled"
    setup.register()
    setup.panel.tick(hidden=False)
    assert str(setup.panel._register_button.cget("state")) == "disabled"
    assert str(setup.panel._remove_button.cget("state")) == "normal"
