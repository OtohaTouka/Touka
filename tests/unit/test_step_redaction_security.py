"""子代理步驟的遮罩（ADR-0359 PR 2）：存檔與給畫面之前都經過 ``step_redaction``."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from src.utils import step_redaction as sr
from src.utils.secrets import SecretScanIncompleteError
from src.utils.tool_step_collector import TRUNCATED_NOTE

KEY_TEXT = "sk-" + "a1B2c3D4" * 6


def _step(**fields: Any) -> dict[str, Any]:
    return {"id": "s1", "tool": "read", "status": "success", "textAt": 3, "args": {}, **fields}


@pytest.mark.parametrize(
    "plain",
    ["", "一般的文字", "print('hello')\n" * 20, '{"path": "a.txt", "tokens": 12}', "兩\n行"],
)
def test_plain_text_is_left_alone(plain: str) -> None:
    assert sr.mask_text(plain) == plain


@pytest.mark.parametrize(
    "text",
    [
        f"用 {KEY_TEXT} 登入",
        f"Authorization: Bearer {KEY_TEXT}",
        f'{{"password": "{KEY_TEXT}"}}',
        f"第一行\n第二行 {KEY_TEXT}\n第三行",
    ],
)
def test_keys_in_text_are_masked(text: str) -> None:
    masked = sr.mask_text(text)
    assert KEY_TEXT not in masked
    assert KEY_TEXT[:12] not in masked


def test_values_under_secret_names_are_masked_even_if_they_look_plain() -> None:
    assert "plain-value" not in sr.mask_text('{"password": "plain-value", "path": "a.txt"}')
    assert "a.txt" in sr.mask_text('{"password": "plain-value", "path": "a.txt"}')


@pytest.mark.parametrize("kept", [4, 7, 12, 20, 40])
def test_a_key_cut_in_half_is_masked(kept: int) -> None:
    """截到剩幾個字都一樣：前面的文字留著，半把不留."""
    masked = sr.mask_text("登入用 " + KEY_TEXT[:kept] + TRUNCATED_NOTE)
    assert masked.startswith("登入用 ")
    assert masked.endswith(TRUNCATED_NOTE)
    if kept > 5:  # 5 個字以下認不出是什麼，也拼不回去
        assert KEY_TEXT[:kept] not in masked


@pytest.mark.parametrize("value", ["two words", 'has "quote', "中文 密碼", "ends with \\"])
def test_a_secret_value_whose_closing_quote_was_cut_off_is_masked(value: str) -> None:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    masked = sr.mask_text('{"path": "a.txt", "password": "' + escaped + TRUNCATED_NOTE)
    assert value not in masked
    assert escaped not in masked
    assert "a.txt" in masked


def test_text_that_was_not_cut_keeps_its_last_word() -> None:
    assert sr.mask_text("檔名是 a_long_file_name.txt") == "檔名是 a_long_file_name.txt"


def test_an_unfinished_scan_never_shows_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def _slow(_text: str) -> str:
        raise SecretScanIncompleteError

    monkeypatch.setattr(sr, "mask_found_secrets", _slow)
    assert sr.mask_text("原文") == sr.SCAN_FAILED_NOTE


def test_arguments_and_results_are_masked_at_any_depth() -> None:
    step = _step(
        args={"password": "plain", "headers": [{"Authorization": "x y"}], "note": KEY_TEXT, "n": 3},
        result={"lines": [f"key={KEY_TEXT}", "ok"]},
    )
    before = copy.deepcopy(step)
    masked = sr.mask_step(step)
    text = str(masked)
    assert KEY_TEXT not in text
    assert "plain" not in text
    assert "x y" not in text
    assert masked["args"]["n"] == 3
    assert masked["result"]["lines"][1] == "ok"
    assert step == before  # 還在跑的那一份不動


def test_the_other_fields_stay_as_they_are() -> None:
    step = _step(status="error", blocked=True, errorClass="timeout", finishedAt=5, durationMs=2)
    assert sr.mask_step(step) == step
