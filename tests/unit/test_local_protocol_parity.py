"""小幫手和 Touka 的協議要相同（ADR-0312）：兩邊各存一份，小幫手不能載入 Touka 的程式。"""

from __future__ import annotations

import ast
import base64
import importlib
import inspect
import json
import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError
from src.core.exceptions import ErrorCode
from src.models import local_bridge as bridge_models
from src.models.local_bridge import (
    ACCOUNT_BLOCKED,
    ACCOUNT_UNKNOWN,
    MAX_CONTAINED_NAMES,
    MAX_ERROR_MESSAGE_CHARS,
    MAX_JOB_RESULT_BYTES,
    MAX_LEASE_SECONDS,
    MAX_OPEN_NAME_CHARS,
    MAX_OPEN_PATH_CHARS,
    MAX_PICTURE_RESULT_BYTES,
    MAX_REPORTED_COMMAND_CHARS,
    MAX_REPORTED_ENDED,
    MAX_REPORTED_FOLDERS,
    MAX_REPORTED_PATH_CHARS,
    MAX_REPORTED_RUNS,
    MAX_REQUESTER_CHARS,
    PICTURE_FIELD,
    PICTURES_FIELD,
    PROTOCOL_VERSION,
    SIGNATURE_HEADER,
    UNSAFE_TEXT_PATTERN,
    DecidedByMode,
    DecidedByRun,
    LocalAction,
    LocalDecision,
    LocalEndLease,
    LocalFolderEntry,
    LocalFolderReport,
    LocalHelloRequest,
    LocalHelloResponse,
    LocalJob,
    LocalJobResult,
    LocalLeaseReport,
    LocalLeaseSeen,
    LocalNetworkEntry,
    LocalNetworkReport,
    LocalPollRequest,
    LocalPollResponse,
    LocalRevokeRequest,
    LocalRunDecision,
    LocalRunEnded,
    LocalRunReport,
    LocalRunSeen,
    LocalWorkspaceRequest,
    LocalWorkspaceSeen,
    RevokeChange,
    WorkspaceLease,
    helper_creates_folders,
    helper_reads_account,
    helper_reports_runs,
    helper_runs_commands,
    helper_sets_workspaces,
)
from src.models.local_folder_souls import (
    MAX_SOUL_CHARS,
    MAX_SOULS_PER_FOLDER,
    LocalWorkspaceProgress,
)
from src.services.avatar_service import detect_image
from src.services.local_bridge import (
    CODE_ALREADY_OPEN,
    DECISION_WAIT_SECONDS,
    HELPER_DECISION_MARGIN_SECONDS,
    HELPER_EXECUTION_LIMIT_SECONDS,
    MAX_PENDING_JOBS,
    OPEN_DECISION_SECONDS,
    OPEN_WAIT_SECONDS,
    RUN_DECISION_SECONDS,
    WORKSPACE_DECISION_SECONDS,
    WORKSPACE_OK_CODES,
    WORKSPACE_WAIT_SECONDS,
)
from src.services.local_runs import MAX_OUTPUT_BYTES, OUTPUT_PART_BYTES, STOPPED_IN_HELPER
from src.services.local_workspaces import NOTHING_DONE, _why_not
from src.services.project_images import MAX_PROJECT_IMAGE_BYTES
from src.tools.builtin.local_helper import _HELPER_IS_OLD, PROPOSE_STATUS_NOTE
from src.tools.builtin.schemas import LOCAL_FILES_SCHEMA
from src.tools.contracts import MAX_LOCAL_INPUT_CHARS
from src.utils import local_bridge_signing as touka_signing
from src.utils import local_command
from src.utils.command_preview import READ_CHARS
from src.utils.local_bridge_signing import (
    ACT_REQUEST_OPEN,
    ACT_REQUEST_WORKSPACE,
    ACT_REVOKE,
    DECIDED_BY_MODES,
    DECIDED_BY_OPEN_REQUEST,
)
from src.utils.local_command import MAX_LOCAL_COMMAND_CHARS
from touka_local import __version__ as helper_version
from touka_local import operations, protocol, service
from touka_local.lease import LeaseTold
from touka_local.protocol import (
    DECIDED_BY_RUN,
    OFFER_OUTCOMES,
    OPTIONAL_WORKSPACE_FIELDS,
    OPTIONAL_WORKSPACE_REPORT_FIELDS,
    parse_poll_response,
)
from touka_local.run_report import run_news

from tests.unit.test_local_run_channel_security import ARGS as RUN_ARGS

run_tool_module = importlib.import_module("src.tools.builtin.local_terminal")
_EMPTY_REPLY = {"job": None, "cancelled": [], "host_mount_roots": [], "end_lease": None}
HELPER = Path(__file__).resolve().parents[2] / "ToukaLocal" / "touka_local"
LOCALES = HELPER.parents[1] / "ToukaChat" / "src" / "locales"


def _constants(file_name: str) -> dict[str, object]:
    """用靜態解析讀小幫手的常數，測試不需要把它加進匯入路徑。"""
    tree = ast.parse((HELPER / file_name).read_text(encoding="utf-8"))
    values: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            try:
                values[node.target.id] = _evaluate(node.value, values)
            except ValueError:
                continue
    return values


def _evaluate(node: ast.expr | None, known: dict[str, object]) -> object:
    if isinstance(node, ast.Name) and node.id in known:
        return known[node.id]
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "frozenset":
        return frozenset(ast.literal_eval(node.args[0]))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return _evaluate(node.left, known) * _evaluate(node.right, known)  # type: ignore[operator]
    if node is None:
        raise ValueError
    return ast.literal_eval(node)


def test_version_and_limits_match() -> None:
    helper = _constants("protocol.py")
    assert helper["PROTOCOL_VERSION"] == PROTOCOL_VERSION
    assert helper["MAX_JOB_RESULT_BYTES"] == MAX_JOB_RESULT_BYTES
    assert helper["MAX_ERROR_MESSAGE_CHARS"] == MAX_ERROR_MESSAGE_CHARS
    assert helper["MAX_REQUESTER_CHARS"] == MAX_REQUESTER_CHARS


def test_actions_match() -> None:
    helper = _constants("protocol.py")
    assert (*helper["ACTIONS"], *helper["RUN_ACTIONS"]) == get_args(LocalAction)
    assert helper_runs_commands(helper_version)


def test_both_read_a_command_with_the_same_file() -> None:
    """看不看得懂，兩邊是同一份程式（ADR-0353 PR 6b）：改一邊要一起改。"""
    touka = Path(local_command.__file__).read_bytes().replace(b"\r\n", b"\n")
    assert (HELPER / "local_command.py").read_bytes().replace(b"\r\n", b"\n") == touka


def test_run_fields_and_ways_to_decide_match() -> None:
    helper = _constants("protocol.py")
    assert helper["RUN_FIELDS"] == frozenset(RUN_ARGS)
    assert helper["RUN_DECISION_FIELDS"] == frozenset(LocalRunDecision.model_fields)
    assert get_args(DecidedByRun) == DECIDED_BY_RUN
    assert helper["RUN_CONFIRM"] == touka_signing.ACT_RUN_CONFIRM
    assert _constants("signing.py")["ACT_RUN"] == touka_signing.ACT_RUN


def test_run_limits_match() -> None:
    assert _constants("approval.py")["MAX_DECISION_SECONDS"] == RUN_DECISION_SECONDS
    runs = _constants("runs.py")
    assert runs["MAX_OUTPUT_BYTES"] == MAX_OUTPUT_BYTES
    assert runs["OUTPUT_PART_BYTES"] == OUTPUT_PART_BYTES
    cage = _constants("cage_boot.py")
    assert cage["MAX_COMMAND_CHARS"] == MAX_LOCAL_COMMAND_CHARS
    assert cage["MAX_COMMAND_BYTES"] == MAX_LOCAL_INPUT_CHARS
    # 沒人按之後給的時間，要短到小幫手不會再開視窗
    assert _constants("run_request.py")["MIN_ASK_SECONDS"] > run_tool_module._TOO_SHORT_TO_ASK


def test_every_reason_a_program_stopped_is_explained() -> None:
    """``runs.py`` 裡停下來的原因每一個都有說法；``ended`` 是正常結束。"""
    runs = _constants("runs.py")
    names = ("NOT_STARTED", "STOPPED", "WITHDRAWN", "PAUSED", "FOLDER", "SCREEN", "CROWDED")
    reasons = {runs[name] for name in (*names, "UNWATCHED")}
    assert reasons == set(run_tool_module._STOPPED_BECAUSE)
    assert runs["ENDED"] not in reasons
    assert runs["STOPPED"] == STOPPED_IN_HELPER


def test_the_settings_page_explains_every_reason() -> None:
    """設定頁對每一個停下來、租約結束的原因都有一句話；沒有的只會說「看小幫手主視窗」。"""
    texts = HELPER.parents[1] / "ToukaChat" / "src" / "locales" / "zh-TW" / "translation.json"
    page = json.loads(texts.read_text(encoding="utf-8"))["settings"]["local_helper_tab"]
    assert set(run_tool_module._STOPPED_BECAUSE) <= set(page["runs"]["why"])
    assert set(page["runs"]["by"]) == set(
        get_args(LocalRunSeen.model_fields["decided_by"].annotation)
    )
    lease = _constants("lease.py")
    ends = {value for name, value in lease.items() if name.startswith("REASON_")}
    assert ends | {"other"} == set(page["lease"]["end_by"])
    pauses = ("LEASE_EXPOSED", "LEASE_NO_CONTACT", "LEASE_TOUKA_OLD", "LEASE_ACCOUNT_UNREAD")
    assert {lease[name] for name in pauses} <= set(page["lease"]["why"])


def test_the_settings_page_explains_every_undone_workspace() -> None:
    """確定沒有做的工作區設定，每個代碼都有一句話；沒有的畫面只會說「不確定」（ADR-0384）。"""
    chat = HELPER.parents[1] / "ToukaChat" / "src"
    words = (chat / "components/settings/tabs/local_workspace_words.ts").read_text(encoding="utf-8")
    table = words.split("REASONS: Record<string, string> = {", 1)[1].split("};", 1)[0]
    said = dict(re.findall(r'^    (\w+): "([\w.]+)",$', table, re.M))
    refuse = ast.parse(inspect.getsource(_why_not))
    codes = {
        node.value
        for part in ast.walk(refuse) if isinstance(part, ast.Return)
        for node in ast.walk(part) if isinstance(node, ast.Constant) and node.value
    }  # fmt: skip
    assert len(codes) >= 4
    codes |= NOTHING_DONE | {"workspace_busy", "no_change"}
    assert codes == set(said)
    for language in ("zh-TW", "en"):
        texts = (chat / "locales" / language / "translation.json").read_text(encoding="utf-8")
        page = json.loads(texts)["settings"]["local_helper_tab"]
        for key in said.values():
            text = page
            for part in key.split("."):
                text = text[part]
            assert text


def test_a_program_near_the_screen_is_not_blamed_on_a_locked_screen() -> None:
    """``screen`` 是隔離檢查沒過（``cage_launch.py`` 的 look_again），不是使用者鎖了螢幕。"""
    assert "lock" not in run_tool_module._STOPPED_BECAUSE["screen"]


def test_fields_match() -> None:
    helper = _constants("protocol.py")
    assert helper["POLL_REQUEST_FIELDS"] == frozenset(LocalPollRequest.model_fields)
    always, optional = helper["POLL_RESPONSE_FIELDS"], helper["OPTIONAL_POLL_RESPONSE_FIELDS"]
    assert always | optional == frozenset(LocalPollResponse.model_fields)
    assert not always & optional
    assert helper["JOB_FIELDS"] == frozenset(LocalJob.model_fields)
    assert helper["RESULT_FIELDS"] == frozenset(LocalJobResult.model_fields)


def test_result_statuses_match() -> None:
    status = LocalJobResult.model_fields["status"].annotation
    assert _constants("protocol.py")["RESULT_STATUSES"] == get_args(status)


def test_decision_limit_matches() -> None:
    helper = _constants("approval.py")
    assert helper["MAX_DECISION_SECONDS"] == DECISION_WAIT_SECONDS - HELPER_DECISION_MARGIN_SECONDS


def test_execution_limit_matches() -> None:
    helper = _constants("service.py")
    assert helper["HELPER_EXECUTION_LIMIT_SECONDS"] == HELPER_EXECUTION_LIMIT_SECONDS


def test_thread_cap_matches_the_queue_limit() -> None:
    assert _constants("service.py")["MAX_JOB_THREADS"] == MAX_PENDING_JOBS


def test_every_item_status_is_explained_to_the_agent() -> None:
    """小幫手多一種項目狀態時，給模型的結果說明也要跟著寫，模型才不會亂猜。"""
    labels = _constants("view.py")["_REPORT_LABELS"]
    assert isinstance(labels, tuple)
    assert labels
    for status, _label in labels:
        # 前面不能接著英文字母或底線，not_done＝ 才不會順便算成 done＝
        assert re.search(rf"(?<![a-z_]){status}＝", PROPOSE_STATUS_NOTE), status


def test_decision_fields_and_modes_match() -> None:
    helper = _constants("protocol.py")
    assert helper["DECISION_FIELDS"] == frozenset(LocalDecision.model_fields)
    assert helper["DECIDED_BY_MODES"] == get_args(DecidedByMode)
    assert helper["DECIDED_BY_MODES"] == DECIDED_BY_MODES


def test_open_request_constants_match() -> None:
    """開放請求（ADR-0320）：視窗時間兩邊相同、Touka 等得比較久；章的寫法相同。"""
    helper = _constants("open_request.py")
    assert helper["OPEN_DECISION_SECONDS"] == OPEN_DECISION_SECONDS
    assert OPEN_WAIT_SECONDS > OPEN_DECISION_SECONDS
    assert _constants("protocol.py")["DECIDED_BY_OPEN_REQUEST"] == DECIDED_BY_OPEN_REQUEST
    assert _constants("signing.py")["ACT_REQUEST_OPEN"] == ACT_REQUEST_OPEN
    assert _constants("paths.py")["MAX_REQUEST_PATH_CHARS"] == MAX_OPEN_PATH_CHARS


def test_workspace_settings_match() -> None:
    """一整份工作區設定（ADR-0384）：欄位、上限、視窗時間、章的寫法與兩種成功的說法."""
    helper = _constants("protocol.py")
    # 選填的放錯組，小幫手會把沒帶的整件拒絕，或收下不該有的
    fields = LocalWorkspaceRequest.model_fields.items()
    always = {name for name, field in fields if field.is_required()}
    assert helper["WORKSPACE_FIELDS"] == always | {"souls"}
    assert OPTIONAL_WORKSPACE_FIELDS == {name for name, _ in fields} - always
    assert helper["MAX_WORKSPACE_SOULS"] == MAX_SOULS_PER_FOLDER
    assert helper["MAX_WORKSPACE_SOUL_CHARS"] == MAX_SOUL_CHARS
    seen = LocalWorkspaceSeen.model_fields.items()
    said_always = {name for name, field in seen if field.is_required()}
    assert helper["WORKSPACE_REPORT_FIELDS"] == said_always
    # 說的是租約怎樣了：四種說法兩邊一樣，畫面另外只多「等著」「不確定」（ADR-0398）
    assert OPTIONAL_WORKSPACE_REPORT_FIELDS == {name for name, _ in seen} - said_always
    assert set(OFFER_OUTCOMES) == set(get_args(WorkspaceLease))
    shown = get_args(LocalWorkspaceProgress.model_fields["lease"].annotation)
    told = {value for one in shown for value in get_args(one)}
    assert told == {*OFFER_OUTCOMES, "waiting", "unsure"}
    rules = _constants("workspace.py")
    assert rules["WORKSPACE_DECISION_SECONDS"] == WORKSPACE_DECISION_SECONDS
    assert WORKSPACE_WAIT_SECONDS > WORKSPACE_DECISION_SECONDS
    # 視窗開著多久，寫著的租約就等多久
    assert _constants("lease.py")["OFFER_READ_SECONDS"] == WORKSPACE_DECISION_SECONDS
    assert {rules["ACCEPTED"], rules["NO_CHANGE"]} == WORKSPACE_OK_CODES
    # 小幫手比名單時說的每一種「不行」，Touka 都知道是沒有做
    said = re.findall(r'Refused\("(\w+)"\)', (HELPER / "workspace.py").read_text(encoding="utf-8"))
    assert {"exec_remove_only", "python_only_new", "bad_request"} <= set(said) <= NOTHING_DONE
    assert _constants("signing.py")["ACT_REQUEST_WORKSPACE"] == ACT_REQUEST_WORKSPACE


def test_picture_names_and_limits_match() -> None:
    assert protocol.PICTURES_FIELD == PICTURES_FIELD
    assert protocol.PICTURE_FIELD == PICTURE_FIELD
    assert protocol.MAX_PICTURE_RESULT_BYTES == MAX_PICTURE_RESULT_BYTES
    assert protocol.MAX_PICTURE_BYTES == MAX_PROJECT_IMAGE_BYTES


def test_the_largest_picture_fits_the_picture_limit() -> None:
    raw = bytes(protocol.MAX_PICTURE_BYTES)
    data = {PICTURE_FIELD: base64.b64encode(raw).decode("ascii"), "size": len(raw)}
    sent = protocol.result_payload("ok", data=data)
    assert len(json.dumps(sent)) <= MAX_PICTURE_RESULT_BYTES
    assert LocalJobResult.model_validate(sent).is_one_picture()


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\nx",
        b"\xff\xd8\xff\xe0",
        b"RIFF0000WEBPVP8 ",
        b"RIFF0000WEB",
        b"RIFF",
        b"RIFF0000WAVEfmt ",
        b"GIF89a",
        b"BM",
        b"",
        b"text",
    ],
)
def test_both_sides_agree_on_what_a_picture_is(data: bytes) -> None:
    assert operations._is_picture(data) == (detect_image(data) is not None)


def test_the_words_name_the_real_limits() -> None:
    """改了上限或版本，說給靈魂和人聽的也要一起改。"""
    text = f"{operations.MAX_READ_BYTES // 1024} KB"
    picture = f"{protocol.MAX_PICTURE_BYTES // 1024**2} MB"
    version = ".".join(map(str, bridge_models._PICTURE_HELPER_VERSION))
    too_large = service._MODEL_MESSAGES["read_too_large"]
    assert text in too_large
    assert picture in too_large
    described = LOCAL_FILES_SCHEMA["function"]["description"]
    assert picture in described
    assert version in described
    assert version in _HELPER_IS_OLD
    guide = (HELPER.parent / "README.md").read_text(encoding="utf-8")
    (view_only,) = [line for line in guide.splitlines() if line.startswith("- **只能看**：")]
    assert picture in view_only
    assert version in view_only
    for language in ("zh-TW", "en"):
        words = json.loads(
            (LOCALES / language / "translation.json").read_text(encoding="utf-8")
        )
        shown = words["settings"]["local_helper_tab"]["folders_pictures"]
        assert picture in shown
        assert version in shown
        assert version in words["projects"]["place"]["folders_help"]
        assert version in words["projects"]["place"]["way"]["read_only"]


def test_only_helpers_that_know_workspaces_get_them() -> None:
    assert helper_sets_workspaces(helper_version), "現在這一版小幫手看得懂"
    assert helper_sets_workspaces("0.19.0")
    assert not any(map(helper_sets_workspaces, (None, "0.18.9", "1.0", "e2e", "")))


def test_only_helpers_that_make_folders_are_asked_to() -> None:
    assert helper_creates_folders(helper_version), "現在這一版小幫手會建"
    assert helper_creates_folders("0.20.0")
    assert not any(map(helper_creates_folders, (None, "0.19.9", "1.0", "e2e", "")))


def test_what_a_review_took_for_granted_matches() -> None:
    """審查時不能上網（ADR-0384）：可有可無的那一格、它的值，與小幫手拒絕時的代碼."""
    helper = _constants("protocol.py")
    assert helper["OPTIONAL_RUN_FIELDS"] == {run_tool_module.OFFLINE_FIELD}
    assert helper["RUN_OFFLINE"] == run_tool_module.OFFLINE_YES
    said = (HELPER / "run_jobs.py").read_text(encoding="utf-8")
    assert f'Refused("{run_tool_module.HELPER_SAYS_ONLINE}")' in said


def test_folder_report_matches() -> None:
    """開放名單的回報（ADR-0330）：欄位、上限與不收的字元兩邊相同，小幫手先過濾，整份才不會被拒。"""
    helper = _constants("protocol.py")
    assert helper["FOLDER_REPORT_FIELDS"] == frozenset(LocalFolderReport.model_fields)
    assert helper["FOLDER_ENTRY_FIELDS"] == frozenset(LocalFolderEntry.model_fields)
    assert helper["MAX_REPORTED_FOLDERS"] == MAX_REPORTED_FOLDERS
    assert helper["MAX_REPORTED_PATH_CHARS"] == MAX_REPORTED_PATH_CHARS
    assert helper["MAX_REPORTED_NAME_CHARS"] == MAX_OPEN_NAME_CHARS
    assert helper["UNSAFE_TEXT_PATTERN"] == UNSAFE_TEXT_PATTERN


def test_run_report_matches() -> None:
    """租約與程式的回報（ADR-0353 PR 7a）：欄位與上限兩邊相同，不然整份被拒、設定頁什麼都看不到。"""
    helper = _constants("protocol.py")
    assert helper["RUN_REPORT_FIELDS"] == frozenset(LocalRunReport.model_fields)
    assert helper["RUN_REPORT_LEASE_FIELDS"] == frozenset(LocalLeaseSeen.model_fields)
    assert helper["RUN_SEEN_FIELDS"] == frozenset(LocalRunSeen.model_fields)
    assert helper["RUN_ENDED_FIELDS"] == frozenset(LocalRunEnded.model_fields)
    assert helper["MAX_REPORTED_RUNS"] == MAX_REPORTED_RUNS
    assert helper["MAX_REPORTED_ENDED"] == MAX_REPORTED_ENDED
    assert helper["MAX_REPORTED_COMMAND_CHARS"] == MAX_REPORTED_COMMAND_CHARS == READ_CHARS + 1
    assert _constants("runs.py")["MAX_RUNNING"] == MAX_REPORTED_RUNS


def test_network_report_matches() -> None:
    """能不能上網的回報（ADR-0383）：欄位兩邊相同，不然整份被拒、設定頁一直說不確定。"""
    helper = _constants("protocol.py")
    assert helper["NETWORK_REPORT_FIELDS"] == frozenset(LocalNetworkReport.model_fields)
    assert helper["NETWORK_ENTRY_FIELDS"] == frozenset(LocalNetworkEntry.model_fields)


def test_only_helpers_that_report_are_said_to() -> None:
    assert helper_reports_runs(helper_version), "現在這一版小幫手會回報"
    assert helper_reports_runs("0.18.0")
    assert not any(map(helper_reports_runs, (None, "0.17.9", "1.0", "e2e", "")))


@pytest.mark.parametrize(
    "told",
    [
        LeaseTold("active", "L" * 22, 604_800),
        LeaseTold("paused", "L" * 22, 1, ("account", "exposed"), ("M" * 22, "touka")),
        LeaseTold("none", last_end=("L" * 22, "expired")),
        LeaseTold("unreadable"),
        LeaseTold("unsaved", last_end=("L" * 22, "stopped")),
    ],
    ids=lambda told: told.state,
)
def test_what_the_helper_says_about_the_lease_is_accepted(told: LeaseTold) -> None:
    news = run_news(lease=told, blocked=["run_too_many"], waiting=None, running=[], recent=[])
    head = {"protocol": PROTOCOL_VERSION, "instance": "I" * 22, "revision": 1}
    assert LocalRunReport.model_validate({**head, **news}).lease.state == told.state


@pytest.mark.parametrize(
    "wrong",
    [
        {"state": "active", "id": None},
        {"state": "active", "remaining_seconds": None},
        {"state": "active", "paused": ["account"]},
        {"state": "paused", "paused": []},
        {"state": "none"},
        {"remaining_seconds": 604_801},
        {"remaining_seconds": 0},
        {"state": "ended"},
    ],
    ids=repr,
)
def test_a_lease_that_contradicts_itself_is_refused(wrong: dict[str, object]) -> None:
    good = {
        "state": "active", "id": "L" * 22, "remaining_seconds": 5, "paused": [], "last_end": None,
    }  # fmt: skip
    LocalLeaseSeen.model_validate(good)
    with pytest.raises(ValidationError):
        LocalLeaseSeen.model_validate(good | wrong)


def test_revoke_and_open_answers_match() -> None:
    """設定頁縮小名單（ADR-0330 2b）：欄位、三種改法、章的寫法相同；已開放與包住的回覆也相同。"""
    revoke = _constants("revoke.py")
    assert revoke["REVOKE_CHANGES"] == get_args(RevokeChange)
    names = ("CHANGE_REMOVE", "CHANGE_READ_ONLY", "CHANGE_NO_NETWORK")
    assert {revoke[name] for name in names} == set(get_args(RevokeChange))
    assert _constants("protocol.py")["REVOKE_FIELDS"] == frozenset(LocalRevokeRequest.model_fields)
    assert _constants("signing.py")["ACT_REVOKE"] == ACT_REVOKE
    opening = _constants("open_request.py")
    assert opening["OPEN_ALREADY_OPEN"] == CODE_ALREADY_OPEN
    assert opening["MAX_CONTAINED_NAMES"] == MAX_CONTAINED_NAMES


def test_protocol_five_constants_match() -> None:
    """協議第 5 版：打招呼、租約、結束租約的欄位，章的標籤與標頭，兩邊相同。"""
    helper = _constants("protocol.py")
    signing = _constants("signing.py")
    assert helper["HELLO_REQUEST_FIELDS"] == frozenset(LocalHelloRequest.model_fields)
    assert helper["HELLO_RESPONSE_FIELDS"] == frozenset(LocalHelloResponse.model_fields)
    assert helper["LEASE_FIELDS"] == frozenset(LocalLeaseReport.model_fields)
    assert helper["END_LEASE_FIELDS"] == frozenset(LocalEndLease.model_fields)
    assert helper["MAX_LEASE_SECONDS"] == MAX_LEASE_SECONDS == 7 * 24 * 60 * 60
    assert helper["SIGNATURE_HEADER"] == SIGNATURE_HEADER
    for name in ("ACT_HELLO", "ACT_POLL", "CHANNEL_KEY_LABEL", "KEY_ID_LABEL", "KEY_ID_CHARS"):
        assert signing[name] == getattr(touka_signing, name)


def test_the_account_mark_matches() -> None:
    """帳號標記（ADR-0353 PR 3c-2）：協議版號不變，所以要分得出哪一版小幫手看得懂這個欄位."""
    helper = _constants("protocol.py")
    assert helper["OPTIONAL_POLL_RESPONSE_FIELDS"] == {"account"}
    assert helper["ACCOUNT_BLOCKED"] == ACCOUNT_BLOCKED
    assert helper["ACCOUNT_UNKNOWN"] == ACCOUNT_UNKNOWN
    for value in ("a" * 64, ACCOUNT_BLOCKED, ACCOUNT_UNKNOWN):
        assert LocalPollResponse(account=value).account == value
        assert parse_poll_response({**_EMPTY_REPLY, "account": value}).account == value
    assert helper_reads_account(helper_version), "現在這一版小幫手要收得到標記"


@pytest.mark.parametrize("version", ["0.8.3", "0.8.10", "0.10.0", "1.0.0"])
def test_newer_helpers_read_the_account_mark(version: str) -> None:
    assert helper_reads_account(version)


@pytest.mark.parametrize(
    "version",
    [
        *("0.8.2", "0.8.1", "0.7.9", "0.8", "1.0", "e2e", ""),
        *("v0.8.3", "0.8.3 ", "0.8.3-rc1", "０.８.３"),
    ],
)
def test_older_or_odd_versions_do_not(version: str) -> None:
    """看不懂的版本當成不支援：多送一個欄位，舊的小幫手會整個斷線。"""
    assert not helper_reads_account(version)


def test_the_mismatch_poll_stays_accepted() -> None:
    """版本不同時給 Touka 記錄的那次 poll 只帶這兩欄；Touka 要一直收得下（不能變成 422）。"""
    helper = _constants("protocol.py")
    assert helper["MISMATCH_POLL_FIELDS"] == frozenset({"protocol", "helper_version"})
    required = {
        name for name, field in LocalPollRequest.model_fields.items() if field.is_required()
    }
    assert required == helper["MISMATCH_POLL_FIELDS"]


def test_the_errors_the_helper_reads_exist() -> None:
    helper = _constants("protocol.py")
    names = [
        "ERROR_NOT_PAIRED",
        "ERROR_NEEDS_NEW_PAIRING",
        "ERROR_PAIRING_CHANGED",
    ]
    for name in names:
        assert helper[name] in ErrorCode.__members__
