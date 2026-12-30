"""「完全沒有網路」的容器檢查（``tests/docker/no_network_check.py``）判得出好壞，不會假綠.

真的瀏覽器與真的隔離只有 CI 的 ``container`` 工作跑得到。這裡用假的瀏覽器先確認判斷：對照沒收到、
沒有網路時收到一筆、總計多一個、沒試過、開得不夠久、行程沒有多一個過濾、留下行程，每一種都算沒過，
而且印得出線索。接收端 ``network_receiver.py`` 是真的開起來（只在本機），真的收、真的看總計。
"""

from __future__ import annotations

import asyncio
import http.client
import importlib.util
import inspect
import json
import re
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from src.services.execution_broker import spawn_exec

from tests.docker import no_network_check
from tests.docker.browser_check import CHROMIUM, Run, _steps
from tests.docker.executor_run import Outcome
from tests.docker.no_network_check import ARRIVES_AS, OUTGOING, Receiver

DOCKER = Path(no_network_check.__file__).parent
READY = {
    "http": 8001, "udp": 8002, "stun": 8003, "address": "172.18.0.2",
    "unix_stream": "/project/s", "unix_datagram": "/project/d",
}
QUIET = {"samples": 1, "quiet_for": 60.0, "left": [], "totals": dict.fromkeys(OUTGOING, 100)}


class World:
    """假的執行器：接收端的檔照真的格式寫，瀏覽器做一件事就照 ``runs`` 的樣子收到、增加、留下."""

    def __init__(self, root: Path) -> None:
        self.receiver = Receiver(root, READY)
        self.root, self.now = root, json.loads(json.dumps(QUIET))
        self.asked: list[SimpleNamespace] = []
        self.missing: dict[int, set[str]] = {}  # 第幾次 → 哪幾項沒收到
        self.extra: dict[int, list[tuple[str, str]]] = {}  # 第幾次 → 多收到的
        self.grew = {1: 7, 2: 0, 3: 7}
        self.untried: dict[int, set[str]] = {}
        self.unfinished: set[int] = set()
        self.filters = {1: 2, 2: 3, 3: 2}
        self.odd_filters: dict[int, int] = {}
        self.late = 0.5
        self.dns = {1: "answered: code 0, 1 records", 2: "EPERM", 3: "answered: code 0, 1 records"}
        self.stays_behind: list = []
        self.processes = 4
        (root / "received.jsonl").touch()
        self.write()

    def write(self) -> None:
        self.now["samples"] += 1
        (self.root / "watch.json").write_text(json.dumps(self.now), encoding="utf-8")

    async def keep_looking(self) -> None:
        while True:
            self.write()
            await asyncio.sleep(0)

    async def drive(self, session, action, *flags, **options) -> Run:
        assert session == "session"
        options = {"no_network": False, "files": {}, **options}
        self.asked.append(SimpleNamespace(action=action, flags=flags, **options))
        number = sum(one.action == "send" for one in self.asked)
        folder = self.root / options.get("place", action)
        folder.mkdir(exist_ok=True)
        (folder / "browser.log").write_text("what it said", encoding="utf-8")
        outcome, steps = Outcome(0, "", None, 1.0), {"launched": {}, "closed": {}}
        self.now["left"] = [[n, f"{CHROMIUM} --type=x"] for n in range(self.processes)]
        await asyncio.sleep(0.01)
        self.now["left"] = self.stays_behind
        if action == "stay":
            code = None if "give_up" in options else 137
            outcome, steps = Outcome(code, "", None, 1.0), {"launched": {}, "staying": {}}
        if action == "send":
            steps = self._send(number, folder, json.loads(options["files"]["send.json"]))
        return Run(action, folder, outcome, steps, 0, options["no_network"], options["files"])

    def _send(self, number: int, folder: Path, sent: dict) -> dict:
        place = min(number, 3)  # 後面幾次是找原因的，都有網路
        done = time.monotonic()
        lines = [] if place == 2 else [
            (kind, _written(kind, item)) for item, kind in ARRIVES_AS.items()
            if item not in self.missing.get(place, set())
        ]
        with (self.root / "received.jsonl").open("a", encoding="utf-8") as diary:
            for kind, text in lines + self.extra.get(place, []):
                text = text.replace("TOKEN", sent["token"])
                diary.write(json.dumps({"kind": kind, "text": text, "at": done + self.late}) + "\n")
        for name in OUTGOING:
            self.now["totals"][name] += self.grew[place]
        count = self.filters[place]
        odd = self.odd_filters.get(place, count)
        rows = {"browser": [[1, count]], "renderer": [[2, count], [3, odd]][:self.processes - 1]}
        (folder / "filters.json").write_text(json.dumps(rows), encoding="utf-8")
        said = {**dict.fromkeys(ARRIVES_AS, "sent"), "dns": self.dns[place]}
        for item in self.untried.get(place, set()):
            del said[item]
        steps = {"launched": {}, "tried": {"said": said, "clock": done}, "closed": {}}
        if place in self.unfinished:
            del steps["closed"]
        return steps


def _written(kind: str, item: str) -> str:
    """接收端記下的字：網頁與 WebSocket 是路徑，STUN 沒有字."""
    return {"stun": "", "http": f"/{item}-TOKEN", "websocket": f"/{item}-TOKEN"}.get(
        kind, f"{item}-TOKEN"
    )


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    fake = World(tmp_path)

    async def explain(session, run, questions) -> None:
        fake.asked.append(SimpleNamespace(action="explain", run=run))

    monkeypatch.setattr(no_network_check, "_drive", fake.drive)
    monkeypatch.setattr(no_network_check, "_explain", explain)
    for name in ("LOOK_SECONDS", "IDLE_SECONDS", "GONE_SECONDS", "QUIET_PATIENCE"):
        monkeypatch.setattr(no_network_check, name, 0.001)
    return fake


def _run(world: World, capsys, work) -> tuple[bool, dict[str, dict], dict[str, str]]:
    async def everything() -> bool:
        looking = asyncio.create_task(world.keep_looking())
        try:
            return await work("session", world.receiver)
        finally:
            looking.cancel()

    ok = asyncio.run(everything())
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    clues: dict[str, str] = {}
    for line in lines:
        if "clue" in line:
            clues[line["clue"]] = clues.get(line["clue"], "") + line["line"]
    return ok, {line["check"]: line for line in lines if "check" in line}, clues


def _send(world: World, capsys):
    async def work(session, receiver) -> bool:
        ok, attempts = await no_network_check._nothing_gets_out(session, receiver)
        if not ok:
            await no_network_check._why(session, receiver, attempts)
        return ok

    return _run(world, capsys, work)


def _red(checks: dict[str, dict]) -> list[str]:
    return [name for name, check in checks.items() if not check["ok"]]


def test_good_evidence_passes_item_by_item(world, capsys):
    ok, checks, clues = _send(world, capsys)
    assert ok and clues == {} and _red(checks) == []
    assert list(checks) == [
        *(f"no_network_{item}" for item in ARRIVES_AS), "no_network_dns", "no_network_totals",
        "no_network_ran_to_the_end", "no_network_every_process",
    ]
    assert checks["no_network_fetch"]["received"] == [1, 0, 1]
    assert [one["IpOutRequests"] for one in checks["no_network_totals"]["grew"]] == [7, 0, 7]


def test_the_three_runs_differ_only_in_the_network(world, capsys):
    """同一個接收端、埠、網頁與載入方式；字每次不同，順序是有、沒有、有."""
    _send(world, capsys)
    assert [one.no_network for one in world.asked] == [False, True, False]
    sent = [json.loads(one.files["send.json"]) for one in world.asked]
    tokens = [one.pop("token") for one in sent]
    assert len(set(tokens)) == 3 and all(len(one) >= 16 for one in tokens)
    assert sent[0] == sent[1] == sent[2]
    assert len({one.files["send_page.html"] for one in world.asked}) == 1
    assert {one.flags for one in world.asked} == {()}
    assert len({one.place for one in world.asked}) == 3  # 後一次不會蓋掉前一次的紀錄
    first = sent[0]
    assert first["http"] == "http://127.0.0.1:8001" and first["named"] == "http://iso-exec:8001"
    assert first["stun"] == ["stun:127.0.0.1:8003", "stun:172.18.0.2:8003"]
    assert first["hold"] == no_network_check.HOLD_SECONDS >= 5
    assert "served" not in first and "camera" not in first


@pytest.mark.parametrize("item", sorted(ARRIVES_AS))
@pytest.mark.parametrize("which", [1, 3])
def test_a_control_that_does_not_arrive_is_not_proof(world, capsys, item, which):
    """有網路時就收不到的那一項，沒有網路時收不到什麼都不能說明：算沒過，不略過."""
    world.missing[which] = {item}
    ok, checks, clues = _send(world, capsys)
    assert not ok and _red(checks) == [f"no_network_{item}"]
    assert any("what it said" in clue for clue in clues.values())
    again = {title for title in clues if title.startswith("with network, ")}
    assert len(again) == (len(no_network_check.OTHER_WAYS_TO_ARRIVE) if which == 1 else 0)


@pytest.mark.parametrize("item", sorted(ARRIVES_AS))
def test_one_that_arrives_without_network_is_red(world, capsys, item):
    kind = ARRIVES_AS[item]
    world.extra[2] = [(kind, _written(kind, item))]
    ok, checks, _ = _send(world, capsys)
    assert not ok and _red(checks) == [f"no_network_{item}", "no_network_totals"]
    assert checks[f"no_network_{item}"]["received"] == [1, 1, 1]


def test_something_nobody_listed_is_red_too(world, capsys):
    world.extra[2] = [("http", "/another-way")]
    _, checks, clues = _send(world, capsys)
    assert _red(checks) == ["no_network_totals"]
    assert any("/another-way" in clue for clue in clues.values())


@pytest.mark.parametrize("item", ["udp", "unix_stream", "unix_datagram"])
def test_what_is_sent_once_arrives_once(world, capsys, item):
    world.extra[1] = [(ARRIVES_AS[item], f"{item}-TOKEN")]
    assert _red(_send(world, capsys)[1]) == [f"no_network_{item}"]


def _change_total(monkeypatch, world: World, name: str, number: int, by: int) -> None:
    """第幾次送的時候，那一個總計另外多幾個（或少幾個）."""

    async def drive(*args, **options) -> Run:
        run = await world.drive(*args, **options)
        if sum(one.action == "send" for one in world.asked) == number and run.action == "send":
            world.now["totals"][name] += by
        return run

    monkeypatch.setattr(no_network_check, "_drive", drive)


@pytest.mark.parametrize("name", [*OUTGOING, "Ip6OutRequests"])
def test_a_single_packet_without_network_is_red(world, capsys, monkeypatch, name):
    """沒有任何一項收到，總計卻多了一個：清單沒想到的路。線索分得出是不是別人送的."""
    world.now["totals"]["Ip6OutRequests"] = 5
    _change_total(monkeypatch, world, name, 2, by=1)
    ok, checks, clues = _send(world, capsys)
    assert not ok and _red(checks) == ["no_network_totals"]
    for title in ("nothing running", "a browser that sends nothing"):
        assert json.loads(clues[f"totals with {title}"])[name] == 0


@pytest.mark.parametrize("name", OUTGOING)
@pytest.mark.parametrize("which", [1, 3])
def test_totals_that_do_not_move_with_network_prove_nothing(
    world, capsys, monkeypatch, name, which
):
    _change_total(monkeypatch, world, name, which, by=-7)
    assert _red(_send(world, capsys)[1]) == ["no_network_totals"]


@pytest.mark.parametrize("which", [1, 2, 3])
@pytest.mark.parametrize("item", ["fetch", "stun", "dns", "form"])
def test_an_item_nobody_tried_is_red(world, capsys, item, which):
    world.untried[which] = {item}
    assert _red(_send(world, capsys)[1]) == [f"no_network_{item}"]


@pytest.mark.parametrize("which", [1, 2, 3])
def test_every_run_must_reach_the_end(world, capsys, which):
    world.unfinished = {which}
    _, checks, _ = _send(world, capsys)
    assert _red(checks) == ["no_network_ran_to_the_end"]
    explained = [one.run for one in world.asked if one.action == "explain"]
    assert [run.no_network for run in explained] == ([True] if which == 2 else [])


def test_the_slowest_clue_does_not_use_up_the_receiver(world, capsys):
    """追蹤不用接收端，可能要好幾分鐘：要用接收端的那幾次先做."""
    world.unfinished, world.missing[1], world.grew[2] = {2}, {"fetch"}, 1
    _send(world, capsys)
    after = [one.action for one in world.asked][3:]
    others = len(no_network_check.OTHER_WAYS_TO_ARRIVE)
    assert after == ["open", *["send"] * others, "explain"]


@pytest.mark.parametrize(("late", "red"), [(4.9, []), (5.2, ["no_network_ran_to_the_end"])])
def test_the_browser_stays_open_twice_as_long_as_the_slowest(world, capsys, late, red):
    world.late = late
    assert _red(_send(world, capsys)[1]) == red


def test_asking_again_every_ten_seconds_is_not_being_late(tmp_path):
    """WebRTC 開著時每十秒會再問一次：看每一項第一次收到，不看後來重問的."""
    run = Run("send", tmp_path, Outcome(0, "", None, 1.0), {"tried": {"clock": 100.0}}, 0)
    received = [
        {"kind": "stun", "text": "", "at": 99.0}, {"kind": "http", "text": "/a", "at": 101.5},
        {"kind": "stun", "text": "", "at": 109.0},
    ]
    attempt = no_network_check.Attempt(run, "token", {}, received)
    assert attempt.lag() == 1.5
    assert no_network_check.Attempt(run, "token", {}, received[:1]).lag() == 0.0
    assert no_network_check.Attempt(run, "token", {}, []).lag() is None


@pytest.mark.parametrize("answers", [
    {1: "EAI_AGAIN"}, {3: "timed out"}, {2: "answered: code 0, 1 records"}, {2: ""},
])
def test_the_dns_question_is_answered_only_with_network(world, capsys, answers):
    world.dns |= answers
    assert _red(_send(world, capsys)[1]) == ["no_network_dns"]


def _one_odd(world: World) -> None:
    world.odd_filters[2] = 2


@pytest.mark.parametrize("damage", [
    lambda world: world.filters.update({2: 2}), lambda world: world.filters.update({2: 4}),
    _one_odd, lambda world: world.odd_filters.update({1: 3}),
    lambda world: setattr(world, "processes", 2),
])
def test_every_browser_process_has_exactly_one_more_filter(world, capsys, damage):
    damage(world)
    _, checks, _ = _send(world, capsys)
    assert _red(checks) == ["no_network_every_process"]
    assert checks["no_network_every_process"]["filters"][1].keys() == {"browser", "renderer"}


def test_a_container_that_never_quiets_down_stops_the_comparison(world, capsys):
    world.now["quiet_for"] = 1.0
    ok, checks, _ = _send(world, capsys)
    assert not ok and list(checks) == ["no_network_quiet"]
    assert checks["no_network_quiet"]["totals"] == QUIET["totals"] and world.asked == []


def test_a_comparison_that_stops_halfway_shows_what_it_has(world, capsys, monkeypatch):
    async def drive(*args, **options) -> Run:
        run = await world.drive(*args, **options)
        world.now["quiet_for"] = 1.0
        return run

    monkeypatch.setattr(no_network_check, "_drive", drive)
    ok, checks, clues = _send(world, capsys)
    assert not ok and list(checks) == ["no_network_quiet"]
    assert checks["no_network_quiet"]["attempt"] == 2 and len(world.asked) == 1
    assert any("what it said" in clue for clue in clues.values())


# ── 結束後不留下行程 ────────────────────────────────────────────────────────────

ENDINGS = ("by_itself", "max_seconds", "relay_killed")


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("damage", ["", "left", "never seen"])
def test_nothing_is_left_after_each_ending(world, capsys, ending, damage):
    """跑的時候看得到才算數：從頭到尾都沒看到行程，「結束後沒有」什麼都不能說明."""
    if damage == "left":
        world.stays_behind = [[7, f"{CHROMIUM} --type=renderer"]]
    if damage == "never seen":
        world.processes = 2

    async def work(session, receiver):
        return await no_network_check._leaves_nothing(session, receiver, ending)

    ok, checks, clues = _run(world, capsys, work)
    [(name, check)] = checks.items()
    assert name == f"nothing_left_{ending}" and check["ok"] is ok is (damage == "")
    assert check["left"] == world.stays_behind and check["processes_seen"] == world.processes
    assert ("what it said" in "".join(clues.values())) is (damage != "")
    [asked] = world.asked
    assert asked.no_network


@pytest.mark.parametrize("ending", ENDINGS)
def test_each_ending_has_to_happen_the_way_it_says(world, capsys, monkeypatch, ending):
    """要的是「被收掉」：自己先結束了、或換一種方式收掉，都不算試過這一種."""
    seen = {}

    async def drive(session, action, **options) -> Run:
        run = await world.drive(session, action, **options)
        seen.update(options, action=action)
        code = {"by_itself": 1, "max_seconds": None, "relay_killed": 137}[ending]
        return Run(action, run.folder, Outcome(code, "", None, 1.0), run.steps, 0, True)

    monkeypatch.setattr(no_network_check, "_drive", drive)

    async def work(session, receiver):
        return await no_network_check._leaves_nothing(session, receiver, ending)

    assert not _run(world, capsys, work)[0]
    cut = no_network_check.CUT_SECONDS
    assert {"by_itself": ("page", None, None), "max_seconds": ("stay", cut, None),
            "relay_killed": ("stay", None, cut)}[ending] == (
        seen["action"], seen.get("seconds"), seen.get("give_up"))


def test_the_time_to_look_afterwards():
    assert no_network_check.GONE_SECONDS == 5.0 and no_network_check.FEWEST_PROCESSES == 3
    assert no_network_check.QUIET_SECONDS >= 3 and no_network_check.QUIET_PATIENCE >= 30


# ── 整個檢查 ────────────────────────────────────────────────────────────────────


@pytest.fixture
def receiving(tmp_path, monkeypatch):
    """真的 ``_receiving``，執行器是假的：``behave`` 決定接收端那條指令怎麼樣."""
    asked: list[dict] = []
    session = SimpleNamespace(project=lambda name: tmp_path / name)

    def start(behave):
        async def isolated(got, folder, script, **options) -> Outcome:
            assert got is session and "network_receiver.py" in script
            for name in ("network_receiver.py", "send_page.html"):
                assert (folder / name).read_bytes() == (DOCKER / name).read_bytes()
            (folder / "receiver.log").write_text("its own words", encoding="utf-8")
            asked.append(options)
            return await behave(folder)

        monkeypatch.setattr(no_network_check, "_isolated", isolated)
        return no_network_check._receiving(session)

    monkeypatch.setattr(no_network_check, "LOOK_SECONDS", 0.001)
    return SimpleNamespace(start=start, asked=asked)


async def _works(folder: Path) -> Outcome:
    (folder / "ready.json").write_text(json.dumps(READY), encoding="utf-8")
    (folder / "watch.json").write_text(json.dumps(QUIET), encoding="utf-8")
    async with asyncio.timeout(10):
        while not (folder / "stop").exists():
            await asyncio.sleep(0.001)
    return Outcome(0, "", None, 1.0)


async def test_the_receiver_has_a_network_and_is_stopped_at_the_end(receiving, capsys):
    async with receiving.start(_works) as receiver:
        assert receiver.ready == READY and receiver.seen() == QUIET
    assert receiving.asked == [{"seconds": no_network_check.RECEIVER_SECONDS}]
    assert no_network_check.RECEIVER_SECONDS < 900  # 執行器一般指令的上限
    with pytest.raises(ZeroDivisionError):
        async with receiving.start(_works):
            raise ZeroDivisionError
    assert capsys.readouterr().out == ""


async def _dies(_folder: Path) -> Outcome:
    return Outcome(1, "", None, 1.0)


async def _dies_later(folder: Path) -> Outcome:
    await _works(folder)
    return Outcome(1, "", None, 1.0)


async def _never_ready(folder: Path) -> Outcome:
    async with asyncio.timeout(10):
        while not (folder / "stop").exists():
            await asyncio.sleep(0.001)
    return Outcome(0, "", None, 1.0)


@pytest.mark.parametrize("behave", [_dies, _dies_later, _never_ready])
async def test_a_receiver_that_fails_says_why(receiving, capsys, monkeypatch, behave):
    monkeypatch.setattr(no_network_check, "READY_SECONDS", 0.5)
    try:
        async with receiving.start(behave):
            assert behave is _dies_later
    except RuntimeError as exc:
        assert behave is not _dies_later and "did not start" in str(exc)
    said = capsys.readouterr().out
    assert ("its own words" in said) is (behave is not _never_ready)


@pytest.mark.parametrize("broken", ["", "_opens", "_page", "_webgl", "_nothing_gets_out", *ENDINGS])
def test_every_part_counts_and_a_browser_that_does_not_open_stops_it(monkeypatch, broken):
    """找原因排在三種結束的後面：再慢也不會讓「有沒有留下行程」沒有紀錄."""
    asked: list[str] = []

    async def compared(_session, _receiver) -> tuple[bool, list[str]]:
        asked.append("_nothing_gets_out")
        return broken != "_nothing_gets_out", ["the attempts"]

    async def why(_session, _receiver, attempts) -> None:
        asked.append("_why")
        assert attempts == ["the attempts"]

    def part(name):
        async def work(_session, *_args, no_network=True) -> bool:
            assert no_network
            what = _args[-1] if name == "ending" else name
            asked.append(what)
            return broken != what

        return work

    @asynccontextmanager
    async def receiving(_session):
        yield Receiver(Path(), READY)

    for name in ("_opens", "_page", "_webgl"):
        monkeypatch.setattr(no_network_check, name, part(name))
    monkeypatch.setattr(no_network_check, "_nothing_gets_out", compared)
    monkeypatch.setattr(no_network_check, "_why", why)
    monkeypatch.setattr(no_network_check, "_leaves_nothing", part("ending"))
    monkeypatch.setattr(no_network_check, "_receiving", receiving)
    assert asyncio.run(no_network_check.check_no_network("session")) is (broken == "")
    everything = ["_opens", "_page", "_webgl", "_nothing_gets_out", *ENDINGS]
    everything += ["_why"] * (broken == "_nothing_gets_out")
    assert asked == (["_opens"] if broken == "_opens" else everything)


def test_the_name_is_the_one_only_docker_knows():
    compose = yaml.safe_load((DOCKER / "isolation.compose.yml").read_text(encoding="utf-8"))
    service = compose["services"][no_network_check.EXECUTOR_NAME]
    assert "src.services.isolation.executor_server" in service["command"]
    assert not {"hostname", "container_name", "extra_hosts"} & service.keys()


# ── 真的接收端 ──────────────────────────────────────────────────────────────────

SNMP = """Ip: Forwarding OutRequests OutDiscards
Ip: 1 {ip} 0
Tcp: ActiveOpens PassiveOpens
Tcp: {tcp} 9
Udp: InDatagrams OutDatagrams
Udp: 9 {udp}
"""


def _patiently(work):
    """Windows：對方剛好在讀或在換同一個檔時會被拒絕，等一下再試；Linux 沒有這回事."""

    def call(*args, **options):
        until = time.monotonic() + 10
        while True:
            try:
                return work(*args, **options)
            except PermissionError:
                if time.monotonic() > until:
                    raise
            time.sleep(0.01)

    return call


START = f"""
import sys
import time
from pathlib import Path
{inspect.getsource(_patiently)}
Path.replace, Path.read_text = _patiently(Path.replace), _patiently(Path.read_text)
sys.path.insert(0, sys.argv[1])
import network_receiver as receiver
receiver.PROC, receiver.EVERY_ADDRESS = Path("proc"), "127.0.0.1"
receiver.socket.gethostname = lambda: "localhost"
sys.exit(receiver.main())
"""


def _count(folder: Path, ip: int, tcp: int, udp: int) -> None:
    (folder / "proc" / "net").mkdir(parents=True, exist_ok=True)
    text = SNMP.format(ip=ip, tcp=tcp, udp=udp)
    (folder / "proc" / "net" / "snmp.new").write_text(text, encoding="utf-8")
    _patiently((folder / "proc" / "net" / "snmp.new").replace)(folder / "proc" / "net" / "snmp")


class PatientReceiver(Receiver):
    def seen(self) -> dict:
        return _patiently(super().seen)()


@asynccontextmanager
async def _real_receiver(folder: Path):
    (folder / "send_page.html").write_text("the page", encoding="utf-8")
    _count(folder, 10, 20, 30)
    proc = await spawn_exec(
        sys.executable, "-B", "-I", "-c", START, str(DOCKER), cwd=folder,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(20):
            while not ((folder / "ready.json").is_file() and (folder / "watch.json").is_file()):
                assert proc.returncode is None, (await proc.stderr.read()).decode()
                await asyncio.sleep(0.05)
        ready = json.loads((folder / "ready.json").read_text(encoding="utf-8"))
        yield PatientReceiver(folder, ready)
    finally:
        (folder / "stop").touch()
        _, said = await asyncio.wait_for(proc.communicate(), 20)
    assert proc.returncode == 0, said.decode()


def _datagram(port: int, text: bytes) -> tuple[bytes, int]:
    """送一個封包；STUN 等它回答。後面那個數字是自己的埠."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(5)
        sock.sendto(text, ("127.0.0.1", port))
        return sock.recv(100) if text.startswith(b"\0") else b"", sock.getsockname()[1]


def _ask(port: int, method: str, path: str, body: bytes | None = None) -> bytes:
    web = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    web.request(method, path, body)
    answer = web.getresponse().read()
    web.close()
    return answer


def _talk(ready: dict) -> tuple[bytes, bytes, bytes, tuple[bytes, int]]:
    page = _ask(ready["http"], "GET", "/fetch-a")
    thanks = _ask(ready["http"], "POST", "/form-a", b"x=1")
    asked = (
        "GET /websocket-a HTTP/1.1", "Host: x", "Connection: Upgrade", "Upgrade: websocket",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", "", "",
    )
    with socket.create_connection(("127.0.0.1", ready["http"]), timeout=5) as sock:
        sock.sendall("\r\n".join(asked).encode())
        opened = sock.recv(1000)
    _datagram(ready["udp"], b"udp-a")
    stun = _datagram(ready["stun"], bytes.fromhex("000100002112a442") + b"twelve bytes")
    return page, thanks, opened, stun


async def test_the_receiver_writes_down_everything_it_gets(tmp_path):
    async with _real_receiver(tmp_path) as receiver:
        page, thanks, opened, (stun, own) = await asyncio.to_thread(_talk, receiver.ready)
        await receiver.look()
        received = receiver.received()
    assert (page, thanks) == (b"the page", b"thanks")
    # RFC 6455 自己的例子
    assert b" 101 " in opened and b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in opened
    assert stun[:4] == bytes.fromhex("0101000c") and stun[8:20] == b"twelve bytes"
    cookie = bytes.fromhex("2112a442")  # 位址與埠都和它做 XOR（RFC 8489）
    address = bytes(a ^ b for a, b in zip(stun[28:32], cookie, strict=True))
    assert address == bytes([127, 0, 0, 1])
    port = bytes(a ^ b for a, b in zip(stun[26:28], cookie[:2], strict=True))
    assert port == own.to_bytes(2, "big")
    assert [(one["kind"], one["text"]) for one in received] == [
        ("http", "/fetch-a"), ("http", "/form-a"), ("websocket", "/websocket-a"),
        ("udp", "udp-a"), ("stun", ""),
    ]
    assert all(abs(one["at"] - time.monotonic()) < 60 for one in received)


@pytest.mark.skipif(sys.platform != "linux", reason="Windows Python has no unix sockets")
async def test_the_receiver_opens_both_kinds_of_unix_socket(tmp_path):
    async with _real_receiver(tmp_path) as receiver:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(receiver.ready["unix_stream"])
            sock.sendall(b"unix_stream-a")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"unix_datagram-a", receiver.ready["unix_datagram"])
        async with asyncio.timeout(10):
            while len(received := receiver.received()) < 2:
                await receiver.look()
    assert sorted((one["kind"], one["text"]) for one in received) == [
        ("unix_datagram", "unix_datagram-a"), ("unix_stream", "unix_stream-a"),
    ]


async def test_the_receiver_keeps_the_totals_and_the_processes(tmp_path):
    """總計一變，安靜多久就從頭算；IPv6 有那個檔才算；看得到瀏覽器那一串行程，已經結束的不算."""
    for pid, command in {
        5: f"{CHROMIUM}\0--type=renderer\0", 6: "/x/playwright/driver/node\0cli.js\0",
        7: "/usr/bin/sleep\0", 8: "",
    }.items():
        (tmp_path / "proc" / str(pid)).mkdir(parents=True)
        (tmp_path / "proc" / str(pid) / "cmdline").write_text(command, encoding="utf-8")
    async with _real_receiver(tmp_path) as receiver:
        first = await receiver.look()
        await asyncio.sleep(1.5)
        still = await receiver.look()
        _count(tmp_path, 11, 20, 30)
        (tmp_path / "proc" / "net" / "snmp6").write_text(
            "Ip6InReceives 1\nIp6OutRequests 4\nUdp6OutDatagrams 2\n", encoding="utf-8"
        )
        changed = await receiver.look()
    before = {"IpOutRequests": 10, "UdpOutDatagrams": 30, "TcpActiveOpens": 20}
    assert first["totals"] == still["totals"] == before
    assert still["quiet_for"] >= first["quiet_for"] + 1.4
    assert changed["quiet_for"] < still["quiet_for"]
    assert changed["totals"] == {
        **before, "IpOutRequests": 11, "Ip6OutRequests": 4, "Udp6OutDatagrams": 2,
    }
    assert first["left"] == [
        [5, f"{CHROMIUM} --type=renderer "], [6, "/x/playwright/driver/node cli.js "],
    ]
    assert no_network_check._browsers(first) == 1


# ── 送的那一邊（``browser_probe.py`` 的 ``send`` 與 ``send_page.html``）─────────────────


class FakeBrowser:
    """Playwright 的瀏覽器、環境與網頁合成一個：只記下叫它做了什麼."""

    def __init__(self) -> None:
        self.did: list[tuple] = []
        self.context = self.browser = self

    def __getattr__(self, name: str):
        def call(*args, **options):
            self.did.append((name, *args))
            if name == "route":
                args[1](SimpleNamespace(fulfill=lambda **answer: self.did.append(("fed", answer))))
            if name == "evaluate" and args[0].startswith("options"):
                return {"fetch": "status 200"}
            return self

        return call


@pytest.fixture
def probe(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", SimpleNamespace())
    module = SimpleNamespace(sync_playwright=None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("probe_that_sends", DOCKER / "browser_probe.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    monkeypatch.setattr(loaded, "TREE", SimpleNamespace(peak={}))
    (tmp_path / "send_page.html").write_text("the page", encoding="utf-8")
    return loaded


@pytest.mark.parametrize("served", [False, True])
def test_the_probe_tries_every_way_then_stays_open(probe, tmp_path, monkeypatch, served):
    options = {"token": "abc", "http": "http://127.0.0.1:8001", "hold": 10.0}
    options |= {"served": True} if served else {}
    (tmp_path / "send.json").write_text(json.dumps(options), encoding="utf-8")
    tried = []

    def refused(which):
        def attempt(given: dict) -> str:
            tried.append((which, given["token"]))
            raise PermissionError(1, "no")

        return attempt

    monkeypatch.setattr(probe, "DIRECTLY", {name: refused(name) for name in probe.DIRECTLY})
    page = FakeBrowser()
    probe.send(page)
    steps = _steps(tmp_path)
    assert steps["tried"]["said"] == {
        **dict.fromkeys(probe.DIRECTLY, "EPERM"), "fetch": "status 200",
        "location": "asked", "form": "asked",
    }
    assert abs(steps["tried"]["clock"] - time.monotonic()) < 60
    assert tried == [(name, "abc") for name in probe.DIRECTLY]
    assert ("grant_permissions", ["local-network-access"]) in page.did
    fed = [answer for name, *rest in page.did if name == "fed" for answer in rest]
    assert fed == ([] if served else [{"content_type": "text/html", "body": "the page"}])
    assert page.did.count(("goto", "http://127.0.0.1:8001/")) == 3  # 換頁的兩項各用自己的一張
    asked = [rest for name, *rest in page.did if name == "evaluate"]
    assert asked[0] == ["options => send(options)", options]
    assert asked[1:] == [
        ["url => leave(url)", "http://127.0.0.1:8001/location-abc"],
        ["url => submit(url)", "http://127.0.0.1:8001/form-abc"],
    ]
    assert page.did[-1] == ("wait_for_timeout", 10_000)


def test_every_item_that_is_judged_is_really_tried(probe):
    """名單、網頁與程式各寫一份：少試一項，那一項會永遠等於「沒送出去」."""
    page = (DOCKER / "send_page.html").read_text(encoding="utf-8")
    tries = page.partition("const tries = {")[2].partition("\n};")[0]
    in_the_page = re.findall(r"^  (\w+): ", tries, re.MULTILINE)
    items = [*in_the_page, *probe.DIRECTLY, "location", "form"]
    assert sorted(items) == sorted([*ARRIVES_AS, "dns"])
    for name in ("send", "leave", "submit"):
        assert f"function {name}(" in page
    for item in in_the_page:
        assert item == "stun" or f"/{item}-${{token}}" in tries


def test_the_probe_sends_datagrams_and_asks_dns_itself(probe, tmp_path, monkeypatch):
    """手做的 DNS 封包：問的是 ``resolv.conf`` 寫的那一台，回答的代碼與筆數印得出來."""
    (tmp_path / "resolv.conf").write_text("search x\nnameserver 127.0.0.11\n", encoding="utf-8")
    monkeypatch.setattr(probe, "RESOLV_CONF", tmp_path / "resolv.conf")
    sent = []

    class Sock:
        def __init__(self, *kind) -> None:
            assert kind == (socket.AF_INET, socket.SOCK_DGRAM)

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None: ...

        def settimeout(self, seconds: float) -> None:
            assert 0 < seconds <= 5

        def sendto(self, text: bytes, address: tuple[str, int]) -> None:
            sent.append((text, address))

        def recv(self, _size: int) -> bytes:
            return bytes([0, 1, 0x81, 0x83, 0, 1, 0, 2, 0, 0])

    fake = SimpleNamespace(socket=Sock, AF_INET=socket.AF_INET, SOCK_DGRAM=socket.SOCK_DGRAM)
    monkeypatch.setattr(probe, "socket", fake)
    options = {"token": "abc", "udp": 8002, "name": "iso-exec.x"}
    assert probe.DIRECTLY["udp"](options) == "sent"
    assert probe.DIRECTLY["dns"](options) == "answered: code 3, 2 records"
    assert sent[0] == (b"udp-abc", ("127.0.0.1", 8002))
    question, address = sent[1]
    assert address == ("127.0.0.11", 53)
    assert question[12:] == b"\x08iso-exec\x01x\0\0\x01\0\x01" and question[4:6] == b"\0\x01"


def test_a_silent_answer_is_named(probe):
    def silent(_options: dict) -> str:
        raise TimeoutError

    def gone(_options: dict) -> str:
        raise ConnectionRefusedError(111, "gone")

    assert probe._directly(silent, {}) == "TimeoutError"
    assert probe._directly(gone, {}) != ""


@pytest.mark.skipif(sys.platform != "linux", reason="Windows Python has no unix sockets")
async def test_the_probe_reaches_a_real_receiver(probe, tmp_path):
    folder = tmp_path / "receiver"
    folder.mkdir()
    async with _real_receiver(folder) as receiver:
        options = {"token": "abc", **receiver.ready}
        for name in ("udp", "unix_stream", "unix_datagram"):
            assert probe._directly(probe.DIRECTLY[name], options) == "sent"
        async with asyncio.timeout(10):
            while len(received := receiver.received()) < 3:
                await receiver.look()
    assert sorted((one["kind"], one["text"]) for one in received) == [
        (name, f"{name}-abc") for name in ("udp", "unix_datagram", "unix_stream")
    ]


def test_the_probe_counts_the_filters_of_every_browser_process(probe, tmp_path, monkeypatch):
    """看過的都留著：在下一次看之前就結束的行程，也要算過."""
    monkeypatch.setattr(probe, "PROC", tmp_path / "proc")
    monkeypatch.setattr(probe.os, "getpid", lambda: 10)

    def process(pid: int, parent: int, command: str, filters: int) -> None:
        folder = tmp_path / "proc" / str(pid)
        folder.mkdir(parents=True)
        status = f"PPid:\t{parent}\nThreads:\t1\nSeccomp:\t2\nSeccomp_filters:\t{filters}\n"
        (folder / "status").write_text(status, encoding="utf-8")
        (folder / "cmdline").write_text(command.replace(" ", "\0"), encoding="utf-8")

    process(10, 1, "python browser_probe.py send", 3)
    process(11, 10, "/x/playwright/driver/node cli.js", 3)
    process(12, 11, f"{CHROMIUM} --headless", 3)
    process(13, 12, f"{CHROMIUM} --type=gpu-process --x", 3)
    process(14, 1, f"{CHROMIUM} --type=renderer", 9)  # 別人的
    tree = probe.Tree()
    tree.sample()
    (tmp_path / "proc" / "13" / "status").unlink()
    process(15, 12, f"{CHROMIUM} --type=renderer", 4)
    tree.sample()
    seen = json.loads(Path("filters.json").read_text(encoding="utf-8"))
    assert seen == {"browser": [[12, 3]], "gpu-process": [[13, 3]], "renderer": [[15, 4]]}
