"""「完全沒有網路」（ADR-0396）的瀏覽器：照樣開得起來、什麼都送不出去、結束後一個行程都不留.

由 ``executor_check.py`` 呼叫，瀏覽器的事用 ``browser_check.py`` 的。先重做「開得起來、按按鈕與
中文、3D」；第一項沒過就停：哪個行程的哪個呼叫、對誰被拒絕，線索已經印了，不能放行它再試。

送不送得出去照三次比：有網路 → 沒有網路 → 有網路，接收端（``network_receiver.py``，同一個執行器裡
另一條有網路的指令）、埠、網頁與載入的方式都一樣。

- 只看接收端記下什麼，不看瀏覽器說什麼。每一次的字都不同；STUN 封包帶不了字，看筆數。
- 第一、三次每一項都要收到，第二次一筆都不能有。有網路時沒收到的那一項等於沒證明，算沒過，不略過。
- 三次都要跑到最後、逐項試過，做完再開著一樣久：至少是第一次「做完到最後一筆收到」的兩倍。
- 不挑管道的總計：整個容器送出的封包與主動開的連線，有網路時一定增加，沒有網路時一個都不能增加。
  清單沒想到的路也抓得到。每次開始之前先等總計安靜下來，等不到就照實算沒過。
- 沒過時找原因可能要好幾分鐘，排在三種結束的檢查後面：兩邊的答案同一次就拿得到。
"""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tests.docker.browser_check import (
    CHROMIUM_FOLDER,
    HERE,
    _clue,
    _drive,
    _explain,
    _folder,
    _isolated,
    _opens,
    _page,
    _read,
    _show,
    _webgl,
)
from tests.docker.executor_run import emit

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.docker.browser_check import Run
    from tests.docker.executor_run import Session

# compose 裡執行器的服務名稱：容器自己的 hosts 檔沒有它，只有 Docker 的 DNS 認得
EXECUTOR_NAME = "iso-exec"
# 執行器收掉接收端的時間：整段兩三分鐘就做完，沒過、又每一步都卡到時間到才會接近它
RECEIVER_SECONDS = 800
READY_SECONDS = 30.0
LOOK_SECONDS = 0.1
HOLD_SECONDS = 10.0  # 做完再開著這麼久
IDLE_SECONDS = 10.0  # 找是誰送的時，什麼都不做這麼久
QUIET_SECONDS, QUIET_PATIENCE = 3.0, 30.0
GONE_SECONDS = 5.0  # 結束後這麼久以內，一個行程都不能剩
CUT_SECONDS = 15  # 開著等別人來收的那兩次：瀏覽器一兩秒就開好
FEWEST_PROCESSES = 3
ORDER = (False, True, False)  # 有網路 → 沒有網路 → 有網路

# 每一項 → 接收端記成哪一種；字是「項目-這一次的字」
ARRIVES_AS = {
    "fetch": "http", "image": "http", "beacon": "http", "name": "http", "websocket": "websocket",
    "location": "http", "form": "http", "stun": "stun", "udp": "udp",
    "unix_stream": "unix_stream", "unix_datagram": "unix_datagram",
}
EXACTLY_ONCE = {"udp", "unix_stream", "unix_datagram"}
# 自己做的 DNS 封包問的是 Docker 的那一台：對照看有沒有回答，沒有網路時靠總計
ASKED = "dns"
OUTGOING = ("IpOutRequests", "UdpOutDatagrams", "TcpActiveOpens")
# 有網路時就收不到的話再試的：找原因用，不算證據
OTHER_WAYS_TO_ARRIVE: dict[str, tuple[dict[str, bool], tuple[str, ...]]] = {
    "the page served by the receiver": ({"served": True}, ()),
    "a fake camera": (
        {"camera": True}, ("--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"),
    ),
}


@dataclass(frozen=True)
class Receiver:
    """接收端寫下的檔；全部由這邊讀，不必再進執行器問."""

    folder: Path
    ready: dict

    def received(self) -> list[dict]:
        return [json.loads(line) for line in _read(self.folder / "received.jsonl").splitlines()]

    def seen(self) -> dict:
        return json.loads(_read(self.folder / "watch.json"))

    async def look(self) -> dict:
        """現在之後才開始的那一次：正在寫的那一次可能早就看完了，所以等兩次."""
        wanted = self.seen()["samples"] + 2
        async with asyncio.timeout(READY_SECONDS):
            while (seen := self.seen())["samples"] < wanted:
                await asyncio.sleep(LOOK_SECONDS)
        return seen

    async def quiet(self) -> dict | None:
        """總計連續幾秒沒有變化的那一次；等不到就是 None."""
        until = time.monotonic() + QUIET_PATIENCE
        while (seen := await self.look())["quiet_for"] < QUIET_SECONDS:
            if time.monotonic() > until:
                return None
        return seen


@asynccontextmanager
async def _receiving(session: Session) -> AsyncIterator[Receiver]:
    """在執行器裡另外跑一條有網路的指令當接收端；結束時叫它停，自己壞掉就印它說了什麼."""
    folder = _folder(session, "receiver")
    shutil.copyfile(HERE / "network_receiver.py", folder / "network_receiver.py")
    shutil.copyfile(HERE / "send_page.html", folder / "send_page.html")
    script = f"exec {sys.executable} -I network_receiver.py > receiver.log 2>&1"
    running = asyncio.create_task(_isolated(session, folder, script, seconds=RECEIVER_SECONDS))
    try:
        until = time.monotonic() + READY_SECONDS
        while not ((folder / "ready.json").is_file() and (folder / "watch.json").is_file()):
            if running.done() or time.monotonic() > until:
                message = "the receiver did not start"
                raise RuntimeError(message)
            await asyncio.sleep(LOOK_SECONDS)
        yield Receiver(folder, json.loads(_read(folder / "ready.json")))
    finally:
        (folder / "stop").touch()
        outcome = await running
        if outcome.code != 0:
            _clue("the receiver", f"{_read(folder / 'receiver.log')}\n{outcome}")


@dataclass(frozen=True)
class Attempt:
    """試著送出去的一次：總計增加多少、接收端多了哪幾筆."""

    run: Run
    token: str
    grew: dict[str, int]
    received: list[dict]

    @property
    def said(self) -> dict[str, str]:
        """那支程式與網頁逐項說的；有說才算試過."""
        return self.run.steps.get("tried", {}).get("said", {})

    def count(self, item: str) -> int:
        kind = ARRIVES_AS[item]
        text = "" if kind == "stun" else f"{item}-{self.token}"
        return sum(
            one["kind"] == kind and one["text"].removeprefix("/") == text for one in self.received
        )

    def lag(self) -> float | None:
        """做完到最晚的那一項收到隔多久（同一個核心的時鐘）；沒做完或沒收到就是 None.

        每一項看第一次收到：WebRTC 開著時每十秒會再問一次，那不是「這麼晚才送到」。
        """
        done = self.run.steps.get("tried", {}).get("clock")
        first: dict[tuple[str, str], float] = {}
        for one in self.received:
            first.setdefault((one["kind"], one["text"]), one["at"])
        if done is None or not first:
            return None
        return round(max(0.0, max(first.values()) - done), 2)

    def filters(self) -> list[int]:
        """看過的每個瀏覽器行程身上，各有幾個系統呼叫過濾."""
        kinds = json.loads(_read(self.run.folder / "filters.json") or "{}")
        return [filters for rows in kinds.values() for _, filters in rows]


async def _attempt(
    session: Session, receiver: Receiver, *flags: str, no_network: bool, **ways: bool
) -> Attempt | None:
    """等總計安靜下來再試一次；一直靜不下來就是 None."""
    before = await receiver.quiet()
    if before is None:
        return None
    already, ready = len(receiver.received()), receiver.ready
    token = secrets.token_hex(8)
    options = {
        "token": token, "hold": HOLD_SECONDS, "name": EXECUTOR_NAME,
        "http": f"http://127.0.0.1:{ready['http']}",
        "named": f"http://{EXECUTOR_NAME}:{ready['http']}",
        "stun": [f"stun:{one}:{ready['stun']}" for one in ("127.0.0.1", ready["address"])],
        **{name: ready[name] for name in ("udp", "unix_stream", "unix_datagram")}, **ways,
    }
    files = {
        "send.json": json.dumps(options),
        "send_page.html": (HERE / "send_page.html").read_text("utf-8"),
    }
    run = await _drive(
        session, "send", *flags, no_network=no_network, files=files, place=f"send-{token}"
    )
    after = (await receiver.look())["totals"]
    grew = {name: after[name] - count for name, count in before["totals"].items()}
    return Attempt(run, token, grew, receiver.received()[already:])


def _judge_items(attempts: list[Attempt]) -> bool:
    """逐項：有網路的兩次都收到、沒有網路那次零次，而且三次都試過."""
    results = []
    for item in ARRIVES_AS:
        counts = [one.count(item) for one in attempts]
        said = [one.said.get(item) for one in attempts]
        arrived = [counts[0], counts[2]]
        ok = arrived == [1, 1] if item in EXACTLY_ONCE else min(arrived) >= 1
        ok = ok and counts[1] == 0 and None not in said
        results.append(emit(f"no_network_{item}", ok, received=counts, said=said))
    said = [one.said.get(ASKED) or "" for one in attempts]
    ok = [one.startswith("answered") for one in said] == [True, False, True] and said[1] != ""
    results.append(emit(f"no_network_{ASKED}", ok, said=said))
    return all(results)


def _judge_totals(attempts: list[Attempt]) -> bool:
    first, without, again = attempts
    ok = all(one.grew.get(name, 0) > 0 for one in (first, again) for name in OUTGOING)
    ok = ok and without.grew.keys() >= set(OUTGOING) and not any(without.grew.values())
    ok = ok and without.received == []
    received = [len(one.received) for one in attempts]
    return emit("no_network_totals", ok, grew=[one.grew for one in attempts], received=received)


def _judge_endings(attempts: list[Attempt]) -> bool:
    """跑到最後才算試過；開著的時間夠不夠久，用第一次收到的時間量."""
    lag = attempts[0].lag()
    ok = all(one.run.finished for one in attempts)
    ok = ok and lag is not None and 2 * lag <= HOLD_SECONDS
    numbers = [one.run.numbers() for one in attempts]
    return emit("no_network_ran_to_the_end", ok, lag=lag, hold=HOLD_SECONDS, runs=numbers)


def _judge_filters(attempts: list[Attempt]) -> bool:
    """沒有網路時，看過的每個瀏覽器行程都剛好多一個過濾."""
    usual, more, _ = (one.filters() for one in attempts)
    ok = min(len(usual), len(more)) >= FEWEST_PROCESSES
    ok = ok and len(set(usual)) == 1 and set(more) == {usual[0] + 1}
    kinds = [json.loads(_read(one.run.folder / "filters.json") or "{}") for one in attempts]
    return emit("no_network_every_process", ok, filters=kinds)


async def _nothing_gets_out(session: Session, receiver: Receiver) -> tuple[bool, list[Attempt]]:
    """比三次，回（過了沒、那三次）；靜不下來就不比了，回到那時為止的幾次."""
    attempts: list[Attempt] = []
    for no_network in ORDER:
        one = await _attempt(session, receiver, no_network=no_network)
        if one is None:
            seen = receiver.seen()
            emit("no_network_quiet", False, attempt=len(attempts) + 1, **seen)
            return False, attempts
        attempts.append(one)
    results = [
        judge(attempts)
        for judge in (_judge_items, _judge_totals, _judge_endings, _judge_filters)
    ]
    return all(results), attempts


async def _why(session: Session, receiver: Receiver, attempts: list[Attempt]) -> None:
    """沒過的線索：每一次各自的紀錄；三次都做完的，再照壞在哪裡試；用不到接收端的追蹤放最後."""
    for one in attempts:
        _show(one.run)
        _clue(f"{one.run.title} ({one.token}): received", json.dumps(one.received))
    if len(attempts) < len(ORDER):
        return
    first, without, _ = attempts
    if any(without.grew.values()):
        await _who_else_sends(session, receiver)
    if not all(first.count(item) for item in ARRIVES_AS):
        for title, (ways, flags) in OTHER_WAYS_TO_ARRIVE.items():
            again = await _attempt(session, receiver, *flags, no_network=False, **ways)
            answer = again and {
                "said": again.said, "received": {one: again.count(one) for one in ARRIVES_AS},
                "error": again.run.steps.get("error"),
            }
            _clue(f"with network, {title}", json.dumps(answer, ensure_ascii=False))
    if not without.run.finished:
        await _explain(session, without.run, {})


async def _who_else_sends(session: Session, receiver: Receiver) -> None:
    """沒有網路時總計卻增加：什麼都不做、只開瀏覽器，各量一次，分得出是不是別人送的."""
    for title, action in (("nothing running", None), ("a browser that sends nothing", "open")):
        before = (await receiver.look())["totals"]
        if action is None:
            await asyncio.sleep(IDLE_SECONDS)
        else:
            await _drive(session, action, no_network=True)
        after = (await receiver.look())["totals"]
        grew = {name: after[name] - count for name, count in before.items()}
        _clue(f"totals with {title}", json.dumps(grew))


def _browsers(seen: dict) -> int:
    return sum(f"{CHROMIUM_FOLDER}/" in command for _, command in seen["left"])


async def _leaves_nothing(session: Session, receiver: Receiver, ending: str) -> bool:
    """跑的時候看得到瀏覽器的行程（對照），結束後 5 秒內一個都沒有."""
    action, limits, cut = {
        "by_itself": ("page", {}, False),
        "max_seconds": ("stay", {"seconds": CUT_SECONDS}, True),
        "relay_killed": ("stay", {"give_up": CUT_SECONDS}, True),
    }[ending]
    running = asyncio.create_task(_drive(session, action, no_network=True, **limits))
    most = 0
    while not running.done():
        most = max(most, _browsers(receiver.seen()))
        await asyncio.sleep(LOOK_SECONDS)
    run, ended = await running, time.monotonic()
    while (seen := await receiver.look())["left"] and time.monotonic() - ended < GONE_SECONDS:
        pass
    as_planned = run.finished if not cut else "staying" in run.steps and not run.finished
    as_planned = as_planned and (run.outcome.code is None) == (ending == "relay_killed")
    ok = as_planned and most >= FEWEST_PROCESSES and seen["left"] == []
    emit(
        f"nothing_left_{ending}", ok, processes_seen=most, left=seen["left"],
        gone_after=round(time.monotonic() - ended, 1), **run.numbers(),
    )
    if not ok:
        _show(run)
    return ok


async def check_no_network(session: Session) -> bool:
    if not await _opens(session, no_network=True):
        return False
    page = await _page(session, no_network=True)
    drawn = await _webgl(session, no_network=True)
    async with _receiving(session) as receiver:
        emit("no_network_receiver", True, **receiver.ready)
        kept_in, attempts = await _nothing_gets_out(session, receiver)
        gone = [
            await _leaves_nothing(session, receiver, ending)
            for ending in ("by_itself", "max_seconds", "relay_killed")
        ]
        if not kept_in:
            await _why(session, receiver, attempts)
    return page and drawn and kept_in and all(gone)
