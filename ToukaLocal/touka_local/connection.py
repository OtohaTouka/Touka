"""連回 Touka（ADR-0312）：只連本機，不走系統代理，不跟隨轉址。

協議第 5 版：每個帶權杖的請求之前，先打招呼確認對方是 Touka（不帶權杖），核對過才送。
poll 的回覆原文有 Touka 的章，核對過才解析、照著做。打招呼沒驗證過的結果只改顯示。
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import re
import secrets
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from touka_local.errors import Refused
from touka_local.protocol import (
    ERROR_NEEDS_NEW_PAIRING,
    ERROR_NOT_PAIRED,
    ERROR_PAIRING_CHANGED,
    JOB_ID,
    PROTOCOL_VERSION,
    SIGNATURE_HEADER,
    ProtocolError,
    error_name,
    hello_request,
    mismatch_poll_request,
    parse_hello_response,
    parse_poll_response,
    poll_request,
    read_json,
    run_confirm_request,
    says_start,
)
from touka_local.signing import (
    DECISION_KEY_BYTES,
    hello_proof_ok,
    key_id,
    poll_signature_ok,
    run_confirm_signature_ok,
)

if TYPE_CHECKING:
    from touka_local.protocol import (
        PollResponse,
    )

TOUKA_HOST: Final = "127.0.0.1"
# 每次讀寫 socket 的上限
POLL_TIMEOUT_SECONDS: Final = 15.0
REQUEST_TIMEOUT_SECONDS: Final = 10.0
# 每個請求從開始到讀完回應（含錯誤的本體）的上限：佔住埠的程式一次送一個位元組也卡不住
# （ADR-0353 PR 3c-1）。是單一請求的，不是整次 poll；poll 時 Touka 最多等 5 秒才回
HELLO_DEADLINE_SECONDS: Final = 15.0
POLL_DEADLINE_SECONDS: Final = 25.0
OTHER_DEADLINE_SECONDS: Final = 15.0
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_HELLO_BYTES: Final = 4 * 1024
MAX_ERROR_BYTES: Final = 4 * 1024

_BASE_PATH: Final = "/v1/local-bridge"
_AUTH_HEADER: Final = "X-Touka-Local-Token"
_TOKEN: Final = re.compile(r"[A-Za-z0-9_-]{20,128}")
_NONCE_BYTES: Final = 16
_HTTP_OK: Final = 200
_HTTP_UNAUTHORIZED: Final = 401
_HTTP_NOT_FOUND: Final = 404
_HTTP_CONFLICT: Final = 409
_HTTP_UNPROCESSABLE: Final = 422
# socket.SHUT_RDWR；能力邊界不准匯入 socket
_SHUT_RDWR: Final = 2
_CONNECTION_FAILURES: Final = (OSError, http.client.HTTPException)
# 打招呼時 Touka 說配對有問題：沒驗證過，只決定要顯示什麼
_HELLO_REFUSALS: Final = {
    ERROR_NOT_PAIRED: "unpaired",
    ERROR_NEEDS_NEW_PAIRING: "needs_new_pairing",
    ERROR_PAIRING_CHANGED: "pairing_changed",
}


class AuthLost(Exception):
    """核對過是 Touka，它說權杖不對：配對失效了。"""


class ProtocolMismatch(Exception):
    """核對過是 Touka，它說小幫手的協議版本比較舊。"""


class ConnectionLost(Exception):
    """連不上 Touka。"""


class LeaseNotAccepted(ConnectionLost):
    """帶著租約的 poll 被說格式不對：舊的 Touka 不收這麼長的租約。沒有章，只能拿來暫停租約。"""


class NotTouka(Exception):
    """連上的對象蓋不出對的章，不是拿著同一把配對鑰匙的 Touka。"""


class ToukaOlder(Exception):
    """Touka 還不認得這一版協議（沒有打招呼的路徑，或版號比較小）。"""


class HelloRefused(Exception):
    """打招呼時對方說配對有問題。沒驗證過，只改顯示，不放棄工作。"""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


class _HttpFailure(Exception):
    """Touka 回了錯誤的狀態碼；錯誤的本體已經在截止時間內讀完。"""

    def __init__(self, code: int, body_error: str | None) -> None:
        super().__init__(code)
        self.code = code
        self.body_error = body_error


@dataclass(frozen=True)
class Deadlines:
    """各種請求的整體截止時間（秒）。"""

    hello: float = HELLO_DEADLINE_SECONDS
    poll: float = POLL_DEADLINE_SECONDS
    other: float = OTHER_DEADLINE_SECONDS


class Deadline:
    """一個請求的整體截止時間：時間到就把連線 shutdown，卡在連線、標頭、本體哪一步都會醒來。

    只屬於這一個請求，所以上一個請求晚觸發的計時器碰不到別的請求。連上之前就到期的，
    連上的那一刻馬上 shutdown。
    """

    def __init__(self, seconds: float) -> None:
        self._lock = threading.Lock()
        self._sock: Any = None
        self._finished = False
        self.expired = False
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True

    def start(self) -> None:
        """開始計時。"""
        self._timer.start()

    def attach(self, sock: Any) -> None:
        """連上了：記住這條連線的 socket。不靠 ``HTTPConnection.sock``，讀本體時它已經是 None。"""
        with self._lock:
            self._sock = sock
            expired = self.expired
        if expired:
            _shut(sock)

    def finish(self) -> None:
        """讀完了：之後到期也不碰連線。"""
        with self._lock:
            self._finished = True
        self._timer.cancel()

    def _fire(self) -> None:
        with self._lock:
            if self._finished:
                return
            self.expired = True
            sock = self._sock
        if sock is not None:
            _shut(sock)


def _shut(sock: Any) -> None:
    """只用 ``close`` 不夠：回應還在讀時 socket 不會真的關。"""
    with contextlib.suppress(OSError):
        sock.shutdown(_SHUT_RDWR)


class _DeadlineRequest(urllib.request.Request):
    """帶著自己的截止時間的請求。"""

    def __init__(
        self, url: str, *, data: bytes, headers: dict[str, str], deadline: Deadline
    ) -> None:
        super().__init__(url, data=data, headers=headers, method="POST")
        self.deadline = deadline


class _DeadlineConnection(http.client.HTTPConnection):
    """連上之後把 socket 交給截止時間。"""

    def __init__(self, host: str, *, deadline: Deadline | None = None, **kwargs: Any) -> None:
        super().__init__(host, **kwargs)
        self._deadline = deadline

    def connect(self) -> None:
        """連線，並讓截止時間管得到這條連線。"""
        super().connect()
        if self._deadline is not None:
            self._deadline.attach(self.sock)


class _DeadlineHandler(urllib.request.HTTPHandler):
    """取代 urllib 預設的 HTTP 處理，連線改用 ``_DeadlineConnection``。"""

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """送出請求。"""
        deadline = req.deadline if isinstance(req, _DeadlineRequest) else None
        return self.do_open(_DeadlineConnection, req, deadline=deadline)


class Opener(Protocol):
    """``urllib`` 的 opener，測試換成假的。"""

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        """送出請求。"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟隨轉址，權杖不會被帶到別的地方。"""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """回傳 None 讓 urllib 把 3xx 當錯誤。"""
        return


def make_opener() -> urllib.request.OpenerDirector:
    """建立不走系統代理、不跟隨轉址的 opener。"""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(), _DeadlineHandler()
    )


def check_port(port: object) -> int:
    """連接埠要是 1 到 65535 的整數。"""
    if type(port) is not int or not 1 <= port <= 65535:
        raise Refused("bad_port")
    return port


def _new_nonce() -> str:
    return secrets.token_urlsafe(_NONCE_BYTES)


def _error_of(exc: urllib.error.HTTPError) -> str | None:
    try:
        body = exc.read(MAX_ERROR_BYTES + 1)
    except _CONNECTION_FAILURES:
        return None
    finally:
        exc.close()
    return None if len(body) > MAX_ERROR_BYTES else error_name(body)


class ToukaClient:
    """呼叫 Touka 的端點。沒有配對鑰匙就不建立：確認不了對方是不是 Touka。"""

    def __init__(
        self,
        *,
        port: int,
        token: str,
        key: bytes,
        helper_version: str,
        opener: Opener | None = None,
        deadlines: Deadlines | None = None,
    ) -> None:
        self._base = f"http://{TOUKA_HOST}:{check_port(port)}{_BASE_PATH}"
        if not isinstance(token, str) or _TOKEN.fullmatch(token) is None:
            raise Refused("bad_token")
        if not isinstance(key, bytes) or len(key) != DECISION_KEY_BYTES:
            raise Refused("needs_new_pairing")
        self._token = token
        self._key = key
        self._key_id = key_id(key)
        self._helper_version = helper_version
        self._opener = opener if opener is not None else make_opener()
        self._deadlines = deadlines if deadlines is not None else Deadlines()

    def pairing_fingerprint(self) -> str:
        """權杖加鑰匙的指紋：租約綁著它，換了權杖或鑰匙租約就失效；只換連接埠不變。"""
        return hashlib.sha256(self._key + b"\0" + self._token.encode("ascii")).hexdigest()

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        timeout: float,
        deadline_seconds: float,
        *,
        with_token: bool,
        limit: int,
    ) -> tuple[int, str | None, bytes]:
        """送一個請求，在截止時間內讀完回應。

        錯誤狀態碼丟 ``_HttpFailure``（本體已經讀了）。截止時間到了一律丟 ``ConnectionLost``：
        讀到一半的內容不能當成成功，也不能說成「不是 Touka」。
        """
        headers = {"Content-Type": "application/json"}
        if with_token:
            headers[_AUTH_HEADER] = self._token
        deadline = Deadline(deadline_seconds)
        request = _DeadlineRequest(
            f"{self._base}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            deadline=deadline,
        )
        deadline.start()
        try:
            reply = self._exchange(request, timeout, limit)
        except (*_CONNECTION_FAILURES, _HttpFailure) as exc:
            if deadline.expired:
                raise ConnectionLost from exc
            raise
        finally:
            deadline.finish()
        if deadline.expired:
            raise ConnectionLost
        return reply

    def _exchange(
        self, request: urllib.request.Request, timeout: float, limit: int
    ) -> tuple[int, str | None, bytes]:
        try:
            response = self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise _HttpFailure(exc.code, _error_of(exc)) from exc
        with response:
            signature = response.headers.get(SIGNATURE_HEADER)
            return response.status, signature, response.read(limit + 1)

    def hello(self) -> int:
        """確認對方是 Touka，回 Touka 的版號。不帶權杖；任何不對都丟例外。"""
        nonce = _new_nonce()
        try:
            status, _signature, body = self._post(
                "/hello",
                hello_request(nonce, self._key_id),
                REQUEST_TIMEOUT_SECONDS,
                self._deadlines.hello,
                with_token=False,
                limit=MAX_HELLO_BYTES,
            )
        except _HttpFailure as exc:
            if exc.code == _HTTP_NOT_FOUND:
                raise ToukaOlder from exc
            if exc.code == _HTTP_CONFLICT:
                state = _HELLO_REFUSALS.get(exc.body_error or "")
                if state is not None:
                    raise HelloRefused(state) from exc
            raise ConnectionLost from exc
        except _CONNECTION_FAILURES as exc:
            raise ConnectionLost from exc
        if status != _HTTP_OK:
            raise ConnectionLost
        if len(body) > MAX_HELLO_BYTES:
            raise NotTouka
        try:
            protocol, proof = parse_hello_response(json.loads(body))
        except (ValueError, RecursionError, ProtocolError) as exc:
            raise NotTouka from exc
        if not hello_proof_ok(self._key, nonce, protocol, proof):
            raise NotTouka
        return protocol

    def _hello_same_version(self, *, note_mismatch: bool) -> None:
        protocol = self.hello()
        if protocol < PROTOCOL_VERSION:
            raise ToukaOlder
        if protocol > PROTOCOL_VERSION:
            if note_mismatch:
                self._note_older_helper()
            raise ProtocolMismatch

    def _note_older_helper(self) -> None:
        """核對過的 Touka 比較新：送一次只有版號的 poll，讓設定頁顯示「小幫手比較舊」。"""
        try:
            self._post(
                "/poll",
                mismatch_poll_request(self._helper_version),
                REQUEST_TIMEOUT_SECONDS,
                self._deadlines.other,
                with_token=True,
                limit=MAX_HELLO_BYTES,
            )
        except (*_CONNECTION_FAILURES, _HttpFailure, ConnectionLost):
            return

    def poll(self, *, lease: tuple[str, int] | None) -> PollResponse:
        """先打招呼，再拿下一件工作。回覆原文的章核對過才解析。"""
        self._hello_same_version(note_mismatch=True)
        nonce = _new_nonce()
        try:
            status, signature, body = self._post(
                "/poll",
                poll_request(self._helper_version, nonce=nonce, lease=lease),
                POLL_TIMEOUT_SECONDS,
                self._deadlines.poll,
                with_token=True,
                limit=MAX_RESPONSE_BYTES,
            )
        except _HttpFailure as exc:
            if exc.code == _HTTP_UNAUTHORIZED:
                raise AuthLost from exc
            # 「版本不符」不在這裡認：打招呼剛核對過版號相同，這個 409 沒有章，
            # 冒充者可以拿它叫人重裝；真的是 Touka 中途升級，下一次打招呼會說（ADR-0353）
            if exc.code == _HTTP_CONFLICT and exc.body_error == ERROR_NEEDS_NEW_PAIRING:
                raise HelloRefused(_HELLO_REFUSALS[exc.body_error]) from exc
            if exc.code == _HTTP_UNPROCESSABLE and lease is not None:
                raise LeaseNotAccepted from exc
            raise ConnectionLost from exc
        except _CONNECTION_FAILURES as exc:
            raise ConnectionLost from exc
        if status != _HTTP_OK:
            raise ConnectionLost
        # 太大的回覆核對不了章：別說成「版本對不上」，那會叫人重裝
        if len(body) > MAX_RESPONSE_BYTES:
            raise NotTouka
        if signature is None or not poll_signature_ok(self._key, nonce, body, signature):
            raise NotTouka
        return parse_poll_response(read_json(body))

    def _accepted(self, path: str, payload: dict[str, Any]) -> bool:
        return self._answer(path, payload) is not None

    def _answer(self, path: str, payload: dict[str, Any]) -> tuple[str | None, bytes] | None:
        """只有 200 才算，回（章、本體）；其他都是 None。"""
        status, signature, body = self._ask(path, payload)
        return (signature, body) if status == _HTTP_OK else None

    def _ask(self, path: str, payload: dict[str, Any]) -> tuple[int, str | None, bytes]:
        """先打招呼，核對過才送。回（狀態碼、章、本體）；打招呼沒過、連不上都是 0。"""
        try:
            self._hello_same_version(note_mismatch=False)
        except (
            ConnectionLost,
            NotTouka,
            ToukaOlder,
            HelloRefused,
            ProtocolMismatch,
        ):
            return 0, None, b""
        try:
            return self._post(
                path,
                payload,
                REQUEST_TIMEOUT_SECONDS,
                self._deadlines.other,
                with_token=True,
                limit=MAX_HELLO_BYTES,
            )
        except _HttpFailure as exc:
            return exc.code, None, b""
        except (*_CONNECTION_FAILURES, ConnectionLost):
            return 0, None, b""

    def confirm(self, job_id: str) -> bool:
        """人按了核准之後問 Touka：工作還在嗎？先打招呼；只有明確的 200 才算還在。"""
        if JOB_ID.fullmatch(job_id) is None:
            return False
        return self._accepted(f"/jobs/{job_id}/confirm", {})

    def confirm_run(self, job_id: str, nonce: str) -> bool:
        """啟動程式之前問 Touka：這件工作還要嗎？要有這一次的章、明確說要，其他都當成不要。"""
        if JOB_ID.fullmatch(job_id) is None:
            return False
        helper_nonce = _new_nonce()
        answer = self._answer(f"/jobs/{job_id}/confirm", run_confirm_request(nonce, helper_nonce))
        if answer is None or answer[0] is None:
            return False
        signature, body = answer
        # 太長的本體讀不完整，章就不會對
        return run_confirm_signature_ok(self._key, helper_nonce, body, signature) and says_start(
            body, job_id=job_id, nonce=nonce, helper_nonce=helper_nonce
        )

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        """回報結果。先打招呼，核對過才送。"""
        if JOB_ID.fullmatch(job_id) is None:
            return False
        return self._accepted(f"/jobs/{job_id}/result", payload)

    def report_folders(self, payload: dict[str, Any]) -> bool:
        """把開放名單送給 Touka，給配對的人在設定頁看（ADR-0330）。先打招呼；只有 200 算送到。"""
        return self._accepted("/folder-report", payload)

    def report_network(self, payload: dict[str, Any]) -> int:
        """把每個資料夾能不能上網送給 Touka（ADR-0382），回狀態碼；連不上是 0。"""
        return self._ask("/network-report", payload)[0]

    def report_runs(self, payload: dict[str, Any]) -> int:
        """把租約與程式的樣子送給 Touka（ADR-0353 PR 7a），回狀態碼；連不上是 0。"""
        return self._ask("/run-report", payload)[0]
