"""協議解析與連線（ADR-0312）：未知欄位拒絕、只連本機、不跟隨轉址。"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

import pytest
from touka_local.connection import (
    POLL_TIMEOUT_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    AuthLost,
    ConnectionLost,
    HelloRefused,
    NoRedirect,
    NotTouka,
    ProtocolMismatch,
    ToukaClient,
    ToukaOlder,
    make_opener,
)
from touka_local.errors import Refused
from touka_local.protocol import (
    HELLO_REQUEST_FIELDS,
    MAX_ERROR_MESSAGE_CHARS,
    MAX_JOB_RESULT_BYTES,
    MAX_LEASE_SECONDS,
    MAX_REQUESTER_CHARS,
    POLL_REQUEST_FIELDS,
    PROTOCOL_VERSION,
    SIGNATURE_HEADER,
    Decision,
    EndLease,
    ProtocolError,
    error_name,
    mismatch_poll_request,
    parse_poll_response,
    poll_request,
    result_payload,
)
from touka_local.signing import key_id, sign_hello, sign_poll

TOKEN = "a" * 43


def _job(**changes: Any) -> dict[str, Any]:
    job = {
        "id": "abc123",
        "action": "read",
        "args": {"path": "Open/a.txt"},
        "requester": "soul",
        "decide_within": 30.0,
        "decision": None,
    }
    job.update(changes)
    return job


_DECISION = {
    "nonce": "n" * 22,
    "digest": "a" * 64,
    "shown": "b" * 64,
    "decided_by": "yolo",
    "signature": "c" * 64,
}


def test_parse_a_decision() -> None:
    parsed = parse_poll_response(
        {
            "job": _job(action="propose", decision=_DECISION),
            "cancelled": [],
            "host_mount_roots": [],
            "end_lease": None,
        }
    )
    assert parsed.job is not None
    assert parsed.job.decision == Decision(**_DECISION)


@pytest.mark.parametrize(
    "decision",
    [
        {**_DECISION, "extra": "x"},
        {key: value for key, value in _DECISION.items() if key != "shown"},
        {**_DECISION, "nonce": 1},
        "yolo",
        [],
    ],
)
def test_a_malformed_decision_can_never_pass(decision: object) -> None:
    """格式不對不丟整份回應（取消清單才不會一起不見），只是這個決定一定核對不過。"""
    parsed = parse_poll_response(
        {
            "job": _job(action="propose", decision=decision),
            "cancelled": ["x"],
            "host_mount_roots": [],
            "end_lease": None,
        }
    )
    assert parsed.cancelled == ("x",)
    assert parsed.job is not None
    assert parsed.job.decision == Decision("", "", "", "", "")


def test_parse_empty_response() -> None:
    parsed = parse_poll_response(
        {"job": None, "cancelled": [], "host_mount_roots": [], "end_lease": None}
    )
    assert parsed.job is None and parsed.cancelled == () and parsed.host_mount_roots == ()


def test_parse_job() -> None:
    parsed = parse_poll_response(
        {"job": _job(), "cancelled": ["x"], "host_mount_roots": ["D:/Work"], "end_lease": None}
    )
    assert parsed.job is not None
    assert parsed.job.id == "abc123"
    assert parsed.job.action == "read"
    assert parsed.job.args == {"path": "Open/a.txt"}
    assert parsed.cancelled == ("x",)
    assert parsed.host_mount_roots == ("D:/Work",)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"job": None, "cancelled": []},
        {"job": None, "cancelled": [], "host_mount_roots": [], "extra": 1},
        {"job": None, "cancelled": "x", "host_mount_roots": [], "end_lease": None},
        {"job": None, "cancelled": [1], "host_mount_roots": [], "end_lease": None},
        {"job": None, "cancelled": [], "host_mount_roots": [1]},
        {"job": _job(extra=1), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(action="shell"), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(args=[]), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(id="../x"), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(id=""), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(requester=1), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(decide_within=0), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {"job": _job(decide_within=-1), "cancelled": [], "host_mount_roots": [], "end_lease": None},
        {
            "job": _job(decide_within=True),
            "cancelled": [],
            "host_mount_roots": [],
            "end_lease": None,
        },
        {
            "job": _job(decide_within=float("nan")),
            "cancelled": [],
            "host_mount_roots": [],
            "end_lease": None,
        },
        {
            "job": _job(decide_within=float("inf")),
            "cancelled": [],
            "host_mount_roots": [],
            "end_lease": None,
        },
        {
            "job": _job(decide_within="30"),
            "cancelled": [],
            "host_mount_roots": [],
            "end_lease": None,
        },
    ],
)
def test_parse_refuses_unexpected_shapes(payload: object) -> None:
    with pytest.raises(ProtocolError):
        parse_poll_response(payload)


def test_poll_request_shape() -> None:
    assert poll_request("0.1.0", nonce="N" * 22, lease=None) == {
        "protocol": PROTOCOL_VERSION,
        "helper_version": "0.1.0",
        "helper_nonce": "N" * 22,
        "lease": None,
    }


def test_the_mismatch_poll_only_carries_the_version() -> None:
    """版本不同時送給 Touka 記錄的 poll 格式永久不變：只有版號與小幫手版本。"""
    assert mismatch_poll_request("0.1.0") == {
        "protocol": PROTOCOL_VERSION,
        "helper_version": "0.1.0",
    }


def test_result_payload_keeps_only_known_fields() -> None:
    assert result_payload("ok", data={"a": 1}) == {
        "status": "ok",
        "code": None,
        "message": None,
        "data": {"a": 1},
    }


def test_result_payload_trims_long_text() -> None:
    payload = result_payload("refused", code="x" * 100, message="y" * (MAX_ERROR_MESSAGE_CHARS + 5))
    assert len(payload["code"]) == 64
    assert len(payload["message"]) == MAX_ERROR_MESSAGE_CHARS


def test_result_payload_replaces_oversized_data() -> None:
    payload = result_payload("ok", data={"text": "x" * (MAX_JOB_RESULT_BYTES + 1)})
    assert payload["status"] == "error"
    assert payload["code"] == "result_too_large"
    assert payload["data"] is None


# --- 連線（協議第 5 版：先打招呼、核對過才送權杖；poll 回覆核對原文的章）---

KEY = bytes(range(32))


@dataclass
class _Response:
    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict)

    def read(self, limit: int = -1) -> bytes:
        return self.body if limit < 0 else self.body[:limit]

    def close(self) -> None:
        return None

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def _http_error(code: int, body: bytes = b"{}") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://x", code, "x", {}, io.BytesIO(body))  # type: ignore[arg-type]


def _error_body(name: str) -> bytes:
    """Touka 的錯誤回應長這樣：``{"detail": {"code": 名稱, "id": 數字, ...}}``。"""
    return json.dumps({"detail": {"code": name, "id": 7000, "message": "x", "i18n": None}}).encode()


def _hello_ok(request: urllib.request.Request, protocol: int = PROTOCOL_VERSION) -> _Response:
    sent = json.loads(request.data)
    proof = sign_hello(KEY, nonce=sent["helper_nonce"], protocol=protocol)
    return _Response(body=json.dumps({"protocol": protocol, "proof": proof}).encode())


def _signed(request: urllib.request.Request, payload: object, key: bytes = KEY) -> _Response:
    body = json.dumps(payload, ensure_ascii=False).encode()
    nonce = json.loads(request.data)["helper_nonce"]
    return _Response(body=body, headers={SIGNATURE_HEADER: sign_poll(key, nonce=nonce, body=body)})


def _hello_signed_with_another_key(request: urllib.request.Request) -> _Response:
    nonce = json.loads(request.data)["helper_nonce"]
    proof = sign_hello(bytes(32), nonce=nonce, protocol=PROTOCOL_VERSION)
    return _Response(body=json.dumps({"protocol": PROTOCOL_VERSION, "proof": proof}).encode())


_EMPTY = {"job": None, "cancelled": [], "host_mount_roots": [], "end_lease": None}


@dataclass
class _Touka:
    """假的 Touka：每個路徑各自回什麼。值可以是回應、例外，或拿到請求再決定的函式。"""

    hello: object = _hello_ok
    poll: object = field(default_factory=lambda: lambda request: _signed(request, _EMPTY))
    other: object = field(default_factory=_Response)
    calls: list[tuple[urllib.request.Request, float]] = field(default_factory=list)

    def open(self, request: urllib.request.Request, timeout: float) -> object:
        self.calls.append((request, timeout))
        path = request.full_url.rsplit("/v1/local-bridge", 1)[1]
        planned = {"/hello": self.hello, "/poll": self.poll}.get(path, self.other)
        # 不寫成 outcome = outcome(request)：tests/lint 的名稱分析遇到自己呼叫自己會停不下來
        decide = callable(planned) and not isinstance(planned, _Response)
        outcome = planned(request) if decide else planned
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def paths(self) -> list[str]:
        return [request.full_url.rsplit("/v1/local-bridge", 1)[1] for request, _ in self.calls]

    def token_sent(self) -> bool:
        return any(request.get_header("X-touka-local-token") for request, _ in self.calls)


def _client(touka: _Touka, port: int = 8000) -> ToukaClient:
    return ToukaClient(port=port, token=TOKEN, key=KEY, helper_version="0.1.0", opener=touka)


def test_poll_says_hello_first_then_polls_with_the_token() -> None:
    touka = _Touka()
    parsed = _client(touka, port=8123).poll(lease=None)
    hello, hello_timeout = touka.calls[0]
    poll, poll_timeout = touka.calls[1]
    assert hello.full_url == "http://127.0.0.1:8123/v1/local-bridge/hello"
    assert hello.get_header("X-touka-local-token") is None
    sent_hello = json.loads(hello.data)
    assert set(sent_hello) == HELLO_REQUEST_FIELDS
    assert sent_hello["protocol"] == PROTOCOL_VERSION
    assert sent_hello["key_id"] == key_id(KEY)
    assert hello_timeout == REQUEST_TIMEOUT_SECONDS
    assert poll.full_url == "http://127.0.0.1:8123/v1/local-bridge/poll"
    assert poll.get_header("X-touka-local-token") == TOKEN
    sent_poll = json.loads(poll.data)
    assert set(sent_poll) == POLL_REQUEST_FIELDS
    assert sent_poll["lease"] is None
    assert sent_poll["helper_nonce"] != sent_hello["helper_nonce"]
    assert poll_timeout == POLL_TIMEOUT_SECONDS
    assert parsed.job is None and parsed.end_lease is None


def test_every_poll_uses_a_new_nonce() -> None:
    touka = _Touka()
    client = _client(touka)
    client.poll(lease=None)
    client.poll(lease=None)
    nonces = [json.loads(request.data)["helper_nonce"] for request, _ in touka.calls]
    assert len(set(nonces)) == len(nonces) == 4


def test_a_lease_is_reported_clamped() -> None:
    touka = _Touka()
    _client(touka).poll(lease=("L" * 22, 10**9))
    assert json.loads(touka.calls[1][0].data)["lease"] == {
        "id": "L" * 22,
        "remaining_seconds": MAX_LEASE_SECONDS,
    }


@pytest.mark.parametrize(
    ("hello", "error"),
    [
        (_http_error(404), ToukaOlder),
        (_http_error(409, _error_body("LOCAL_HELPER_NOT_PAIRED")), HelloRefused),
        (_http_error(409, _error_body("LOCAL_HELPER_NEEDS_NEW_PAIRING")), HelloRefused),
        (_http_error(409, _error_body("LOCAL_HELPER_PAIRING_CHANGED")), HelloRefused),
        (_http_error(409, _error_body("SOMETHING_ELSE")), ConnectionLost),
        (_http_error(409, b"not json"), ConnectionLost),
        (_http_error(409, _error_body("LOCAL_HELPER_NOT_PAIRED") + b" " * 5000), ConnectionLost),
        (_http_error(429), ConnectionLost),
        (_http_error(500), ConnectionLost),
        (_http_error(401), ConnectionLost),
        (_http_error(302), ConnectionLost),
        (urllib.error.URLError("refused"), ConnectionLost),
        (TimeoutError(), ConnectionLost),
        (OSError("reset"), ConnectionLost),
        (_Response(body=b"not json"), NotTouka),
        (_Response(body=b"[]"), NotTouka),
        (_Response(body=json.dumps({"protocol": 5}).encode()), NotTouka),
        (_Response(body=json.dumps({"protocol": "5", "proof": "a" * 64}).encode()), NotTouka),
        (_Response(body=json.dumps({"protocol": 5, "proof": "a" * 64}).encode()), NotTouka),
        (_Response(status=204), ConnectionLost),
        (_hello_signed_with_another_key, NotTouka),
    ],
)
def test_a_failed_hello_never_sends_the_token(hello: object, error: type[Exception]) -> None:
    touka = _Touka(hello=hello)
    with pytest.raises(error):
        _client(touka).poll(lease=None)
    assert touka.paths() == ["/hello"]
    assert not touka.token_sent()


@pytest.mark.parametrize(
    ("name", "state"),
    [
        ("LOCAL_HELPER_NOT_PAIRED", "unpaired"),
        ("LOCAL_HELPER_NEEDS_NEW_PAIRING", "needs_new_pairing"),
        ("LOCAL_HELPER_PAIRING_CHANGED", "pairing_changed"),
    ],
)
def test_hello_refusals_carry_the_state_to_show(name: str, state: str) -> None:
    with pytest.raises(HelloRefused) as caught:
        _client(_Touka(hello=_http_error(409, _error_body(name)))).poll(lease=None)
    assert caught.value.state == state


def test_hello_with_an_oversized_body_is_not_touka(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("touka_local.connection.MAX_HELLO_BYTES", 4)
    touka = _Touka()
    with pytest.raises(NotTouka):
        _client(touka).poll(lease=None)
    assert not touka.token_sent()


def test_older_helper_lets_touka_record_the_mismatch_once() -> None:
    """Touka 版號比較新：核對過才送一次只有版號的 poll，讓設定頁顯示「小幫手比較舊」。"""
    touka = _Touka(
        hello=lambda request: _hello_ok(request, protocol=PROTOCOL_VERSION + 1),
        poll=_http_error(409, _error_body("LOCAL_HELPER_PROTOCOL_MISMATCH")),
    )
    with pytest.raises(ProtocolMismatch):
        _client(touka).poll(lease=None)
    assert touka.paths() == ["/hello", "/poll"]
    assert json.loads(touka.calls[1][0].data) == {
        "protocol": PROTOCOL_VERSION,
        "helper_version": "0.1.0",
    }


def test_older_touka_gets_no_token() -> None:
    touka = _Touka(hello=lambda request: _hello_ok(request, protocol=PROTOCOL_VERSION - 1))
    with pytest.raises(ToukaOlder):
        _client(touka).poll(lease=None)
    assert not touka.token_sent()


def test_a_forged_proof_for_another_protocol_is_not_touka() -> None:
    def forged(request: urllib.request.Request) -> _Response:
        nonce = json.loads(request.data)["helper_nonce"]
        proof = sign_hello(KEY, nonce=nonce, protocol=PROTOCOL_VERSION)
        return _Response(
            body=json.dumps({"protocol": PROTOCOL_VERSION + 1, "proof": proof}).encode()
        )

    touka = _Touka(hello=forged)
    with pytest.raises(NotTouka):
        _client(touka).poll(lease=None)
    assert not touka.token_sent()


@pytest.mark.parametrize(
    ("poll", "error"),
    [
        (_http_error(401), AuthLost),
        # 打招呼剛核對過版號相同：沒有章的「版本不符」不叫人重裝（ADR-0353）
        (_http_error(409, _error_body("LOCAL_HELPER_PROTOCOL_MISMATCH")), ConnectionLost),
        (_http_error(409, _error_body("LOCAL_HELPER_NEEDS_NEW_PAIRING")), HelloRefused),
        (_http_error(409, b"{}"), ConnectionLost),
        (_http_error(400), ConnectionLost),
        (_http_error(500), ConnectionLost),
        (urllib.error.URLError("refused"), ConnectionLost),
        (TimeoutError(), ConnectionLost),
        (_Response(status=204), ConnectionLost),
    ],
)
def test_poll_failures(poll: object, error: type[Exception]) -> None:
    with pytest.raises(error):
        _client(_Touka(poll=poll)).poll(lease=None)


def test_a_poll_reply_without_a_good_stamp_is_not_used() -> None:
    unsigned = _Response(body=json.dumps({**_EMPTY, "job": _job()}).encode())
    with pytest.raises(NotTouka):
        _client(_Touka(poll=unsigned)).poll(lease=None)


def test_a_replayed_poll_reply_is_not_used() -> None:
    """錄下前一次 poll 的回覆（含章）原封不動回給這一次：隨機數不同，核對不過。"""
    recorded: list[_Response] = []

    def first_then_replay(request: urllib.request.Request) -> _Response:
        if not recorded:
            recorded.append(_signed(request, {**_EMPTY, "job": _job()}))
        return recorded[0]

    client = _client(_Touka(poll=first_then_replay))
    assert client.poll(lease=None).job is not None
    with pytest.raises(NotTouka):
        client.poll(lease=None)


def test_a_reply_signed_with_another_key_is_not_used() -> None:
    touka = _Touka(poll=lambda request: _signed(request, _EMPTY, key=bytes(32)))
    with pytest.raises(NotTouka):
        _client(touka).poll(lease=None)


def test_a_reply_changed_after_signing_is_not_used() -> None:
    def tampered(request: urllib.request.Request) -> _Response:
        response = _signed(request, {**_EMPTY, "cancelled": ["a"]})
        response.body = response.body.replace(b'"a"', b'"b"')
        return response

    with pytest.raises(NotTouka):
        _client(_Touka(poll=tampered)).poll(lease=None)


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"job": null}'])
def test_a_signed_but_malformed_reply_is_a_protocol_error(body: bytes) -> None:
    def signed_raw(request: urllib.request.Request) -> _Response:
        nonce = json.loads(request.data)["helper_nonce"]
        return _Response(
            body=body, headers={SIGNATURE_HEADER: sign_poll(KEY, nonce=nonce, body=body)}
        )

    with pytest.raises(ProtocolError):
        _client(_Touka(poll=signed_raw)).poll(lease=None)


def test_poll_refuses_oversized_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """太大的回覆核對不了章：算「確認不了是 Touka」，不是「版本對不上」（後者會叫人重裝）。"""
    monkeypatch.setattr("touka_local.connection.MAX_RESPONSE_BYTES", 4)
    with pytest.raises(NotTouka):
        _client(_Touka()).poll(lease=None)


def test_absurdly_nested_json_is_a_protocol_error() -> None:
    def nested(request: urllib.request.Request) -> _Response:
        body = b"[" * 200_000
        nonce = json.loads(request.data)["helper_nonce"]
        return _Response(
            body=body, headers={SIGNATURE_HEADER: sign_poll(KEY, nonce=nonce, body=body)}
        )

    with pytest.raises(ProtocolError):
        _client(_Touka(poll=nested)).poll(lease=None)


def test_end_lease_is_parsed() -> None:
    touka = _Touka(
        poll=lambda request: _signed(request, {**_EMPTY, "end_lease": {"lease_id": "L" * 22}})
    )
    assert _client(touka).poll(lease=None).end_lease == EndLease(lease_id="L" * 22)
    touka = _Touka(
        poll=lambda request: _signed(request, {**_EMPTY, "end_lease": {"lease_id": None}})
    )
    assert _client(touka).poll(lease=None).end_lease == EndLease(lease_id=None)


@pytest.mark.parametrize(
    "end_lease",
    [{"lease_id": "short"}, {"lease_id": 1}, {}, {"lease_id": None, "x": 1}, "all", True],
)
def test_a_malformed_end_lease_is_a_protocol_error(end_lease: object) -> None:
    touka = _Touka(poll=lambda request: _signed(request, {**_EMPTY, "end_lease": end_lease}))
    with pytest.raises(ProtocolError):
        _client(touka).poll(lease=None)


@pytest.mark.parametrize("key", [None, b"", bytes(31), "k" * 32])
def test_a_client_needs_the_pairing_key(key: object) -> None:
    with pytest.raises(Refused) as caught:
        ToukaClient(port=8000, token=TOKEN, key=key, helper_version="0.1.0", opener=_Touka())  # type: ignore[arg-type]
    assert caught.value.code == "needs_new_pairing"


@pytest.mark.parametrize("port", [0, -1, 65536, "8000", True, None])
def test_bad_port_is_refused(port: object) -> None:
    with pytest.raises(Refused) as caught:
        ToukaClient(port=port, token=TOKEN, key=KEY, helper_version="0.1.0", opener=_Touka())  # type: ignore[arg-type]
    assert caught.value.code == "bad_port"


@pytest.mark.parametrize("token", ["", "short", "a" * 42 + "\r", "a b" + "c" * 40, None, "é" * 43])
def test_bad_token_is_refused(token: object) -> None:
    with pytest.raises(Refused) as caught:
        ToukaClient(port=8000, token=token, key=KEY, helper_version="0.1.0", opener=_Touka())  # type: ignore[arg-type]
    assert caught.value.code == "bad_token"


def test_confirm_says_hello_first_and_is_true_only_on_200() -> None:
    touka = _Touka()
    assert _client(touka).confirm("job1") is True
    assert touka.paths() == ["/hello", "/jobs/job1/confirm"]
    assert touka.calls[1][0].get_header("X-touka-local-token") == TOKEN


@pytest.mark.parametrize(
    "outcome",
    [
        _Response(status=204),
        _http_error(410),
        _http_error(401),
        _http_error(500),
        urllib.error.URLError("x"),
        TimeoutError(),
    ],
)
def test_confirm_false_on_anything_else(outcome: object) -> None:
    assert _client(_Touka(other=outcome)).confirm("job1") is False


@pytest.mark.parametrize(
    "hello",
    [
        lambda _request: _http_error(404),
        lambda _request: _http_error(409, _error_body("LOCAL_HELPER_PAIRING_CHANGED")),
        lambda _request: urllib.error.URLError("x"),
        lambda _request: _Response(body=b"not json"),
        lambda request: _hello_ok(request, protocol=PROTOCOL_VERSION + 1),
    ],
)
def test_requests_with_the_token_are_not_sent_without_a_good_hello(hello: object) -> None:
    touka = _Touka(hello=hello)
    client = _client(touka)
    assert client.confirm("job1") is False
    assert client.result("job1", result_payload("ok")) is False
    assert client.report_folders({"x": 1}) is False
    assert set(touka.paths()) == {"/hello"}
    assert not touka.token_sent()


def test_result_says_hello_first_and_posts_the_payload() -> None:
    touka = _Touka()
    payload = result_payload("ok", data={"a": 1})
    assert _client(touka).result("job1", payload) is True
    assert touka.paths() == ["/hello", "/jobs/job1/result"]
    assert json.loads(touka.calls[1][0].data) == payload


@pytest.mark.parametrize(
    "outcome", [_http_error(410), _http_error(413), urllib.error.URLError("x")]
)
def test_result_false_when_not_delivered(outcome: object) -> None:
    assert _client(_Touka(other=outcome)).result("job1", result_payload("ok")) is False


def test_report_folders_says_hello_first() -> None:
    touka = _Touka()
    assert _client(touka).report_folders({"x": 1}) is True
    assert touka.paths() == ["/hello", "/folder-report"]


def test_job_id_cannot_change_the_url() -> None:
    touka = _Touka()
    assert _client(touka).confirm("../../evil") is False
    assert touka.calls == []


def test_opener_ignores_system_proxies_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:1")
    opener = make_opener()
    assert [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)] == []
    assert [h for h in opener.handlers if isinstance(h, NoRedirect)]
    plain = [h for h in opener.handlers if type(h) is urllib.request.HTTPRedirectHandler]
    assert plain == []


def test_no_redirect_refuses_to_build_a_request() -> None:
    request = urllib.request.Request("http://127.0.0.1:8000/x")
    assert NoRedirect().redirect_request(request, None, 302, "x", {}, "http://evil/") is None  # type: ignore[arg-type]


def test_long_requester_is_cut_to_the_protocol_limit() -> None:
    parsed = parse_poll_response({**_EMPTY, "job": _job(requester="x" * 500)})
    assert parsed.job is not None
    assert len(parsed.job.requester) == MAX_REQUESTER_CHARS


@pytest.mark.parametrize(
    ("body", "name"),
    [
        (_error_body("LOCAL_HELPER_NOT_PAIRED"), "LOCAL_HELPER_NOT_PAIRED"),
        (b'{"detail": {"code": 7005}}', None),
        (b'{"detail": "x"}', None),
        (b"[]", None),
        (b"not json", None),
        (b"", None),
    ],
)
def test_error_names_are_read_from_the_detail(body: bytes, name: str | None) -> None:
    assert error_name(body) == name
