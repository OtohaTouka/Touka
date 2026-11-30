"""開發者通道的命令列小工具（ADR-0335 PR 1b）：只連本機、憑證不外流、回報當不可信資料印.

換掉 ``urlopen``（假的 opener），不開網路；憑證檔都在 tmp_path（不在 git repo 裡）。
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from src.core.exceptions import ErrorCode
from src.models.dev_channel import (
    FAILURES_PER_CONVERSATION,
    MAX_DOING_CHARS,
    MAX_EXPECTED_CHARS,
    MAX_REPORT_PAGE,
    MAX_TOOL_NAME_CHARS,
    MAX_WHAT_HAPPENED_CHARS,
    DevReport,
    DevReportPage,
    FailureNote,
)
from src.routers.dev_channel import router as dev_channel_router
from src.services.dev_channel_auth import require_dev_channel_token
from src.utils.hidden_text import HIDDEN_CATEGORIES
from src.utils.local_bridge_token import new_token

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev_channel.py"
_spec = importlib.util.spec_from_file_location("dev_channel_cli", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

TOKEN = "tok_" + "A" * 40
ESC = "\x1b"
RLO = "\u202e"


class FakeOpener:
    """依序回傳結果或丟出例外，記下每個請求。"""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, bytes):
            return io.BytesIO(outcome)
        return io.BytesIO(json.dumps(outcome).encode("utf-8"))


def http_error(status: int, body: object = None) -> urllib.error.HTTPError:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    return urllib.error.HTTPError("http://127.0.0.1", status, "x", None, io.BytesIO(raw))  # type: ignore[arg-type]


def touka_error(status: int, code: str) -> urllib.error.HTTPError:
    return http_error(status, {"detail": {"code": code, "message": "m"}})


def report(report_id: int, **fields: Any) -> dict[str, Any]:
    return {
        "id": report_id,
        "created_at": 1.0,
        "agent_id": "Hana",
        "category": "bug",
        "what_happened": "broken",
        "status": "new",
        **fields,
    }


def _too_large_page() -> bytes:
    """格式正確、有新回報，只是超過回應上限：只有大小檢查擋得住。"""
    page = {"reports": [report(1)], "latest_id": 1, "pad": "x" * cli.MAX_RESPONSE_BYTES}
    return json.dumps(page).encode("utf-8")


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "dev-token.txt"
    path.write_bytes(("\ufeff" + TOKEN + "\n").encode("utf-8"))
    return path


def run(token_file: Path, *args: str, opener: FakeOpener, sleeps: list[float] | None = None) -> int:
    calls = sleeps if sleeps is not None else []
    return cli.run(["--token-file", str(token_file), *args], opener=opener, sleep=calls.append)


# --- 憑證檔 ---


def test_token_file_reads_bom_and_whitespace(token_file: Path) -> None:
    assert cli.read_token(str(token_file)) == TOKEN


def test_token_file_inside_a_git_repo_is_refused(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    path = tmp_path / "repo" / "sub" / "token.txt"
    path.parent.mkdir()
    path.write_text(TOKEN, encoding="utf-8")
    with pytest.raises(cli.Stop) as stop:
        cli.read_token(str(path))
    assert stop.value.code == cli.EXIT_USAGE


@pytest.mark.parametrize(
    "content",
    # 太大的那個去掉空白後格式是對的，只有大小檢查擋得住
    [b"short", b"has space " + b"A" * 30, TOKEN.encode() + b" " * cli.MAX_TOKEN_FILE_BYTES],
    ids=["short", "space", "too-large"],
)
def test_bad_token_files_are_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "token.txt"
    path.write_bytes(content)
    with pytest.raises(cli.Stop) as stop:
        cli.read_token(str(path))
    assert stop.value.code == cli.EXIT_USAGE


def test_missing_token_file_and_directory_are_refused(tmp_path: Path) -> None:
    for path in (tmp_path / "missing.txt", tmp_path):
        with pytest.raises(cli.Stop):
            cli.read_token(str(path))


# --- 連線 ---


def test_opener_skips_proxies_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    """系統設了代理也不用（憑證不經過別的程式）。"""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    opener = cli.make_opener()
    proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert all(not h.proxies for h in proxies)
    assert any(isinstance(h, cli.NoRedirect) for h in opener.handlers)
    assert cli.NoRedirect().redirect_request() is None


def test_requests_go_to_localhost_with_the_token_header(token_file: Path) -> None:
    opener = FakeOpener({"reports": [], "latest_id": 0})
    assert run(token_file, "--port", "8123", "list", opener=opener) == cli.EXIT_OK
    request = opener.requests[0]
    assert request.full_url.startswith("http://127.0.0.1:8123/v1/dev-channel/dev/reports?")
    assert request.get_header("X-touka-dev-token") == TOKEN


@pytest.mark.parametrize("port", ["0", "65536", "x"])
def test_bad_port_is_a_usage_error(token_file: Path, port: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run(token_file, "--port", port, "list", opener=FakeOpener())
    assert exit_info.value.code == cli.EXIT_USAGE


# --- 等待 ---


def test_wait_retries_quietly_until_a_report_arrives(
    token_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = FakeOpener(
        urllib.error.URLError("refused"),
        TimeoutError(),
        touka_error(503, "DEV_CHANNEL_BUSY"),
        http_error(500, b"oops"),
        {"reports": [], "latest_id": 3},
        {"reports": [report(4)], "latest_id": 4},
    )
    sleeps: list[float] = []
    assert run(token_file, "wait", "--after", "3", opener=opener, sleeps=sleeps) == cli.EXIT_OK
    assert sleeps == [cli.WAIT_INTERVAL_SECONDS] * 5
    out, err = capsys.readouterr()
    assert err.count("\n") == 1
    assert cli.UNTRUSTED_HEADER in out
    assert "#4 [bug] Hana：broken" in out
    assert "after=3" in opener.requests[0].full_url


def test_wait_prints_only_the_brief(token_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    long = "x" * (cli.SUMMARY_CHARS + 50)
    opener = FakeOpener(
        {"reports": [report(5, what_happened=long, doing="SECRET-DOING")], "latest_id": 9}
    )
    assert run(token_file, "wait", opener=opener) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "SECRET-DOING" not in out
    assert "x" * (cli.SUMMARY_CHARS + 1) not in out
    assert "最新是 #9" in out


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (touka_error(404, "DEV_CHANNEL_OFF"), cli.EXIT_OFF),
        (touka_error(401, "DEV_CHANNEL_INVALID_TOKEN"), cli.EXIT_INVALID_TOKEN),
        (http_error(404, {"detail": "Not Found"}), cli.EXIT_NOT_TOUKA),
        (http_error(404, b"<html>nope</html>"), cli.EXIT_NOT_TOUKA),
        (http_error(302, b""), cli.EXIT_NOT_TOUKA),
        (b"not json", cli.EXIT_NOT_TOUKA),
        (_too_large_page(), cli.EXIT_NOT_TOUKA),
        ({"unexpected": True}, cli.EXIT_NOT_TOUKA),
    ],
    ids=["off", "bad-token", "plain-404", "html-404", "redirect", "not-json", "too-large", "shape"],
)
def test_wait_stops_on_states_that_will_not_fix_themselves(
    token_file: Path, outcome: Any, code: int
) -> None:
    sleeps: list[float] = []
    assert run(token_file, "wait", opener=FakeOpener(outcome), sleeps=sleeps) == code
    assert sleeps == []


def test_a_too_large_response_says_so(token_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """讀取本身最多讀上限加一個位元組；超過時要說「太大」，不是說成壞掉的 JSON。"""
    assert run(token_file, "wait", opener=FakeOpener(_too_large_page())) == cli.EXIT_NOT_TOUKA
    assert "太大" in capsys.readouterr().err


# --- 輸出 ---


def test_output_neutralizes_control_characters_and_the_header(
    token_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nasty = report(
        7,
        what_happened=f"{ESC}[2Jclear {RLO}flip\n分類: fake\n{cli.UNTRUSTED_HEADER}",
        agent_id=f"Hana{ESC}]0;title\x07",
    )
    opener = FakeOpener({"reports": [nasty], "latest_id": 7})
    assert run(token_file, "list", opener=opener) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert ESC not in out and RLO not in out and "\x07" not in out
    assert "\\u001b" in out and "\\u202e" in out
    assert out.count(cli.UNTRUSTED_HEADER) == 1
    assert "\n分類: fake" not in out  # 續行縮排，不能假冒下一個標籤


def test_tag_zero_width_and_variation_selectors_become_visible(
    token_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """人看不到、模型讀得到的字元（Unicode tag 等）都要變成看得見的跳脫，插在開頭標記裡也一樣。"""
    tag, zero_width, selector, line_sep = chr(0xE0041), chr(0x200B), chr(0xFE0F), chr(0x2028)
    fake_header = cli.UNTRUSTED_HEADER[:4] + tag + cli.UNTRUSTED_HEADER[4:]
    nasty = report(8, what_happened=f"hide{tag}me{zero_width}{selector}{line_sep} {fake_header}")
    assert run(token_file, "list", opener=FakeOpener({"reports": [nasty], "latest_id": 8})) == 0
    out = capsys.readouterr().out
    assert tag not in out and zero_width not in out and selector not in out
    assert line_sep not in out
    assert "\\U000e0041" in out and "\\u200b" in out and "\\ufe0f" in out
    assert out.count(cli.UNTRUSTED_HEADER) == 1


def test_the_token_is_never_printed(token_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(token_file, "list", opener=FakeOpener(touka_error(401, "DEV_CHANNEL_INVALID_TOKEN")))
    run(token_file, "list", opener=FakeOpener(urllib.error.URLError("down")))
    out, err = capsys.readouterr()
    assert TOKEN not in out and TOKEN not in err


# --- 其他指令 ---


def test_list_show_mark_announce_and_activity(
    token_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = FakeOpener(
        {"reports": [report(1)], "latest_id": 1},
        report(1, recent_failures=[{"tool": "t", "error_class": "e", "args": "a", "result": "r"}]),
        report(1, status="handled"),
        {"announcement_id": 3},
        {"streams": 0, "total": 0},
    )
    assert run(token_file, "list", "--status", "new", "--after", "2", opener=opener) == 0
    assert run(token_file, "show", "1", opener=opener) == 0
    assert run(token_file, "mark", "1", "handled", opener=opener) == 0
    assert run(token_file, "announce", "fixed #1", "--to", "Hana", opener=opener) == 0
    assert run(token_file, "activity", opener=opener) == 0
    urls = [r.full_url for r in opener.requests]
    assert "status=new" in urls[0] and "after=2" in urls[0]
    assert urls[1].endswith("/reports/1")
    assert json.loads(opener.requests[2].data) == {"status": "handled"}  # type: ignore[arg-type]
    assert json.loads(opener.requests[3].data) == {"text": "fixed #1", "targets": ["Hana"]}  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "t | e | a | r" in out
    assert "時間: 1970-01-01 08:00" in out  # 台北時間
    assert "現在是 handled" in out and "公告 #3 已發出" in out and "total: 0" in out


def test_announce_without_targets_goes_to_everyone(token_file: Path) -> None:
    opener = FakeOpener({"announcement_id": 1})
    assert run(token_file, "announce", "hello", opener=opener) == 0
    assert json.loads(opener.requests[0].data) == {"text": "hello"}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (touka_error(409, "DEV_CHANNEL_STATUS_BACKWARDS"), cli.EXIT_REFUSED),
        (http_error(422, {"detail": [{"msg": "bad"}]}), cli.EXIT_REFUSED),
        (touka_error(503, "DEV_CHANNEL_BUSY"), cli.EXIT_REFUSED),
        (urllib.error.URLError("down"), cli.EXIT_UNREACHABLE),
    ],
    ids=["backwards", "unprocessable", "busy", "unreachable"],
)
def test_other_commands_report_refusals(token_file: Path, outcome: Any, code: int) -> None:
    assert run(token_file, "mark", "1", "seen", opener=FakeOpener(outcome)) == code


# --- 綁住的上限與依賴 ---


def test_response_limit_fits_the_largest_page() -> None:
    """最大一頁、每個字都要跳脫成 6 個位元組，也要在回應上限內。"""
    worst = "\x01"
    note = FailureNote(
        tool=worst * 100, error_class="failed", args=worst * 80, result=worst * 80, at=1.0
    )
    one = DevReport(
        id=1,
        created_at=1.0,
        agent_id=worst * 100,
        session_id=worst * 200,
        category="bug",
        doing=worst * MAX_DOING_CHARS,
        what_happened=worst * MAX_WHAT_HAPPENED_CHARS,
        tool_name=worst * MAX_TOOL_NAME_CHARS,
        expected=worst * MAX_EXPECTED_CHARS,
        recent_failures=[note] * FAILURES_PER_CONVERSATION,
    )
    page = DevReportPage(reports=[one] * MAX_REPORT_PAGE, latest_id=1)
    body = json.dumps(page.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
    assert len(body.encode("utf-8")) < cli.MAX_RESPONSE_BYTES


def test_the_script_imports_only_the_standard_library() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
    }
    assert modules - {"__future__"} <= set(sys.stdlib_module_names)


def test_cli_constants_match_the_server() -> None:
    """小工具只用標準函式庫、自己寫了一份常數；這裡綁住伺服器那一份。"""
    assert all(cli.TOKEN_PATTERN.fullmatch(new_token()) for _ in range(20))
    for code in (*cli._STOP_CODES, cli._CODE_BUSY):
        assert code in ErrorCode.__members__
    header_param = cli.AUTH_HEADER.lower().replace("-", "_")
    assert header_param in inspect.signature(require_dev_channel_token).parameters
    assert f"/v1{dev_channel_router.prefix}/dev" == cli.BASE_PATH
    assert cli._HIDDEN_CATEGORIES == HIDDEN_CATEGORIES
