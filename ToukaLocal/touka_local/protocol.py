"""和 Touka 之間的資料格式（ADR-0312）。

Touka 端的 ``ToukaProxy/src/models/local_bridge.py`` 是準；這裡另存一份是因為小幫手不能
載入 Touka 的程式。``tests/unit/test_local_protocol_parity.py`` 核對兩邊相同。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterable

PROTOCOL_VERSION: Final = 5
MAX_JOB_RESULT_BYTES: Final = 1024 * 1024
# 看圖（ADR-0399）：Touka 說這個模型看得到圖，才有前一個；回圖時用後一個，值是 base64
PICTURES_FIELD: Final = "pictures"
PICTURE_FIELD: Final = "picture"
MAX_PICTURE_BYTES: Final = 4 * 1024 * 1024
# 只有回圖的那一件用：4 MiB 編成 base64 是 5,592,408 個字，加上外層還有餘
MAX_PICTURE_RESULT_BYTES: Final = 6 * 1024 * 1024
MAX_ERROR_MESSAGE_CHARS: Final = 2000
MAX_CODE_CHARS: Final = 64
MAX_REQUESTER_CHARS: Final = 128

ACTIONS: Final = (
    "list",
    "read",
    "create_folder",
    "create_file",
    "propose",
    "preview",
    "request_open",
    "revoke",
    "request_workspace",
)
# 跑程式的工作（ADR-0353）：Touka 只送給 0.17.0 以上的小幫手，所以不放進上面兩邊相同的那一份
RUN_ACTIONS: Final = ("run", "run_output", "run_stop", "run_presence")
RESULT_STATUSES: Final = ("ok", "refused", "error")
POLL_REQUEST_FIELDS: Final = frozenset({"protocol", "helper_version", "helper_nonce", "lease"})
POLL_RESPONSE_FIELDS: Final = frozenset({"job", "cancelled", "host_mount_roots", "end_lease"})
# 帳號標記（ADR-0353 PR 3c-2）：Touka 只送給 0.8.3 以上的小幫手，更舊的 Touka 不送。
# 是 64 個十六進位字元，或下面兩個字；只拿來比和開租約時同不同
OPTIONAL_POLL_RESPONSE_FIELDS: Final = frozenset({"account"})
ACCOUNT_BLOCKED: Final = "blocked"
ACCOUNT_UNKNOWN: Final = "unknown"
ACCOUNT_MARK: Final = re.compile(r"[0-9a-f]{64}")
# 協議第 5 版：先打招呼（不帶權杖），Touka 用配對鑰匙推導的鑰匙蓋章回來，核對過才送權杖。
# 打招呼的格式永久不變；版本不同時送給 Touka 記錄的 poll 也只帶版號與小幫手版本。
HELLO_REQUEST_FIELDS: Final = frozenset({"protocol", "helper_nonce", "key_id"})
HELLO_RESPONSE_FIELDS: Final = frozenset({"protocol", "proof"})
MISMATCH_POLL_FIELDS: Final = frozenset({"protocol", "helper_version"})
# poll 回覆原文的章放在這個標頭
SIGNATURE_HEADER: Final = "X-Touka-Local-Signature"
LEASE_FIELDS: Final = frozenset({"id", "remaining_seconds"})
END_LEASE_FIELDS: Final = frozenset({"lease_id"})
MAX_LEASE_SECONDS: Final = 7 * 24 * 60 * 60
# 小幫手看得懂的 Touka 錯誤（``detail.code`` 是名稱字串）
ERROR_NOT_PAIRED: Final = "LOCAL_HELPER_NOT_PAIRED"
ERROR_NEEDS_NEW_PAIRING: Final = "LOCAL_HELPER_NEEDS_NEW_PAIRING"
ERROR_PAIRING_CHANGED: Final = "LOCAL_HELPER_PAIRING_CHANGED"
JOB_FIELDS: Final = frozenset({"id", "action", "args", "requester", "decide_within", "decision"})
DECISION_FIELDS: Final = frozenset({"nonce", "digest", "shown", "decided_by", "signature"})
# 照模式的決定只有這三種；在小幫手視窗按的由小幫手自己記
DECIDED_BY_MODES: Final = ("user_card", "auto_review", "yolo")
DECIDED_BY_HELPER_WINDOW: Final = "helper_window"
# 開放請求的章（ADR-0320）：只證明是 Touka 送的，一定跳視窗，不算照模式的決定
DECIDED_BY_OPEN_REQUEST: Final = "owner_request"
RESULT_FIELDS: Final = frozenset({"status", "code", "message", "data"})
# ``run`` 的內容與決定（ADR-0353 PR 4c-1），值全部是字串；Touka 端 PR 6 才接。
# ``input`` 送進那個程式的標準輸入，沒有也要送空的；``reasons`` 是為什麼要人按的代碼
RUN_FIELDS: Final = frozenset(
    {
        "command",
        "input",
        "folder",
        "path",
        "subfolder",
        "lease",
        "account",
        "soul",
        "conversation",
        "reasons",
    }
)
# 有才送：審查員放行時，那個資料夾還不能上網（ADR-0384）。其他多出來的照樣拒絕
OPTIONAL_RUN_FIELDS: Final = frozenset({"offline"})
RUN_OFFLINE: Final = "yes"
RUN_DECISION_FIELDS: Final = frozenset({"nonce", "digest", "decided_by", "signature"})
# 要人在小幫手的視窗按（PR 4d）
DECIDED_BY_HELPER_PROMPT: Final = "helper_prompt"
DECIDED_BY_RUN: Final = ("auto_review", "yolo", DECIDED_BY_HELPER_PROMPT)
# 啟動前向 Touka 確認：回覆本體的用途，也是回覆原文的章的用途。
# 給 PR 6 的約定：Touka 第一次回「要」就把工作標成已啟動，之後一律回「不要」；已經撤回的、已經
# 收到結果的（拒絕也算）也回「不要」。回了「要」之後小幫手仍可能拒絕或啟動失敗，Touka 以回報的
# 結果為準
RUN_CONFIRM: Final = "run_confirm"

JOB_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
NONCE: Final = re.compile(r"[A-Za-z0-9_-]{22}")

# 開放名單回報給 Touka（ADR-0330）：只給配對的人在設定頁看，Touka 只放記憶體
FOLDER_REPORT_FIELDS: Final = frozenset(
    {"protocol", "instance", "revision", "exposed", "folders", "omitted"}
)
FOLDER_ENTRY_FIELDS: Final = frozenset({"name", "path", "writable", "usable", "executable"})
# 可以跑程式的資料夾各自能不能上網（ADR-0383）：和開放名單同一個修改次數，另一個入口
# ``workspace`` 是最後一份人按了同意的工作區設定：工作編號，與還在不在處理（ADR-0384）
NETWORK_REPORT_FIELDS: Final = frozenset(
    {"protocol", "instance", "revision", "folders", "workspace"}
)
WORKSPACE_REPORT_FIELDS: Final = frozenset({"job", "working"})
# 要求順便開租約、而且資料夾有結果了才有（ADR-0398）；上一版的 Touka 不收
OPTIONAL_WORKSPACE_REPORT_FIELDS: Final = frozenset({"lease"})
OFFER_STARTED: Final = "started"
OFFER_PAUSED: Final = "paused"
OFFER_ALREADY: Final = "already"
OFFER_NOT_STARTED: Final = "not_started"
OFFER_OUTCOMES: Final = (OFFER_STARTED, OFFER_PAUSED, OFFER_ALREADY, OFFER_NOT_STARTED)
NETWORK_ENTRY_FIELDS: Final = frozenset({"path", "network"})
# 設定頁縮小名單（ADR-0330 2b）：拿掉、改成只能讀或關掉上網，規則在 revoke.py
REVOKE_FIELDS: Final = frozenset({"name", "path", "change"})
# 一整份工作區設定（ADR-0384），規則在 workspace.py
WORKSPACE_FIELDS: Final = frozenset(
    {"path", "writable", "executable", "network", "python", "souls"}
)
# 名稱只寫這一次：誰碰得到開租約的東西，測試有一份名單
WORKSPACE_START_LEASE: Final = "start_lease"
# 有才送，而且只能是 true：請小幫手先建這個資料夾、順便開始租約（ADR-0398）。
# 其他多出來的照樣拒絕
OPTIONAL_WORKSPACE_FIELDS: Final = frozenset({"create", WORKSPACE_START_LEASE})
MAX_WORKSPACE_SOULS: Final = 500
MAX_WORKSPACE_SOUL_CHARS: Final = 200
MAX_REPORTED_FOLDERS: Final = 64
MAX_REPORTED_PATH_CHARS: Final = 1024
MAX_REPORTED_NAME_CHARS: Final = 300
# 租約與程式現在怎麼樣（ADR-0353 PR 7a）：只給配對的人看，Touka 只放記憶體
RUN_REPORT_FIELDS: Final = frozenset(
    {
        "protocol",
        "instance",
        "revision",
        "lease",
        "blocked",
        "waiting",
        "running",
        "recent",
    }
)
RUN_REPORT_LEASE_FIELDS: Final = frozenset(
    {"state", "id", "remaining_seconds", "paused", "last_end"}
)
RUN_SEEN_FIELDS: Final = frozenset(
    {
        "job",
        "run",
        "soul",
        "conversation",
        "decided_by",
        "folder",
        "subfolder",
        "command",
        "seconds",
        "stopping",
        "starting",
    }
)
RUN_ENDED_FIELDS: Final = frozenset(
    {
        "job",
        "run",
        "soul",
        "conversation",
        "decided_by",
        "folder",
        "subfolder",
        "command",
        "seconds",
        "code",
        "why",
        "ended_seconds_ago",
    }
)
MAX_REPORTED_RUNS: Final = 4
MAX_REPORTED_ENDED: Final = 10
# 比 Touka 給人看的多一個字：切在金鑰中間的，Touka 才知道後面還有、要遮
MAX_REPORTED_COMMAND_CHARS: Final = 4_001
# Touka 不收的字元：控制字元與改變顯示方向的字元（parity 測試核對兩邊相同）
UNSAFE_TEXT_PATTERN: Final = r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
_UNSAFE_TEXT: Final = re.compile(UNSAFE_TEXT_PATTERN)


class ProtocolError(Exception):
    """Touka 送來的內容不是這一版協議認得的。"""


@dataclass(frozen=True)
class Decision:
    """Touka 照模式做的決定和它蓋的章。格式不對時各欄是空字串，核對一定不過。

    ``run`` 的決定沒有 ``shown``（沒有另外給人看的文字），那一欄是空字串。
    """

    nonce: str
    digest: str
    shown: str
    decided_by: str
    signature: str


_UNUSABLE_DECISION: Final = Decision("", "", "", "", "")


@dataclass(frozen=True)
class Job:
    """一件工作。``decision`` 只有照模式決定的搬移、刪除清單才有。"""

    id: str
    action: str
    args: dict[str, Any]
    requester: str
    decide_within: float
    decision: Decision | None = None


@dataclass(frozen=True)
class EndLease:
    """Touka 要小幫手結束租約。

    ``lease_id`` 是 None 時不論哪個租約都結束：現在的 Touka 不送，3b 那一版還會送，所以照收。
    """

    lease_id: str | None


@dataclass(frozen=True)
class PollResponse:
    """一次輪詢的回應。"""

    job: Job | None
    cancelled: tuple[str, ...]
    host_mount_roots: tuple[str, ...]
    end_lease: EndLease | None = None
    # 回覆裡沒有這個欄位（舊的 Touka）是 None
    account: str | None = None


def _text_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ProtocolError
    return tuple(value)


def _parse_decision(value: object, fields: frozenset[str]) -> Decision | None:
    """沒有決定是 None；有但格式不對時當作蓋錯章（搬移、刪除改跳視窗，跑程式拒絕）。"""
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or not all(isinstance(item, str) for item in value.values())
    ):
        return _UNUSABLE_DECISION
    return Decision(**{"shown": "", **value})


def _parse_job(value: object) -> Job:
    if not isinstance(value, dict) or set(value) != JOB_FIELDS:
        raise ProtocolError
    job_id, action, args = value["id"], value["action"], value["args"]
    requester, decide_within = value["requester"], value["decide_within"]
    if (
        not isinstance(job_id, str)
        or JOB_ID.fullmatch(job_id) is None
        or action not in (*ACTIONS, *RUN_ACTIONS)
        or not isinstance(args, dict)
        or not isinstance(requester, str)
        or isinstance(decide_within, bool)
        or not isinstance(decide_within, int | float)
        or not math.isfinite(decide_within)
        or decide_within <= 0
    ):
        raise ProtocolError
    return Job(
        job_id,
        action,
        args,
        requester[:MAX_REQUESTER_CHARS],
        float(decide_within),
        _parse_decision(
            value["decision"], RUN_DECISION_FIELDS if action == "run" else DECISION_FIELDS
        ),
    )


def _parse_end_lease(value: object) -> EndLease | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != END_LEASE_FIELDS:
        raise ProtocolError
    lease_id = value["lease_id"]
    if lease_id is not None and (
        not isinstance(lease_id, str) or NONCE.fullmatch(lease_id) is None
    ):
        raise ProtocolError
    return EndLease(lease_id)


def _parse_account(payload: dict[str, Any]) -> str | None:
    if "account" not in payload:
        return None
    value = payload["account"]
    if not isinstance(value, str) or (
        value not in (ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN) and ACCOUNT_MARK.fullmatch(value) is None
    ):
        raise ProtocolError
    return value


def parse_poll_response(payload: object) -> PollResponse:
    """解析輪詢回應：四個欄位一個都不能少，只多得了 ``account``，其他都拒絕。"""
    if (
        not isinstance(payload, dict)
        or set(payload) - OPTIONAL_POLL_RESPONSE_FIELDS != POLL_RESPONSE_FIELDS
    ):
        raise ProtocolError
    raw_job = payload["job"]
    return PollResponse(
        job=None if raw_job is None else _parse_job(raw_job),
        cancelled=_text_list(payload["cancelled"]),
        host_mount_roots=_text_list(payload["host_mount_roots"]),
        end_lease=_parse_end_lease(payload["end_lease"]),
        account=_parse_account(payload),
    )


def _once_each(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ProtocolError
    return found


def read_json(body: bytes) -> object:
    """解析蓋過章的回覆。同一個鍵出現兩次就不用：兩邊可能各認一個。"""
    try:
        return json.loads(body, object_pairs_hook=_once_each)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError from exc


def run_confirm_request(nonce: str, helper_nonce: str) -> dict[str, Any]:
    """啟動前問 Touka 工作還在不在：``run`` 的一次性號碼，與小幫手這一次的隨機數。"""
    return {"nonce": nonce, "helper_nonce": helper_nonce}


def says_start(body: bytes, *, job_id: str, nonce: str, helper_nonce: str) -> bool:
    """核對過章的回覆是不是對這件工作、這一次問的「要」。其他都當成不要。"""
    try:
        payload = read_json(body)
    except ProtocolError:
        return False
    expected = {"act": RUN_CONFIRM, "job": job_id, **run_confirm_request(nonce, helper_nonce)}
    return (
        isinstance(payload, dict)
        and payload.get("start") is True
        and payload == {**expected, "start": True}
    )


def parse_hello_response(payload: object) -> tuple[int, str]:
    """打招呼的回應：Touka 的版號與章。格式不對就不是 Touka。"""
    if not isinstance(payload, dict) or set(payload) != HELLO_RESPONSE_FIELDS:
        raise ProtocolError
    protocol, proof = payload["protocol"], payload["proof"]
    if isinstance(protocol, bool) or not isinstance(protocol, int) or not isinstance(proof, str):
        raise ProtocolError
    return protocol, proof


def hello_request(nonce: str, key_id: str) -> dict[str, Any]:
    """打招呼要帶的內容：版號、這次的隨機數、鑰匙編號。不帶權杖。"""
    return {"protocol": PROTOCOL_VERSION, "helper_nonce": nonce, "key_id": key_id}


def poll_request(
    helper_version: str, *, nonce: str, lease: tuple[str, int] | None
) -> dict[str, Any]:
    """輪詢要帶的內容。租約只送剩下秒數，Touka 用自己的時鐘算（WSL2 的時鐘會漂）。"""
    reported = None
    if lease is not None:
        lease_id, remaining = lease
        reported = {
            "id": lease_id,
            "remaining_seconds": max(1, min(int(remaining), MAX_LEASE_SECONDS)),
        }
    return {
        "protocol": PROTOCOL_VERSION,
        "helper_version": helper_version,
        "helper_nonce": nonce,
        "lease": reported,
    }


def mismatch_poll_request(helper_version: str) -> dict[str, Any]:
    """版本不同時，讓 Touka 記下「小幫手比較舊」的那次 poll。格式永久不變。"""
    return {"protocol": PROTOCOL_VERSION, "helper_version": helper_version}


def error_name(body: bytes) -> str | None:
    """Touka 錯誤回應裡的錯誤名稱（``detail.code``）。讀不出來就是 None。"""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    code = detail.get("code") if isinstance(detail, dict) else None
    return code if isinstance(code, str) else None


def result_payload(
    status: str,
    *,
    code: str | None = None,
    message: str | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """組回報的內容，長度超過協議上限的不送出去。"""
    payload = {
        "status": status,
        "code": None if code is None else code[:MAX_CODE_CHARS],
        "message": None if message is None else message[:MAX_ERROR_MESSAGE_CHARS],
        "data": data,
    }
    limit = MAX_PICTURE_RESULT_BYTES if PICTURE_FIELD in (data or {}) else MAX_JOB_RESULT_BYTES
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > limit:
        return {
            "status": "error",
            "code": "result_too_large",
            "message": "The result was too large to send back.",
            "data": None,
        }
    return payload


def is_reportable_text(text: str, limit: int) -> bool:
    """Touka 收得下：長度在上限內、沒有不收的字元，也沒有單獨的代理字元（UTF-8 編不出來）。"""
    return (
        1 <= len(text) <= limit
        and _UNSAFE_TEXT.search(text) is None
        and not any(0xD800 <= ord(c) <= 0xDFFF for c in text)
    )


def folder_report(
    *,
    instance: str,
    revision: int,
    exposed: bool,
    folders: Iterable[tuple[str, str, bool, bool, bool]],
) -> dict[str, Any]:
    """開放名單的回報。Touka 不收的與超過上限的不送，只算個數，整份才不會被拒。"""
    entries: list[dict[str, Any]] = []
    omitted = 0
    for name, path, writable, usable, executable in folders:
        if (
            len(entries) >= MAX_REPORTED_FOLDERS
            or not is_reportable_text(name, MAX_REPORTED_NAME_CHARS)
            or not is_reportable_text(path, MAX_REPORTED_PATH_CHARS)
        ):
            omitted += 1
            continue
        entries.append(
            {
                "name": name,
                "path": path,
                "writable": writable,
                "usable": usable,
                "executable": executable,
            }
        )
    return {
        "protocol": PROTOCOL_VERSION,
        "instance": instance,
        "revision": revision,
        "exposed": exposed,
        "folders": entries,
        "omitted": omitted,
    }


def network_report(
    *,
    instance: str,
    revision: int,
    folders: Iterable[tuple[str, bool]],
    workspace: dict[str, Any] | None,
) -> dict[str, Any]:
    """每個可以跑程式的資料夾能不能上網。Touka 不收的不送：它那邊就是「不確定」。"""
    entries = [
        {"path": path, "network": network}
        for path, network in folders
        if is_reportable_text(path, MAX_REPORTED_PATH_CHARS)
    ]
    return {
        "protocol": PROTOCOL_VERSION,
        "instance": instance,
        "revision": revision,
        "folders": entries[:MAX_REPORTED_FOLDERS],
        "workspace": workspace,
    }
