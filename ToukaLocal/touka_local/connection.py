"""連回 Touka（ADR-0312）：只連本機，不走系統代理，不跟隨轉址。

協議第 5 版：每個帶權杖的請求之前，先打招呼確認對方是 Touka（不帶權杖），核對過才送。
poll 的回覆原文有 Touka 的章，核對過才解析、照著做。打招呼沒驗證過的結果只改顯示。
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any, Final, Protocol

from touka_local.errors import Refused
from touka_local.protocol import (
    ERROR_NEEDS_NEW_PAIRING,
    ERROR_NOT_PAIRED,
    ERROR_PAIRING_CHANGED,
    ERROR_PROTOCOL_MISMATCH,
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
)
from touka_local.signing import (
    DECISION_KEY_BYTES,
    hello_proof_ok,
    key_id,
    poll_signature_ok,
)

if TYPE_CHECKING:
    from touka_local.protocol import (
        PollResponse,
    )

TOUKA_HOST: Final = "127.0.0.1"
POLL_TIMEOUT_SECONDS: Final = 15.0
REQUEST_TIMEOUT_SECONDS: Final = 10.0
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


class NotTouka(Exception):
    """連上的對象蓋不出對的章，不是拿著同一把配對鑰匙的 Touka。"""


class ToukaOlder(Exception):
    """Touka 還不認得這一版協議（沒有打招呼的路徑，或版號比較小）。"""


class HelloRefused(Exception):
    """打招呼時對方說配對有問題。沒驗證過，只改顯示，不放棄工作。"""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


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
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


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

    def _post(
        self, path: str, payload: dict[str, Any], timeout: float, *, with_token: bool, limit: int
    ) -> tuple[int, str | None, bytes]:
        headers = {"Content-Type": "application/json"}
        if with_token:
            headers[_AUTH_HEADER] = self._token
        request = urllib.request.Request(
            f"{self._base}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with self._opener.open(request, timeout=timeout) as response:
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
                with_token=False,
                limit=MAX_HELLO_BYTES,
            )
        except urllib.error.HTTPError as exc:
            if exc.code == _HTTP_NOT_FOUND:
                exc.close()
                raise ToukaOlder from exc
            if exc.code == _HTTP_CONFLICT:
                state = _HELLO_REFUSALS.get(_error_of(exc) or "")
                if state is not None:
                    raise HelloRefused(state) from exc
            exc.close()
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
                with_token=True,
                limit=MAX_HELLO_BYTES,
            )
        except urllib.error.HTTPError as exc:
            exc.close()
        except _CONNECTION_FAILURES:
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
                with_token=True,
                limit=MAX_RESPONSE_BYTES,
            )
        except urllib.error.HTTPError as exc:
            if exc.code == _HTTP_UNAUTHORIZED:
                exc.close()
                raise AuthLost from exc
            if exc.code == _HTTP_CONFLICT:
                name = _error_of(exc)
                if name == ERROR_PROTOCOL_MISMATCH:
                    raise ProtocolMismatch from exc
                if name == ERROR_NEEDS_NEW_PAIRING:
                    raise HelloRefused(_HELLO_REFUSALS[name]) from exc
            exc.close()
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
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError) as exc:
            raise ProtocolError from exc
        return parse_poll_response(payload)

    def _accepted(self, path: str, payload: dict[str, Any]) -> bool:
        try:
            self._hello_same_version(note_mismatch=False)
        except (
            ConnectionLost,
            NotTouka,
            ToukaOlder,
            HelloRefused,
            ProtocolMismatch,
        ):
            return False
        try:
            status, _signature, _body = self._post(
                path, payload, REQUEST_TIMEOUT_SECONDS, with_token=True, limit=MAX_HELLO_BYTES
            )
        except urllib.error.HTTPError as exc:
            exc.close()
            return False
        except _CONNECTION_FAILURES:
            return False
        return status == _HTTP_OK

    def confirm(self, job_id: str) -> bool:
        """人按了核准之後問 Touka：工作還在嗎？先打招呼；只有明確的 200 才算還在。"""
        if JOB_ID.fullmatch(job_id) is None:
            return False
        return self._accepted(f"/jobs/{job_id}/confirm", {})

    def result(self, job_id: str, payload: dict[str, Any]) -> bool:
        """回報結果。先打招呼，核對過才送。"""
        if JOB_ID.fullmatch(job_id) is None:
            return False
        return self._accepted(f"/jobs/{job_id}/result", payload)

    def report_folders(self, payload: dict[str, Any]) -> bool:
        """把開放名單送給 Touka，給配對的人在設定頁看（ADR-0330）。先打招呼；只有 200 算送到。"""
        return self._accepted("/folder-report", payload)
