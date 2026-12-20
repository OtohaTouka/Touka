"""指令輸出的緩衝與即時輸出的合併（ADR-0363 第 2 節）：頭尾保留、省略多少、最快多久送一次."""

from __future__ import annotations

import pytest
from src.utils import command_output_buffer as cob
from src.utils.command_output_buffer import CommandOutput, LiveOutput

HEAD, LIMIT = cob.SAVED_HEAD_BYTES, cob.MAX_SAVED_OUTPUT_BYTES


def _fed(text: str, step: int) -> CommandOutput:
    output = CommandOutput()
    for start in range(0, len(text), step):
        output.append(text[start : start + step])
    return output


def test_short_output_is_kept_whole():
    output = _fed("第一行\nsecond\n", 1)
    assert output.text() == "第一行\nsecond\n"
    assert output.body() == ("第一行\nsecond\n".encode(), 0)
    assert output.total_bytes == len("第一行\nsecond\n".encode())


@pytest.mark.parametrize("step", [7, 4096, 3 * 1024 * 1024, 20 * 1024 * 1024])
def test_long_output_keeps_the_head_and_the_tail(step: int):
    text = "H" * HEAD + "m" * (3 * 1024 * 1024) + "T" * (LIMIT - HEAD)
    if step == 7:  # 逐小段餵只驗邏輯，不用餵滿 8 MB
        text = text[: HEAD + 70]
    output = _fed(text, step)
    body, omitted = output.body()
    if step == 7:
        assert (body, omitted) == (text.encode(), 0)
        return
    assert omitted == 3 * 1024 * 1024
    assert body == b"H" * HEAD + f"\n…[{omitted} bytes omitted]…\n".encode() + b"T" * (LIMIT - HEAD)
    assert output.total_bytes == len(text)


def test_exactly_the_limit_is_not_cut():
    output = _fed("字" * (LIMIT // 3) + "x" * (LIMIT % 3), 100_000)
    body, omitted = output.body()
    assert omitted == 0 and len(body) == LIMIT


def test_a_cut_never_splits_a_character():
    text = "字" * ((LIMIT + 900) // 3)
    body, omitted = _fed(text, 50_001).body()
    assert omitted > 0 and omitted % 3 == 0
    assert body.decode("utf-8").replace("字", "") == f"\n…[{omitted} bytes omitted]…\n"


def test_memory_stays_bounded_however_much_is_printed():
    output = CommandOutput()
    for _ in range(40):
        output.append("z" * (1024 * 1024))
    assert output.total_bytes == 40 * 1024 * 1024
    assert len(output._head) + sum(map(len, output._tail)) <= LIMIT + 1024 * 1024


def test_one_character_at_a_time_does_not_pile_up():
    """話多的程式一次只印一個字：併成大段，不留下幾百萬個小物件."""
    output = CommandOutput("H" * HEAD)
    for _ in range(200_000):
        output.append("x")
    assert output.body() == (b"H" * HEAD + b"x" * 200_000, 0)
    assert len(output._tail) < 10


def test_tail_gives_the_last_characters():
    output = CommandOutput("開頭" + "a" * 50)
    assert output.tail(10) == "…(truncated)…\n" + "a" * 10
    assert CommandOutput("短").tail(10) == "短"
    output = _fed("H" * HEAD + "xyz", 4096)
    assert output.tail(5) == "…(truncated)…\nHHxyz"  # 尾段不夠時往開頭借


def test_live_output_is_sent_by_time_only():
    live = LiveOutput()
    assert live.due_in(0.0) is None  # 沒有東西就不用送
    live.add("one ")
    assert live.due_in(10.0) == 0  # 第一段馬上送
    assert live.take(10.0) == "one "
    live.add("two ")
    live.add("three")
    assert live.due_in(10.1) == pytest.approx(cob.LIVE_INTERVAL_SECONDS - 0.1)
    assert live.due_in(10.0 + cob.LIVE_INTERVAL_SECONDS) == 0
    assert live.take(10.5) == "two three"
    assert live.due_in(10.6) is None


def test_live_output_sends_only_the_end_and_says_how_much_was_skipped():
    live = LiveOutput()
    for _ in range(300):
        live.add("x" * 1000)
    live.add("END")
    sent = live.take(1.0)
    skipped = 300_003 - cob.LIVE_MAX_CHARS
    assert sent == f"…({skipped} characters skipped)…\n" + "x" * (cob.LIVE_MAX_CHARS - 3) + "END"
    live.add("next")
    assert live.take(2.0) == "next"  # 略過的數字不帶到下一次
