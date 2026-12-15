"""小幫手自己的驗證碼 App（ADR-0353 PR 3c-1）：RFC 6238，SHA-1、6 位、30 秒。"""

from __future__ import annotations

import base64

import pytest
from touka_local.totp import (
    TOTP_PERIOD_SECONDS,
    TOTP_SECRET_BYTES,
    code_at,
    is_code,
    matching_step,
    secret_text,
    time_step,
)

# RFC 6238 附錄 B 的 SHA-1 種子；8 位的測資取最後 6 位
RFC_SECRET = b"12345678901234567890"


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_codes_match_rfc_6238(seconds: int, expected: str) -> None:
    assert code_at(RFC_SECRET, time_step(seconds)) == expected


def test_a_step_is_thirty_seconds() -> None:
    assert TOTP_PERIOD_SECONDS == 30
    assert time_step(0) == 0
    assert time_step(29.9) == 0
    assert time_step(30) == 1


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_one_step_either_side_is_accepted(offset: int) -> None:
    now = 1234567890
    step = time_step(now) + offset
    assert matching_step(RFC_SECRET, code_at(RFC_SECRET, step), now) == step


@pytest.mark.parametrize("offset", [-2, 2])
def test_two_steps_away_is_refused(offset: int) -> None:
    now = 1234567890
    code = code_at(RFC_SECRET, time_step(now) + offset)
    assert matching_step(RFC_SECRET, code, now) is None


@pytest.mark.parametrize(
    "code",
    [
        "２８７０８２",  # 全形數字
        "٢٨٧٠٨٢",  # 阿拉伯數字
        "28708",
        "2870820",
        " 287082",
        "287082\n",
        "",
        None,
        287082,
    ],
)
def test_only_six_ascii_digits_count_as_a_code(code: object) -> None:
    assert is_code(code) is False
    assert matching_step(RFC_SECRET, code, 59) is None


def test_six_ascii_digits_are_a_code() -> None:
    assert is_code("287082") is True


def test_the_secret_is_shown_in_groups_of_four() -> None:
    secret = bytes(range(TOTP_SECRET_BYTES))
    shown = secret_text(secret)
    groups = shown.split(" ")
    assert [len(group) for group in groups] == [4] * 8
    assert base64.b32decode("".join(groups)) == secret


def test_a_wrong_code_does_not_match() -> None:
    now = 1234567890
    right = code_at(RFC_SECRET, time_step(now))
    wrong = f"{(int(right) + 1) % 1_000_000:06d}"
    assert matching_step(RFC_SECRET, wrong, now) is None
