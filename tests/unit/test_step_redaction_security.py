"""子代理步驟的遮罩（ADR-0359 PR 2）：存檔與給畫面之前都經過 ``step_redaction``."""

from __future__ import annotations

import copy
import itertools
import json
import random
from typing import Any

import pytest
from src.utils import step_redaction as sr
from src.utils.secrets import MASK, PRIVATE_KEY_TO_END, SecretScanIncompleteError
from src.utils.time_utils import get_monotonic_ms
from src.utils.tool_step_collector import TRUNCATED_NOTE
from src.utils.turn_notices import MAX_NOTICE_CHARS, stored_notice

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


def test_a_value_with_a_key_in_the_middle_is_masked_to_its_end() -> None:
    """兩種樣式疊在一起時遮到比較遠的那個結尾."""
    text = '"password": "x Bearer abcdefghijklmnop hunter2", "b": "後面"'
    assert sr.mask_text(text) == f'"password": "{MASK}", "b": "後面"'


def test_a_private_key_is_hidden_to_the_end_with_a_note() -> None:
    text = "PRIVATE_KEY=-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----\n後面"
    assert sr.mask_text("前面 " + text) == f"前面 PRIVATE_KEY={PRIVATE_KEY_TO_END}"
    # 後面還有別的要遮時，說明照樣留著
    both = sr.mask_text(text + 'password = "hunter2"')
    assert both == f"PRIVATE_KEY={PRIVATE_KEY_TO_END}"


def test_a_value_whose_line_was_cut_before_the_closing_quote_is_masked() -> None:
    """grep 遇到很長的行只留關鍵字附近，收尾的引號不見了."""
    masked = sr.mask_text('settings.py:12: ... JWT_SIGNING_SECRET = "0123456789abcdef...\nnext = 1')
    assert "0123456789abcdef" not in masked
    assert masked.endswith("\nnext = 1")


def test_every_cut_is_handled_not_only_the_last_one() -> None:
    """參數太多時整組收成一個 JSON 字串，前面每個值各自截過."""
    half = KEY_TEXT[:40]
    text = json.dumps({"a": half + TRUNCATED_NOTE, "b": "尾巴", "c": "x"}, ensure_ascii=False)
    masked = sr.mask_text(text[:-4] + TRUNCATED_NOTE)
    assert half not in masked
    assert "尾巴" in masked


def test_a_cut_value_that_is_not_secret_keeps_its_text() -> None:
    masked = sr.mask_text('{"content": "第一行 說明' + TRUNCATED_NOTE)
    assert masked == '{"content": "第一行 說明' + TRUNCATED_NOTE


def _nested(value: Any, depth: int) -> str:
    for _ in range(depth):
        value = {"ok": True, "preview": json.dumps(value, ensure_ascii=False)}
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize("depth", [0, 1, 2])
@pytest.mark.parametrize("value", ["hunter2-plain", 'has "quote"', "two words"])
def test_a_password_inside_a_json_string_is_masked(depth: int, value: str) -> None:
    """改檔工具的結果是 JSON，檔案內容在裡面再跳脫一層（審查時實測漏掉的）."""
    masked = sr.mask_text(_nested({"password": value, "path": "a.txt"}, depth))
    for word in value.replace('"', " ").split():  # 引號後面的也不能漏
        assert word not in masked
    assert "a.txt" in masked


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("  1\tDB_PASSWORD=hunter2 # 資料庫", "# 資料庫"),
        (json.dumps({"preview": "A=1\nDB_PASSWORD=hunter2\nB=ok-b"}), "ok-b"),
        ("password = 'hunter2'\nname = 'ok'", "name = 'ok'"),
        ('password: "hunter2"', "password"),
        ('password = "hunter2' + TRUNCATED_NOTE, TRUNCATED_NOTE),
        ("{'password': 'hunter2', 'path': 'a.txt'}", "a.txt"),
        ("postgres://user:hunter2@host/db", "@host/db"),
    ],
)
def test_other_ways_of_writing_a_password_are_masked(text: str, kept: str) -> None:
    masked = sr.mask_text(text)
    assert "hunter2" not in masked
    assert kept in masked


# 遮罩的整類問題是「一個寫法認錯，後面真的值就露出來」：每種寫法放在每種前文後面、包 0～2 層 JSON
STYLES = [
    '"password": "{}"',
    "'password': '{}'",
    '"password": "{}", "path": "ok"',
    'password = "{}"',
    "password: '{}'",
    'password: str = "{}"',
    'password := "{}"',
    'password = b"{}"',
    'password = """{}"""',
    'os.environ["API_KEY"] = "{}"',
    "{{'password' => '{}'}}",
    "DB_PASSWORD={}",
    'DB_PASSWORD="{}"',
    "redis://:{}@host/0",
    "postgres://user:{}@host/db",
]
BEFORE = [
    "",
    "config.json:3: ",  # grep -rn
    "config.py: ",  # grep -r
    "  12\t",
    "Response: ",
    'x = input("password: ")\n',
    'x = input("password: "); ',
    "it's ",
    '"a": "b", ',
    '"password": "", ',
    "name: ",
    'print("token: ", ',
    "password = get()\n",
    "API_KEY=",
    "AUTH_TYPE=Bearer\n",  # 金鑰樣式跨過換行，把下一行的名字吃掉
    "Authorization: Basic\n",
    "id sk-aaaaaaaaaaaa",
]


VALUES = ["hunter2-plain", "hunter2.it'sfine-plain", "hunter2/plain", "hunter2=p@ss:plain"]


@pytest.mark.parametrize("depth", [0, 1, 2])
@pytest.mark.parametrize("before", BEFORE)
def test_whatever_comes_before_never_uncovers_a_password(before: str, depth: int) -> None:
    shown = []
    for style, value in itertools.product(STYLES, VALUES):
        if ("'" in style and "'" in value) or ("://" in style and "/" in value):
            continue  # 這種寫法裡要先跳脫，或寫成 %2F
        text: Any = before + style.format(value) + " # 後面\n下一行"
        for _ in range(depth):
            text = json.dumps({"preview": text}, ensure_ascii=False)
        masked = sr.mask_text(text)
        if "hunter2" in masked or "plain" in masked:
            shown.append((text, masked))
    assert shown == []


# 隨機拼的前後文：看起來像金鑰樣式開頭、名字、等號、引號、反斜線的碎片
BITS = [
    "Bearer", "Basic", "Authorization:", "sk-", "sk-abcdefghijkl", "ghp_", "AKIA", "eyJ", "token",
    "password", "TOKEN", "API_KEY", "=", ":", '"', "'", "\\\\", "3:", "a.py:", "//", "@", "(", ")",
    "{", "}", ",", "x", "abc.def", "中文", "http:", "-", "_", "=>", ":=", "None",
    "str", " ", "\n", "\t",
]  # fmt: skip


def test_random_surroundings_never_uncover_a_password() -> None:
    rng, shown = random.Random(7), []
    for _ in range(20_000):
        before = "".join(rng.choices(BITS, k=rng.randrange(9))) + rng.choice([" ", "\n", ", ", ""])
        after = rng.choice([" ", "\n"]) + "".join(rng.choices(BITS, k=rng.randrange(5)))
        text = before + rng.choice(STYLES).format("hunter2.plain") + after
        for _ in range(rng.randrange(3)):
            text = json.dumps({"preview": text}, ensure_ascii=False)
        masked = sr.mask_text(text)
        if "hunter2" in masked or "plain" in masked:
            shown.append((text, masked))
    assert shown == []


@pytest.mark.parametrize(
    "code",
    [
        "token = get_token()\nif token == 'x':",
        "def f(token: str | None = None) -> None:",
        "https://example.com:8080/a?b=c",
        'print("password: ")',
        'print("password: ")\nprint("下一行")',
        '{"tokens": 12, "path": "a.txt"}',
    ],
)
def test_ordinary_code_is_left_alone(code: str) -> None:
    assert sr.mask_text(code) == code


# 每一種都在以前的樣式或容易寫壞的樣式上是平方時間；比對時不放 GIL，慢了整個 Touka 會停住
HOSTILE = [
    "a" * 200_000,
    "a" * 200_000 + TRUNCATED_NOTE,
    "a.b-" * 50_000 + "，" + TRUNCATED_NOTE,
    '"password": "' * 15_000,
    '\\"password\\": \\"' * 12_000,
    "'password': \"" * 14_000,
    'password="' * 20_000,
    "A_TOKEN=" * 25_000,
    "password" + " " * 200_000,
    "\\" * 200_000,
    "//a:" * 50_000,
    "//" + "a:" * 100_000,
    "A_TOKEN=x" * 22_000,
    "password = '" * 16_000,
    'password: """' * 15_000,
    "password:" + "a " * 100_000,
    "'password': \"a\\" * 12_000,
    "@" * 100_000 + "//a:" + "@" * 100_000,
    'password="aaaaaaaa,' * 10_000,
]


@pytest.mark.parametrize("text", HOSTILE, ids=range(len(HOSTILE)))
def test_long_hostile_text_is_masked_quickly(text: str) -> None:
    started = get_monotonic_ms()
    sr.mask_text(text)
    assert get_monotonic_ms() - started < 5_000


def test_characters_that_cannot_be_stored_are_replaced() -> None:
    masked = sr.mask_text("壞的\ud83d字，好的😀")
    assert masked == "壞的?字，好的😀"
    masked.encode("utf-8")


def test_text_that_was_not_cut_keeps_its_last_word() -> None:
    assert sr.mask_text("檔名是 a_long_file_name.txt") == "檔名是 a_long_file_name.txt"


def test_an_unfinished_scan_never_shows_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def _slow(_text: str) -> list[Any]:
        raise SecretScanIncompleteError

    monkeypatch.setattr(sr, "find_secrets", _slow)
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


def test_names_written_by_the_model_are_masked_too() -> None:
    masked = sr.mask_step(_step(tool=f"read {KEY_TEXT}", args={KEY_TEXT: 1, "note": "a"}))
    assert KEY_TEXT not in str(masked)
    assert masked["args"]["note"] == "a"


def test_a_notice_cut_in_the_middle_of_a_key_is_masked() -> None:
    """小提示的字截到 300 字時沒有說明."""
    detail = "說" * (MAX_NOTICE_CHARS - 12) + " " + KEY_TEXT  # 留下的太短，光看樣式認不出來
    event = {"kind": "approval_blocked", "params": {"detail": detail, "call_id": "b1", "n": 3}}
    stored = stored_notice(event)
    assert stored is not None
    assert KEY_TEXT[:11] in stored["params"]["detail"]
    masked = sr.mask_notice(stored)
    assert KEY_TEXT[:9] not in str(masked)
    assert (masked["kind"], masked["params"]["call_id"]) == ("approval_blocked", "b1")


def test_the_other_fields_stay_as_they_are() -> None:
    step = _step(status="error", blocked=True, errorClass="timeout", finishedAt=5, durationMs=2)
    assert sr.mask_step(step) == step
