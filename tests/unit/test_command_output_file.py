"""指令輸出存成檔案的純函式（第 22 項 E2）：檔名、頭尾截斷、檔頭、指紋、刪舊檔、把位置附到結果上.

靈魂跑測試要留證據時，叫 Touka 把那次指令的完整輸出存成檔案，證據不經過模型的手。這裡只測不碰
磁碟的部分；寫檔、刪舊檔與子代理的去處在 ``test_command_output_save.py``。
"""

from __future__ import annotations

import hashlib
import json

import pytest
from src.services import tool_errors
from src.utils import command_output_file as cof
from src.utils.tool_outcome import (
    TERMINAL_EXIT_CODE,
    result_counts_as_success,
    unstructured_failure,
)

_EPOCH = 1_796_110_200.0  # 2026-12-01 07:30:00 UTC


# --- 檔名 ------------------------------------------------------------------


def test_the_file_name_is_utc_time_then_the_execution_id():
    assert cof.saved_file_name(_EPOCH, "ab12cd34") == "20261201T073000Z-ab12cd34.txt"


def test_a_subagent_tag_goes_after_the_execution_id_so_names_still_sort_by_time():
    early = cof.saved_file_name(_EPOCH, "ffffffff", "0123abcd")
    late = cof.saved_file_name(_EPOCH + 1, "00000000")
    assert early == "20261201T073000Z-ffffffff-sub0123abcd.txt"
    assert sorted([late, early]) == [early, late]


@pytest.mark.parametrize(
    "name",
    [
        "20261201T073000Z-ab12cd34.txt",
        "20261201T073000Z-ab12cd34-sub0123abcd.txt",
    ],
)
def test_touka_names_are_recognised(name: str):
    assert cof.is_saved_file_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "report.txt",
        "20261201T073000Z-ab12cd34.txt.bak",
        "20261201T073000Z-AB12CD34.txt",
        "20261201T073000Z-ab12cd34-subzz.txt",
        "../20261201T073000Z-ab12cd34.txt",
        "20261201T073000Z-ab12cd34.TXT",
    ],
)
def test_other_names_are_not_touka_files(name: str):
    assert not cof.is_saved_file_name(name)


@pytest.mark.parametrize("bad", ["", "ab12cd3", "../../x", "AB12CD34", "ab12cd34\n"])
def test_a_bad_execution_id_is_refused(bad: str):
    with pytest.raises(ValueError):
        cof.saved_file_name(_EPOCH, bad)


@pytest.mark.parametrize("bad", ["sub1", "../x", "0123ABCD"])
def test_a_bad_subagent_tag_is_refused(bad: str):
    with pytest.raises(ValueError):
        cof.saved_file_name(_EPOCH, "ab12cd34", bad)


def test_the_subagent_tag_comes_from_the_server_made_subagent_id():
    assert cof.subagent_tag("__SUBAGENT_0123abcd__") == "0123abcd"
    assert cof.subagent_tag("Touka") is None
    assert cof.subagent_tag("__SUBAGENT_../x__") is None


# --- 頭尾截斷 ----------------------------------------------------------------


def test_output_under_the_cap_is_kept_as_is():
    data = b"line\r\n" * 10
    assert cof.fit_output(data) == (data, 0)


def test_output_over_the_cap_keeps_the_head_and_the_tail_and_says_what_was_left_out():
    head = b"H" * cof.SAVED_HEAD_BYTES
    middle = b"M" * 1000
    tail = b"T" * (cof.MAX_SAVED_OUTPUT_BYTES - cof.SAVED_HEAD_BYTES)
    body, omitted = cof.fit_output(head + middle + tail)
    assert omitted == 1000
    assert body.startswith(head)
    assert body.endswith(tail)
    assert b"M" not in body
    assert b"1000 bytes omitted" in body


def test_the_cut_never_splits_a_character():
    # 三位元組的中文字跨在兩個切點上
    head = b"a" * (cof.SAVED_HEAD_BYTES - 1) + "中".encode()
    tail = "文".encode() + b"b" * (cof.MAX_SAVED_OUTPUT_BYTES - cof.SAVED_HEAD_BYTES - 1)
    body, omitted = cof.fit_output(head + b"x" * 7 + tail)
    body.decode("utf-8")  # 切在字元邊界上才解得開
    assert omitted > 0
    assert body.count("中".encode()) + body.count("文".encode()) <= 2


# --- 檔頭與指紋 --------------------------------------------------------------


def test_the_file_has_a_header_and_the_output_bytes_unchanged():
    output = "第一行\r\nsecond\n"
    data = cof.build_saved_file(
        command='pytest -q "a b"\nrm x',
        exit_code=1,
        stopped=False,
        started_at=_EPOCH,
        finished_at=_EPOCH + 2.5,
        output=output,
    )
    header, _, body = data.partition(cof.OUTPUT_MARKER.encode())
    assert body == output.encode()  # 換行照原樣（不轉換）
    text = header.decode()
    # 指令裡的換行不會斷開檔頭
    assert json.dumps('pytest -q "a b"\nrm x', ensure_ascii=False) in text
    assert "exit_code: 1" in text
    assert "2026-12-01T15:30:00+08:00" in text
    assert "2026-12-01T15:30:02.500000+08:00" in text


def test_a_stopped_command_says_so():
    data = cof.build_saved_file(
        command="sleep 100", exit_code=None, stopped=True,
        started_at=_EPOCH, finished_at=_EPOCH, output="partial",
    )
    assert b"exit_code: stopped (output so far)" in data


def test_the_fingerprint_is_the_sha256_of_the_file_bytes():
    data = b"abc\r\n"
    assert cof.sha256_hex(data) == hashlib.sha256(data).hexdigest()


# --- 刪舊檔 ------------------------------------------------------------------


def _names(count: int) -> list[str]:
    return [cof.saved_file_name(_EPOCH + i, f"{i:08x}") for i in range(count)]


def test_only_the_oldest_touka_files_beyond_the_limit_are_removed():
    names = _names(cof.MAX_SAVED_OUTPUT_FILES + 2)
    others = ["notes.txt", "20261201T073000Z-zz.txt"]
    gone = cof.names_to_remove([*reversed(names), *others])
    assert gone == names[:2]


def test_nothing_is_removed_at_the_limit():
    assert cof.names_to_remove(_names(cof.MAX_SAVED_OUTPUT_FILES)) == []


# --- 附到結果上 --------------------------------------------------------------

_SAVED = cof.SavedOutput(
    path="outputs/commands/20261201T073000Z-ab12cd34.txt", size=42, sha256="a" * 64
)
_MARKDOWN = (
    "<details>\n<summary>🖥️ ❌ bash: `pytest` (exit 1, 5ms)</summary>\n\n"
    "```\n[EXIT_CODE: 1]\nError: boom\n```\n\n</details>"
)


def test_a_markdown_result_gets_the_saved_line_first_and_its_outcome_is_unchanged():
    out = cof.attach_save_note(_MARKDOWN, _SAVED)
    first, _, rest = out.partition("\n")
    assert rest == _MARKDOWN
    assert _SAVED.path in first and "42 bytes" in first and "sha256 " + "a" * 64 in first
    assert not first.startswith(("Error:", "❌"))
    assert TERMINAL_EXIT_CODE.search(out).group(1) == "1"
    for name in ("execute_command", "get_command_result"):
        assert result_counts_as_success(name, out) == result_counts_as_success(name, _MARKDOWN)
        assert unstructured_failure(name, out) == unstructured_failure(name, _MARKDOWN)


def test_a_json_result_gets_a_field_before_the_preview_and_stays_structured():
    success = tool_errors.build_tool_success(
        "Command stopped by request: sleep 100", preview="x" * 5000, execution_id="ab12cd34"
    )
    out = cof.attach_save_note(success, _SAVED)
    assert tool_errors.is_tool_success(out) and tool_errors.is_structured_payload(out)
    payload = json.loads(out)
    assert list(payload)[:3] == ["ok", "message", "saved_output"]
    assert payload["saved_output"] == {"path": _SAVED.path, "bytes": 42, "sha256": "a" * 64}
    assert _SAVED.path in out[:2000]  # 對話存檔只留前 2,000 字也看得到
    assert payload["preview"] == "x" * 5000


def test_a_json_error_keeps_its_error_class_first():
    error = tool_errors.build_tool_error(
        tool_errors.PERMISSION_DENIED, "Command was stopped", suggestion="s", reason="r"
    )
    out = cof.attach_save_note(error, _SAVED)
    assert tool_errors.is_tool_error(out)
    assert list(json.loads(out))[:3] == ["error_class", "message", "saved_output"]


def test_a_note_that_nothing_was_saved_is_attached_the_same_way():
    note = cof.NotSaved("the dispatching agent is not a soul")
    out = cof.attach_save_note(_MARKDOWN, note)
    assert out.startswith("Output not saved: the dispatching agent is not a soul\n")
    assert not out.startswith(("Error:", "❌"))
    payload = json.loads(cof.attach_save_note(tool_errors.build_tool_success("m"), note))
    assert payload["saved_output"] == {"not_saved": "the dispatching agent is not a soul"}
