"""Touka 和小幫手兩邊真的接起來跑一個程式（ADR-0353 PR 6a）.

Touka 這邊是真的執行器、工具、通道與端點；小幫手那邊是真的連線程式、服務、核對與核准視窗的規則，
只有「開程式」和「人在不在」是假的。中間不開連接埠，直接把請求交給端點。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError
from src.main import app
from src.models.identity import AgentIdentity
from src.models.local_folder_souls import LocalWorkspaceWish
from src.routers import local_bridge as router_module
from src.services import local_execution as execution_module
from src.services import local_folder_settings, local_workspaces
from src.services.hooks.stopping import stop_baseline
from src.services.identity_router import get_verified_identity
from src.services.local_bridge import workspace_signer
from src.services.local_execution import begin_local_turn
from src.services.local_folder_access import by_name
from src.services.local_folder_recheck import Taken, look_again
from src.services.local_folder_souls import folder_key
from src.services.rhythm_service import rhythm_service
from src.services.tool_images import ToolImages
from src.tools.builtin import local_helper as files_module
from src.utils import async_db
from touka_local import __version__
from touka_local.connection import ToukaClient
from touka_local.operations import MAX_READ_BYTES
from touka_local.protocol import Decision, Job
from touka_local.runs import Output
from touka_local.workspace import verify_workspace

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import MARK, PERSON, PLAIN, SESSION, TICK, local_rig, run_row
from tests.support.project_in_use import PROJECT, add_chat, add_project, change, look_it_up
from tests.unit.local_helper.test_local_helper_run_jobs import ARGS, _Helper
from tests.unit.test_local_execution_security import reviewed as reviewed

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

NAME = "ComfyUI"
CODE = "print('你好')"


class _Reply(io.BytesIO):
    def __init__(self, answer: httpx.Response) -> None:
        super().__init__(answer.content)
        self.status, self.headers = answer.status_code, answer.headers


class _StraightToTouka:
    """取代小幫手的連線：請求原文交給 Touka 的端點，回覆原文交回去."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 5000)),
            follow_redirects=False,
        )

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        sent = self.http.post(request.full_url, content=request.data, headers=dict(request.headers))
        answer = asyncio.run_coroutine_threadsafe(sent, self.loop).result(timeout)
        if answer.status_code != 200:
            raise urllib.error.HTTPError(
                request.full_url, answer.status_code, "", answer.headers, _Reply(answer)
            )
        return _Reply(answer)


class _Both:
    def __init__(self, rig: LocalRig, helper: _Helper) -> None:
        self.rig, self.helper = rig, helper
        self.printed, self.running, self.why = "好了\n".encode(), False, "ended"
        helper.runs.output = self._output  # type: ignore[method-assign]
        helper.runs.stop_one = self._stop  # type: ignore[method-assign]

    def _output(self, _run: str, start: int, _lease: str) -> Output:
        ended = not self.running
        why = self.why if ended else ""
        code = 0 if ended else None
        return Output(self.printed[start:], running=self.running, code=code, why=why, cut=False)

    def _stop(self, *, run: str = "", job: str = "", why: str = "stopped") -> str:
        self.helper.runs.stopped.append((run, job, why))
        self.running, self.why = False, why
        return why

    async def serve(self) -> None:
        while True:
            await asyncio.to_thread(self.helper.service.poll_once)

    async def run(self, command: str = PLAIN, **how: Any) -> str:
        return await self.rig.run(command, folder=NAME, **how)

    async def press(self, *, yes: bool) -> None:
        """人看到小幫手的視窗，按了核准或拒絕."""
        async with asyncio.timeout(5):
            while self.helper.gate.current is None:
                await asyncio.sleep(TICK)
        asked = self.helper.gate.current.plan
        self.helper.clock.now += 2
        if yes:
            await asyncio.to_thread(self.helper.press, asked)
        else:
            await asyncio.to_thread(self.helper.service.reject, asked.job.id)


class _Looking:
    """靈魂用檔案工具看小幫手開放的資料夾；``taken_away`` 是看到一半被拿掉."""

    def __init__(self, both: _Both, fs: Any) -> None:
        self.both, self.fs, self.taken_away = both, fs, False
        both.helper.service._operations._look = self._look

    @contextlib.contextmanager
    def _look(self, _cage: Any, _path: str) -> Iterator[Any]:
        """從把手看的那一層另外測（``test_local_helper_cage_files.py``）."""
        yield self.fs
        if self.taken_away:
            self.both.helper.grants.remove(NAME)

    async def ask(self, action: str, **args: Any) -> str:
        return await files_module.local_files(action, _ctx=self.both.rig.ctx, **args)


@pytest.fixture
async def both(
    fs: Any, trash: Any, clock: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[_Both]:
    async with local_rig(tmp_path, monkeypatch) as rig:
        rig.helper.gone = True  # 假的小幫手下線，換真的
        store = execution_module.get_local_pairing_store()
        code = (await store.create(PERSON)).code
        rig.bridge.invalidate(store.generation())
        monkeypatch.setattr(router_module, "get_local_bridge", lambda: rig.bridge)
        monkeypatch.setattr(router_module, "get_local_pairing_store", lambda: store)
        monkeypatch.setattr(router_module, "read_paired_account", lambda _who: rig.mark)
        monkeypatch.setattr(router_module, "get_local_runs", execution_module.get_local_runs)
        monkeypatch.setattr(router_module, "POLL_HOLD_SECONDS", 0.02)
        token, _, key_text = code.partition(".")
        key = base64.urlsafe_b64decode(key_text + "=")
        helper = await asyncio.to_thread(_Helper, fs, trash, clock, tmp_path / "helper")
        fs.add_file(ARGS["path"] + PLAIN.split(" ", 1)[0].removeprefix("."))
        road = _StraightToTouka(asyncio.get_running_loop())
        client = ToukaClient(
            port=8000, token=token, key=key, helper_version=__version__, opener=road
        )
        helper.pairing_key = key
        helper.service._client = client
        helper.service._reporter.connection_lost()  # 換了配對，名單要重送
        await asyncio.to_thread(helper.service.poll_once)
        helper.watch.tick()  # Touka 回的掛載位置換了，要重看一次
        await asyncio.to_thread(helper.start_lease)
        made = _Both(rig, helper)
        serving = asyncio.create_task(made.serve())
        try:
            async with asyncio.timeout(5):
                while rig.bridge.lease_for_run() is None or not rig.bridge.folder_list().folders:
                    await asyncio.sleep(TICK)
            for folder in rig.bridge.folder_list().folders:  # 小幫手真的回報的位置（ADR-0376）
                await rig.souls.add(PERSON, folder_key(folder.path), folder.name, [SOUL.agent_id])
            rig.ctx |= stop_baseline(SESSION)
            await begin_local_turn(rig.ctx, rig.ctx["ui_requester"], PERSON)
            yield made
        finally:
            serving.cancel()
            await asyncio.sleep(0.1)
            await road.http.aclose()
            rhythm_service.reload_all()


async def test_the_mode_lets_it_run(both: _Both) -> None:
    text = await both.run(input=CODE, mode="YOLO")
    (approved,) = both.helper.runs.started
    assert (approved.command, approved.given) == (PLAIN, CODE)
    assert (approved.folder, approved.place) == (ARGS["path"], ARGS["path"])
    assert approved.lease == both.rig.ctx["local_turn"].lease
    assert "好了" in text
    assert "exit code 0" in text


@pytest.mark.parametrize("yes", [True, False])
async def test_the_person_decides_in_the_window(both: _Both, *, yes: bool) -> None:
    asked = asyncio.create_task(both.run(input=CODE, mode="Manual"))
    await both.press(yes=yes)
    text = await asked
    assert len(both.helper.runs.started) == yes
    assert ("pressed approve" in text) is yes
    assert ("rejected" in text or "refused" in text) is not yes


async def _until_told(both: _Both, *, network: bool) -> None:
    """等到 Touka 聽小幫手說了那個資料夾能不能上網."""
    async with asyncio.timeout(5):
        while True:
            folder = by_name(both.rig.bridge.folder_list().folders or [], NAME)
            if folder is not None and folder.network is network:
                return
            await asyncio.sleep(TICK)


async def test_closing_the_internet_reaches_touka(both: _Both) -> None:
    """小幫手說的到得了 Touka；關掉之後送來的程式不能上網（ADR-0383）."""
    await _until_told(both, network=True)
    await both.run(input=CODE)
    await asyncio.to_thread(both.helper.grants.shrink, NAME, ARGS["path"], "no_network")
    await _until_told(both, network=False)
    await both.run(input=CODE)
    assert [one.network for one in both.helper.runs.started] == [True, False]


async def test_the_internet_opened_after_the_review(
    both: _Both, reviewed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """審查員以為不能上網才放行，之後人在小幫手打開了：小幫手自己就不跑，不靠 Touka 聽說了沒有."""
    grants, bridge = both.helper.grants, both.rig.bridge
    await asyncio.to_thread(grants.shrink, NAME, ARGS["path"], "no_network")
    await _until_told(both, network=False)
    codes: list[str | None] = []
    deliver = bridge.deliver

    def noted(job_id: str, generation: int, result: Any) -> bool:
        codes.append(result.code)
        return deliver(job_id, generation, result)

    async def opened() -> None:
        await asyncio.to_thread(lambda: grants.widen(grants.seen(ARGS["path"])))

    monkeypatch.setattr(bridge, "deliver", noted)
    reviewed["during"] = opened
    text = await both.run(input=CODE, mode="Auto")
    assert reviewed["requests"][0].local.offline is True
    assert both.helper.runs.started == []
    assert codes == ["run_network_open"]
    assert '"reason": "network_unclear"' in text
    reviewed["during"] = None
    # 聽說之前再送，會照樣當成不能上網、再被擋一次
    await _until_told(both, network=True)
    await both.run(input=CODE, mode="Auto")
    assert [one.network for one in both.helper.runs.started] == [True]


async def test_settings_from_the_page_reach_the_window(
    both: _Both, fs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定頁送一整份設定：小幫手跳視窗，人按了同意，真的開好了，勾的靈魂才用得到（ADR-0384）."""
    service, place = both.helper.service, ARGS["path"].replace("ComfyUI", "Notes")
    fs.add_dir(place)
    person = AgentIdentity.for_role(PERSON, "admin", is_human=True)
    monkeypatch.setitem(app.dependency_overrides, get_verified_identity, lambda: person)
    for module in (router_module, local_workspaces, local_folder_settings):
        for name, value in both.rig.wiring.items():
            if hasattr(module, name) and name != "get_local_pairing_store":
                monkeypatch.setattr(module, name, value)
    paired = execution_module.get_local_pairing_store()
    monkeypatch.setattr(local_workspaces, "get_local_pairing_store", lambda: paired)
    monkeypatch.setattr(local_folder_settings, "get_local_pairing_store", lambda: paired)
    soul = SOUL.agent_id
    monkeypatch.setattr(local_folder_settings.soul_io, "list_soul_ids", lambda: [soul])
    monkeypatch.setattr(local_folder_settings, "souls_of_others", lambda _who: frozenset())
    monkeypatch.setattr(local_workspaces, "projects_using", AsyncMock(return_value={}))
    key = folder_key(place)
    seen: list[tuple[str, bool] | None] = []
    take = both.rig.bridge.accept_network

    def noted(generation: int, report: Any) -> None:
        about = report.workspace
        seen.append(None if about is None else (about.job, about.working))
        take(generation, report)

    monkeypatch.setattr(both.rig.bridge, "accept_network", noted)

    async def until_told(what: tuple[str, bool]) -> None:
        async with asyncio.timeout(5):
            while what not in seen:
                await asyncio.sleep(TICK)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost", follow_redirects=False
    ) as page:

        async def send(path: str, **more: Any) -> dict[str, Any]:
            body = {"path": path, "writable": True, "adding": True, "souls": [soul]}
            body |= dict.fromkeys(("executable", "network", "python"), False) | more
            answer = await page.post(
                "/v1/local-bridge/workspaces",
                json=body,
                headers={"Origin": "http://localhost:3001"},
            )
            assert answer.status_code == 200, answer.text
            return answer.json()

        def told() -> tuple[str | None, bool | None]:
            shown = local_workspaces.progress_for(PERSON)
            return (None, None) if shown is None else (shown.state, shown.souls_saved)

        # 送來的寫法多了斜線、大小寫不同：對得上小幫手名單上的那一筆
        assert (await send(place.upper() + "\\"))["state"] == "asking"
        async with asyncio.timeout(5):
            while (now := service._gate.current) is None or not now.plan.openable:
                await asyncio.sleep(TICK)
        assert (now.plan.path.casefold(), now.plan.souls) == (place.casefold(), (soul,))
        both.helper.clock.now += 2
        await asyncio.to_thread(service.approve_workspace, now.job_id, now.plan.digest)
        await until_told((now.job_id, True))
        async with asyncio.timeout(5):
            while told()[0] != "checking":
                await asyncio.sleep(TICK)
        assert key not in both.rig.souls.folders_of(PERSON, soul)
        await asyncio.to_thread(lambda: both.helper.grants.add(place, writable=True))
        service.opening_over(opened=True)
        await until_told((now.job_id, False))
        async with asyncio.timeout(5):
            while told() != ("done", True):
                await asyncio.sleep(TICK)
        assert key in both.rig.souls.folders_of(PERSON, soul)
        assert (await send(place))["code"] == "workspace_listed"
        # 請小幫手建的（ADR-0398）：多一格也對得上章，視窗畫好了還沒建
        both.helper.clock.now += 60
        fresh = ARGS["path"].replace("ComfyUI", "Fresh")
        assert (await send(fresh, executable=True, create=True))["state"] == "asking"
        async with asyncio.timeout(5):
            while (now := service._gate.current) is None or not now.plan.openable:
                await asyncio.sleep(TICK)
        assert (now.plan.path, now.plan.builds) == (fresh, True)
        assert not fs.exists(fresh)


def test_a_path_touka_takes_is_never_called_a_bad_stamp() -> None:
    """小幫手不收的字元，Touka 送出前就要擋：不然畫面會叫人重新產生配對碼（ADR-0384）."""
    key, taken = b"k" * 32, 0
    for code in range(1, 0x300):
        path = ARGS["path"].replace("ComfyUI", f"a{chr(code)}b")
        settings = dict.fromkeys(("writable", "executable", "network", "python"), False)
        try:
            wish = LocalWorkspaceWish(path=path, adding=True, souls=[], **settings)
        except ValidationError:
            continue
        taken += 1
        args = {"path": wish.path, "souls": [], **settings}
        stamp = workspace_signer(key, args)("w1").model_dump()
        job = Job("w1", "request_workspace", args, "Owner", 5.0, Decision(**stamp))
        assert verify_workspace(job, key).path, hex(code)
    assert taken > 0x200


@pytest.fixture
def looking(both: _Both, fs: Any, monkeypatch: pytest.MonkeyPatch) -> _Looking:
    paired = execution_module.get_local_pairing_store()
    monkeypatch.setattr(files_module, "get_local_bridge", lambda: both.rig.bridge)
    monkeypatch.setattr(files_module, "get_local_pairing_store", lambda: paired)
    monkeypatch.setattr(files_module, "has_another_owner", lambda *_who: False)
    return _Looking(both, fs)


async def test_a_soul_looks_into_the_program_folder(
    both: _Both, looking: _Looking, fs: Any
) -> None:
    """檔案工具看得到可以跑程式的資料夾，改不了；看到一半被拿掉的不給（ADR-0353 的修訂）."""
    ask = looking.ask
    fs.add_file(ARGS["path"] + r"\notes.txt", "這是裡面的".encode())

    assert f'"{NAME}"' in await ask("list")
    assert f"{NAME}/notes.txt" in await ask("list", path=NAME)
    text = await ask("read", path=f"{NAME}/notes.txt")
    assert "這是裡面的" in text
    assert files_module.LOCAL_DATA_NOTICE in text
    before = dict(fs.names)
    for action, args in (
        ("create_folder", {"path": f"{NAME}/new"}),
        ("create_file", {"path": f"{NAME}/new.txt", "content": "x"}),
        ("propose", {"items": [{"op": "delete", "path": f"{NAME}/notes.txt"}], "reason": "x"}),
    ):
        assert '"reason": "folder_view_only"' in await ask(action, **args)
    assert fs.names == before
    looking.taken_away = True
    text = await ask("read", path=f"{NAME}/notes.txt")
    assert "這是裡面的" not in text
    assert both.helper.grants.find(NAME, look=True) is None  # 真的是中途拿掉的


async def test_a_soul_sees_a_picture_in_the_program_folder(
    both: _Both, looking: _Looking, fs: Any
) -> None:
    """比文字上限大的圖走完整條路，一個位元組不差；看到一半被拿掉的不給（ADR-0399）."""
    picture = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8192
    fs.add_file(ARGS["path"] + r"\out.png", picture)
    seen = ToolImages(visible=True)
    said = await looking.ask("read", path=f"{NAME}/out.png", _tool_images=seen)
    assert "'out.png' is an image" in said
    assert len(said) < 1000
    assert [base64.b64decode(one.data) for one in seen.items] == [picture]
    looking.taken_away = True
    late = ToolImages(visible=True)
    await looking.ask("read", path=f"{NAME}/out.png", _tool_images=late)
    assert late.items == []
    assert both.helper.grants.find(NAME, look=True) is None


async def test_a_model_that_cannot_see_gets_no_picture(
    looking: _Looking, fs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """圖不離開電腦：小幫手連讀都只讀文字的上限；靈魂說得出是模型看不到."""
    fs.add_file(ARGS["path"] + r"\out.png", b"\x89PNG\r\n\x1a\n" + bytes(64))
    reads = MagicMock(wraps=fs.read)
    monkeypatch.setattr(fs, "read", reads)
    blind = ToolImages(visible=False)
    said = await looking.ask("read", path=f"{NAME}/out.png", _tool_images=blind)
    assert [call.args[1] for call in reads.call_args_list] == [MAX_READ_BYTES + 1]
    assert "That file is not plain text." in said
    assert "If it is a picture: the current model" in said


async def test_stopping_the_turn_reaches_the_program(both: _Both) -> None:
    both.running = True
    assert "still running" in await both.run(input=CODE)
    rhythm_service.interrupt_session(SESSION)
    async with asyncio.timeout(5):
        while not both.helper.runs.stopped:
            await asyncio.sleep(TICK)
    (approved,) = both.helper.runs.started
    assert both.helper.runs.stopped[0][:2] == ("run-1", approved.job)


async def test_the_mode_switch_is_off_in_the_helper(both: _Both) -> None:
    """Touka 說可以，小幫手的開關關著：照樣要人按；靈魂知道是人按的."""
    both.helper.following = False
    asked = asyncio.create_task(both.run(input=CODE, mode="YOLO"))
    await both.press(yes=True)
    assert "pressed approve" in await asked


async def test_another_password_stops_everything(both: _Both) -> None:
    assert both.rig.mark == MARK
    both.rig.mark = "b" * 64
    assert "start_over" in await both.run(input=CODE)
    assert both.helper.runs.started == []


async def test_the_helper_has_the_last_word_about_the_folder(both: _Both) -> None:
    """Touka 手上的名單還說可以，小幫手自己看到籠子不對：不跑，靈魂讀得到原因."""
    both.helper.cage_ready = False
    text = await both.run(input=CODE)
    assert both.helper.runs.started == []
    assert "error_class" in text
    assert "folder" in text


async def test_the_person_left_after_touka_asked(
    both: _Both, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Touka 問的時候人還在、指令到小幫手時已經不在：小幫手自己再看，YOLO 也要人按."""
    looks = [False, True]
    monkeypatch.setattr(_Helper, "away", property(lambda _self: looks.pop(0)), raising=False)
    asked = asyncio.create_task(both.run(input=CODE, mode="YOLO"))
    await both.press(yes=True)
    assert "pressed approve" in await asked
    assert looks == []


async def test_a_person_stopping_it_counts_as_a_no(both: _Both) -> None:
    """人在小幫手按了停止：靈魂下一個指令要他按，不照模式跑."""
    both.running = True
    assert "still running" in await both.run(input=CODE, mode="YOLO")
    both._stop(run="run-1")
    asked = asyncio.create_task(both.run(input=CODE, mode="YOLO"))
    await both.press(yes=False)
    await asked
    assert len(both.helper.runs.started) == 1


async def test_the_page_sees_the_program_and_stops_it(both: _Both) -> None:
    """小幫手真的回報、Touka 真的收：看得到租約、是哪段對話，按停止真的送到小幫手."""
    both.running = True
    assert "still running" in await both.run(input=CODE)
    (approved,) = both.helper.runs.started
    rows = [run_row(approved.job, command=approved.command, folder=approved.name)]
    both.helper.runs.programs[approved.pairing] = (rows, [])
    runs = execution_module.get_local_runs()
    async with asyncio.timeout(5):
        while not runs.listed(PERSON).running:
            await asyncio.sleep(TICK)
    (row,) = runs.listed(PERSON).running or []
    assert (row.job, row.session_id, row.folder) == (approved.job, SESSION, NAME)
    seen = both.rig.bridge.lease_view()
    assert (seen.state, seen.lease_id) == ("active", approved.lease)
    assert await runs.stop_from_page(row.job, PERSON, both.rig.bridge.generation) == "stopped"
    assert both.helper.runs.stopped == [("run-1", approved.job, "withdrawn")]


async def test_a_projects_folder_runs_only_for_its_own_conversations(
    both: _Both, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """沒有挑這個靈魂：專案的對話跑得動，搬走就停；同一個靈魂的別段對話不行（ADR-0378）."""
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "projects.db")
    await async_db.init_db_async()
    folder = by_name(both.rig.bridge.folder_list().folders or [], NAME)
    assert folder is not None
    await both.rig.souls.drop(PERSON, folder_key(folder.path), None)
    look_it_up(monkeypatch)
    await add_project(PROJECT, folder.name, at=folder.path)
    await add_chat(SESSION, None)
    refused = await both.run(input=CODE, mode="YOLO")
    assert (both.helper.runs.started, "error_class" in refused) == ([], True)
    await add_chat(SESSION, PROJECT)
    both.running = True
    assert "still running" in await both.run(input=CODE, mode="YOLO")
    await change("DELETE FROM project_local_folders")
    left = await look_again([Taken(PERSON, folder_key(folder.path), folder.name)])
    assert left.still_stopping == 0
    (approved,) = both.helper.runs.started
    assert both.helper.runs.stopped == [("run-1", approved.job, "withdrawn")]


async def test_the_page_knows_which_window_is_waiting(both: _Both) -> None:
    both.helper.following = False
    asked = asyncio.create_task(both.run(input=CODE, mode="YOLO"))
    async with asyncio.timeout(5):
        while both.rig.bridge.waiting_job is None:
            await asyncio.sleep(TICK)
    assert both.helper.gate.current is not None
    assert both.rig.bridge.waiting_job == both.helper.gate.current.plan.job.id
    await both.press(yes=False)
    await asked


async def test_ending_from_the_page_is_told_back(both: _Both) -> None:
    """設定頁按結束：小幫手真的結束、說是 Touka 要的，畫面從「結束中」變成「已結束」."""
    lease = both.rig.bridge.lease_for_run()
    assert lease is not None
    assert both.rig.bridge.request_end_lease(lease)
    async with asyncio.timeout(5):
        while both.rig.bridge.lease_view().state != "ended":
            assert both.rig.bridge.lease_view().state == "ending"
            await asyncio.sleep(TICK)
    seen = both.rig.bridge.lease_view()
    assert seen.last_end is not None
    assert (seen.last_end.id, seen.last_end.reason) == (lease, "touka")
