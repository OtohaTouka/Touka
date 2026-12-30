"""實際驗證用的假 MCP 伺服器：工具用表單向人要資料（ADR-0295）.

由 ``serve_real_backend.py`` 在另一個執行緒啟動，產品經真的 HTTP 連過來；
檔名不符合 pytest 與 smoke 的自動 discovery。

同一個埠另有 ``/control/abort-next`` 斷線開關（只綁 127.0.0.1）：POST 設好、GET 查、DELETE 解除。
設好後，下一個帶 id 的 JSON-RPC 請求在回應前把那條連線硬斷，模擬 CI 上看過的 ReadError（決定 15）。
POST 帶 ``?method=tools/call`` 時只斷那一種請求（測「斷在工具呼叫中」）。
"""

import json
import socket
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from mcp import types
from mcp.server import MCPServer
from mcp.server.mcpserver import Context

HOST = "127.0.0.1"
FORM_QUESTION = "q"
STARTUP_TIMEOUT_S = 30
STARTUP_POLL_S = 0.05
# 產品的 HTTP 客戶端閒置 5 秒就丟連線；uvicorn 預設也是 5 秒。兩邊同時到期時，
# 客戶端可能拿已關的連線送請求（ReadError，MCP 整條連線就斷了）。
# 伺服器撐久一點，永遠是客戶端先丟（ADR-0295 決定 15）。
KEEP_ALIVE_S = 3600

# 和 ToukaChat/e2e-real/lib/constants.ts 同一句：hook 收到的內容與畫面都要看到它
FORM_MESSAGE = "實際驗證：請填這個欄位"

CONTROL_PATH = "/control/abort-next"
MCP_PATHS = ("/mcp", "/mcp/")

Scope = dict[str, Any]
Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]

server = MCPServer("e2e", version="1.0.0")


@server.tool()
def ask_form(ctx: Context) -> str | types.InputRequiredResult:
    """Ask a person to fill one field and return what came back."""
    responses = ctx.input_responses
    if not responses:
        return types.InputRequiredResult(
            inputRequests={
                FORM_QUESTION: types.ElicitRequest(
                    params=types.ElicitRequestFormParams(
                        message=FORM_MESSAGE,
                        requestedSchema={
                            "type": "object",
                            "properties": {"answer": {"type": "string", "title": "答案"}},
                            "required": ["answer"],
                        },
                    )
                )
            }
        )
    answer = responses[FORM_QUESTION]
    return f"action={answer.action} content={answer.content}"


class AbortSwitch:
    """斷線開關的狀態；只在 uvicorn 的事件迴圈裡讀寫."""

    def __init__(self) -> None:
        self.armed = False
        self.method: str | None = None
        self.uvicorn_server: uvicorn.Server | None = None

    def state(self) -> dict[str, Any]:
        return {"armed": self.armed, "method": self.method}


switch = AbortSwitch()


async def _reply(send: Send, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _read_all(receive: Receive) -> tuple[bytes, list[Message]]:
    messages: list[Message] = []
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request" or not message.get("more_body"):
            break
    return b"".join(m.get("body", b"") for m in messages if m["type"] == "http.request"), messages


def _replay(messages: list[Message], receive: Receive) -> Receive:
    """把讀過的訊息原樣交回去（含 more_body），讀完再接回原本的 receive."""
    pending = list(messages)

    async def replayed() -> Message:
        return pending.pop(0) if pending else await receive()

    return replayed


def _is_target(body: bytes, method: str | None) -> bool:
    """帶 id 的 JSON-RPC request，有指定 method 時還要相符.

    notification 失敗時產品不會判失聯，所以不拿它來斷。
    """
    try:
        payload = json.loads(body)
    except ValueError:
        return False
    items = payload if isinstance(payload, list) else [payload]
    return any(
        isinstance(item, dict)
        and "id" in item
        and "method" in item
        and (method is None or item["method"] == method)
        for item in items
    )


def _control(scope: Scope) -> tuple[int, dict[str, Any]]:
    method = scope["method"]
    if method == "POST":
        query = parse_qs(scope.get("query_string", b"").decode())
        switch.armed, switch.method = True, (query.get("method") or [None])[0]
    elif method == "DELETE":
        switch.armed, switch.method = False, None
    elif method != "GET":
        return 405, {"error": "method"}
    return 200, switch.state()


def _abort_connection(scope: Scope) -> bool:
    """用 scope 的 client 找到這次請求的連線並硬斷；找不到就回 False."""
    state = switch.uvicorn_server.server_state if switch.uvicorn_server else None
    client = tuple(scope.get("client") or ())
    if not client:
        return False
    for connection in list(state.connections if state else []):
        if tuple(getattr(connection, "client", None) or ()) == client:
            connection.transport.abort()
            return True
    return False


def with_abort_switch(app: App) -> App:
    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await app(scope, receive, send)
        if scope["path"] == CONTROL_PATH:
            return await _reply(send, *_control(scope))
        if not (switch.armed and scope["method"] == "POST" and scope["path"] in MCP_PATHS):
            return await app(scope, receive, send)
        body, messages = await _read_all(receive)
        if not _is_target(body, switch.method):
            return await app(scope, _replay(messages, receive), send)
        switch.armed, switch.method = False, None
        if not _abort_connection(scope):
            # 大聲失敗：測試等不到失聯時，backend.log 有這行可查
            sys.stderr.write(f"fake MCP abort switch: no connection for {scope.get('client')}\n")
            return await _reply(send, 500, {"error": "abort switch could not find the connection"})
        while (await receive())["type"] != "http.disconnect":
            pass
        return None

    return wrapped


def start_in_background(port: int) -> None:
    """在 daemon 執行緒跑；跟著行程結束。"""
    app = server.streamable_http_app(json_response=True, stateless_http=True, host=HOST)
    uvicorn_server = uvicorn.Server(
        uvicorn.Config(
            with_abort_switch(app),
            host=HOST,
            port=port,
            access_log=False,
            log_level="warning",
            timeout_keep_alive=KEEP_ALIVE_S,
        )
    )
    switch.uvicorn_server = uvicorn_server
    run_in_background(uvicorn_server, "Fake MCP server")


def run_in_background(
    uvicorn_server: uvicorn.Server, name: str, sockets: list[socket.socket] | None = None
) -> None:
    """在 daemon 執行緒跑一個伺服器，等到它起來才回來；起不來就整個結束。"""
    thread = threading.Thread(target=uvicorn_server.run, args=(sockets,), daemon=True)
    thread.start()
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while not uvicorn_server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            sys.exit(f"{name} did not start")
        time.sleep(STARTUP_POLL_S)
