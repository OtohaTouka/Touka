"""真 Windows 的行為（ADR-0312）：CI 只有 Linux，這些在本機跑，結果附在審查資料裡。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

import pytest

if sys.platform == "win32":
    import _winapi
    import tkinter
    import winreg
    from tkinter import ttk

    # 視窗程式會載入 tkinter，CI 的 Linux 上不一定有，不能在收集測試時就載入
    from touka_local import app as app_module
    from touka_local import watch_panel as watch_panel_module
    from touka_local.app import ApprovalWindow, MainWindow, OpenRequestWindow, _setup_display
    from touka_local.run_window import RunRequestWindow
    from touka_local.workspace_window import WorkspaceWindow

import base64
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import PureWindowsPath
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from test_local_helper_update_desk import Desk
from touka_local import grants as grants_module
from touka_local import settings as settings_module
from touka_local import tray as tray_module
from touka_local import winapi as winapi_module
from touka_local.approval import ApprovalGate, PendingApproval
from touka_local.cage_folder import new_cage_name
from touka_local.cage_watch import (
    GONE,
    NEW,
    WORD_FILLING,
    WORD_NEW,
    WORD_STOPPED,
    WORD_TIDYING,
    Finding,
)
from touka_local.cages import CLOSING, MAKING, READY, SPENT, Cage, OpenStopped
from touka_local.display import DisplayScale
from touka_local.errors import Refused
from touka_local.exec_locations import ExecLocations
from touka_local.exec_records import ExecRecords
from touka_local.executable_scan import AutoRunItem, ScanResult, scan_folder
from touka_local.fsops import RealFs
from touka_local.grants import (
    LIST_BROKEN,
    LIST_UNREADABLE,
    Environment,
    Grant,
    GrantBook,
    Seen,
)
from touka_local.lease import (
    LEASE_ACCOUNT_UNREAD,
    LEASE_FILE,
    LeaseBook,
    LeaseSources,
    LeaseStatus,
)
from touka_local.open_request import STATE_NOT_OPENABLE, STATE_OPENABLE, checking
from touka_local.operations import ApplyLimits, Operations, Plan, PlanItem
from touka_local.presence import REASON_TOUKA_FOLDER, AttentionTracker
from touka_local.protocol import RUN_FIELDS, Decision, Job
from touka_local.rollback import VersionBook
from touka_local.run_request import (
    RUN_ASKING,
    RUN_NOT_TOLD,
    RUN_STARTED,
    WHY_SWITCH,
    RunRequest,
)
from touka_local.run_text import run_notice_text
from touka_local.run_until import RunUntil, RunWindow
from touka_local.runs import Running
from touka_local.service import (
    CLOSE_BLOCKED,
    CLOSE_NOW,
    CLOSE_WAIT,
    STATE_UNPAIRED,
    HelperService,
)
from touka_local.settings import ModeSwitches, Settings, load_settings
from touka_local.starter_python import PYTHON_FOLDER, Starter
from touka_local.touka_folder import (
    FOLDER_OPEN,
    FOLDER_UNCHECKED,
    FOLDER_UNREADABLE,
    FolderWatch,
    Verdict,
)
from touka_local.tray import ICON_ALERT, MENU, STEP_LEASE, STEP_STOP_ALL, Tray, icon_kind
from touka_local.view import (
    EXEC_CLOSE_WARNING,
    EXEC_CONFIRM_LABEL,
    EXEC_LEFT_NOTICE,
    EXEC_STOPPING,
    LEASE_CONFIRM_TITLE,
    LEASE_REVOKE_PENDING_NOTICE,
    LEASE_STOPPED_TEXT,
    NEW_FOLDER_WAITS,
    OPENING_BUSY,
    PICTURES_SEEN,
    QUIT_LABEL,
    STARTER_ASK,
    STARTER_LEAVING,
    STARTER_NONE,
    STARTER_REOPENED,
    STARTER_THERE,
    TRAY_TITLE,
    close_hint_text,
    connection_text,
    exec_confirm_rules,
    lease_close_warning,
    lease_revoke_pending_text,
    refusal_text,
    starter_left_text,
    starter_progress_text,
    tray_notice,
    tray_tooltip,
)
from touka_local.workspace import ADD, EXECUTABLE, WIDEN, WorkspaceRequest
from touka_local.winapi import (
    acl_is_special,
    acquire_single_instance,
    consume_show_event,
    create_show_event,
    drive_type,
    drives_without_permissions,
    environment_names,
    expand_environment,
    file_access,
    known_folder_path,
    real_location,
    registry_environment,
    signal_show_event,
)

if TYPE_CHECKING:
    from pathlib import Path

    from touka_local.open_request import OpenRequest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="只測真 Windows")

_FILE_ATTRIBUTE_HIDDEN = 0x2


def _junction(link: Path, target: Path) -> None:
    _winapi.CreateJunction(str(target), str(link))


def _environment(tmp_path: Path) -> Environment:
    return Environment(
        user_profile="Z:\\NoUser",
        windows_dir="Z:\\NoWindows",
        program_files=("Z:\\NoProgramFiles",),
        program_data="Z:\\NoProgramData",
        app_data="Z:\\NoAppData",
        local_app_data="Z:\\NoLocalAppData",
        code_paths=("Z:\\NoPython",),
        helper_dir=str(tmp_path / "helper"),
        touka_folder="Z:\\NoTouka",
    )


class _KeepTrash:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, path: str) -> str:
        self.sent.append(path)
        return "ok"


@pytest.fixture
def real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Operations, GrantBook, Path, _KeepTrash]:
    # pytest 的暫存資料夾在 AppData 底下，這裡要測的是真的檔案系統，不是這條規則
    monkeypatch.setattr(grants_module, "SYSTEM_FOLDER_NAMES", frozenset())
    open_dir = tmp_path / "Open"
    open_dir.mkdir()
    book = GrantBook(
        tmp_path / "g.json", fs=RealFs(), env=_environment(tmp_path), drive_type=lambda _a: "fixed"
    )
    book.add(str(open_dir), writable=True)
    trash = _KeepTrash()
    operations = Operations(
        fs=RealFs(), grants=book, trash=trash, clock=lambda: 0.0, journal_dir=tmp_path / "journal"
    )
    return operations, book, open_dir, trash


def _limits() -> ApplyLimits:
    return ApplyLimits(should_stop=lambda: False, deadline=1.0)


def test_rename_never_overwrites(tmp_path: Path) -> None:
    source = tmp_path / "a.txt"
    target = tmp_path / "b.txt"
    source.write_text("source", encoding="utf-8")
    target.write_text("target", encoding="utf-8")
    with pytest.raises(FileExistsError):
        RealFs().rename(str(source), str(target))
    assert target.read_text(encoding="utf-8") == "target"
    assert source.exists()


def test_create_new_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")
    with pytest.raises(FileExistsError):
        RealFs().create_new(str(target), b"new")
    assert target.read_text(encoding="utf-8") == "old"


def test_mkdir_on_existing_fails(tmp_path: Path) -> None:
    with pytest.raises(FileExistsError):
        RealFs().mkdir(str(tmp_path))


def test_junction_is_seen_as_link(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    _junction(link, target)
    info = RealFs().lstat(str(link))
    assert info is not None and info.is_reparse is True


def test_plain_folder_is_not_a_link(tmp_path: Path) -> None:
    info = RealFs().lstat(str(tmp_path))
    assert info is not None and info.is_dir is True and info.is_reparse is False


def test_lstat_of_missing_path(tmp_path: Path) -> None:
    assert RealFs().lstat(str(tmp_path / "none")) is None
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    assert RealFs().lstat(str(tmp_path / "file.txt" / "inside")) is None


def test_hidden_attribute_is_seen(tmp_path: Path) -> None:
    file = tmp_path / "a.txt"
    file.write_text("x", encoding="utf-8")
    assert ctypes.windll.kernel32.SetFileAttributesW(str(file), _FILE_ATTRIBUTE_HIDDEN)
    info = RealFs().lstat(str(file))
    assert info is not None and info.is_hidden is True


def test_temp_drive_is_fixed(tmp_path: Path) -> None:
    assert drive_type(tmp_path.anchor) == "fixed"


def test_junction_inside_open_folder_is_refused(real) -> None:
    operations, _book, open_dir, _trash = real
    outside = open_dir.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    _junction(open_dir / "link", outside)
    with pytest.raises(Refused) as caught:
        operations.read({"path": "Open/link/secret.txt"})
    assert caught.value.code == "link"
    assert operations.list({"path": "Open"})["entries"] == [{"path": "Open/link", "type": "link"}]


def test_junction_inside_a_folder_blocks_the_whole_item(real) -> None:
    operations, _book, open_dir, trash = real
    outside = open_dir.parent / "outside"
    outside.mkdir()
    sub = open_dir / "sub"
    sub.mkdir()
    _junction(sub / "link", outside)
    with pytest.raises(Refused) as caught:
        operations.plan({"items": [{"op": "delete", "path": "Open/sub"}], "reason": "x"})
    assert caught.value.code == "link"
    assert trash.sent == []


def test_alternate_data_stream_and_device_names_are_refused(real) -> None:
    operations, _book, _open_dir, _trash = real
    for path in ("Open/a.txt:hidden", "Open/CON", "Open/nul.txt", "Open/COM¹"):
        with pytest.raises(Refused):
            operations.create_file({"path": path, "content": "x"})


def test_full_flow_moves_and_undoes(real) -> None:
    operations, _book, open_dir, _trash = real
    (open_dir / "a.txt").write_text("hello", encoding="utf-8")
    (open_dir / "folder").mkdir()
    (open_dir / "folder" / "b.txt").write_text("deep", encoding="utf-8")
    (open_dir / "dest").mkdir()
    plan = operations.plan(
        {
            "items": [
                {"op": "move", "path": "Open/a.txt", "to": "Open/dest/a.txt"},
                {"op": "move", "path": "Open/folder", "to": "Open/dest/folder"},
            ],
            "reason": "整理",
        }
    )
    report = operations.apply(plan, _limits())
    assert [i["status"] for i in report["items"]] == ["done", "done"]
    assert (open_dir / "dest" / "a.txt").read_text(encoding="utf-8") == "hello"
    assert (open_dir / "dest" / "folder" / "b.txt").read_text(encoding="utf-8") == "deep"
    assert operations.undo(report["batch"]) == {"restored": 2, "skipped": 0, "not_undoable": 0}
    assert (open_dir / "a.txt").read_text(encoding="utf-8") == "hello"
    assert (open_dir / "folder" / "b.txt").read_text(encoding="utf-8") == "deep"


def test_changed_file_is_skipped_for_real(real) -> None:
    operations, _book, open_dir, trash = real
    file = open_dir / "a.txt"
    file.write_text("before", encoding="utf-8")
    plan = operations.plan({"items": [{"op": "delete", "path": "Open/a.txt"}], "reason": "x"})
    file.write_text("after, and longer", encoding="utf-8")
    report = operations.apply(plan, _limits())
    assert report["items"][0]["status"] == "changed"
    assert trash.sent == []


def test_new_file_deep_in_a_folder_is_seen_for_real(real) -> None:
    operations, _book, open_dir, trash = real
    deep = open_dir / "sub" / "deep"
    deep.mkdir(parents=True)
    (deep / "a.txt").write_text("x", encoding="utf-8")
    plan = operations.plan({"items": [{"op": "delete", "path": "Open/sub"}], "reason": "x"})
    (deep / "new.txt").write_text("x", encoding="utf-8")
    assert operations.apply(plan, _limits())["items"][0]["status"] == "changed"
    assert trash.sent == []


def _test_name(kind: str) -> str:
    # 不用正式名稱：本機可能有真的小幫手在背景跑（ADR-0312 修訂，2026-11）
    return f"Local\\ToukaLocalTest{kind}-{uuid.uuid4().hex}"


def test_a_second_copy_is_refused() -> None:
    name = _test_name("Mutex")
    acquire_single_instance(name)
    assert acquire_single_instance(name) is False


def test_a_second_copy_can_call_up_the_first() -> None:
    name = _test_name("Show")
    handle = create_show_event(name)
    assert handle is not None
    try:
        assert consume_show_event(handle) is False
        assert signal_show_event(name) is True
        assert signal_show_event(name) is True
        # 自動重設：連續兩次通知只算一次
        assert consume_show_event(handle) is True
        assert consume_show_event(handle) is False
    finally:
        _winapi.CloseHandle(handle)


def test_an_event_someone_else_made_is_not_used() -> None:
    name = _test_name("Show")
    squatter = create_show_event(name)
    assert squatter is not None
    try:
        assert create_show_event(name) is None
    finally:
        _winapi.CloseHandle(squatter)


def test_calling_up_without_a_running_helper_fails() -> None:
    assert signal_show_event(_test_name("Show")) is False


def test_consuming_without_an_event_is_always_false() -> None:
    assert consume_show_event(None) is False


def test_the_main_window_asks_its_own_show_event() -> None:
    name = _test_name("Show")
    handle = create_show_event(name)
    assert handle is not None
    try:
        requested = app_module._show_requests(handle)
        assert requested() is False
        assert signal_show_event(name) is True
        assert requested() is True
        assert requested() is False
    finally:
        _winapi.CloseHandle(handle)
    assert app_module._show_requests(None)() is False


@pytest.mark.parametrize(
    ("background", "paired", "show_ready", "hidden"),
    [
        (True, True, True, True),
        (True, True, False, False),
        (True, False, True, False),
        (False, True, True, False),
    ],
)
def test_only_a_paired_startup_launch_starts_hidden(
    caplog: pytest.LogCaptureFixture,
    *,
    background: bool,
    paired: bool,
    show_ready: bool,
    hidden: bool,
) -> None:
    root = tkinter.Tk()
    try:
        with caplog.at_level(logging.WARNING):
            app_module._prepare_main_window(
                root, background=background, paired=paired, show_ready=show_ready
            )
        assert (root.state() == "withdrawn") is hidden
        # 叫不出來時留一筆紀錄，之後查得到為什麼主視窗一直顯示、× 只最小化
        assert any("show event" in record.getMessage() for record in caplog.records) is (
            not show_ready
        )
    finally:
        root.destroy()


def test_approval_window_shows_every_full_path() -> None:
    """表格放不下長路徑，核准前要能在視窗上看到每一項的完整路徑。"""
    root = tkinter.Tk()
    root.withdraw()
    try:
        items = tuple(
            PlanItem(
                op="delete",
                source_text=f"Open/{name}",
                destination_text=None,
                source_full=f"D:\\Open\\{name}",
                destination_full=None,
                size=1,
                is_folder=False,
                contained=0,
                unusual=(),
                mtime_ns=1,
                snapshot=(),
            )
            for name in ("first.txt", "second.txt")
        )
        pending = PendingApproval(
            job_id="j",
            plan=Plan(items=items, reason="r", digest="d" * 64),
            requester="",
            offered_at=0.0,
            deadline=1.0,
        )
        window = ApprovalWindow(
            root,
            pending,
            on_approve=lambda: None,
            on_reject=lambda: None,
            display=DisplayScale(factor=2.0),
        )
        text = window._paths.get("1.0", "end")
        assert "D:\\Open\\first.txt" in text
        assert "D:\\Open\\second.txt" in text
        assert window._paths.cget("state") == "disabled"
    finally:
        root.destroy()


def _open_pending(request: OpenRequest) -> PendingApproval:
    return PendingApproval(
        job_id="o", plan=request, requester="owner", offered_at=0.0, deadline=120.0
    )


def test_open_window_defaults_to_reject_and_read_only() -> None:
    """開放請求（ADR-0320）：預設焦點在拒絕、核准鍵先停用、權限預設只能看、完整路徑看得到。"""
    root = tkinter.Tk()
    root.withdraw()
    try:
        request = replace(
            checking("D:\\Photos"), state=STATE_OPENABLE, folder="D:\\Photos\\家 2026"
        )
        window = OpenRequestWindow(
            root,
            _open_pending(request),
            on_approve=lambda: None,
            on_reject=lambda: None,
            display=DisplayScale(factor=1.0),
        )
        root.update()
        assert window.default_button.cget("text") == "拒絕"
        assert window._approve is not None
        assert str(window._approve.cget("state")) == "disabled"
        assert window.writable is False
        assert "D:\\Photos\\家 2026" in window.path_box.get("1.0", "end")
        assert window.path_box.cget("state") == "disabled"
        window._enable_approve()
        assert str(window._approve.cget("state")) == "normal"
    finally:
        root.destroy()


def test_a_place_that_cannot_be_opened_only_offers_acknowledge() -> None:
    root = tkinter.Tk()
    root.withdraw()
    try:
        request = replace(checking("D:\\Missing"), state=STATE_NOT_OPENABLE, reason="not_found")
        window = OpenRequestWindow(
            root,
            _open_pending(request),
            on_approve=lambda: None,
            on_reject=lambda: None,
            display=DisplayScale(factor=1.0),
        )
        root.update()
        assert window.default_button.cget("text") == "知道了"
        assert window._approve is None
        assert "D:\\Missing" in window.path_box.get("1.0", "end")
    finally:
        root.destroy()


def test_display_setup_runs_on_a_real_window() -> None:
    root = tkinter.Tk()
    root.withdraw()
    try:
        assert _setup_display(root).factor >= 1.0
    finally:
        root.destroy()


class _BrokenRoot:
    def winfo_fpixels(self, _distance: str) -> float:
        raise tkinter.TclError


def test_display_setup_failure_keeps_the_default_sizes() -> None:
    assert _setup_display(_BrokenRoot()) == DisplayScale()  # type: ignore[arg-type]


def _pending(reason: str = "") -> PendingApproval:
    item = PlanItem(
        op="delete",
        source_text="Open/a.txt",
        destination_text=None,
        source_full="D:\\Open\\a.txt",
        destination_full=None,
        size=1,
        is_folder=False,
        contained=0,
        unusual=(),
        mtime_ns=1,
        snapshot=(),
    )
    return PendingApproval(
        job_id="j",
        plan=Plan(items=(item,), reason="r", digest="d" * 64),
        requester="",
        offered_at=0.0,
        deadline=1.0,
        reason=reason,
    )


@pytest.mark.parametrize(("reason", "shown"), [("marked", True), ("no_decision", False)])
def test_approval_window_says_which_floor_opened_it(reason: str, *, shown: bool) -> None:
    root = tkinter.Tk()
    root.withdraw()
    try:
        window = ApprovalWindow(
            root,
            _pending(reason),
            on_approve=lambda: None,
            on_reject=lambda: None,
            display=DisplayScale(),
        )
        assert (window._floor is not None) is shown
    finally:
        root.destroy()


class _FakeTray:
    """代替系統匣：記下主視窗送來的提示、圖示與通知。"""

    def __init__(self, on_left, on_right) -> None:
        self.on_left = on_left
        self.on_right = on_right
        self.created_with: str | None = None
        self.updates: list[tuple[str, str]] = []
        self.notices: list[tuple[str, str]] = []

    def create(self, _make_image, tooltip: str) -> bool:
        self.created_with = tooltip
        return True

    def update(self, tooltip: str, icon: str) -> None:
        self.updates.append((tooltip, icon))

    def notify(self, title: str, message: str) -> None:
        self.notices.append((title, message))


def _fake_tray(_root, on_left, on_right) -> _FakeTray:
    return _FakeTray(on_left, on_right)


class _NoTray(_FakeTray):
    """建不起來的系統匣。"""

    def create(self, _make_image, tooltip: str) -> bool:
        self.created_with = tooltip
        return False


def _no_tray(_root, on_left, on_right) -> _NoTray:
    return _NoTray(on_left, on_right)


def _has_systray(root) -> bool:
    """這個 Tk 有沒有 tk systray（3.12 的 Tk 8.6 沒有，小幫手的 Tk 9.0 有）。"""
    try:
        root.tk.call("tk", "systray", "exists")
    except tkinter.TclError:
        return False
    return True


class _ShowRequests:
    """代替命名事件：測試把「再開一次」放進來，主視窗每一輪取一次。"""

    def __init__(self) -> None:
        self.pending = 0

    def __call__(self) -> bool:
        if self.pending:
            self.pending -= 1
            return True
        return False


class _Cages:
    """代替 ``CageKeeper``：開放的步驟在 test_local_helper_cage.py，這裡只看視窗怎麼用。"""

    def __init__(self, book: GrantBook) -> None:
        self._book = book
        self.scanned: list[str] = []
        self.ticks = 0
        self.open_executable = lambda _scan, **_options: None

    def scan(self, path: str, **options):
        self.scanned.append(path)
        return self._book.scan(path, **options)

    def tick(self) -> None:
        self.ticks += 1

    def working_at(self) -> str:
        return "venv\\a\u200b.py"


class _Watch:
    """代替 ``CageWatch``：什麼時候看、怎麼比在 test_local_helper_cage_watch.py。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.words: dict[str, str] = {}
        self.stops: dict[str, tuple[str, str]] = {}
        self.findings: list[Finding] = []
        self.accepted: list[Finding] = []
        self.asked_why: list[str] = []
        self.answer: bool | Exception = True
        self.ticks = 0
        self.mark = False

    def tick(self) -> list[tuple[str, str]]:
        self.ticks += 1
        events, self.events = self.events, []
        return events

    def wants_you(self) -> bool:
        return self.mark

    def word(self, path: str) -> str | None:
        return self.words.get(path)

    def why_stopped(self, path: str) -> tuple[str, str] | None:
        self.asked_why.append(path)
        return self.stops.get(path)

    def finding(self, path: str) -> Finding | None:
        return next((one for one in self.findings if one.cage.path == path), None)

    def accept(self, finding: Finding) -> bool:
        if isinstance(self.answer, Exception):
            raise self.answer
        self.accepted.append(finding)
        self.findings.remove(finding)
        return self.answer


class _Drives:
    def __init__(self) -> None:
        self.found: list[str] = []
        self.leased: list[bool] = []

    def tick(self, *, leased: bool) -> list[str]:
        self.leased.append(leased)
        found, self.found = self.found, []
        return found


def _build_main_window(
    real,
    tmp_path: Path,
    *,
    show_ready: bool = True,
    make_tray=_fake_tray,
    update_desk=None,
    look=lambda _mounts: Verdict(None),
    clock=lambda: 0.0,
):
    operations, book, _open_dir, _trash = real
    switches = ModeSwitches(tmp_path / "helper")
    gate = ApprovalGate(clock=lambda: 0.0)
    service = HelperService(
        client=None,
        operations=operations,
        gate=gate,
        grants=book,
        clock=lambda: 0.0,
        spawn=lambda work: work(),
        decision_key=switches.decision_key,
        following=switches.following,
        mode_reset=switches.reset_at,
        folder_problem=lambda: None,
    )
    helper = tmp_path / "helper"
    lease = LeaseBook(
        helper / LEASE_FILE,
        LeaseSources(pairing=lambda: "fp", account_of=lambda: "a" * 64, problem=lambda: None),
        wall=lambda: 1.8e9,
        mono=lambda: 0.0,
    )
    root = tkinter.Tk()
    # 開機啟動的樣子：建好 root 馬上收起來，第一次 update 之前
    root.withdraw()
    requests = _ShowRequests()
    window = MainWindow(
        root,
        service=service,
        gate=gate,
        grants=book,
        cages=_Cages(book),
        operations=operations,
        settings=Settings(port=8000, token=None, touka_folder="Z:\\NoTouka"),
        settings_file=tmp_path / "helper" / "settings.json",
        display=DisplayScale(),
        switches=switches,
        show_requested=requests,
        show_ready=show_ready,
        tracker=AttentionTracker(clock=clock),
        make_tray=make_tray,
        lease=lease,
        version_book=VersionBook(helper, None),
        folder_watch=FolderWatch(
            look=look, mounts=book.mount_roots, clock=clock, spawn=lambda work: work()
        ),
        watch=_Watch(),
        drives=_Drives(),
        updates=update_desk,
    )
    return window, switches, tmp_path / "helper", requests


def test_both_lists_stay_visible_next_to_an_update(real, tmp_path: Path, maker) -> None:
    """更新列多了幾行（ADR-0358 B）：最近批次還沒配對時也要看得到，不能被擠掉。"""
    desk = Desk(maker)
    desk.github.publish("0.10.1", protocol=6, security_level=2, state_format=2)
    desk.check()
    # 加上 Touka 資料夾那一列（ADR-0353 PR 4a），是最擠的情況
    window, *_rest = _build_main_window(
        real, tmp_path, update_desk=desk.desk, look=lambda _m: _open_folder(command="x")
    )
    root = window._root
    root.deiconify()
    window._refresh()
    root.update()
    try:
        texts = [str(label.cget("text")) for label in _labels_in(root)]
        assert any("更新後不能換回現在這一版" in text for text in texts)
        assert any("收緊之前不能開租約" in text for text in texts)
        for table in (window._grant_table, window._batch_table):
            # 標題一行，至少再看得到兩筆
            row = table.winfo_reqheight() / (int(str(table.cget("height"))) + 1)
            assert table.winfo_height() >= 3 * row - 1
    finally:
        root.destroy()


def _open_folder(command: str | None = None) -> Verdict:
    touka = "D:\\Touka"
    return Verdict(FOLDER_OPEN, touka, touka, ("S-1-1-0",), command=command)


class _Folder:
    """主視窗看到的 Touka 資料夾檢查結果；測試換掉 ``verdict`` 再 ``look``。"""

    def __init__(self, real, tmp_path: Path) -> None:
        self.verdict = _open_folder(command="tighten it")
        self.book = real[1]
        self.now = 0.0
        self.window, *_rest = _build_main_window(
            real, tmp_path, look=lambda _m: self.verdict, clock=lambda: self.now
        )
        self.panel = self.window._folder_panel
        self.tray = self.window._tray
        # 先跑一輪：還沒配對的提醒算已經提醒過，再收起來
        self.verdict, first = Verdict(None), self.verdict
        self.window._refresh()
        self.verdict = first
        self.window._root.withdraw()

    def look(self, verdict: Verdict | None = None) -> None:
        self.verdict = verdict or self.verdict
        self.window._folder_watch.look_again()
        # 第一輪看，第二輪系統匣才知道
        self.window._refresh()
        self.window._refresh()
        self.window._root.update()

    @property
    def text(self) -> str | None:
        return str(self.panel.label.cget("text")) if self.panel._row.winfo_manager() else None

    @property
    def loud(self) -> tuple[bool, bool, int]:
        """紅字、紅圖示、通知了幾次這件事。"""
        notices = [text for _title, text in self.tray.notices if "Touka 資料夾的權限" in text]
        red = str(self.panel.label.cget("foreground")) not in ("", "SystemWindowText")
        return red, self.window._attention >= {REASON_TOUKA_FOLDER}, len(notices)


@pytest.fixture
def folder(real, tmp_path: Path):
    made = _Folder(real, tmp_path)
    try:
        yield made
    finally:
        made.window._root.destroy()


def test_an_open_touka_folder_is_a_quiet_line_for_file_tools_only(folder) -> None:
    """沒有可以跑程式的資料夾、沒有租約：只有一行說明，圖示不變、不通知（ADR-0353 PR 4a）。"""
    folder.look()
    assert "所有人（Everyone）" in (folder.text or "")
    assert folder.loud == (False, False, 0)


def test_it_is_loud_once_a_folder_may_run_programs(folder, monkeypatch) -> None:
    running = replace(folder.book.grants()[0], executable=True)
    monkeypatch.setattr(folder.book, "grants", lambda: [running])
    for _round in range(3):
        folder.look()
    assert folder.loud == (True, True, 1)
    # 處理好就整行不見；還在檢查不算警告
    folder.look(Verdict(None))
    assert (folder.text, folder.window._attention) == (None, {STATE_UNPAIRED})
    folder.look(Verdict(FOLDER_UNCHECKED))
    assert "連上 Touka" in (folder.text or "")
    assert folder.loud == (False, False, 1)


def test_waking_up_does_not_notify_again(folder, monkeypatch) -> None:
    """電腦睡了很久、或掛載位置剛收到：結果過期要重看，但不是新的狀況。"""
    running = replace(folder.book.grants()[0], executable=True)
    monkeypatch.setattr(folder.book, "grants", lambda: [running])
    folder.look()
    for _night in range(3):
        folder.window._root.withdraw()
        folder.now += 8 * 3600
        for _round in range(3):
            folder.window._refresh()
    folder.window._root.withdraw()
    folder.book.set_mount_roots(["D:/work"])
    folder.look()
    assert folder.loud == (True, True, 1)


def test_it_is_loud_while_a_lease_is_open(folder) -> None:
    folder.look(Verdict(None))
    lease = folder.window._lease
    lease.start_lease(lease.prepare())
    folder.look(_open_folder())
    assert folder.loud == (True, True, 1)


def test_the_command_is_copied_by_the_button_only(folder, monkeypatch) -> None:
    # 不碰這台電腦真的剪貼簿
    copied: list[str] = []
    monkeypatch.setattr(folder.window._root, "clipboard_clear", copied.clear)
    monkeypatch.setattr(folder.window._root, "clipboard_append", copied.append)
    folder.look()
    assert copied == []
    folder.panel.copy.invoke()
    assert copied == ["tighten it"]
    # 給不了指令時按不了
    for _twice in range(2):
        folder.look(Verdict(FOLDER_UNREADABLE, "D:\\Touka\\nul"))
    assert str(folder.panel.copy.cget("state")) == "disabled"
    folder.panel.copy.invoke()
    assert copied == ["tighten it"]
    assert "D:\\Touka\\nul" in (folder.text or "")


def test_the_button_checks_again(folder) -> None:
    folder.look()
    folder.verdict = Verdict(None)
    folder.panel.again.invoke()
    folder.window._refresh()
    assert folder.text is None


def test_the_real_check_is_put_together_for_this_computer(real, tmp_path: Path) -> None:
    """主視窗用的那一份：真的權限、真的使用者；測試的暫存資料夾只開放給自己。"""
    touka = tmp_path / "Touka"
    (touka / "data" / "local_bridge").mkdir(parents=True)
    (touka / "data" / "local_bridge" / "pairing.json").write_text("x", encoding="utf-8")
    env = replace(_environment(tmp_path), touka_folder=str(touka))
    until = RunUntil(mono=time.monotonic, wall=time.time)
    watch = app_module._make_folder_watch(env, RealFs(), real[1], until.folder)
    assert watch.look_now() is None
    assert watch.problem() is None
    assert until.folder.look().allowed
    _icacls(touka, "/grant", "*S-1-1-0:(OI)(CI)(R)")
    assert watch.look_now() == FOLDER_OPEN
    assert watch.verdict.command is not None
    assert watch.problem() == FOLDER_OPEN
    assert not until.folder.look().allowed


def _labels_in(widget) -> list[ttk.Label]:
    found = [widget] if isinstance(widget, ttk.Label) else []
    return found + [label for child in widget.winfo_children() for label in _labels_in(child)]


@pytest.fixture
def main_window(real, tmp_path: Path):
    window, switches, helper, _requests = _build_main_window(real, tmp_path)
    try:
        yield window, switches, helper
    finally:
        window._root.destroy()


@pytest.fixture
def shown_window(real, tmp_path: Path):
    """主視窗開著、第一輪已經跑過（還沒配對的提醒算已經提醒過）。"""
    window, _switches, _helper, requests = _build_main_window(real, tmp_path)
    root = window._root
    root.deiconify()
    window._refresh()
    root.update()
    try:
        yield window, requests
    finally:
        root.destroy()


def _press_close(window, monkeypatch: pytest.MonkeyPatch) -> None:
    # 照使用者按右上角 × 的路徑：視窗管理員的關閉訊息綁的那個命令。
    # × 不該問要不要結束；萬一問了就回「取消」，讓測試失敗而不是卡在對話框
    asked: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox, "askokcancel", lambda title, *_a, **_k: asked.append(title)
    )
    root = window._root
    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
    assert asked == []


@pytest.mark.parametrize(
    "state", ["not_touka", "touka_older", "unpaired", "needs_new_pairing", "pairing_changed"]
)
def test_long_connection_texts_wrap_inside_the_window(shown_window, state: str) -> None:
    """冒充者造成的狀態說明很長，又是唯一的對策（ADR-0353）：狀態列要換行，不能被切掉。"""
    window, _requests = shown_window
    window._service.state = state
    window._refresh()
    window._root.update()
    assert window._status.cget("text").endswith(connection_text(state))
    assert window._status.winfo_reqwidth() <= window._display.px(app_module._MAIN_WRAP)
    # 狀態列換成好幾行之後，最後放的訊息列（存配對碼的結果寫在這裡）不能被擠出視窗
    window._notice.configure(text="已儲存。")
    window._root.update()
    notice = window._notice
    assert notice.winfo_ismapped()
    assert notice.winfo_height() >= notice.winfo_reqheight()
    bottom = notice.winfo_rooty() + notice.winfo_height()
    assert bottom <= window._root.winfo_rooty() + window._root.winfo_height()


def test_the_close_button_only_hides_the_window(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()
    assert window._root.state() == "withdrawn"
    # 還沒配對的提醒剛才開著時已經算過，收起來後不會馬上又跑回來
    window._refresh()
    window._root.update()
    assert window._root.state() == "withdrawn"


def test_the_close_button_minimizes_when_the_window_cannot_be_called_up(
    real, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _switches, _helper, _requests = _build_main_window(real, tmp_path, show_ready=False)
    root = window._root
    try:
        root.deiconify()
        window._refresh()
        root.update()
        _press_close(window, monkeypatch)
        root.update()
        assert root.state() == "iconic"
    finally:
        root.destroy()


def test_opening_it_again_brings_the_window_back(shown_window, monkeypatch) -> None:
    window, requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()
    requests.pending = 1
    window._refresh()
    window._root.update()
    assert window._root.state() == "normal"


class _RoundFailed(Exception):
    pass


def test_a_failing_round_still_brings_the_window_back(shown_window, monkeypatch) -> None:
    window, requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()

    def broken() -> None:
        raise _RoundFailed

    # 例如審批視窗一直建不起來：這段時間收著的主視窗也要叫得出來
    monkeypatch.setattr(window, "_sync_approval", broken)
    requests.pending = 1
    with pytest.raises(_RoundFailed):
        window._refresh()
    window._root.update()
    assert window._root.state() == "normal"


def test_a_new_condition_surfaces_a_hidden_window_minimized(main_window) -> None:
    window, _switches, _helper = main_window
    # 還沒配對：開機時藏起來的主視窗以最小化出現，不搶焦點
    window._refresh()
    window._root.update()
    assert window._root.state() == "iconic"


def test_approval_windows_show_while_the_main_window_is_hidden(main_window) -> None:
    window, _switches, _helper = main_window
    root = window._root
    assert root.state() == "withdrawn"
    pending = PendingApproval(
        job_id="j",
        plan=Plan(items=(), reason="r", digest="d" * 64),
        requester="",
        offered_at=0.0,
        deadline=1.0,
    )
    approval = ApprovalWindow(
        root, pending, on_approve=lambda: None, on_reject=lambda: None, display=DisplayScale()
    )
    root.update()
    assert approval._window.winfo_ismapped()
    # 主視窗沒有被叫出來（還沒配對的提醒最多讓它最小化）
    assert root.state() != "normal"


def test_quitting_still_asks_first(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    asked: list[str] = []

    def answer(_title: str, text: str, **_kwargs: object) -> bool:
        asked.append(text)
        return False

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    window._quit_button.invoke()
    assert ["正在跑的程式也會全部停掉" in text for text in asked] == [True]
    assert window._root.winfo_exists()


def test_a_cancelled_quit_says_why(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    monkeypatch.setattr(app_module.messagebox, "askokcancel", lambda *_a, **_k: True)
    monkeypatch.setattr(window._service, "request_close", lambda: CLOSE_WAIT)
    window._quit_button.invoke()
    assert window._closing
    # 等著關的時候又來一份清單：不關，而且說清楚
    monkeypatch.setattr(window._service, "request_close", lambda: CLOSE_BLOCKED)
    window._tick()
    assert not window._closing
    assert "先不關" in window._notice.cget("text")


def test_quitting_stops_the_opening_even_when_it_has_to_wait(shown_window, monkeypatch) -> None:
    """確認框說「現在結束就不會開放」：等別的事做完的那段時間，資料夾不能照樣開好。"""
    window, _requests = shown_window
    stopped: list[bool] = []
    window._scan_window = SimpleNamespace(over=False, close=lambda: stopped.append(True))
    monkeypatch.setattr(app_module.messagebox, "askokcancel", lambda *_a, **_k: True)
    # 沒有要結束的時候不能停：開放被取消，小幫手卻還開著
    monkeypatch.setattr(window._service, "request_close", lambda: CLOSE_BLOCKED)
    window._quit_button.invoke()
    assert stopped == []
    monkeypatch.setattr(window._service, "request_close", lambda: CLOSE_WAIT)
    window._quit_button.invoke()
    # 正在設權限的，第一下只叫停，第二下才收掉
    assert stopped == [True, True]
    window._scan_window = None


def test_every_round_says_that_stop_can_still_be_pressed(main_window) -> None:
    """主視窗卡住、人按不到停止的話，程式最多再跑兩分鐘（ADR-0353 PR 4c-2）。"""
    window, _switches, _helper = main_window
    said: list[bool] = []
    window._service._runs = SimpleNamespace(
        window_alive=lambda: said.append(True), running=list, unclean=list
    )
    window._tick()
    assert said == [True]


def test_the_main_window_lists_what_is_running_and_stops_the_one_pressed(main_window) -> None:
    window, _switches, _helper = main_window
    stopped: list[str] = []
    window._service._runs = SimpleNamespace(
        window_alive=lambda: None,
        running=lambda: [Running("r1", "python a.py", "D:\\AI", 5, stopping=False)],
        unclean=list,
        stop_one=lambda *, run: stopped.append(run),
    )
    window._refresh()
    slot = window._programs_panel.slots[0]
    assert "python a.py" in slot.label.cget("text")
    slot.button.invoke()
    assert stopped == ["r1"]


def _run_waits(window) -> RunRequest:
    """一個要人按的指令在等。"""
    request = RunRequest(
        job=Job(id="r1", action="run", args={}, requester="", decide_within=540.0),
        args={**dict.fromkeys(RUN_FIELDS, ""), "command": "python a.py", "folder": "AI"},
        decision=Decision(nonce="n", digest="d", shown="", decided_by="yolo", signature="s"),
        why=WHY_SWITCH,
        place="D:\\AI",
        window=RunWindow(allowed=True, stops=0, going=True, cuts=0),
        stops=0,
        cage="c",
        cage_number=1,
    )
    window._gate.offer("r1", request, 540)
    return request


def test_a_command_gets_its_own_window_and_button(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    pressed: list[tuple[str, str]] = []
    monkeypatch.setattr(window._service, "approve_run", lambda *args: pressed.append(args))
    request = _run_waits(window)
    window._sync_approval()
    shown = window._approval
    assert isinstance(shown, RunRequestWindow)
    shown.approve.configure(state="normal")
    for _round in range(3):
        window._sync_approval()
    assert pressed == []
    shown.approve.invoke()
    assert pressed == [("r1", request.digest)]
    window._gate.reject("r1")
    window._sync_approval()
    assert window._approval is None
    assert not shown.window.winfo_exists()


def test_the_same_job_again_gets_a_new_window(main_window) -> None:
    """編號、內容都一樣也是另一件：留著舊的話，「核准」已經可以按，按了會再跑一次（DEV-B）。"""
    window, _switches, _helper = main_window
    _run_waits(window)
    window._sync_approval()
    old = window._approval
    old.approve.configure(state="normal")
    # 一按核准，關卡就空了；主視窗下一輪之前，同一件又來
    window._gate._pending = None
    _run_waits(window)
    window._sync_approval()
    assert window._approval is not old
    assert not old.window.winfo_exists()
    assert str(window._approval.approve.cget("state")) == "disabled"


def test_a_press_that_has_to_wait_says_so_and_keeps_the_window(main_window) -> None:
    window, _switches, _helper = main_window
    _run_waits(window)
    window._sync_approval()
    window._service._run_jobs.gone = lambda _request: None
    window._approval.approve.configure(state="normal")
    window._approval.approve.invoke()
    assert "等一下再按" in window._notice.cget("text")
    assert "等一下再按" in window._approval.hint.cget("text")
    window._sync_approval()
    assert window._approval is not None


def test_what_became_of_a_command_is_said_and_only_bad_news_is_notified(main_window) -> None:
    window, _switches, _helper = main_window
    before = len(window._tray.notices)
    for kind, loud in (
        (RUN_ASKING, 0),
        (RUN_STARTED, 0),
        ("run_stopped", 1),
        (RUN_NOT_TOLD, 2),
        ("run_no_answer", 3),
    ):
        window._service.run_notices.append((kind, "AI"))
        window._refresh_runs()
        assert window._notice.cget("text") == run_notice_text(kind, "AI")
        assert len(window._tray.notices) - before == loud
    assert not window._service.run_notices


def test_what_touka_could_not_save_is_the_last_thing_said(main_window, monkeypatch) -> None:
    """關掉上網卻存不進去：重畫名單時也會說它要重新開放，不能把是誰關的、沒存進去蓋掉。"""
    window, _switches, _helper = main_window
    window._grants._put([Grant("Run", "D:\\Run", writable=True, executable=True)], [])
    monkeypatch.setattr(window._grants, "needs_reopening", lambda _grant: True)
    window._service.open_outcome = ("touka_no_network_unsaved", "Run")
    window._refresh_open_requests()
    said = window._notice.cget("text")
    assert window._cages_said == {"D:\\Run"}
    assert said.startswith("Touka 設定頁關掉了「Run」上網，但存不進去")
    assert "改成可以跑程式" in said  # 被蓋掉的那句說的事，這裡也要說


def test_what_touka_changed_outlasts_a_command_that_did_not_run(shown_window) -> None:
    """同一輪兩邊都有話：沒跑的指令另有系統通知，Touka 改了什麼只寫在這裡。"""
    window, _requests = shown_window
    before = len(window._tray.notices)
    window._service.open_outcome = ("touka_removed_unsaved", "Run")
    window._service.run_notices.append((RUN_NOT_TOLD, "Run"))
    window._refresh()
    assert window._notice.cget("text").startswith("Touka 設定頁拿掉了「Run」，但名單存不進去")
    assert len(window._tray.notices) == before + 1


def test_one_button_resumes_both_kinds(main_window) -> None:
    window, _switches, _helper = main_window
    for pause in (window._service._open_pause, window._service._ask_pause):
        for _ in range(3):
            pause.missed(time.monotonic())
    window._refresh_open_requests()
    text = window._pause_label.cget("text")
    assert "開放請求" in text
    assert "照模式核准的照做" in text
    assert window._resume.winfo_manager() == "pack"
    window._resume.invoke()
    assert window._pause_label.cget("text") == ""
    assert window._service.asks_paused_until is None
    assert window._resume.winfo_manager() == ""


def test_the_stop_buttons_are_never_pushed_out(shown_window, monkeypatch) -> None:
    """提醒全部都在、四個程式都在跑：每一個「停止」都還按得到。"""
    window, _requests = shown_window
    for name in ("open_paused_until", "asks_paused_until"):
        later = property(lambda _self: time.monotonic() + 300)
        monkeypatch.setattr(HelperService, name, later)
    window._service.state = "touka_older"
    running = [
        Running(f"r{n}", "python a.py " * 9, "D:\\AI\\" + "x" * 90, 5, stopping=False)
        for n in range(4)
    ]
    monkeypatch.setattr(window._service, "running_programs", lambda: running)
    monkeypatch.setattr(window._programs_panel, "_programs", lambda: running)
    window._refresh()
    window._root.update()
    bottom = window._root.winfo_rooty() + window._root.winfo_height()
    for slot in window._programs_panel.slots:
        assert slot.button.winfo_ismapped()
        assert slot.button.winfo_rooty() + slot.button.winfo_height() <= bottom


def test_the_switch_is_saved_when_ticked(main_window) -> None:
    window, switches, helper = main_window
    window._following.set(True)
    window._toggle_following()
    assert switches.following() is True
    assert settings_module.load_mode_following(helper / settings_module.MODE_FOLLOWING_FILE)
    window._following.set(False)
    window._toggle_following()
    assert switches.following() is False


def test_a_switch_that_cannot_be_saved_shows_as_off(main_window, monkeypatch) -> None:
    window, switches, _helper = main_window

    def broken(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(settings_module, "save_mode_following", broken)
    window._following.set(True)
    window._toggle_following()
    assert window._following.get() is False
    assert switches.following() is False


def test_a_new_pairing_code_stores_the_key_and_a_keyless_one_is_refused(main_window) -> None:
    """協議第 5 版：沒有鑰匙就確認不了對方是不是 Touka，舊的配對碼不收，原本的配對不動。"""
    window, switches, helper = main_window
    key = bytes(range(32))
    token = "t" * 43
    window._code.set(f"{token}.{base64.urlsafe_b64encode(key).decode().rstrip('=')}")
    window._save_pairing()
    assert switches.decision_key() == key
    assert load_settings(helper / "settings.json").token == token
    assert "重新產生配對碼" not in window._notice.cget("text")
    window._code.set("u" * 43)
    window._save_pairing()
    assert switches.decision_key() == key
    assert settings_module.load_decision_key(helper / settings_module.DECISION_KEY_FILE) == key
    assert load_settings(helper / "settings.json").token == token
    assert "重新產生配對碼" in window._notice.cget("text")


def test_changing_only_the_port_keeps_the_key(main_window) -> None:
    window, switches, _helper = main_window
    key = bytes(range(32))
    window._code.set(f"{'t' * 43}.{base64.urlsafe_b64encode(key).decode().rstrip('=')}")
    window._save_pairing()
    window._port.set("8123")
    window._save_pairing()
    assert switches.decision_key() == key


def test_recalculating_needs_a_second_yes(main_window, monkeypatch) -> None:
    window, switches, _helper = main_window
    answers = iter([False, True])
    monkeypatch.setattr(
        "touka_local.app.messagebox.askokcancel", lambda *_args, **_kwargs: next(answers)
    )
    window._reset_hourly()
    assert switches.reset_at() is None
    window._reset_hourly()
    assert switches.reset_at() is not None


def test_unreadable_records_are_named_in_the_main_window(main_window, tmp_path: Path) -> None:
    window, _switches, _helper = main_window
    folder = tmp_path / "journal"
    folder.mkdir(exist_ok=True)
    broken = folder / f"{'a' * 32}.json"
    broken.write_text("{not json", encoding="utf-8")
    window._refresh_mode_hint()
    assert str(broken) in window._mode_hint.cget("text")


# --- 系統匣（ADR-0338）：主視窗這一側用假的系統匣；真的圖示在最後一條 ---


def test_the_main_window_creates_the_tray_with_its_two_buttons(main_window) -> None:
    window, _switches, _helper = main_window
    fake = window._tray
    assert fake.created_with == tray_tooltip(STATE_UNPAIRED, frozenset())
    assert fake.on_left is not None
    assert fake.on_right is not None


def test_a_left_click_on_the_tray_brings_the_window_back(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()
    window._tray.on_left()
    window._root.update()
    assert window._root.state() == "normal"


def test_the_tray_tooltip_and_icon_follow_the_state(main_window) -> None:
    window, _switches, _helper = main_window
    window._refresh()
    reasons = frozenset({STATE_UNPAIRED})
    assert window._tray.updates[-1] == (tray_tooltip(STATE_UNPAIRED, reasons), icon_kind(reasons))


def test_a_new_condition_notifies_while_the_window_is_hidden(main_window) -> None:
    window, _switches, _helper = main_window
    window._refresh()
    assert window._tray.notices == [(TRAY_TITLE, tray_notice(frozenset({STATE_UNPAIRED})))]


def test_no_notice_while_the_window_is_open(shown_window) -> None:
    window, _requests = shown_window
    window._refresh()
    assert window._tray.notices == []


def test_a_tray_failure_never_blocks_the_approval_window(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    synced: list[bool] = []
    monkeypatch.setattr(window, "_sync_approval", lambda: synced.append(True))

    def broken(_tooltip: str, _icon: str) -> None:
        raise _RoundFailed

    # 真的 Tray 不會丟例外；萬一寫錯，核准視窗也要先處理好
    monkeypatch.setattr(window._tray, "update", broken)
    with pytest.raises(_RoundFailed):
        window._refresh()
    assert synced == [True]


def _quit_steps() -> tuple[str, ...]:
    return next(steps for label, steps in MENU if label == QUIT_LABEL)


def test_quitting_from_the_tray_shows_the_window_then_asks(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()
    asked: list[str] = []

    def answer(title: str, _text: str, **_kwargs: object) -> bool:
        # 問的時候主視窗已經叫出來了，確認框才不會被藏在收起來的視窗後面
        asked.append(window._root.state())
        return False

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    window._run_tray_steps(_quit_steps())
    window._root.update()
    assert asked == ["normal"]
    assert window._root.winfo_exists()


def test_quitting_from_the_tray_while_a_dialog_is_open_asks_only_once(
    shown_window, monkeypatch
) -> None:
    window, _requests = shown_window
    asked: list[str] = []

    def answer(title: str, _text: str, **_kwargs: object) -> bool:
        asked.append(title)
        # 確認框開著時，又從系統匣按了一次「結束」
        window._run_tray_steps(_quit_steps())
        window._root.update()
        return False

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    window._quit_button.invoke()
    window._root.update()
    assert len(asked) == 1


def test_the_real_tray_icon_is_created_or_cleanly_refused() -> None:
    # 3.12 的 Tk 8.6 沒有 tk systray：要安靜地建不起來；小幫手的 3.14.10（Tk 9.0）要建得起來。
    # 不呼叫 sysnotify：會跳出真的通知
    root = tkinter.Tk()
    root.withdraw()
    try:
        has_systray = _has_systray(root)
        made = Tray(root, (tkinter.TclError,), on_left=lambda: None, on_right=lambda: None)
        created = made.create(lambda data: tkinter.PhotoImage(master=root, data=data), "測試")
        assert created is has_systray
        made.update("測試二", ICON_ALERT)
        if created:
            assert root.tk.call("tk", "systray", "exists")
            root.tk.call("tk", "systray", "destroy")
    finally:
        root.destroy()


def test_tkinter_names_the_tray_buttons_the_way_the_check_expects(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Tk 8.6 沒有系統匣，分不出「名稱被擋」和「建不起來」：直接拿 tkinter 真的取的名稱核對
    root = tkinter.Tk()
    root.withdraw()
    try:
        made = Tray(root, (tkinter.TclError,), on_left=lambda: None, on_right=lambda: None)
        for method in (made._left, made._right):
            name = root.register(method)
            assert tray_module._checked(name) == name
        with caplog.at_level(logging.WARNING):
            if made.create(lambda data: tkinter.PhotoImage(master=root, data=data), "測試"):
                root.tk.call("tk", "systray", "destroy")
        assert not any("looked unsafe" in record.getMessage() for record in caplog.records)
    finally:
        root.destroy()


@pytest.mark.parametrize(("make_tray", "ready"), [(_fake_tray, True), (_no_tray, False)])
def test_the_close_hint_follows_whether_the_tray_exists(
    real, tmp_path: Path, make_tray, *, ready: bool
) -> None:
    window, _switches, _helper, _requests = _build_main_window(real, tmp_path, make_tray=make_tray)
    try:
        # 建不起來時和 0.6.0 一字不差
        expected = close_hint_text(show_ready=True, tray_ready=ready)
        assert window._close_hint.cget("text") == expected
    finally:
        window._root.destroy()


def test_the_real_tray_is_wired_into_the_main_window(real, tmp_path: Path) -> None:
    # 用 main() 的 _make_tray：Tk 8.6 建不起來、Tk 9.0 建得起來（主視窗銷毀時 Tk 會拿掉圖示）
    window, _switches, _helper, _requests = _build_main_window(
        real, tmp_path, make_tray=app_module._make_tray
    )
    try:
        has_systray = _has_systray(window._root)
        assert window._tray_ready is has_systray
        assert window._close_hint.cget("text") == close_hint_text(
            show_ready=True, tray_ready=has_systray
        )
    finally:
        window._root.destroy()


def test_the_tray_buttons_and_menu_are_the_planned_ones(main_window) -> None:
    window, _switches, _helper = main_window
    assert window._tray.on_left == window._show_window
    assert window._tray.on_right == window._popup_tray_menu
    menu = window._tray_menu
    assert menu.index("end") == len(MENU) - 1
    shown = [
        "" if menu.type(i) == "separator" else menu.entrycget(i, "label") for i in range(len(MENU))
    ]
    assert shown == [label for label, _ in MENU]


def _menu_index(step: str) -> int:
    return next(i for i, (_label, steps) in enumerate(MENU) if step in steps)


def _answering(monkeypatch: pytest.MonkeyPatch, *, confirmed: bool) -> list[str]:
    """代替確認框：記下問了什麼，照樣回答。"""
    asked: list[str] = []

    def answer(title: str, _text: str, **_options: object) -> bool:
        asked.append(title)
        return confirmed

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    return asked


def test_the_lease_item_shows_the_window_then_asks(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    asked = _answering(monkeypatch, confirmed=True)
    window._tray_menu.invoke(_menu_index(STEP_LEASE))
    assert asked == [], "等主視窗畫出來才問，確認框才不會藏在後面"
    window._root.update()
    assert window._root.state() == "normal"
    assert asked == [LEASE_CONFIRM_TITLE]
    assert window._lease.status() is not None
    window._refresh()
    assert "租約開著" in window._tray.updates[-1][0]


def test_the_lease_item_does_nothing_while_closing(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    asked = _answering(monkeypatch, confirmed=True)
    window._closing = True
    window._tray_menu.invoke(_menu_index(STEP_LEASE))
    window._closing = False
    window._root.update()
    assert asked == []


def test_surfacing_never_asks_for_a_lease(main_window, monkeypatch) -> None:
    """Touka 造成的狀態只會讓主視窗浮出，不會跳開租約的確認框。"""
    window, _switches, _helper = main_window
    asked = _answering(monkeypatch, confirmed=True)
    window._service.state = "not_touka"
    window._refresh()
    window._root.update()
    assert window._root.state() == "iconic"
    assert asked == []
    assert window._lease.status() is None


def test_the_confirm_lists_the_folders_that_run_programs(main_window, monkeypatch) -> None:
    """可以跑程式的都列；暫停的、不能上網的也標出來。"""
    window, _switches, _helper = main_window
    entries = [
        (Grant("Run", "D:\\Run", writable=True, executable=True, network=True), True),
        (Grant("Gone", "D:\\Gone", writable=True, executable=True), False),
        (Grant("Read", "D:\\Read", writable=False), True),
    ]
    monkeypatch.setattr(window._grants, "snapshot", lambda: (1, entries))
    listed = [("D:\\Run", True, True), ("D:\\Gone", False, False)]
    assert window._folders_that_run_programs() == listed
    assert [app_module._access_text(grant) for grant, _usable in entries] == [
        "可以跑程式",
        "可以跑程式，不能上網",
        "只能看",
    ]


def test_quitting_with_an_unwritten_lease_end_warns_first(main_window, monkeypatch) -> None:
    """結束紀錄寫不進、正式檔也刪不掉時，結束小幫手的確認框先提醒（對抗式 DEV-B MEDIUM-2）。"""
    window, _switches, _helper = main_window
    monkeypatch.setattr(window._lease, "write_problem", lambda: "where-the-lease-file-is")
    asked: list[str] = []

    def answer(_title, text, **_kwargs) -> bool:
        asked.append(text)
        return False

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    window._close()
    assert len(asked) == 1
    assert asked[0].endswith(lease_close_warning("where-the-lease-file-is"))


def test_stopping_everything_stops_the_programs_before_anything_else(
    main_window, monkeypatch
) -> None:
    """收回租約要等磁碟、等別人放掉鎖；停程式排在它前面（ADR-0353 PR 4c-2）。"""
    window, _switches, _helper = main_window
    order: list[str] = []
    monkeypatch.setattr(window._service, "stop_programs", lambda: order.append("programs"))
    monkeypatch.setattr(window._lease, "end_now", lambda _reason: order.append("lease"))
    window._stop_all()
    assert order == ["programs", "lease"]


def test_no_new_lease_while_something_is_not_stopped(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    assert window._look_before_a_lease() is None
    monkeypatch.setattr(window._service, "not_stopped", lambda: [("D:\\AI", ())])
    assert window._look_before_a_lease() == "run_not_stopped"


@pytest.mark.parametrize("reader", ["load_settings", "ModeSwitches"])
def test_files_that_stay_in_use_do_not_open_the_helper(monkeypatch, tmp_path, reader: str) -> None:
    """當成沒有配對開下去的話，租約會被結束，人還去重新配對。"""
    said: list[str] = []

    def in_use(_file: Path) -> None:
        raise PermissionError(13, "in use", str(tmp_path / "the-file"))

    monkeypatch.setattr(app_module.winapi, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(app_module.winapi, "create_show_event", lambda: None)
    monkeypatch.setattr(app_module, "load_settings", lambda _file: Settings())
    monkeypatch.setattr(
        app_module, "load_environment", lambda *_given: SimpleNamespace(helper_dir=str(tmp_path))
    )
    monkeypatch.setattr(app_module, reader, in_use)
    monkeypatch.setattr(app_module.messagebox, "showerror", lambda _title, text: said.append(text))
    assert app_module.main() == 1
    (text,) = said
    assert "「the-file」" in text
    # 訊息開著時再開一次，第二個只會安靜結束
    assert "先關掉這個訊息，再打開一次" in text


def test_a_file_another_program_really_holds_is_waited_for(tmp_path: Path) -> None:
    """真的不分享地打開它，像掃描中的防毒：放開就讀得到，不會變成沒有配對。"""
    settings_module.save_settings(tmp_path / "settings.json", Settings(token="t"))
    settings_module.save_decision_key(tmp_path / "decision_key", b"k" * 32)
    held = [
        _winapi.CreateFile(str(tmp_path / name), 0x80000000, 0, _winapi.NULL, 3, 0, _winapi.NULL)
        for name in ("settings.json", "decision_key")
    ]
    with pytest.raises(PermissionError):
        (tmp_path / "settings.json").read_bytes()
    letting_go = threading.Timer(0.5, lambda: [_winapi.CloseHandle(one) for one in held])
    letting_go.start()
    assert load_settings(tmp_path / "settings.json").token == "t"
    assert ModeSwitches(tmp_path).decision_key() == b"k" * 32
    letting_go.join()


def test_stopping_everything_ends_the_lease_and_the_batch(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    window._lease.start_lease(window._lease.prepare())
    assert window._lease.status() is not None
    stops: list[bool] = []
    monkeypatch.setattr(window._service, "stop_running", lambda: stops.append(True))
    window._tray_menu.invoke(_menu_index(STEP_STOP_ALL))
    assert window._lease.status() is None
    assert stops == [True]
    assert window._notice.cget("text") == LEASE_STOPPED_TEXT
    assert "已經叫" in LEASE_STOPPED_TEXT, "這時候還不知道停乾淨了沒"
    assert (TRAY_TITLE, LEASE_STOPPED_TEXT) in window._tray.notices


def test_stopping_everything_with_a_locked_lease_file_says_so(main_window, monkeypatch) -> None:
    """收回還沒做完（租約檔刪不掉）：主視窗寫路徑，通知只說去看主視窗（通知有長度上限）。"""
    window, _switches, _helper = main_window
    monkeypatch.setattr(window._service, "stop_running", lambda: None)
    monkeypatch.setattr(window._lease, "write_problem", lambda: "where-the-lease-file-is")
    window._tray_menu.invoke(_menu_index(STEP_STOP_ALL))
    assert window._notice.cget("text") == lease_revoke_pending_text(
        "where-the-lease-file-is", unreadable=False
    )
    assert (TRAY_TITLE, LEASE_REVOKE_PENDING_NOTICE) in window._tray.notices


def test_stopping_everything_with_an_unreadable_lease_file_says_so(
    main_window, monkeypatch
) -> None:
    """租約檔讀不到也刪不掉：主視窗說「讀不到」不是「存不進去」（DEV-B 第 3 輪）。"""
    window, _switches, _helper = main_window
    monkeypatch.setattr(window._service, "stop_running", lambda: None)
    monkeypatch.setattr(window._lease, "unreadable", lambda: True)
    monkeypatch.setattr(window._lease, "write_problem", lambda: "where-the-lease-file-is")
    window._tray_menu.invoke(_menu_index(STEP_STOP_ALL))
    assert window._notice.cget("text") == lease_revoke_pending_text(
        "where-the-lease-file-is", unreadable=True
    )
    assert (TRAY_TITLE, LEASE_REVOKE_PENDING_NOTICE) in window._tray.notices


def test_a_lease_event_is_said_and_notified_once(main_window) -> None:
    window, _switches, _helper = main_window
    window._lease.start_lease(window._lease.prepare())
    reported = window._lease.report()
    assert reported is not None
    window._lease.end_if(reported[0], "touka")
    window._refresh()
    window._refresh()
    touka = [message for _title, message in window._tray.notices if "Touka 結束了租約" in message]
    assert len(touka) == 1


def test_everything_still_fits_with_the_lease_rows(shown_window, monkeypatch) -> None:
    """3b 留下的：最長的狀態說明＋停收列＋兩行模式提示＋最長的租約列，訊息列仍在視窗裡。"""
    window, _requests = shown_window
    monkeypatch.setattr(
        HelperService, "open_paused_until", property(lambda _self: time.monotonic() + 300)
    )
    window._service.state = "touka_older"
    paused = LeaseStatus(end=0, remaining=7 * 24 * 3600, paused=(LEASE_ACCOUNT_UNREAD,))
    monkeypatch.setattr(window._lease, "status", lambda: paused)
    window._refresh()
    window._mode_hint.configure(text="第一行提示\n第二行提示")
    window._notice.configure(text="已儲存。")
    window._root.update()
    notice = window._notice
    assert window._pause_label.winfo_ismapped()
    assert "暫停中" in window._lease_panel._lease_label.cget("text")
    assert notice.winfo_ismapped()
    assert notice.winfo_height() >= notice.winfo_reqheight()
    bottom = notice.winfo_rooty() + notice.winfo_height()
    assert bottom <= window._root.winfo_rooty() + window._root.winfo_height()


def test_the_open_item_brings_the_window_back_without_asking(shown_window, monkeypatch) -> None:
    window, _requests = shown_window
    _press_close(window, monkeypatch)
    window._root.update()
    asked: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox, "askokcancel", lambda title, *_a, **_k: asked.append(title)
    )
    window._tray_menu.invoke(0)
    window._root.update()
    assert window._root.state() == "normal"
    assert asked == []


# --- 可以跑程式的位置規則（ADR-0353 PR 3b）：真的 Windows 才讀得到 ---


def test_every_known_folder_can_be_asked_for() -> None:
    desktop = known_folder_path("Desktop")
    assert desktop is not None
    assert desktop.casefold().endswith("desktop")
    for name in ("Documents", "Downloads", "Startup", "CommonStartup", "Public", "PublicDesktop"):
        assert known_folder_path(name)


def test_path_is_read_from_the_registry_without_expanding() -> None:
    user, machine = registry_environment("Path")
    assert "system32" in machine.casefold()
    assert isinstance(user, str)
    assert registry_environment("TOUKA_NO_SUCH_VALUE") == ["", ""]


def test_the_names_of_all_variables_are_read_without_their_values() -> None:
    """使用者的與系統的。和標準函式庫列出來的比；不印出內容，這是測試的人自己的電腦。"""
    expected = []
    system = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    places = ((winreg.HKEY_CURRENT_USER, "Environment"), (winreg.HKEY_LOCAL_MACHINE, system))
    for root, place in places:
        with winreg.OpenKey(root, place) as key:
            for index in range(winreg.QueryInfoKey(key)[1]):
                expected.append(winreg.EnumValue(key, index)[0])
    names = environment_names()
    same = sorted(names) == sorted(set(expected))
    assert same
    assert "PATHEXT" in names


def test_variable_names_that_cannot_be_read_are_said(monkeypatch) -> None:
    def broken() -> list[str]:
        raise OSError(5, "x")

    assert app_module._variable_names() is not None
    monkeypatch.setattr(app_module.winapi, "environment_names", broken)
    assert app_module._variable_names() is None


def test_variables_are_expanded_and_missing_ones_are_left_as_is() -> None:
    windows = PureWindowsPath(expand_environment("%WINDIR%"))
    assert windows.is_absolute()
    assert windows.name.casefold() == "windows"
    assert expand_environment("%TOUKA_NO_SUCH_VARIABLE%") == "%TOUKA_NO_SUCH_VARIABLE%"


def test_drives_that_keep_no_permissions_are_found(monkeypatch) -> None:
    kinds = {
        "C:\\": "fixed",
        "D:\\": "cdrom",
        "E:\\": "removable",
        "F:\\": "removable",
        "N:\\": "remote",
    }
    asked: list[str] = []

    def keeps(drive: str) -> bool:
        asked.append(drive)
        if drive == "F:\\":
            # 空的讀卡機
            raise OSError(21, drive)
        return drive == "C:\\"

    monkeypatch.setattr(winapi_module.os, "listdrives", lambda: list(kinds))
    monkeypatch.setattr(winapi_module, "drive_type", kinds.get)
    monkeypatch.setattr(winapi_module, "keeps_permissions", keeps)
    assert drives_without_permissions() == ["E:\\"]
    assert asked == ["C:\\", "E:\\", "F:\\"]


def test_the_system_drive_of_this_computer_keeps_permissions() -> None:
    assert PureWindowsPath(expand_environment("%WINDIR%")).anchor not in (
        drives_without_permissions()
    )


def test_the_real_location_follows_a_junction(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    _junction(tmp_path / "link", target)
    assert real_location(str(tmp_path / "link" / "x")) is None
    (target / "x").mkdir()
    real = real_location(str(tmp_path / "link" / "x"))
    assert real is not None
    assert real.casefold() == real_location(str(target / "x")).casefold()  # type: ignore[union-attr]
    assert real_location(str(tmp_path / "missing")) is None


def test_the_real_location_rules_read_this_computer(tmp_path: Path) -> None:
    # 用小幫手自己的展開讀這台電腦的環境變數；不存在的（原樣留下 %X%）不放
    names = ("PATH", "USERPROFILE", "HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "PSModulePath")
    expanded = {name: expand_environment(f"%{name}%") for name in names}
    environ = {name: value for name, value in expanded.items() if value != f"%{name}%"}
    env = replace(_environment(tmp_path), user_profile=environ["USERPROFILE"])
    checker = ExecLocations(app_module.exec_location_sources(env, RealFs(), environ))
    assert checker.blocked()
    with pytest.raises(Refused) as caught:
        checker(str(tmp_path))
    assert caught.value.code == "exec_location"


def _icacls(path: Path, *args: str) -> None:
    """只改測試自己建的暫存資料夾的權限。"""
    # 固定的系統工具、參數是測試自己的暫存路徑（ADR-0353 PR 3b）
    subprocess.run(["icacls", str(path), *args], check=True, capture_output=True)  # noqa: S603, S607


def test_ordinary_permissions_are_not_special(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert acl_is_special(str(plain)) is False


def test_permissions_that_do_not_follow_the_parent_are_special(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    _icacls(kept, "/inheritance:d")
    assert acl_is_special(str(kept)) is True


def test_an_explicit_grant_to_everyone_is_special(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    _icacls(shared, "/grant", "*S-1-1-0:(R)")
    assert acl_is_special(str(shared)) is True


def test_a_group_allowed_by_the_parent_is_not_special(tmp_path: Path) -> None:
    """沿用上層的是磁碟的預設，不是這個資料夾自己開放的。"""
    shared = tmp_path / "shared"
    shared.mkdir()
    _icacls(shared, "/grant", "*S-1-1-0:(OI)(CI)(R)")
    inside = shared / "inside"
    inside.mkdir()
    assert "S-1-1-0" in {sid for _kind, _flags, sid in file_access(str(inside))[1] or ()}
    assert acl_is_special(str(inside)) is False


def test_a_new_folder_is_really_made_and_looks_ordinary(tmp_path: Path, monkeypatch) -> None:
    """請小幫手建的（ADR-0398）：只建一層；沿用上層的權限不算特殊，不然會變成要按兩次。"""
    monkeypatch.setattr(grants_module, "SYSTEM_FOLDER_NAMES", frozenset())
    parent = tmp_path / "AI"
    parent.mkdir()
    _icacls(parent, "/grant", "*S-1-1-0:(OI)(CI)(R)")
    book = GrantBook(
        tmp_path / "g.json",
        fs=RealFs(),
        env=_environment(tmp_path),
        drive_type=lambda _a: "fixed",
        exec_locations=lambda _path, _also=(): None,
        exec_records=ExecRecords(tmp_path / "exec"),
    )
    book.set_mount_roots([])
    with pytest.raises(Refused) as caught:
        book.create_exec_folder(str(parent / "no"), "New")
    assert (caught.value.code, list(parent.iterdir())) == ("not_found", [])
    made = parent / "New"
    assert book.check_new_exec_folder(str(made)) == str(made)
    assert not made.exists()
    assert book.create_exec_folder(str(parent), "New") == str(made)
    assert [item.name for item in parent.iterdir()] == ["New"]
    assert acl_is_special(str(made)) is False
    with pytest.raises(Refused) as caught:
        book.check_new_exec_folder(str(made))
    assert caught.value.code == "exists"


def test_the_scan_sees_hard_links_on_windows(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    result = scan_folder(
        str(root), fs=RealFs(), clock=lambda: 1.0, pathext=(), special_acl=acl_is_special
    )
    assert result.entries_seen == 1
    os.link(root / "a.txt", tmp_path / "outside.txt")
    with pytest.raises(Refused) as caught:
        scan_folder(
            str(root), fs=RealFs(), clock=lambda: 1.0, pathext=(), special_acl=acl_is_special
        )
    assert caught.value.code == "hard_link"


def test_the_scan_refuses_a_junction_on_windows(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    _junction(root / "sub" / "link", outside)
    with pytest.raises(Refused) as caught:
        scan_folder(
            str(root), fs=RealFs(), clock=lambda: 1.0, pathext=(), special_acl=acl_is_special
        )
    assert caught.value.code == "link"


@pytest.mark.parametrize("name", ["lib.", "lib "])
def test_the_scan_refuses_names_windows_would_rewrite(tmp_path: Path, name: str) -> None:
    """結尾的點或空白只能用長路徑前綴建；一般路徑會看到 ``lib``，連結檢查會看錯。"""
    root = tmp_path / "root"
    (root / "lib").mkdir(parents=True)
    os.mkdir("\\\\?\\" + str(root / "lib") + name[-1])
    with pytest.raises(Refused) as caught:
        scan_folder(
            str(root), fs=RealFs(), clock=lambda: 1.0, pathext=(), special_acl=acl_is_special
        )
    assert caught.value.code == "bad_path"
    assert caught.value.detail == name
    os.rmdir("\\\\?\\" + str(root / "lib") + name[-1])


# --- 開放成可以跑程式、收回之後（ADR-0353 PR 4b）---


@pytest.fixture
def opening(main_window, monkeypatch, tmp_path):
    """走訪完、按了確認：開放的工作放在 ``works`` 裡還沒跑。"""
    window, _switches, _helper = main_window
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    window._scan_then(str(tmp_path / "Open"), executable=True)
    works.pop(0)()
    # 走訪要經過籠子那一邊：它多看擁有者、有沒有程式開著寫，並記下是哪一個資料夾
    assert window._cages.scanned == [str(tmp_path / "Open")]
    shown = window._scan_window
    shown._poll()
    assert str(shown._confirm["text"]) == EXEC_CONFIRM_LABEL

    def confirm(result) -> None:
        def work(_scan, *, progress, **_options):
            progress(12)
            if isinstance(result, Exception):
                raise result
            return result

        window._cages.open_executable = work
        shown._confirmed()

    return window, shown, works, confirm


def test_confirming_shows_where_it_is_until_it_is_open(opening) -> None:
    window, shown, works, confirm = opening
    confirm(Grant("Comfy", "D:\\AI\\Comfy", writable=True, executable=True))
    text = str(shown._status["text"])
    assert "正在設權限" in text
    assert "venv\\a⍰.py" in text
    assert str(shown._confirm["state"]) == "disabled"
    works.pop(0)()
    shown._poll()
    assert window._scan_window is None
    assert str(window._notice["text"]) == "已開放「Comfy」。"


@pytest.mark.parametrize("way", ["picked", "onedrive", "looked first"])
def test_a_folder_opened_in_the_main_window_says_so(main_window, monkeypatch, way: str) -> None:
    """從主視窗開的一般資料夾：開了之後說圖片也看得到（ADR-0399）。"""
    window, _switches, _helper = main_window
    grant = Grant("Notes", "D:\\Notes", writable=False)
    monkeypatch.setattr(app_module.filedialog, "askdirectory", lambda **_k: grant.path)
    monkeypatch.setattr(window._grants, "add", lambda _path, *, writable: grant)
    monkeypatch.setattr(window._grants, "needs_onedrive_hint", lambda _grant: way == "onedrive")
    if way == "looked first":
        window._opened(grant)
    else:
        window._add(writable=False)
    said = str(window._notice["text"])
    assert said.endswith(PICTURES_SEEN)
    assert said.startswith("這是 OneDrive" if way == "onedrive" else "已開放「Notes」。")


def _shown_texts(widget) -> list[str]:
    own = [str(widget["text"])] if "text" in widget.keys() else []
    return own + [text for child in widget.winfo_children() for text in _shown_texts(child)]


@pytest.mark.parametrize("online", [True, False])
def test_the_folder_opens_as_the_window_says(
    main_window, monkeypatch, tmp_path, online: bool
) -> None:
    """視窗開著的時候名單變了：還是照視窗寫的開（ADR-0383）。"""
    window, _switches, _helper = main_window
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    answers = [online, not online]
    monkeypatch.setattr(window._grants, "opens_online", lambda _path: answers.pop(0))
    window._scan_then(str(tmp_path / "Open"), executable=True)
    shown = window._scan_window
    assert exec_confirm_rules(online=online) in _shown_texts(shown._window)
    works.pop(0)()
    shown._poll()
    asked: list[object] = []

    def make(_scan, *, online: bool, **_options) -> Grant:
        asked.append(online)
        return Grant("Comfy", "D:\\Comfy", writable=True, executable=True, network=online)

    window._cages.open_executable = make
    shown._confirmed()
    works.pop(0)()
    assert asked == [online]


def test_cancelling_waits_so_it_can_say_how_much_changed(opening) -> None:
    window, shown, works, confirm = opening
    confirm(OpenStopped("cancelled", "", 34))
    shown.close()
    assert window._scan_window is shown
    shown._poll()
    assert str(shown._status["text"]) == EXEC_STOPPING
    works.pop(0)()
    shown._poll()
    text = str(shown._status["text"])
    assert text.startswith("沒有開放：已取消")
    assert "34 項已經改成只有你能用" in text
    shown.close()
    assert window._scan_window is None


@contextmanager
def _held(path: str):
    """代替 ``CageKeeper.held``。"""
    info = os.lstat(path)
    yield SimpleNamespace(is_dir=True, tag=0, volume=info.st_dev, file=info.st_ino)


def test_a_python_is_offered_only_where_it_can_go(main_window, monkeypatch, tmp_path) -> None:
    """安裝程式放的那一份才有得放；已經有的不動；正在用的籠子裡不放（ADR-0353 PR 6b）。"""
    window, _switches, _helper = main_window
    folder = tmp_path / "Comfy"
    folder.mkdir()
    asked: list[str] = []
    answers = [False, True]

    def ask(_title: str, text: str, **_options: object) -> bool:
        asked.append(text)
        return answers.pop(0)

    monkeypatch.setattr(app_module.messagebox, "askyesno", ask)
    assert window._ask_starter(str(folder)) is None
    window._cages.held = _held
    window._own_python = tmp_path / "python"
    assert window._ask_starter(str(folder)) is None
    assert isinstance(window._ask_starter(str(folder)), Starter)
    assert asked == [STARTER_ASK, STARTER_ASK]
    monkeypatch.setattr(window._grants, "cage_at", lambda _path: "cage")
    assert window._ask_starter(str(folder)) is None
    monkeypatch.setattr(window._grants, "cage_at", lambda _path: None)
    (folder / PYTHON_FOLDER).mkdir()
    assert window._ask_starter(str(folder)) is None
    assert str(window._notice["text"]) == STARTER_THERE
    assert len(asked) == 2


@pytest.mark.parametrize("opened", [True, False])
def test_the_python_stays_only_if_the_folder_opened(
    main_window, monkeypatch, tmp_path, opened: bool
) -> None:
    window, _switches, _helper = main_window
    source, folder = tmp_path / "python", tmp_path / "Comfy"
    for made in (source, folder):
        made.mkdir()
    (source / "python.exe").write_bytes(b"MZ")
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    checked: list[object] = []

    def scan(path: str, *, prepare, **options):
        prepare(path, cancelled=options["cancelled"], progress=options["progress"])
        return window._grants.scan(path, **options)

    def make(_scan, *, verify, **_options):
        checked.append(verify(lambda: False))
        if not opened:
            raise OpenStopped("cage_failed", "", 0)
        return Grant("Comfy", str(folder), writable=True, executable=True)

    window._cages.scan, window._cages.open_executable = scan, make
    starter = Starter(source, _held)
    window._scan_then(str(folder), executable=True, starter=starter)
    shown = window._scan_window
    starter.copying = True
    shown._poll()
    assert str(shown._status["text"]) == starter_progress_text(0)
    works.pop(0)()
    assert starter.copying is False
    shown._poll()
    assert (folder / PYTHON_FOLDER / "python.exe").exists()
    shown._confirmed()
    works.pop(0)()
    shown._poll()
    if not opened:
        (folder / PYTHON_FOLDER / "mine.txt").write_bytes(b"mine")
        shown.close()
    works.pop(0)()
    window._refresh_cages()
    assert checked == [None]
    assert (folder / PYTHON_FOLDER / "python.exe").exists() is opened
    said = str(window._notice["text"])
    assert ("沒有拿乾淨" in said) is not opened
    if not opened:
        assert "沒有開放" in said
        assert window._tray.notices[-1][1] == said


@pytest.mark.parametrize("left", [False, True])
def test_quitting_takes_the_python_away_first(
    main_window, monkeypatch, tmp_path, left: bool
) -> None:
    """人還在看清單就結束小幫手：拿掉它；拿不乾淨就說留在哪裡。"""
    window, _switches, _helper = main_window
    source, folder = tmp_path / "python", tmp_path / "Comfy"
    for made in (source, folder):
        made.mkdir()
    (source / "python.exe").write_bytes(b"MZ")
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)

    def scan(path: str, *, prepare, **options):
        prepare(path, cancelled=options["cancelled"], progress=options["progress"])
        return window._grants.scan(path, **options)

    window._cages.scan = scan
    window._scan_then(str(folder), executable=True, starter=Starter(source, _held))
    works.pop(0)()
    if left:
        (folder / PYTHON_FOLDER / "mine.txt").write_bytes(b"mine")
    said: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox, "showwarning", lambda _title, text, **_options: said.append(text)
    )
    monkeypatch.setattr(app_module.messagebox, "askokcancel", lambda *_a, **_k: True)
    monkeypatch.setattr(window._service, "request_close", lambda: CLOSE_NOW)
    gone: list[bool] = []
    monkeypatch.setattr(window._root, "destroy", lambda: gone.append(True))
    window._close()
    assert gone == [True]
    assert (folder / PYTHON_FOLDER).exists() is left
    place = str(folder / PYTHON_FOLDER)
    assert said == ([starter_left_text(place, None)] if left else [])
    assert all("沒有開放" in text for text in said)
    assert str(window._notice["text"]) == STARTER_LEAVING
    # 已經收過的不再收、不再說
    said.clear()
    window._say("")
    window._close()
    assert (said, str(window._notice["text"])) == ([], "")


def test_the_last_python_is_tidied_up_before_another_folder(
    main_window, monkeypatch, tmp_path
) -> None:
    """每一條開放的路都等上一份收完，位置才放出來（ADR-0384）。"""
    window, _switches, _helper = main_window
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    assert window._service.claim_opening()
    last = Starter(tmp_path / "python", _held)
    window._opening_over(last, lambda _opened: window._service.release_opening(), False)
    asked: list[str] = []
    monkeypatch.setattr(window._grants, "check_can_add_executable", asked.append)
    window._check_then_scan(str(tmp_path))
    assert (str(window._notice["text"]), asked) == (OPENING_BUSY, [])
    window._say("")
    window._scan_then(str(tmp_path), executable=False)
    assert (str(window._notice["text"]), window._scan_window) == (OPENING_BUSY, None)
    works.pop()()
    assert last.over
    window._scan_then(str(tmp_path), executable=False)
    assert window._scan_window is not None


def test_a_new_folder_is_not_made_while_another_is_being_opened(
    main_window, monkeypatch, tmp_path
) -> None:
    """不先建好才說要等：留下空資料夾，同一個名稱又建不了。"""
    window, _switches, _helper = main_window
    done: list[str] = []
    monkeypatch.setattr(
        app_module.filedialog, "askdirectory", lambda **_k: done.append("where") or ""
    )
    monkeypatch.setattr(
        window._grants, "create_exec_folder", lambda *_a: done.append("made") or str(tmp_path)
    )
    assert window._service.claim_opening()
    for press in (
        window._new_exec_folder,
        # 正在打名稱時才被佔住
        lambda: window._made_exec_folder(str(tmp_path), "New"),
    ):
        window._say("")
        press()
        assert (str(window._notice["text"]), done) == (OPENING_BUSY, [])


def test_a_new_folder_that_has_to_wait_says_it_is_there(main_window, monkeypatch, tmp_path) -> None:
    """建好之後、還在問要不要放 Python 時，Touka 的設定剛好送來。"""
    window, _switches, _helper = main_window
    made = str(tmp_path / "New")
    monkeypatch.setattr(window._grants, "create_exec_folder", lambda *_a: made)
    monkeypatch.setattr(
        window, "_ask_starter", lambda _path: window._service.claim_opening() and None
    )
    window._made_exec_folder(str(tmp_path), "New")
    assert str(window._notice["text"]) == NEW_FOLDER_WAITS.format(path=made)
    assert window._scan_window is None


def test_a_window_that_only_shows_why_it_failed_is_not_in_the_way(
    main_window, monkeypatch, tmp_path
) -> None:
    """失敗後留著的視窗不算忙碌：再開一次就換掉，不必先關。"""
    window, _switches, _helper = main_window
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    window._scan_then(str(tmp_path / "Missing"), executable=False)
    failed = window._scan_window
    # 還在檢查時只叫到前面
    window._scan_then(str(tmp_path / "Open"), executable=False)
    assert window._scan_window is failed
    works.pop(0)()
    failed._poll()
    assert str(failed._status["text"]).startswith("沒有開放：")
    window._scan_then(str(tmp_path / "Open"), executable=False)
    assert window._scan_window is not failed
    assert len(works) == 1


def test_a_window_that_cannot_be_drawn_lets_go_of_the_place(
    main_window, monkeypatch, tmp_path
) -> None:
    window, _switches, _helper = main_window

    def broken(*_args, **_settings) -> None:
        raise tkinter.TclError

    monkeypatch.setattr(app_module, "ExecScanWindow", broken)
    window._scan_then(str(tmp_path / "Open"), executable=False)
    assert "沒有開放" in str(window._notice["text"])
    assert "沒有開放" in window._tray.notices[-1][1]
    assert not window._service.opening_busy


def _workspace(window, folder: Path, **changes) -> WorkspaceRequest:
    """Touka 送來、檢查過、等人按的設定。"""
    values = {
        "path": str(folder),
        "folder": str(folder),
        "writable": False,
        "executable": False,
        "network": False,
        "python": False,
        "souls": (),
        "digest": "d",
        "kind": ADD,
        "seen": window._grants.seen(str(folder)),
        "state": STATE_OPENABLE,
    }
    request = WorkspaceRequest(**{**values, **changes})
    window._gate.offer("w1", request, 300.0, requester="owner")
    window._sync_approval()
    return request


def test_a_lease_that_cannot_be_read_is_said_in_the_window(
    main_window, monkeypatch, tmp_path
) -> None:
    window, _switches, _helper = main_window
    monkeypatch.setattr(window._lease, "unreadable", lambda: True)
    _workspace(window, tmp_path, writable=True, executable=True, kind=EXECUTABLE)
    shown = "".join(box.text.get("1.0", "end") for box in window._approval.boxes)
    assert "不確定有沒有租約" in shown


def test_agreeing_in_the_window_opens_the_folder(main_window, monkeypatch, tmp_path) -> None:
    window, _switches, _helper = main_window
    folder = tmp_path / "Notes"
    folder.mkdir()
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    _workspace(window, folder)
    asking = window._approval
    assert isinstance(asking, WorkspaceWindow)
    # 太早按：視窗留著，寫為什麼
    window._approve_workspace(window._gate.current, None)
    assert str(asking.hint["text"]) == refusal_text("too_soon")
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    window._sync_approval()
    assert window._approval is None
    assert window._service.opening_busy
    shown = window._scan_window
    works.pop(0)()
    shown._poll()
    assert "Notes" in {grant.name for grant in window._grants.grants()}
    assert not window._service.opening_busy
    # 上一個的結果留著，下一個被按了同意才關
    other = tmp_path / "Other"
    other.mkdir()
    window._gate._cooldown_until = 0.0
    _workspace(window, other)
    monkeypatch.setattr(window._gate, "_clock", lambda: 4.0)
    assert window._scan_window is shown
    window._approve_workspace(window._gate.current, None)
    assert window._scan_window is not shown


# --- 順便開始租約（ADR-0398）---


@pytest.fixture
def leasing(main_window, monkeypatch, tmp_path):
    """Touka 送來的「可以跑程式」設定，連同 7 天租約，等人按。背景的工作叫了才跑。"""
    window, _switches, _helper = main_window
    folder = tmp_path / "Comfy"
    folder.mkdir()
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    grant = Grant("Comfy", str(folder), writable=True, executable=True)
    result = ScanResult(str(folder), 0.0, 1, (), (), (), ())

    def make(*_args, **_options) -> Grant:
        window._grants._put([grant], [Cage(new_cage_name(), str(folder), 1, 1, READY)])
        return grant

    window._cages.scan = lambda _path, **_options: result
    window._cages.open_executable = make

    def ask() -> None:
        _workspace(
            window, folder, writable=True, executable=True, kind=EXECUTABLE, with_lease=True
        )

    def agree() -> None:
        monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
        window._approval.approve.configure(state="normal")
        window._approval.approve.invoke()

    def finish() -> None:
        # 收掉的視窗，背景的工作也要做完
        shown = window._last_opening
        while works:
            works.pop(0)()
            shown._poll()

    return window, ask, agree, finish


def _shown(window) -> str:
    return "".join(box.text.get("1.0", "end") for box in window._approval.boxes)


def test_agreeing_opens_the_folder_and_the_lease(leasing) -> None:
    """一次同意，兩件都做完，結果自己收掉、通知一次。"""
    window, ask, agree, finish = leasing
    ask()
    assert len(window._approval.boxes) == 3
    assert "（這次要開放的）" in _shown(window)
    assert window._lease.status() is None
    agree()
    assert window._lease.status() is None
    finish()
    assert window._lease.status() is not None
    assert window._service._workspace_lease == "started"
    assert not window._service.opening_busy
    window._root.update()
    assert window._scan_window is None
    told = [text for _title, text in window._tray.notices if "已開放「Comfy」" in text]
    assert len(told) == 1
    assert "7 天的租約也開始了" in told[0]


@pytest.mark.parametrize("ends", ["cancelled", "waits", "waits, cancelled again", "blocked"])
def test_quitting_is_remembered(leasing, monkeypatch, ends: str) -> None:
    """結束的確認框開著、等著關的時候都不開租約；真的不結束了才恢復。"""
    window, _ask, _agree, _finish = leasing
    seen: list[bool] = []
    answers = [ends != "cancelled", False]

    def asked(*_args, **_options) -> bool:
        seen.append(window._lease_offers.quitting())
        return answers.pop(0)

    monkeypatch.setattr(app_module.messagebox, "askokcancel", asked)
    monkeypatch.setattr(
        window._service, "request_close", lambda: "blocked" if ends == "blocked" else CLOSE_WAIT
    )
    assert not window._lease_offers.quitting()
    window._close()
    waits = ends.startswith("waits")
    assert (seen, window._lease_offers.quitting()) == ([True], waits)
    if ends == "waits, cancelled again":
        window._close()
        assert (seen, window._lease_offers.quitting()) == ([True, True], True)
    window._closing = False


def test_quitting_that_went_wrong_does_not_stay(leasing, monkeypatch) -> None:
    window, _ask, _agree, _finish = leasing
    monkeypatch.setattr(app_module.messagebox, "askokcancel", MagicMock(side_effect=OSError))
    with pytest.raises(OSError):
        window._close()
    assert not window._lease_offers.quitting()


@pytest.mark.parametrize("when", ["before", "after"])
def test_stopping_everything_leaves_no_lease(leasing, when: str) -> None:
    window, ask, agree, finish = leasing
    ask()
    if when == "before":
        window._stop_all()
        agree()
        finish()
        # 按同意在後面：資料夾照開，租約要重新決定
        assert "Comfy" in {grant.name for grant in window._grants.grants()}
        assert "等的時候情況變了" in str(window._notice["text"])
    else:
        agree()
        window._stop_all()
        finish()
        assert "Comfy" not in {grant.name for grant in window._grants.grants()}
    assert window._lease.status() is None


def test_a_broken_offer_still_shows_the_folder_window(leasing, monkeypatch) -> None:
    window, ask, agree, finish = leasing
    monkeypatch.setattr(window._folder_watch, "look_now", MagicMock(side_effect=OSError))
    ask()
    assert len(window._approval.boxes) == 2
    assert "這次不能一起開租約" in _shown(window)
    agree()
    finish()
    assert "Comfy" in {grant.name for grant in window._grants.grants()}
    assert (window._lease.status(), window._service._workspace_lease) == (None, "not_started")


def test_one_look_that_goes_wrong_after_opening_is_a_reason(leasing, monkeypatch) -> None:
    window, ask, agree, finish = leasing
    monkeypatch.setattr(window._folder_watch, "look_for_a_job", MagicMock(side_effect=OSError))
    ask()
    agree()
    finish()
    assert "Comfy" in {grant.name for grant in window._grants.grants()}
    assert window._lease.status() is None
    assert "租約沒有開始" in str(window._scan_window._status["text"])


def test_a_program_that_did_not_stop_is_in_the_way(leasing, monkeypatch) -> None:
    window, ask, agree, finish = leasing
    ask()
    monkeypatch.setattr(window._service, "not_stopped", lambda: [("D:\\Old", ())])
    agree()
    finish()
    assert window._lease.status() is None
    assert refusal_text("run_not_stopped") in str(window._scan_window._status["text"])


@pytest.mark.parametrize("how", ["next round", "quitting"])
def test_the_main_window_says_where_a_new_folder_is_left(
    main_window, monkeypatch, tmp_path, how: str
) -> None:
    """建好之後關掉視窗：主視窗自己會說留在哪裡（ADR-0398）。"""
    window, _switches, _helper = main_window
    made = tmp_path / "Fresh"
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)
    result = ScanResult(str(made), 0.0, 1, (), (), (), ())
    window._cages.scan = lambda _path, **_options: result

    def make(_parent: str, _name: str) -> str:
        made.mkdir()
        return str(made)

    monkeypatch.setattr(window._grants, "create_exec_folder", make)
    _workspace(
        window, made, writable=True, executable=True, kind=EXECUTABLE, create=True, once=True
    )
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    shown = window._scan_window
    works.pop(0)()
    shown._poll()
    assert "再按一次" in str(shown._status["text"])
    shown.close()
    assert window._scan_window is None
    boxes: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox, "showwarning", lambda _title, text, **_options: boxes.append(text)
    )
    if how == "quitting":
        monkeypatch.setattr(window._root, "destroy", lambda: None)
        window._leave()
        assert [f"留在 {made}" in text for text in boxes] == [True]
    else:
        window._refresh_cages()
        assert f"留在 {made}" in str(window._notice["text"])
        assert f"留在 {made}" in window._tray.notices[-1][1]


@pytest.mark.parametrize(
    ("own", "there", "reopening", "note"),
    [
        (True, False, False, ""),
        (False, False, False, STARTER_NONE),
        (True, True, False, STARTER_THERE),
        (True, False, True, STARTER_REOPENED),
    ],
)
def test_no_python_does_not_stop_the_folder(
    main_window, monkeypatch, tmp_path, own: bool, there: bool, reopening: bool, note: str
) -> None:
    """放不了 Python 的照樣開放，寫為什麼沒有放。"""
    window, _switches, _helper = main_window
    folder = tmp_path / "Comfy"
    folder.mkdir()
    if there:
        (folder / PYTHON_FOLDER).mkdir()
    window._cages.held = _held
    window._own_python = tmp_path / "python" if own else None
    monkeypatch.setattr(app_module, "_spawn", lambda _work: None)
    grant = Grant("Comfy", str(folder), writable=True, executable=True) if reopening else None
    _workspace(
        window,
        folder,
        writable=True,
        executable=True,
        python=True,
        kind=EXECUTABLE,
        seen=Seen(grant, None, 0),
    )
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    assert (window._starter is not None, window._scan_window._note) == (not note, note)


def test_trouble_right_after_agreeing_lets_go_of_the_place(
    main_window, monkeypatch, tmp_path
) -> None:
    window, _switches, _helper = main_window

    def broken(*_args, **_settings) -> None:
        raise PermissionError

    monkeypatch.setattr(window, "_why_no_python", broken)
    window._cages.held = _held
    _workspace(window, tmp_path, writable=True, executable=True, python=True, kind=EXECUTABLE)
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    assert (window._scan_window, window._service.opening_busy) == (None, False)
    assert "沒有開放" in window._tray.notices[-1][1]
    assert "請從 Touka 重新送" in window._tray.notices[-1][1]


def test_a_wider_setting_whose_window_cannot_be_drawn_did_not_close_the_folder(
    main_window, monkeypatch, tmp_path
) -> None:
    window, _switches, _helper = main_window

    def broken(*_args, **_settings) -> None:
        raise tkinter.TclError

    window._grants._put([Grant("Notes", str(tmp_path), writable=False)], [])
    monkeypatch.setattr(app_module, "WorkspaceScanWindow", broken)
    _workspace(window, tmp_path, writable=True, kind=WIDEN)
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    assert not window._service.opening_busy
    said = window._tray.notices[-1][1]
    assert said.startswith("沒有改：")
    assert "請從 Touka 重新送" in said


@pytest.mark.parametrize("when", ["later", "quitting", "tidied", "unseen"])
def test_a_python_left_in_an_open_folder_does_not_say_it_is_closed(
    main_window, monkeypatch, tmp_path, when: str
) -> None:
    """放不進去、又拿不乾淨，資料夾照樣開了：最後看到的那一句不能說沒有開放。

    結束小幫手時，收尾還沒輪到（``quitting``）、剛收完還沒說（``tidied``）、背景剛做完視窗還沒來看
    （``unseen``）都一樣。
    """
    window, _switches, _helper = main_window
    source, folder = tmp_path / "python", tmp_path / "Comfy"
    for made in (source, folder):
        made.mkdir()
    (source / "python.exe").write_bytes(b"MZ")
    works: list = []
    monkeypatch.setattr(app_module, "_spawn", works.append)

    def busy(_self, staged: Path, _final: Path) -> None:
        # 別的程式放了東西進來，也改不了名
        (staged / "mine.txt").write_bytes(b"mine")
        raise PermissionError

    def scan(path: str, *, prepare=None, **options):
        if prepare is not None:
            prepare(path, cancelled=options["cancelled"], progress=options["progress"])
        return window._grants.scan(path, **options)

    monkeypatch.setattr(Starter, "_rename", busy)
    window._cages.held, window._own_python = _held, source
    window._cages.scan = scan
    grant = Grant("Comfy", str(folder), writable=True, executable=True)

    def make(*_args, **_options) -> Grant:
        window._grants._put([grant], [Cage(new_cage_name(), str(folder), 1, 1, READY)])
        return grant

    window._cages.open_executable = make
    _workspace(window, folder, writable=True, executable=True, python=True, kind=EXECUTABLE)
    monkeypatch.setattr(window._gate, "_clock", lambda: 2.0)
    window._approve_workspace(window._gate.current, None)
    shown = window._scan_window
    works.pop(0)()
    shown._poll()
    if not works:
        shown._confirmed()
    works.pop(0)()
    if when != "unseen":
        shown._poll()
        assert str(shown._status["text"]).startswith("已開放「Comfy」")
    said: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox, "showwarning", lambda _title, text, **_options: said.append(text)
    )
    if when in ("later", "tidied"):
        works.pop(0)()
    if when != "later":
        monkeypatch.setattr(window._root, "destroy", lambda: None)
        window._leave()
    else:
        window._refresh_cages()
        said.append(window._tray.notices[-1][1])
        assert said[-1] == str(window._notice["text"])
    assert len(said) == 1
    assert "touka-python" in said[0]
    assert "已經開放" in said[0]
    assert "沒有開放" not in said[0]


def test_a_python_left_in_a_stopped_folder_does_not_say_it_is_open(main_window, tmp_path) -> None:
    """停用的還在名單上，重新開放沒做成：籠子在的才是開著。"""
    window, _switches, _helper = main_window
    folder = tmp_path / "Comfy"
    left = str(folder / PYTHON_FOLDER)
    window._grants._put([Grant("Comfy", str(folder), writable=True, executable=True)], [])
    assert window._left_text(left).startswith("沒有開放，")
    _with_cages(window, Cage(new_cage_name(), str(folder), 1, 1, READY))
    assert window._left_text(left).startswith("資料夾已經開放，")
    window._grants._put([Grant("Comfy", str(folder), writable=True)], [])
    assert window._left_text(left).startswith("沒有改成可以跑程式，")


def test_a_python_is_still_taken_away_without_a_thread(main_window, monkeypatch, tmp_path) -> None:
    window, _switches, _helper = main_window
    starter = Starter(tmp_path / "python", _held)

    def no_thread(_work) -> None:
        raise RuntimeError

    monkeypatch.setattr(app_module, "_spawn", no_thread)
    released: list[bool] = []
    window._opening_over(starter, released.append, False)
    assert (starter.over, released) == (True, [False])


def test_a_second_close_does_not_wait(opening) -> None:
    """有東西卡住停不下來時，視窗還是關得掉。"""
    window, shown, _works, confirm = opening
    confirm(OpenStopped("cancelled", "", 1))
    shown.close()
    shown.close()
    assert window._scan_window is None


def _rows(window) -> list[tuple[str, ...]]:
    table = window._grant_table
    return [tuple(map(str, table.item(row, "values"))) for row in table.get_children()]


def test_one_without_a_cage_has_to_be_opened_again(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    book = window._grants
    running = replace(book.grants()[0], executable=True)
    monkeypatch.setattr(book, "grants", lambda: [running])
    monkeypatch.setattr(book, "paused_names", lambda: [running.name])
    monkeypatch.setattr(book, "needs_reopening", lambda _grant: True)
    started: list[str] = []
    monkeypatch.setattr(window, "_check_then_scan", started.append)
    window._refresh_grants()
    assert _rows(window)[0][3] == "要重新開放"
    assert "改成可以跑程式" in str(window._notice["text"])
    # 只說一次，不蓋掉後來的訊息
    window._say("x")
    window._refresh_grants_status()
    assert str(window._notice["text"]) == "x"
    window._grant_table.selection_set(running.name)
    window._make_exec()
    assert started == [running.path]
    # 沒連上 Touka：不說「已經開放」，開放前的檢查會說是為什麼
    monkeypatch.setattr(book, "needs_reopening", lambda _grant: False)
    monkeypatch.setattr(book, "is_usable", lambda _grant: False)
    window._refresh_grants()
    assert _rows(window)[0][3] == "暫停"
    window._grant_table.selection_set(running.name)
    window._make_exec()
    assert started == [running.path] * 2
    monkeypatch.setattr(book, "is_usable", lambda _grant: True)
    window._make_exec()
    assert started == [running.path] * 2
    assert "不用再開一次" in str(window._notice["text"])


@pytest.mark.parametrize("network", [True, False])
@pytest.mark.parametrize("button", ["_remove", "_toggle"])
def test_a_folder_that_runs_programs_is_only_removed_after_asking(
    main_window, monkeypatch, button: str, network: bool
) -> None:
    window, _switches, _helper = main_window
    book = window._grants
    running = replace(book.grants()[0], executable=True, network=network)
    monkeypatch.setattr(book, "grants", lambda: [running])
    removed: list[str] = []
    monkeypatch.setattr(book, "remove", removed.append)
    asked: list[str] = []
    answers = iter([False, True])

    def ask(_title: str, text: str, *, default: str) -> bool:
        asked.append(text)
        return default == "no" and next(answers)

    monkeypatch.setattr(app_module.messagebox, "askyesno", ask)
    for kept in (True, False):
        window._grant_table.selection_set(running.name)
        getattr(window, button)()
        assert removed == ([] if kept else [running.name])
    said = f"拿掉「{running.name}」的話，靈魂在裡面正在跑的程式會停"
    assert [said in text for text in asked] == [True, True]
    assert ["會變回可以上網" in text for text in asked] == [not network] * 2


# --- 定期檢查的結果（ADR-0353 PR 4e）---

WATCHED = "D:\\AI\\Comfy"


def _seen(rel: str, **changes) -> AutoRunItem:
    return AutoRunItem(rel, "x", **changes)


def _finding(*rels: str, hidden: int = 0) -> Finding:
    cage = Cage("n", WATCHED, 1, 1, READY)
    return Finding(cage, {NEW: list(map(_seen, rels)), GONE: []}, frozenset(), hidden)


@pytest.fixture
def watched(main_window, monkeypatch):
    """名單上有一個可以跑程式的資料夾，選著它。"""
    window, _switches, _helper = main_window
    grant = Grant("Comfy", WATCHED, writable=True, executable=True)
    monkeypatch.setattr(window._grants, "grants", lambda: [grant])
    monkeypatch.setattr(window._grants, "paused_names", lambda: ["Comfy"])
    # 沒有別的事要提醒：圖示變了就是因為檢查結果
    monkeypatch.setattr(app_module, "attention_reasons", lambda **_options: frozenset())
    window._refresh()
    assert window._tray.updates[-1][1] != ICON_ALERT
    window._refresh_grants()
    window._grant_table.selection_set("Comfy")
    return window, window._watch_panel._watch


@pytest.mark.parametrize("shown", ["normal", "iconic", "withdrawn"])
def test_something_to_look_at_is_said_once_wherever_the_window_is(watched, shown) -> None:
    window, watch = watched
    window._root.state(shown)
    window._tray.notices.clear()
    watch.words[WATCHED] = WORD_NEW
    watch.mark = True
    watch.events = [(WORD_NEW, "Comfy")]
    before = window._root.state()
    window._refresh()
    (notice,) = window._tray.notices
    assert "「Comfy」有新東西要你看" in notice[1]
    assert notice[1] == str(window._notice["text"])
    # 那一列馬上變，選的還是它；圖示有記號，但不叫出主視窗
    assert _rows(window)[0][3] == "有新東西要看"
    assert window._selected(window._grant_table) == "Comfy"
    assert window._tray.updates[-1][1] == ICON_ALERT
    assert window._root.state() == before
    window._refresh()
    assert len(window._tray.notices) == 1


def test_quiet_findings_only_change_the_row(watched) -> None:
    window, watch = watched
    window._tray.notices.clear()
    watch.words[WATCHED] = WORD_NEW
    calm = window._tray.updates[-1][1]
    window._refresh()
    window._refresh_grants_status()
    assert _rows(window)[0][3] == "有新東西要看"
    assert (window._tray.notices, window._tray.updates[-1][1]) == ([], calm)


def test_every_word_has_its_own_text_on_the_row(watched) -> None:
    window, watch = watched
    said = []
    for word in (None, WORD_FILLING, WORD_NEW, WORD_STOPPED, WORD_TIDYING):
        watch.words = {} if word is None else {WATCHED: word}
        window._refresh_grants()
        said.append(_rows(window)[0][3])
    # 沒有要先寫的才寫原本那幾種；先後在 test_local_helper_cage_watch.py
    words = ["快放滿了", "有新東西要看", "停用了", "還沒整理完"]
    assert said == ["暫停", *words]


def test_a_drive_without_permissions_is_said(watched) -> None:
    window, _watch = watched
    window._tray.notices.clear()
    window._watch_panel._drives.found = ["E:\\"]
    window._refresh()
    assert "E:\\ 記不住權限" in window._tray.notices[0][1]
    assert window._watch_panel._drives.leased[-1] is False


def test_nothing_to_look_at_says_so(watched) -> None:
    window, _watch = watched
    for selected in ("Comfy", ""):
        window._say("")
        window._grant_table.selection_set(*([selected] if selected else []))
        window._show_findings()
        assert "沒有要你看的" in str(window._notice["text"])
        assert window._watch_panel.shown is None


def test_why_it_was_stopped_is_shown(watched, monkeypatch) -> None:
    window, watch = watched
    watch.stops[WATCHED] = ("link", "models\u200b")
    said: list[str] = []

    def show(_title, text, **_options) -> None:
        said.append(text)

    monkeypatch.setattr(watch_panel_module.messagebox, "showinfo", show)
    window._show_findings()
    assert "連結" in said[0]
    assert "⟦models⍰⟧" in said[0]
    # 問了原因就算看過：只有按了才問
    assert watch.asked_why == [WATCHED]


def _enabled(shown) -> bool:
    return str(shown.seen["state"]) == "normal"


def _wait_until_it_can_be_pressed(window, shown) -> None:
    deadline = time.monotonic() + 5
    while not _enabled(shown) and time.monotonic() < deadline:
        window._root.update()
        time.sleep(0.02)
    assert _enabled(shown)


def test_seen_goes_through_one_screen_at_a_time(watched) -> None:
    window, watch = watched
    first, second = _finding("a.lnk", hidden=1), _finding("b.lnk")
    watch.findings = [first, second]
    window._show_findings()
    shown = window._watch_panel.shown
    text = shown.list.get("1.0", "end")
    assert "⟦a.lnk⟧" in text
    assert "還有 1 筆" in str(shown.status["text"])
    # 剛出現時不能按：連點兩下不會把下一批也算進去
    assert not _enabled(shown)
    _wait_until_it_can_be_pressed(window, shown)
    shown.seen.invoke()
    assert watch.accepted == [first]
    assert "⟦a.lnk⟧" not in shown.list.get("1.0", "end")
    assert "⟦b.lnk⟧" in shown.list.get("1.0", "end")
    assert not _enabled(shown)
    shown.seen.invoke()
    assert watch.accepted == [first]
    _wait_until_it_can_be_pressed(window, shown)
    shown.seen.invoke()
    assert watch.accepted == [first, second]
    assert not shown.window.winfo_exists()


@pytest.mark.parametrize("answer", [bool, OSError])
def test_seen_that_was_not_kept_says_so(watched, answer) -> None:
    window, watch = watched
    watch.findings = [_finding("a.lnk")]
    # 每次做新的：共用的例外丟過之後，會一直拿著那次的視窗
    watch.answer = answer()
    window._show_findings()
    shown = window._watch_panel.shown
    shown._accept()
    assert "沒有記下" in str(shown.status["text"])
    assert shown.window.winfo_exists()


def test_closing_the_list_right_away_leaves_no_error_behind(watched) -> None:
    window, watch = watched
    watch.findings = [_finding("a.lnk")]
    window._show_findings()
    first = window._watch_panel.shown
    # 再按一次換成最新的；不會留下兩個
    window._show_findings()
    assert not first.window.winfo_exists()
    window._watch_panel.shown.window.destroy()
    errors: list[object] = []
    window._root.report_callback_exception = lambda *details: errors.append(details)
    deadline = time.monotonic() + app_module.APPROVE_DELAY_SECONDS + 0.5
    while time.monotonic() < deadline:
        window._root.update()
        time.sleep(0.02)
    assert errors == []


def test_the_list_opens_while_a_folder_is_being_opened(opening, monkeypatch) -> None:
    window, shown, _works, _confirm = opening
    watch = window._watch_panel._watch
    watch.findings = [_finding("a.lnk")]
    window._watch_panel.show(WATCHED)
    assert window._scan_window is shown
    assert window._watch_panel.shown.window.winfo_exists()
    window._watch_panel.shown.window.destroy()


def _with_cages(window, *cages: Cage) -> None:
    with window._grants._lock:
        window._grants._put(window._grants.grants(), list(cages))


def test_what_was_not_tidied_stays_on_the_list_until_you_have_seen_it(
    main_window, monkeypatch
) -> None:
    window, _switches, _helper = main_window
    busy = Cage(new_cage_name(), "D:\\AI\\Busy", 1, 1, CLOSING)
    done = Cage(new_cage_name(), "D:\\AI\\Done", 1, 2, SPENT)
    left = Cage(new_cage_name(), "D:\\AI\\Left", 1, 3, SPENT, False, ("a.txt",), 1)
    _with_cages(window, busy, done, left)
    window._refresh()
    assert window._cages.ticks >= 1
    assert str(window._notice["text"]) == EXEC_LEFT_NOTICE
    window._refresh_grants()
    assert [row[1:] for row in _rows(window)[1:]] == [
        ("D:\\AI\\Busy", "", "還沒整理完"),
        ("D:\\AI\\Left", "", "1 項要看一下"),
    ]
    window._say("x")
    window._refresh()
    assert str(window._notice["text"]) == "x"
    asked: list[str] = []
    answers = iter([False, True])

    def ask(_title, text, **_kwargs) -> bool:
        asked.append(text)
        return next(answers)

    monkeypatch.setattr(app_module.messagebox, "askokcancel", ask)
    for cage, kept in ((busy, 3), (left, 3), (left, 2)):
        window._grant_table.selection_set("*" + cage.name)
        window._remove()
        assert len(window._grants.cages()) == kept
        if cage is busy:
            assert "請等它做完" in str(window._notice["text"])
    assert len(asked) == 2
    assert "⟦a.txt⟧" in asked[0]


def test_one_that_was_stopped_but_not_saved_leaves_the_list_at_once(
    main_window, monkeypatch
) -> None:
    window, _switches, _helper = main_window
    book = window._grants
    name = book.grants()[0].name

    def gone(_name: str) -> None:
        with book._lock:
            book._put([], book.cages())
        raise Refused("stopped_not_saved")

    monkeypatch.setattr(book, "remove", gone)
    window._grant_table.selection_set(name)
    window._remove()
    assert name not in [row[0] for row in _rows(window)]
    assert "已經停用了" in str(window._notice["text"])


def test_quitting_while_opening_says_what_happens(main_window, monkeypatch) -> None:
    window, _switches, _helper = main_window
    asked: list[str] = []

    def answer(_title, text, **_kwargs) -> bool:
        asked.append(text)
        return False

    monkeypatch.setattr(app_module.messagebox, "askokcancel", answer)
    window._close()
    _with_cages(window, Cage(new_cage_name(), "D:\\AI\\Busy", 1, 1, MAKING))
    window._close()
    assert EXEC_CLOSE_WARNING not in asked[0]
    assert asked[1].endswith(EXEC_CLOSE_WARNING)


@pytest.mark.parametrize(
    ("field", "value", "words"),
    [
        ("load_problem", LIST_BROKEN, "開放名單讀不懂"),
        ("load_problem", LIST_UNREADABLE, "請重開小幫手"),
        ("interrupted", ("D:\\AI\\Comfy",), "上次有資料夾開放到一半"),
    ],
)
def test_what_happened_to_the_list_is_said_at_the_start(
    real, tmp_path, field, value, words
) -> None:
    setattr(real[1], field, value)
    window, *_rest = _build_main_window(real, tmp_path)
    try:
        assert words in str(window._notice["text"])
    finally:
        window._root.destroy()
