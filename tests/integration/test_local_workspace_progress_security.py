"""從設定頁新增、放寬工作區（ADR-0384）：什麼時候才算做好、這次勾的靈魂什麼時候才算數.

測試扮上線的小幫手：拿工作、回答、送兩份回報。時鐘是假的；不開視窗、不碰資料夾。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any, Final

import pytest
from fastapi import Response
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.local_bridge import (
    PROTOCOL_VERSION,
    LocalFolderReport,
    LocalJobResult,
    LocalNetworkReport,
    LocalRevokeRequest,
    LocalRevokeResult,
)
from src.models.local_folder_souls import (
    LocalFolderProject,
    LocalFolderSoulsRequest,
    LocalWorkspaceWish,
)
from src.routers import local_bridge as router_module
from src.services import (
    local_folder_access,
    local_folder_recheck,
    local_folder_settings,
    local_folder_souls,
    local_runs,
    local_workspace_wishes,
    local_workspaces,
)
from src.services.local_bridge import LocalBridge
from src.services.local_bridge_pairing import LocalPairingStore
from src.services.local_folder_souls import LocalFolderSoulsStore, folder_key
from src.services.local_workspaces import NOTHING_DONE, ask_helper, progress_for

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from src.models.local_bridge import LocalJob
    from src.models.local_folder_souls import LocalWorkspaceProgress

PERSON: Final = "Owner"
ME: Final = AgentIdentity.for_role(PERSON, "admin", is_human=True)
MIMI, NONO, SHARED = "Mimi", "Nono", "Shared"
# 不寫磁碟代號：Touka 不判斷路徑，規則都在小幫手（PATH_LITERAL_SSOT）
PLACE: Final = str(PureWindowsPath("相片", "家 2026", "ComfyUI"))
OTHER: Final = str(PureWindowsPath("相片", "別的"))
KEY: Final = folder_key(PLACE)
FIRST_START, SECOND_START = "I" * 22, "J" * 22
# 等背景做完最多這麼久。過的時候不會多等；整套測試同時跑、電腦很忙時 5 秒不夠
PATIENCE_SECONDS: Final = 30
PLAIN: Final = {"writable": True, "executable": False, "network": False, "python": False}
RUNS: Final = {"writable": True, "executable": True, "network": True, "python": True}


def entry(path: str = PLACE, **changes: Any) -> dict[str, Any]:
    """名單上的一筆；``network`` 送在另一份回報."""
    name = PureWindowsPath(path).name
    base = {"name": name, "path": path, "writable": True, "usable": True, "executable": False}
    return {**base, "network": False, **changes}


@dataclass
class Desk:
    """設定頁這一邊，加上測試扮的小幫手."""

    bridge: LocalBridge
    pairing: LocalPairingStore
    souls: LocalFolderSoulsStore
    now: list[float]
    version: str = "0.19.0"
    revision: int = 0
    instance: str = FIRST_START
    folders: list[dict[str, Any]] = field(default_factory=list)
    omitted: int = 0
    jobs: list[LocalJob] = field(default_factory=list)
    using: dict[str, list[LocalFolderProject]] | None = field(default_factory=dict)

    async def poll(self) -> None:
        answer = await self.bridge.poll(self.pairing.generation(), self.version, hold=0)
        if answer is not None and answer.job is not None:
            self.jobs.append(answer.job)

    async def network(
        self, *, working: bool | None = None, job: str | None = None, lease: str | None = None
    ) -> None:
        """能不能上網、最後一份有人同意的設定做到哪裡：小幫手先送這一份."""
        record = self.pairing.current()
        assert record is not None
        told = None if working is None else {"job": job or self.jobs[-1].id, "working": working}
        if told is not None and lease is not None:
            told["lease"] = lease
        runs = [f for f in self.folders if f["executable"]]
        rows = [{"path": f["path"], "network": f["network"]} for f in runs]
        report = LocalNetworkReport.model_validate({
            "protocol": PROTOCOL_VERSION, "instance": self.instance, "revision": self.revision,
            "folders": rows, "workspace": told,
        })  # fmt: skip
        await router_module.report_network(report, record)

    async def names(self, *, revision: int | None = None) -> None:
        """開放名單."""
        record = self.pairing.current()
        assert record is not None
        rows = [{k: v for k, v in f.items() if k != "network"} for f in self.folders]
        report = LocalFolderReport.model_validate({
            "protocol": PROTOCOL_VERSION, "instance": self.instance, "exposed": False,
            "revision": self.revision if revision is None else revision,
            "folders": rows, "omitted": self.omitted,
        })  # fmt: skip
        await router_module.report_folders(report, record)

    async def report(self, *folders: dict[str, Any], **told: Any) -> None:
        """名單改成這些，兩份回報都送."""
        self.folders, self.revision = list(folders), self.revision + 1
        await self.poll()
        await self.network(**told)
        await self.names()

    async def send(self, **changes: Any) -> LocalWorkspaceProgress:
        body = {"path": PLACE, **PLAIN, "adding": True, "souls": [MIMI], "project": None}
        return await ask_helper(ME, LocalWorkspaceWish(**{**body, **changes}))

    async def sent(self, **changes: Any) -> LocalJob:
        """送出，小幫手拿到工作."""
        assert (await self.send(**changes)).state == "asking"
        before = len(self.jobs)
        async with asyncio.timeout(PATIENCE_SECONDS):
            while len(self.jobs) == before:
                await asyncio.sleep(0)
                await self.poll()
        return self.jobs[-1]

    async def answer(self, code: str = "accepted", status: str = "ok", **more: Any) -> None:
        job = self.jobs[-1].id
        assert self.bridge.deliver(
            job, self.pairing.generation(), LocalJobResult(status=status, code=code, **more)
        )
        await self.quiet()

    async def quiet(self) -> None:
        """背景的都做完；還在等小幫手回答的那一件不等."""
        async with asyncio.timeout(PATIENCE_SECONDS):
            while any(t.get_name() == local_workspaces.SAVING for t in asyncio.all_tasks()):
                await asyncio.sleep(0.001)
            for _ in range(5):
                await asyncio.sleep(0.001)

    async def pass_time(self, seconds: float) -> None:
        self.now[0] += seconds
        await self.poll()

    def state(self) -> str | None:
        shown = progress_for(PERSON)
        return None if shown is None else shown.state

    def shown(self) -> LocalWorkspaceProgress:
        shown = progress_for(PERSON)
        assert shown is not None
        return shown

    def picked(self, key: str = KEY) -> list[str]:
        return next((one.souls for one in self.souls.entries(PERSON) if one.key == key), [])

    async def done(self, **changes: Any) -> None:
        """從送出到做好、存好，一路順利."""
        asked = {**PLAIN, **changes}
        await self.sent(**changes)
        await self.answer()
        shape = {k: asked[k] for k in ("writable", "executable", "network")}
        await self.report(entry(**shape), working=False)
        await self.quiet()


@pytest.fixture
async def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    now = [1000.0]
    bridge = LocalBridge(clock=lambda: now[0], check_interval=0.01)
    pairing = LocalPairingStore(path=tmp_path / "pairing.json")
    await pairing.create(PERSON)
    bridge.invalidate(pairing.generation())
    souls = LocalFolderSoulsStore(path=tmp_path / "folder_souls.json")
    wishes = local_workspace_wishes.LocalWorkspaceWishes(clock=lambda: now[0])
    runs, recheck = local_runs.LocalRuns(lambda: bridge), local_folder_recheck.FolderRecheck()
    wiring: dict[str, Callable[[], Any]] = {
        "get_local_bridge": lambda: bridge,
        "get_local_pairing_store": lambda: pairing,
        "get_local_folder_souls": lambda: souls,
        "get_local_workspace_wishes": lambda: wishes,
        "get_local_runs": lambda: runs,
        "get_folder_recheck": lambda: recheck,
    }
    for module in (
        router_module, local_workspaces, local_folder_settings, local_folder_access,
        local_folder_recheck, local_folder_souls,
    ):  # fmt: skip
        for name, value in wiring.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(
        local_folder_settings.soul_io, "list_soul_ids", lambda: [MIMI, NONO, SHARED]
    )
    monkeypatch.setattr(local_folder_settings, "souls_of_others", lambda _who: frozenset({SHARED}))
    made = Desk(bridge, pairing, souls, now)

    async def using(_person: str) -> Any:
        return made.using

    monkeypatch.setattr(local_workspaces, "projects_using", using)
    await made.report(entry(OTHER))
    return made


# ---- 什麼時候才算做好 ----


async def test_the_picked_souls_count_only_after_it_is_open(desk: Desk) -> None:
    """送出、按同意、檢查中都還用不到；做好了不用再去那一列挑."""
    await desk.sent()
    assert (desk.state(), desk.picked()) == ("asking", [])
    await desk.answer()
    assert (desk.state(), desk.picked()) == ("checking", [])
    await desk.report(entry(OTHER), working=True)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("checking", [])
    await desk.report(entry(OTHER), entry(), working=False)
    await desk.quiet()
    shown = desk.shown()
    assert (shown.state, shown.code, shown.souls_saved) == ("done", None, True)
    assert (shown.id, shown.name, shown.adding) == (KEY, "ComfyUI", True)
    assert desk.picked() == [MIMI]
    assert PLACE not in shown.model_dump_json()


async def test_a_folder_the_helper_made_counts_the_same_way(desk: Desk) -> None:
    """請小幫手建的（ADR-0398）：做好之後，這次勾的靈魂照樣存."""
    desk.version = "0.20.0"
    await desk.report()
    job = await desk.sent(**RUNS, create=True)
    assert job.args["create"] is True
    await desk.answer()
    assert (desk.state(), desk.picked()) == ("checking", [])
    await desk.report(entry(executable=True, network=True), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


# ---- 順便開租約（ADR-0398）：只照小幫手說的 ----


LEASED: Final = {**RUNS, "start_lease": True}
RUNNING: Final = {"executable": True, "network": True}


@pytest.fixture
async def leasing(desk: Desk) -> Desk:
    desk.version = "0.20.0"
    await desk.report(entry(OTHER))
    return desk


def _told(desk: Desk) -> tuple[str, str | None]:
    return desk.shown().state, desk.shown().lease


@pytest.mark.parametrize("said", ["started", "paused", "already", "not_started"])
async def test_the_lease_is_what_the_helper_said(leasing: Desk, said: str) -> None:
    """等人按、檢查中都說在等；做好的時候說什麼就是什麼，之後不再改."""
    job = await leasing.sent(**LEASED)
    assert job.args["start_lease"] is True
    assert _told(leasing) == ("asking", "waiting")
    await leasing.answer()
    await leasing.report(entry(OTHER), working=True)
    assert _told(leasing) == ("checking", "waiting")
    await leasing.report(entry(**RUNNING), working=False, lease=said)
    assert _told(leasing) == ("done", said)
    await leasing.report(entry(**RUNNING), working=False)
    await leasing.report(entry(OTHER))
    other = "started" if said != "started" else "not_started"
    await leasing.report(entry(**RUNNING), working=False, lease=other)
    assert _told(leasing) == ("done", said)


async def test_a_helper_that_says_nothing_about_the_lease_is_unsure(leasing: Desk) -> None:
    """不說就是不確定：不能猜成開始了，也不能說沒有."""
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.report(entry(**RUNNING), working=False)
    assert _told(leasing) == ("done", "unsure")


async def test_a_lease_told_while_the_folder_is_unclear_is_kept(leasing: Desk) -> None:
    """名單還說不準（暫停中）時說過的，等到有結論照樣用；太久沒消息的也照說過的."""
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.report(entry(**RUNNING, usable=False), working=False, lease="started")
    assert _told(leasing) == ("checking", "waiting")
    await leasing.report(entry(**RUNNING), working=False)
    assert _told(leasing) == ("done", "started")


async def test_a_lease_told_and_then_silence_is_not_lost(leasing: Desk) -> None:
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.report(entry(**RUNNING, usable=False), working=False, lease="started")
    await leasing.pass_time(76)
    assert _told(leasing) == ("unsure", "started")


async def test_a_lease_nobody_heard_about_is_unsure(leasing: Desk) -> None:
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.pass_time(76)
    assert _told(leasing) == ("unsure", "unsure")


async def test_what_is_still_being_done_does_not_say_how_the_lease_went(leasing: Desk) -> None:
    """還在做的、別件的、名單沒跟上的都不算小幫手的結論."""
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.report(entry(OTHER), working=True, lease="started")
    await leasing.report(entry(OTHER), working=False, job="Z" * 22, lease="started")
    leasing.folders, leasing.revision = [entry(**RUNNING)], leasing.revision + 1
    await leasing.network(working=False, lease="already")
    assert _told(leasing) == ("checking", "waiting")
    leasing.revision += 1
    await leasing.report(entry(**RUNNING), working=False)
    assert _told(leasing) == ("done", "unsure")


@pytest.mark.parametrize("code", ["not_opened", "lease_not_with_this", "helper_offline"])
async def test_nothing_done_started_no_lease(leasing: Desk, code: str) -> None:
    await leasing.sent(**LEASED)
    await leasing.answer(code, "refused", message="No.")
    assert (_told(leasing), leasing.shown().code) == (("not_done", "not_started"), code)


async def test_a_folder_that_did_not_open_says_what_the_helper_said(leasing: Desk) -> None:
    await leasing.sent(**LEASED)
    await leasing.answer()
    await leasing.report(entry(OTHER), working=False, lease="not_started")
    assert _told(leasing) == ("not_done", "not_started")


async def test_without_asking_nothing_is_said_about_a_lease(leasing: Desk) -> None:
    """沒有要求的，小幫手多說了也不提；送出去的也沒有那一格."""
    job = await leasing.sent(**RUNS)
    assert "start_lease" not in job.args
    assert _told(leasing) == ("asking", None)
    await leasing.answer()
    await leasing.report(entry(**RUNNING), working=False, lease="started")
    assert _told(leasing) == ("done", None)


async def test_an_older_helper_that_takes_over_never_gets_a_lease_request(leasing: Desk) -> None:
    """排著的時候換回 0.19.0：它多看到一格就整件拒絕，交出去之前就停下來."""
    assert (await leasing.send(**LEASED)).state == "asking"
    before = len(leasing.jobs)
    leasing.version = "0.19.0"
    async with asyncio.timeout(PATIENCE_SECONDS):
        while leasing.state() == "asking":
            await leasing.poll()
            await asyncio.sleep(0)
    assert len(leasing.jobs) == before
    assert (_told(leasing), leasing.shown().code) == (("not_done", "not_started"), "helper_too_old")


async def test_a_folder_that_already_runs_programs_gets_no_lease_request(leasing: Desk) -> None:
    """表單只在這次才變成可以跑程式時給這一格；畫面舊了的請人重看."""
    await leasing.report(entry(executable=True))
    changes = {**LEASED, "python": False, "adding": False, "souls": []}
    shown = await leasing.send(**changes)
    assert (shown.state, shown.code, shown.lease) == (
        "not_done", "workspace_changed", "not_started",
    )  # fmt: skip


async def test_a_plain_folder_may_become_one_with_a_lease(leasing: Desk) -> None:
    await leasing.report(entry())
    job = await leasing.sent(**{**LEASED, "python": False, "adding": False, "souls": []})
    assert job.args["start_lease"] is True


async def test_the_report_may_come_before_the_answer(desk: Desk) -> None:
    """回報裡有這一件，本身就是有人按過同意；回答晚到、沒送到都一樣."""
    await desk.sent()
    await desk.report(working=True)
    assert desk.state() == "checking"
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


@pytest.mark.parametrize(
    ("told", "folder"),
    [
        ({"working": None}, {}),
        ({"working": False, "job": "Z" * 22}, {}),
        ({"working": False}, {"usable": False}),
    ],
    ids=["nothing", "another job", "paused"],
)
async def test_what_the_report_does_not_say_is_not_done(
    desk: Desk, told: dict[str, Any], folder: dict[str, Any]
) -> None:
    """不知道：不是做好了，也不是沒做。等太久說不確定，靈魂不存."""
    await desk.sent()
    await desk.answer()
    await desk.report(entry(**folder), **told)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("checking", [])
    await desk.pass_time(76)
    assert (desk.state(), desk.picked()) == ("unsure", [])


async def test_a_list_from_another_start_does_not_count(desk: Desk) -> None:
    await desk.sent()
    await desk.answer()
    desk.folders, desk.revision = [entry()], desk.revision + 1
    await desk.names()
    desk.instance = SECOND_START
    await desk.network(working=False)
    assert desk.state() == "checking"


async def test_an_older_list_does_not_count(desk: Desk) -> None:
    """只到了比較新的那份網路回報，手上的名單還是之前的：不能說成沒開成."""
    await desk.sent()
    await desk.answer()
    desk.folders, desk.revision = [entry()], desk.revision + 1
    await desk.network(working=False)
    assert desk.state() == "checking"
    await desk.names()
    assert desk.state() == "done"


async def test_a_list_touka_shrank_itself_does_not_count(desk: Desk) -> None:
    """拿掉別的資料夾會把手上的名單標成新的次數，裡面卻還沒有剛開好的那一個."""
    await desk.sent()
    await desk.answer()
    desk.folders, desk.revision = [entry(OTHER), entry()], desk.revision + 1
    await desk.network(working=False)
    gone = LocalRevokeRequest(name=PureWindowsPath(OTHER).name, path=OTHER, change="remove")
    record = desk.pairing.current()
    assert record is not None
    desk.bridge.apply_revoke(
        record.generation, gone, (desk.instance, desk.revision + 1),
        LocalRevokeResult(status="done", removed=True),
    )  # fmt: skip
    local_workspaces.note_report()
    assert desk.state() == "checking"
    desk.revision += 1
    await desk.report(entry(), working=False)
    assert desk.state() == "done"


async def test_a_shrink_keeps_what_the_helper_said_about_the_job(desk: Desk) -> None:
    await desk.sent()
    await desk.answer()
    await desk.report(entry(OTHER), working=True)
    record = desk.pairing.current()
    assert record is not None
    gone = LocalRevokeRequest(name=PureWindowsPath(OTHER).name, path=OTHER, change="remove")
    desk.bridge.apply_revoke(
        record.generation, gone, (desk.instance, desk.revision + 1),
        LocalRevokeResult(status="done", removed=True),
    )  # fmt: skip
    assert desk.bridge.workspace_seen(desk.jobs[-1].id) is True


@pytest.mark.parametrize(
    "folder",
    [None, {"writable": False}, {"executable": False, "network": False}, {"network": False}],
    ids=repr,
)
async def test_a_different_result_is_not_done(desk: Desk, folder: dict[str, Any] | None) -> None:
    await desk.sent(**RUNS)
    await desk.answer()
    shape = {"executable": True, "network": True, **(folder or {})}
    if not shape.get("writable", True):
        shape["executable"] = False
    await desk.report(*([] if folder is None else [entry(**shape)]), working=False)
    await desk.quiet()
    shown = desk.shown()
    assert (shown.state, shown.code, shown.souls_saved) == ("not_done", None, None)
    assert desk.picked() == []


async def test_a_list_that_was_cut_short_says_nothing(desk: Desk) -> None:
    await desk.sent()
    await desk.answer()
    desk.omitted = 1
    await desk.report(entry(OTHER), working=False)
    assert desk.state() == "checking"


async def test_unknown_internet_is_not_done(desk: Desk) -> None:
    """網路那一份沒說這個資料夾：不能當成照選的開了."""
    await desk.sent(**RUNS)
    await desk.answer()
    await desk.poll()
    desk.folders, desk.revision = [], desk.revision + 1
    await desk.network(working=False)
    desk.folders = [entry(executable=True, network=True)]
    await desk.names()
    assert desk.state() == "checking"


async def test_the_helper_leaving_halfway_is_not_still_checking(desk: Desk) -> None:
    await desk.sent()
    await desk.answer()
    await desk.report(working=True)
    desk.now[0] += 74
    assert desk.state() == "checking"
    desk.now[0] += 2
    assert desk.state() == "unsure"


async def test_a_long_check_stays_checking(desk: Desk) -> None:
    """走訪大的資料夾要好幾分鐘；做完那一下對不上，也不閃成不確定."""
    await desk.sent()
    await desk.answer()
    for _ in range(20):
        await desk.pass_time(30)
        await desk.report(working=True)
        assert desk.state() == "checking"
    desk.folders, desk.revision = [entry()], desk.revision + 1
    await desk.network(working=False)
    assert desk.state() == "checking"


async def test_agreeing_minutes_later_is_still_checking(desk: Desk) -> None:
    """人看完視窗才按，常常超過 75 秒."""
    await desk.sent()
    for _ in range(8):
        await desk.pass_time(15)
    assert desk.state() == "asking"
    await desk.answer()
    assert desk.state() == "checking"


async def test_a_list_too_old_to_show_says_nothing(desk: Desk) -> None:
    """名單太久沒來，手上是空的：不能當成那個資料夾沒有開."""
    await desk.sent()
    await desk.answer()
    for _ in range(4):
        await desk.pass_time(19)
    await desk.network(working=False)
    assert desk.state() == "unsure"
    await desk.names()
    assert desk.state() == "not_done"


async def test_an_older_helper_took_over_halfway(desk: Desk) -> None:
    """還在檢查時換回不送這一份回報的舊版：不能一直說檢查中."""
    await desk.sent()
    await desk.answer()
    await desk.report(working=True)
    desk.instance = SECOND_START
    for _ in range(3):
        await desk.pass_time(30)
        await desk.names()
    assert desk.state() == "unsure"


# ---- 沒有結果，但視窗可能還開著 ----


async def test_a_lost_line_does_not_drop_the_open_window(desk: Desk) -> None:
    """斷線一下，小幫手的視窗還在：再送一件的話，按了同意也沒有人記得這次勾的."""
    await desk.sent()
    desk.now[0] += 25
    await desk.quiet()
    assert (desk.state(), desk.shown().code) == ("unsure", "result_unknown")
    for _ in range(19):  # 視窗開 300 秒
        await desk.pass_time(15)
    await desk.report(entry(OTHER))
    assert (await desk.send(path="別處")).code == "workspace_busy"
    await desk.report(entry(OTHER), entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


@pytest.mark.parametrize(
    ("code", "status", "state", "next_one"),
    [("not_opened", "refused", "not_done", "asking"), ("accepted", "ok", "unsure", "not_done")],
)
async def test_an_answer_that_came_after_a_lost_line(
    desk: Desk, code: str, status: str, state: str, next_one: str
) -> None:
    """按了拒絕：視窗關了，馬上能再送。按了同意：正要開始做，不能放開."""
    job, record = await desk.sent(), desk.pairing.current()
    assert record is not None
    desk.now[0] += 100
    await desk.quiet()
    await desk.report(entry(OTHER))
    with pytest.raises(ToukaException) as caught:
        await router_module.submit_result(job.id, LocalJobResult(status=status, code=code), record)
    assert caught.value.code is ErrorCode.LOCAL_HELPER_JOB_GONE
    assert desk.state() == state
    assert (await desk.send(path="別處")).state == next_one


async def test_a_late_answer_to_something_else_changes_nothing(desk: Desk) -> None:
    await desk.sent()
    desk.now[0] += 25
    await desk.quiet()
    local_workspaces.late_answer("other", LocalJobResult(status="refused", code="not_opened"))
    assert desk.state() == "unsure"


async def test_a_late_answer_does_not_undo_what_the_helper_said(desk: Desk) -> None:
    job = await desk.sent()
    await desk.report(entry(OTHER), working=True)
    late = LocalJobResult(status="refused", code="not_opened")
    local_workspaces.late_answer(job.id, late)
    desk.now[0] += 25
    await desk.quiet()
    local_workspaces.late_answer(job.id, late)
    assert desk.state() == "checking"


async def test_after_the_window_must_have_closed(desk: Desk) -> None:
    await desk.sent()
    await desk.answer("result_unknown", "error")
    assert (await desk.send(path="別處")).code == "workspace_busy"
    for _ in range(18):
        await desk.pass_time(19)
    await desk.names()
    assert (await desk.send(path="別處")).state == "asking"


async def test_the_helper_restarted_while_the_window_was_open(desk: Desk) -> None:
    """視窗沒了：不用等到期限才說，也不說成沒有做（可能剛按過）."""
    await desk.sent()
    await desk.report(entry(OTHER))
    assert desk.state() == "asking"
    desk.instance = SECOND_START
    await desk.report(entry(OTHER))
    assert (desk.state(), desk.shown().code) == ("unsure", "result_unknown")
    assert (await desk.send(path="別處")).state == "asking"


async def test_the_helper_restarted_while_checking(desk: Desk) -> None:
    """檢查跟著舊的那一次沒了：不再說檢查中，也能再送."""
    await desk.sent()
    await desk.answer()
    await desk.report(entry(OTHER), working=True)
    desk.instance = SECOND_START
    await desk.report(entry(OTHER))
    assert (desk.state(), desk.shown().code) == ("unsure", None)
    assert (await desk.send(path="別處")).state == "asking"


async def test_the_helper_restarted_after_saying_nothing_to_change(desk: Desk) -> None:
    """它說過已經是這樣：重開也不影響，等名單對上."""
    await desk.sent()
    await desk.answer("no_change")
    await desk.report(entry(OTHER))
    desk.instance = SECOND_START
    await desk.report(entry(OTHER))
    assert desk.state() == "unsure"
    await desk.report(entry(OTHER), entry())
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


@pytest.mark.parametrize("only", ["names", "network"])
async def test_the_helper_restarted_just_before_it_took_the_job(desk: Desk, only: str) -> None:
    """拿走的是新的那一次啟動：視窗正開著。只到了一份回報的，還不知道是哪一次."""
    await desk.sent()
    desk.instance = SECOND_START
    await (desk.names() if only == "names" else desk.network())
    await desk.report(entry(OTHER))
    await desk.report(entry(OTHER))
    assert desk.state() == "asking"


async def test_a_restarted_helper_that_is_doing_it(desk: Desk) -> None:
    """舊的那一次先回報過，工作卻是新的那一次拿走的：它說在做，就是在做."""
    await desk.sent()
    await desk.report(entry(OTHER))
    desk.instance = SECOND_START
    await desk.report(entry(OTHER))
    assert desk.state() == "unsure"
    await desk.report(entry(OTHER), working=True)
    assert desk.state() == "checking"


async def test_a_report_before_it_was_sent_does_not_say_who_took_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """還在拿掉這次沒勾的靈魂時，舊的那一次回報過；工作是重開之後拿走的，它的視窗正開著."""
    monkeypatch.setattr(local_workspaces, "_souls_now", lambda *_args: [NONO])
    entered, go_on = asyncio.Event(), asyncio.Event()

    async def slow(*_args: Any) -> list[str]:
        entered.set()
        await go_on.wait()
        return []

    monkeypatch.setattr(local_workspaces, "take_away", slow)
    sending = asyncio.create_task(desk.send())
    await entered.wait()
    await desk.report(entry(OTHER))
    desk.instance = SECOND_START
    go_on.set()
    assert (await sending).state == "asking"
    async with asyncio.timeout(PATIENCE_SECONDS):
        while not desk.jobs:
            await asyncio.sleep(0)
            await desk.poll()
    await desk.report(entry(OTHER))
    assert desk.state() == "asking"
    assert (await desk.send(path="別處")).code == "workspace_busy"


async def test_a_report_before_the_helper_took_it_does_not_say_who_did(desk: Desk) -> None:
    """排進去了、還沒人拿：舊的那一次最後的回報先到，拿走的是重開之後的那一次，它的視窗正開著."""
    assert (await desk.send()).state == "asking"
    await desk.quiet()
    desk.revision += 1
    await desk.network()
    await desk.names()
    desk.instance = SECOND_START
    await desk.poll()
    assert len(desk.jobs) == 1
    await desk.report(entry(OTHER))
    assert desk.state() == "asking"
    assert (await desk.send(path="別處")).code == "workspace_busy"
    await desk.answer()
    await desk.report(entry(OTHER), entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


# ---- 結論只定一次 ----


async def test_done_stays_done(desk: Desk) -> None:
    await desk.done(**RUNS)
    assert desk.state() == "done"
    await desk.report(entry(executable=True, network=False), working=False)  # 之後關掉上網
    assert desk.state() == "done"
    await desk.report(working=None)  # 小幫手重開過，也沒有那個資料夾了
    assert desk.state() == "done"
    desk.now[0] += 100  # 小幫手離線
    assert (desk.state(), desk.shown().souls_saved) == ("done", True)


async def test_not_done_does_not_become_done_later(desk: Desk) -> None:
    """沒開成，之後人自己在主視窗開了一樣的：這次勾的靈魂不能冒出來."""
    await desk.sent()
    await desk.answer()
    await desk.report(working=False)
    assert desk.state() == "not_done"
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("not_done", [])


async def test_unsure_can_still_turn_out_done(desk: Desk) -> None:
    await desk.sent()
    await desk.answer("result_unknown", "error")
    assert (desk.state(), desk.shown().code) == ("unsure", "result_unknown")
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


async def test_the_result_is_forgotten_after_a_while(desk: Desk) -> None:
    await desk.sent()
    await desk.answer("result_unknown", "error")
    await desk.pass_time(29 * 60)
    assert desk.state() == "unsure"
    await desk.pass_time(2 * 60)
    assert desk.state() is None
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert desk.picked() == []


# ---- 小幫手的回答 ----


@pytest.mark.parametrize("code", sorted(NOTHING_DONE))
async def test_codes_that_mean_nothing_was_done(desk: Desk, code: str) -> None:
    await desk.sent()
    await desk.answer(code, "refused")
    assert (desk.state(), desk.shown().code) == ("not_done", code)
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert desk.picked() == []


def test_which_codes_mean_nothing_was_done() -> None:
    """漏了只會說成不確定；多了會把做了的說成沒做，所以逐一列在這裡."""
    assert NOTHING_DONE == {
        # 還沒交出去
        "helper_offline", "helper_busy", "helper_too_old", "timed_out", "pairing_changed",
        # 小幫手沒有跳視窗
        "helper_exposed", "open_paused", "approval_busy", "approval_cooldown", "bad_signature",
        "bad_request", "needs_new_pairing", "exec_remove_only", "python_only_new", "io_error",
        "lease_not_with_this",
        "internal",
        # 跳了視窗，人沒有同意
        "not_opened", "no_decision",
    }  # fmt: skip


@pytest.mark.parametrize("code", ["result_unknown", "some_new_code"])
async def test_other_codes_are_unsure(desk: Desk, code: str) -> None:
    await desk.sent()
    await desk.answer(code, "error")
    assert (desk.state(), desk.shown().code) == ("unsure", code)
    # 有回答的視窗已經關了；不知道結果的可能還開著
    after = "not_done" if code == "result_unknown" else "asking"
    assert (await desk.send(path="別處")).state == after


async def test_an_answer_that_makes_no_sense_is_unsure(desk: Desk) -> None:
    await desk.sent()
    await desk.answer("done")
    assert (desk.state(), desk.shown().code) == ("unsure", "bad_result")


async def test_nothing_to_change_counts_once_the_list_agrees(desk: Desk) -> None:
    """小幫手說已經是這樣，Touka 的名單還沒跟上：等名單，不說成沒有做."""
    await desk.sent()
    await desk.answer("no_change")
    assert desk.state() == "checking"
    await desk.report(entry())
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


@pytest.mark.parametrize(
    ("old", "asked"),
    [
        (entry(writable=False), PLAIN),
        (entry(), RUNS),
        (entry(executable=True), {**RUNS, "python": False}),
    ],
)
async def test_nothing_to_change_with_an_old_list_here(
    desk: Desk, old: dict[str, Any], asked: dict[str, Any]
) -> None:
    """人剛在小幫手放寬，回答比新名單先到：手上比較窄的是舊的，不定案."""
    await desk.report(old)
    await desk.sent(adding=False, souls=[], **asked)
    await desk.answer("no_change")
    assert desk.state() == "checking"
    shape = {k: asked[k] for k in ("writable", "executable", "network")}
    await desk.report(entry(**shape))
    assert desk.state() == "done"


async def test_nothing_to_change_because_it_is_wider(desk: Desk) -> None:
    await desk.sent(writable=False)
    await desk.answer("no_change")
    await desk.report(entry(writable=True))
    await desk.quiet()
    assert (desk.state(), desk.shown().code, desk.picked()) == ("not_done", "no_change", [])


# ---- 送出之前 ----


async def test_what_the_person_ticked_is_what_the_window_says(desk: Desk) -> None:
    desk.using = {KEY: [LocalFolderProject(id="p1", name="生圖\u202e")]}
    job = await desk.sent(souls=[MIMI, NONO, MIMI], project="新專案")
    assert job.args == {
        "path": PLACE,
        **PLAIN,
        "souls": [
            "存好之後，專案「新專案」的對話（只屬於你的靈魂都用得到）",
            "專案「生圖」的對話（只屬於你的靈魂都用得到）",
            MIMI,
            NONO,
        ],
    }


async def test_the_window_never_gets_an_empty_list(desk: Desk) -> None:
    """空的時候小幫手寫「以前選過的同意之後就用得到」，這裡沒勾的已經拿掉了."""
    assert (await desk.sent(souls=[])).args["souls"] == ["還沒選：同意之後，誰都還不能用"]


async def test_unread_projects_are_said(desk: Desk) -> None:
    desk.using = None
    assert (await desk.sent()).args["souls"] == ["讀不到有哪些專案在用", MIMI]


async def test_many_projects_do_not_hide_the_souls(desk: Desk) -> None:
    """小幫手的視窗只列前 10 行."""
    desk.using = {KEY: [LocalFolderProject(id=str(n), name=f"第 {n} 個") for n in range(12)]}
    said = (await desk.sent(souls=[MIMI, NONO], project="遊戲")).args["souls"]
    assert len(said) == 7
    assert said[-3].startswith("另外 9 個專案")
    assert said[-2:] == [MIMI, NONO]


async def test_long_names_still_fit(desk: Desk) -> None:
    job = await desk.sent(project="長" * 200)
    assert all(1 <= len(line) <= 200 for line in job.args["souls"])
    assert job.args["souls"][0].endswith("都用得到）")


async def test_widening_says_who_can_use_it_now(desk: Desk) -> None:
    await desk.report(entry(executable=True))
    await desk.souls.add(PERSON, KEY, "ComfyUI", [NONO])
    job = await desk.sent(**{**RUNS, "python": False}, adding=False, souls=[])
    assert job.args["souls"] == [NONO]
    await desk.answer()
    await desk.report(entry(executable=True, network=True), working=False)
    await desk.quiet()
    shown = desk.shown()
    assert (shown.state, shown.souls_saved, desk.picked()) == ("done", None, [NONO])


@pytest.mark.parametrize(
    ("now", "asked"),
    [
        ({"writable": False}, PLAIN),
        ({}, {**RUNS, "network": False}),
        ({"writable": False}, RUNS),
        ({"executable": True}, {**RUNS, "python": False}),
        ({"executable": True, "usable": False}, {**RUNS, "network": False, "python": False}),
    ],
    ids=["read only to writable", "to executable", "both", "online", "open again"],
)
async def test_every_way_to_widen_is_sent(
    desk: Desk, now: dict[str, Any], asked: dict[str, Any]
) -> None:
    """一般資料夾的上網小幫手本來就不回報：不能因為「不知道」就擋掉."""
    await desk.report(entry(**now))
    assert (await desk.send(**asked, adding=False, souls=[])).state == "asking"


@pytest.mark.parametrize(
    ("now", "asked"),
    [
        ({"writable": True}, {**PLAIN, "writable": False}),
        ({"executable": True}, PLAIN),
        ({"executable": True, "network": True}, {**RUNS, "network": False}),
    ],
    ids=["writable", "executable", "internet"],
)
async def test_nothing_narrower_is_sent(
    desk: Desk, now: dict[str, Any], asked: dict[str, Any]
) -> None:
    await desk.report(entry(**now))
    refused = await desk.send(**asked, adding=False, souls=[])
    assert (refused.state, refused.code, desk.state()) == ("not_done", "workspace_changed", None)


async def test_internet_nobody_told_us_about_is_not_sent(desk: Desk) -> None:
    await desk.poll()
    desk.folders, desk.revision = [], desk.revision + 1
    await desk.network()
    desk.folders = [entry(executable=True)]
    await desk.names()
    refused = await desk.send(**{**RUNS, "python": False}, adding=False, souls=[])
    assert refused.code == "workspace_changed"


async def test_a_listed_folder_is_not_added_again(desk: Desk) -> None:
    await desk.report(entry())
    for path in (PLACE, PLACE.lower(), PLACE + "\\"):
        assert (await desk.send(path=path)).code == "workspace_listed"
    assert (await desk.send(path=OTHER, adding=False, souls=[])).code == "workspace_not_listed"


async def test_when_the_helper_cannot_take_it(desk: Desk) -> None:
    desk.version = "0.18.0"
    await desk.poll()
    assert (await desk.send()).code == "helper_too_old"
    desk.now[0] += 60
    assert (await desk.send()).code == "helper_offline"
    desk.version = "0.19.0"
    await desk.pass_time(60)
    assert (await desk.send()).code == "list_not_ready"


async def test_a_visible_helper_is_not_asked(desk: Desk) -> None:
    await desk.souls.add(PERSON, KEY, "ComfyUI", [NONO])
    record = desk.pairing.current()
    assert record is not None
    report = LocalFolderReport(
        protocol=PROTOCOL_VERSION, instance=desk.instance, revision=desk.revision, exposed=True,
        folders=[], omitted=0,
    )  # fmt: skip
    await router_module.report_folders(report, record)
    assert (await desk.send()).code == "helper_exposed"
    assert desk.picked() == [NONO]


@pytest.mark.parametrize("soul", [SHARED, "Nobody"])
async def test_a_soul_that_cannot_be_picked(desk: Desk, soul: str) -> None:
    with pytest.raises(ToukaException) as caught:
        await desk.send(souls=[MIMI, soul])
    assert caught.value.code is ErrorCode.LOCAL_HELPER_SOUL_NOT_ALLOWED
    assert desk.state() is None


@pytest.mark.parametrize("state", ["asking", "checking"])
async def test_one_at_a_time(desk: Desk, state: str) -> None:
    """第二個分頁再送：第一件的進度還在，記得的靈魂也沒有被動到."""
    await desk.souls.add(PERSON, folder_key("別處"), "別處", [NONO])
    first = await desk.sent()
    if state == "checking":
        await desk.answer()
    second = await desk.send(path="別處", souls=[])
    assert (second.state, second.code) == ("not_done", "workspace_busy")
    assert desk.shown().state == state
    assert desk.picked(folder_key("別處")) == [NONO]
    assert [job.id for job in desk.jobs] == [first.id]


async def test_two_at_the_same_moment(desk: Desk) -> None:
    both = await asyncio.gather(desk.send(), desk.send(path="別處"))
    assert sorted(one.state for one in both) == ["asking", "not_done"]


async def test_after_it_ended_another_can_be_sent(desk: Desk) -> None:
    await desk.sent()
    await desk.answer("not_opened", "refused")
    assert (await desk.send(path="別處")).state == "asking"
    assert desk.shown().name == "別處"


# ---- 以前記得的 ----


async def test_the_unticked_are_taken_off_before_the_window(desk: Desk) -> None:
    """人按同意的那一刻，記得的就馬上用得到：等做好再拿就晚了."""
    await desk.souls.add(PERSON, KEY, "ComfyUI", [MIMI, NONO])
    await desk.sent(souls=[MIMI])
    assert desk.picked() == [MIMI]
    await desk.answer("not_opened", "refused")
    assert desk.picked() == [MIMI]


@pytest.mark.parametrize("broken", ["picked", "drop"])
async def test_nothing_is_sent_when_they_cannot_be_taken_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    await desk.souls.add(PERSON, KEY, "ComfyUI", [MIMI, NONO])

    async def cannot(*_args: Any) -> list[str]:
        raise ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED)

    monkeypatch.setattr(desk.souls, broken, cannot if broken == "drop" else lambda _who: None)
    with pytest.raises(ToukaException) as caught:
        await desk.send()
    assert caught.value.code is ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED
    await desk.poll()
    assert (desk.state(), desk.jobs) == (None, [])


async def test_pairing_again_while_they_are_taken_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """等的時候換了配對：這一份不送給新的那個小幫手."""
    await desk.souls.add(PERSON, KEY, "ComfyUI", [MIMI, NONO])
    monkeypatch.setattr(router_module, "verify_origin", lambda _request: None)
    real = local_workspaces.take_away

    async def slow(*args: Any) -> Any:
        await router_module.create_pairing(None, ME)  # type: ignore[arg-type]
        return await real(*args)

    monkeypatch.setattr(local_workspaces, "take_away", slow)
    with pytest.raises(ToukaException) as caught:
        await desk.send()
    assert caught.value.code is ErrorCode.LOCAL_HELPER_PAIRING_CHANGED
    await desk.poll()
    assert (desk.state(), desk.jobs) == (None, [])


# ---- 等的時候變了 ----


async def test_changes_to_other_folders_do_not_matter(desk: Desk) -> None:
    other = folder_key(OTHER)
    await desk.souls.add(PERSON, other, "別的", [MIMI, NONO])
    await desk.sent()
    await local_folder_settings.take_away(PERSON, other, [MIMI])
    await desk.souls.drop(PERSON, other, None)
    await desk.answer()
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.shown().souls_saved, desk.picked()) == (True, [MIMI])


@pytest.mark.parametrize("how", ["taken off", "deleted"])
async def test_changes_after_it_was_saved_do_not_unsay_it(desk: Desk, how: str) -> None:
    await desk.done(souls=[MIMI, NONO])
    if how == "deleted":
        await desk.souls.forget_soul(AgentIdentity.for_role(NONO, "Owner"))
    else:
        await local_folder_settings.take_away(PERSON, KEY, [NONO])
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.shown().souls_saved, desk.picked()) == ("done", True, [MIMI])


async def test_a_soul_deleted_while_waiting(desk: Desk) -> None:
    """同名重建的是另一個靈魂，不能沿用."""
    await desk.sent(souls=[MIMI, NONO])
    await desk.souls.forget_soul(AgentIdentity.for_role(MIMI, "Owner"))
    await desk.answer()
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.shown().souls_saved, desk.picked()) == ("done", False, [])


async def test_a_soul_shared_for_a_moment_while_waiting(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """多了別的擁有者又收回：要重新挑（ADR-0376），名單檔裡沒有它也一樣."""
    await desk.sent()
    monkeypatch.setattr(local_folder_settings, "souls_of_others", lambda _who: frozenset({MIMI}))
    await local_folder_settings.forget_shared()
    monkeypatch.setattr(local_folder_settings, "souls_of_others", lambda _who: frozenset())
    await desk.answer()
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.shown().souls_saved, desk.picked()) == (False, [])


async def test_a_soul_taken_off_while_it_is_being_saved(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """存的那一刻要再看：剛從那一列拿掉的，不能又被存回去."""
    await desk.sent()
    await desk.answer()
    real, taken = desk.souls._change, []

    async def slow(change: Any) -> None:
        if not taken:
            taken.append(True)
            await local_folder_settings.take_away(PERSON, KEY, [MIMI])
        await real(change)

    monkeypatch.setattr(desk.souls, "_change", slow)
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert taken
    assert (desk.shown().souls_saved, desk.picked()) == (False, [])


async def test_the_folder_taken_out_again(desk: Desk) -> None:
    await desk.sent()
    await desk.souls.drop(PERSON, KEY, None)
    assert desk.state() is None
    await desk.answer()
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert desk.picked() == []


@pytest.mark.parametrize("how", ["again", "removed"])
async def test_pairing_again_forgets_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    await desk.sent()
    monkeypatch.setattr(router_module, "verify_origin", lambda _request: None)
    if how == "again":
        await router_module.create_pairing(None, ME)  # type: ignore[arg-type]
    else:
        await router_module.delete_pairing(None, ME)  # type: ignore[arg-type]
        await desk.pairing.create(PERSON)
        desk.bridge.invalidate(desk.pairing.generation())
    assert desk.state() is None
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert desk.picked() == []


async def test_another_pairing_never_gets_the_souls(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在等檔案的鎖時換了配對：同一個人也要重新來."""
    await desk.sent()
    await desk.answer()
    real, swapped = desk.souls._change, []

    async def slow(change: Any) -> None:
        if not swapped:
            swapped.append(True)
            await desk.pairing.create(PERSON)
        await real(change)

    monkeypatch.setattr(desk.souls, "_change", slow)
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert swapped
    assert (desk.shown().souls_saved, desk.picked()) == (False, [])


async def test_another_person_does_not_see_it(desk: Desk) -> None:
    await desk.sent()
    assert progress_for("Somebody") is None


# ---- 存靈魂 ----


async def test_a_failed_save_is_said_and_not_tried_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """說了沒有存、請人重選：人改挑別的之後，原本勾的不能又冒出來."""
    await desk.sent()
    await desk.answer()

    async def cannot(_change: Any) -> None:
        raise ToukaException(ErrorCode.LOCAL_HELPER_SOULS_NOT_SAVED)

    with monkeypatch.context() as broken:
        broken.setattr(desk.souls, "_change", cannot)
        await desk.report(entry(), working=False)
        await desk.quiet()
        assert (desk.state(), desk.shown().souls_saved) == ("done", False)
    await desk.souls.add(PERSON, KEY, "ComfyUI", [NONO])
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.shown().souls_saved, desk.picked()) == (False, [NONO])


async def test_choosing_again_ends_the_notice(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """說了沒有存，人在那一列選好了：不用再說。別的資料夾、存好了的不受影響."""
    monkeypatch.setattr(router_module, "require_trusted_origin", lambda _request: None)

    async def choose(place: str) -> None:
        body = LocalFolderSoulsRequest(id=folder_key(place), souls=[NONO])
        await router_module.add_folder_souls(body, None, ME)  # type: ignore[arg-type]

    await desk.sent()
    await desk.souls.forget_soul(AgentIdentity.for_role(MIMI, "Owner"))
    await desk.answer()
    await desk.report(entry(), entry(OTHER), working=False)
    await desk.quiet()
    await choose(OTHER)
    assert (desk.state(), desk.shown().souls_saved) == ("done", False)
    await choose(PLACE)
    assert desk.state() is None
    assert desk.picked() == [NONO]


@pytest.mark.parametrize("why", ["on hold", "never told"])
async def test_choosing_again_when_unsure_counts_instead(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """畫面說不確定、請人在那一列選靈魂：照這次選的，之後做好了也不把原本勾的加回來."""
    monkeypatch.setattr(router_module, "require_trusted_origin", lambda _request: None)
    await desk.sent()
    await desk.answer()
    desk.folders, desk.revision = [entry(usable=why != "on hold")], desk.revision + 1
    for _ in range(5):
        await desk.pass_time(20)
        await desk.network(working=False if why == "on hold" else None)
        await desk.names()
    assert desk.state() == "unsure"
    body = LocalFolderSoulsRequest(id=KEY, souls=[NONO])
    await router_module.add_folder_souls(body, None, ME)  # type: ignore[arg-type]
    # 視窗可能還開著：不能連「先不收新的」也忘掉
    assert desk.state() == "unsure"
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [NONO])


async def test_choosing_more_while_it_is_checking(desk: Desk) -> None:
    """還在檢查時另外選了別的：畫面沒有請人重選，原本勾的照樣存."""
    await desk.sent()
    await desk.answer()
    local_workspaces.get_local_workspace_wishes().chosen_again(KEY)
    await desk.report(entry(), working=False)
    await desk.quiet()
    assert (desk.state(), desk.picked()) == ("done", [MIMI])


async def test_choosing_more_after_it_was_saved(desk: Desk) -> None:
    await desk.done()
    local_workspaces.get_local_workspace_wishes().chosen_again(KEY)
    assert (desk.state(), desk.shown().souls_saved) == ("done", True)


async def test_the_page_is_one_moment(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """讀名單檔的時候小幫手剛好回報：不能說做好了，名單上卻沒有它."""
    await desk.sent()
    await desk.answer()
    loop, real = asyncio.get_running_loop(), local_folder_settings.folder_page

    def slow(*args: Any) -> Any:
        report = desk.report(entry(), working=False)
        asyncio.run_coroutine_threadsafe(report, loop).result(5)
        return real(*args)

    async def nobody(_person: str) -> dict[str, list[LocalFolderProject]]:
        return {}

    monkeypatch.setattr(router_module, "projects_using", nobody)
    with monkeypatch.context() as busy:
        busy.setattr(local_folder_settings, "folder_page", slow)
        page = await router_module.list_folders(Response(), ME)
    assert page.workspace is not None
    assert (page.workspace.state, [one.path for one in page.folders or []]) == ("checking", [OTHER])
    page = await router_module.list_folders(Response(), ME)
    assert page.workspace is not None
    assert (page.workspace.state, [one.path for one in page.folders or []]) == ("done", [PLACE])


async def test_the_helper_does_not_wait_for_the_save(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """檔案的鎖最多等 30 秒，小幫手的回報 10 秒就逾時."""
    await desk.sent()
    await desk.answer()
    go, real, saves = asyncio.Event(), desk.souls._change, []

    async def slow(change: Any) -> None:
        saves.append(True)
        await go.wait()
        await real(change)

    monkeypatch.setattr(desk.souls, "_change", slow)
    async with asyncio.timeout(2):
        await desk.report(entry(), working=False)
        await desk.report(entry(), working=False)
    await asyncio.sleep(0.01)
    assert (desk.state(), desk.picked(), len(saves)) == ("done", [], 1)
    assert desk.shown().souls_saved is None  # 還沒存，不是沒有存
    assert (await desk.send(path="別處")).code == "workspace_busy"  # 換掉的話就不會存了
    go.set()
    await desk.quiet()
    assert (desk.shown().souls_saved, desk.picked()) == (True, [MIMI])


async def test_nothing_ticked_saves_nothing(desk: Desk) -> None:
    await desk.done(souls=[])
    assert (desk.state(), desk.shown().souls_saved, desk.picked()) == ("done", None, [])


async def test_a_broken_send_does_not_block_the_next_one(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def breaks(*_args: Any, **_kwargs: Any) -> LocalJobResult:
        raise OSError("boom")

    with monkeypatch.context() as broken:
        broken.setattr(desk.bridge, "submit", breaks)
        await desk.send()
        await desk.quiet()
    assert (desk.state(), desk.shown().code) == ("unsure", "result_unknown")
    assert (await desk.send()).state == "asking"
