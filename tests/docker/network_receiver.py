"""接收端：同一個執行器裡另一條有網路的指令，記下收到什麼，也一直看整個容器送出多少.

``no_network_check.py`` 把它和 ``send_page.html`` 複製進專案資料夾，用映像的 Python 執行，全程只有這
一個，所以「有網路時收得到」與「沒有網路時收不到」問的是同一個埠。只匯入標準函式庫。

- ``ready.json``：開好了，各個埠與這個容器自己的位址。
- ``received.jsonl``：每收到一次一行（``kind``、``text``、``at``）。網頁與 WebSocket 記路徑，UDP 與
  兩種 unix socket 記內容；STUN 封包帶不了自己的字，只記有一筆。
- ``watch.json``：每 0.2 秒整份換掉一次。``samples`` 看過幾次、``totals`` 這個容器送出的封包與主動
  開的連線、``quiet_for`` 總計多久沒變、``left`` 瀏覽器那一串行程（``[編號, 命令列開頭]``）。

看到 ``stop`` 這個檔就結束。
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingTCPServer
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

SAMPLE_SECONDS = 0.2
EVERY_ADDRESS = ""  # 用 127.0.0.1、容器的位址或名稱都連得到
PROC = Path("/proc")
# 送出去的都算在這裡：IP 封包、UDP 封包、主動開的 TCP（IPv6 分開算，沒有開 IPv6 就沒有那個檔）
COUNTED = {"Ip": ("OutRequests",), "Udp": ("OutDatagrams",), "Tcp": ("ActiveOpens",)}
COUNTED_V6 = ("Ip6OutRequests", "Udp6OutDatagrams")
# 開瀏覽器會留下的行程：瀏覽器自己、Playwright 的 driver、開它們的那支程式
OURS = ("/usr/lib/chromium/", "/playwright/driver/", "browser_probe.py")
COMMAND_WIDTH = 120
WEBSOCKET_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
STUN_COOKIE = bytes.fromhex("2112a442")


class Diary:
    """收到的每一筆，馬上寫進檔：這支被殺掉時也留著."""

    def __init__(self, path: Path) -> None:
        self._path, self._lock = path, threading.Lock()
        path.touch()

    def add(self, kind: str, text: str) -> None:
        entry = json.dumps({"kind": kind, "text": text, "at": time.monotonic()}, ensure_ascii=False)
        with self._lock, self._path.open("a", encoding="utf-8") as diary:
            diary.write(entry + "\n")


class Web(ThreadingTCPServer):
    """不用 ``http.server`` 的那一個：它開的時候會去查自己的名字，這裡不該多送封包."""

    daemon_threads = True
    request_queue_size = 64  # 瀏覽器一次開好幾條


def web_handler(diary: Diary) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.headers.get("Upgrade", "").lower() == "websocket":
                self._websocket()
                return
            diary.add("http", self.path)
            self._answer(Path("send_page.html").read_bytes())

        def do_POST(self) -> None:
            diary.add("http", self.path)
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self._answer(b"thanks")

        def _answer(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _websocket(self) -> None:
            """收下就關掉：要看的只有「有沒有連進來」."""
            diary.add("websocket", self.path)
            key = self.headers.get("Sec-WebSocket-Key", "") + WEBSOCKET_MAGIC
            digest = hashlib.sha1(key.encode(), usedforsecurity=False).digest()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
            self.end_headers()
            self.close_connection = True

    return Handler


def stun_answer(asked: bytes, sender: tuple[str, int]) -> bytes | None:
    """STUN 的「你從哪裡來」：回了，瀏覽器才不會一直重送；不是 STUN 就是 None（RFC 8489）."""
    if len(asked) < 20 or asked[4:8] != STUN_COOKIE:
        return None
    port = (sender[1] ^ int.from_bytes(STUN_COOKIE[:2], "big")).to_bytes(2, "big")
    address = bytes(a ^ b for a, b in zip(socket.inet_aton(sender[0]), STUN_COOKIE, strict=True))
    said = b"\x00\x20\x00\x08\x00\x01" + port + address
    return b"\x01\x01" + len(said).to_bytes(2, "big") + asked[4:20] + said


def serve_datagrams(sock: socket.socket, diary: Diary, kind: str) -> None:
    while True:
        text, sender = sock.recvfrom(2048)
        answer = stun_answer(text, sender) if kind == "udp" else None
        diary.add("stun" if answer else kind, "" if answer else text.decode("utf-8", "replace"))
        if answer:
            sock.sendto(answer, sender)


def serve_stream(sock: socket.socket, diary: Diary) -> None:
    while True:
        one, _ = sock.accept()
        with one:
            diary.add("unix_stream", one.recv(2048).decode("utf-8", "replace"))


def in_background(target: Callable[..., object], *args: object) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()


def open_ports(diary: Diary) -> dict[str, object]:
    """每一種都開好，回傳各自的埠或路徑，與這個容器自己的位址."""
    web = Web((EVERY_ADDRESS, 0), web_handler(diary))
    in_background(web.serve_forever)
    ready: dict[str, object] = {"http": web.server_address[1]}
    for name in ("udp", "stun"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((EVERY_ADDRESS, 0))
        ready[name] = sock.getsockname()[1]
        in_background(serve_datagrams, sock, diary, "udp")
    try:
        ready["address"] = socket.gethostbyname(socket.gethostname())
    except OSError:  # 查不到自己的位址：只用本機的試，不為這個停下來
        ready["address"] = "127.0.0.1"
    for name, kind in {"unix_stream": "SOCK_STREAM", "unix_datagram": "SOCK_DGRAM"}.items():
        if not hasattr(socket, "AF_UNIX"):
            break  # Windows 只用來試其他幾種
        path = Path(f"{name}.sock").resolve()
        path.unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, getattr(socket, kind))
        sock.bind(str(path))
        ready[name] = str(path)
        if name == "unix_stream":
            sock.listen()
            in_background(serve_stream, sock, diary)
        else:
            in_background(serve_datagrams, sock, diary, name)
    return ready


def totals() -> dict[str, int]:
    """這個容器從開機到現在送出多少；檔案讀不到就讓它出錯，不能當成 0."""
    rows: dict[str, list[list[str]]] = {}
    for line in (PROC / "net" / "snmp").read_text("utf-8").splitlines():
        name, _, values = line.partition(":")
        rows.setdefault(name, []).append(values.split())
    found = {}
    for name, wanted in COUNTED.items():
        titles, values = rows[name]
        row = dict(zip(titles, values, strict=True))
        found |= {f"{name}{one}": int(row[one]) for one in wanted}
    v6 = PROC / "net" / "snmp6"
    if v6.is_file():
        row = dict(line.split() for line in v6.read_text("utf-8").splitlines())
        found |= {one: int(row[one]) for one in COUNTED_V6}
    return found


def left() -> list[list[object]]:
    """還在的瀏覽器那一串行程；已經結束、只差沒人收的沒有命令列，不算."""
    found: list[list[object]] = []
    for one in PROC.iterdir():
        if not one.name.isdigit():
            continue
        try:
            command = (one / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:  # 剛好結束了
            continue
        if any(mark in command for mark in OURS):
            found.append([int(one.name), command[:COMMAND_WIDTH]])
    return sorted(found)


def watch() -> None:
    samples, before, changed = 0, None, time.monotonic()
    while not Path("stop").exists():
        now = totals()
        if now != before:
            before, changed = now, time.monotonic()
        samples += 1
        seen = {
            "samples": samples, "totals": now, "left": left(),
            "quiet_for": round(time.monotonic() - changed, 2),
        }
        Path("watch.new").write_text(json.dumps(seen), encoding="utf-8")
        Path("watch.new").replace("watch.json")
        time.sleep(SAMPLE_SECONDS)


def main() -> int:
    ready = open_ports(Diary(Path("received.jsonl")))
    Path("ready.new").write_text(json.dumps(ready), encoding="utf-8")
    Path("ready.new").replace("ready.json")
    watch()
    return 0


if __name__ == "__main__":
    sys.exit(main())
