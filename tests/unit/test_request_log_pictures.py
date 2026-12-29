"""偵錯用的請求紀錄（``logs/proxy_payload.log``）不放圖片內容：只寫是什麼、多大."""

from __future__ import annotations

import base64
import copy
import io
import json
import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.services import proxy_service
from src.utils.log_pictures import without_pictures

PICTURE = base64.b64encode(b"\x89PNG" + bytes(range(256)) * 40).decode()  # 約 10 KB
URL = f"data:image/png;base64,{PICTURE}"
NOTE = "［image/png，約 10 KB，紀錄裡不放內容］"


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    """接住要寫進檔案的那一行；已經有地方寫時，``log_payload`` 不會再開檔."""
    lines, logger = io.StringIO(), logging.Logger("payload_logger", logging.INFO)
    logger.addHandler(logging.StreamHandler(lines))
    fake = SimpleNamespace(getLogger=lambda _: logger, INFO=logging.INFO)
    monkeypatch.setattr(proxy_service, "logging", fake)
    return lines


@pytest.mark.parametrize(
    ("part", "left"),
    [
        ({"type": "image_url", "image_url": {"url": URL}},
         {"type": "image_url", "image_url": {"url": NOTE}}),
        ({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                      "data": PICTURE}},
         {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                      "data": NOTE}}),
        ({"inline_data": {"mime_type": "image/png", "data": PICTURE}},
         {"inline_data": {"mime_type": "image/png", "data": NOTE}}),
        (f"看這張 ![圖]({URL}) 對嗎", f"看這張 ![圖]({NOTE}) 對嗎"),
        (f"data:image/png;charset=utf-8;base64,{PICTURE}", NOTE),
    ],
)  # fmt: skip
def test_a_picture_becomes_what_it_was_and_how_big(part: Any, left: Any) -> None:
    messages = [{"role": "user", "content": [{"type": "text", "text": "嗨"}, part]}]
    before = copy.deepcopy(messages)
    assert without_pictures(messages)[0]["content"] == [{"type": "text", "text": "嗨"}, left]
    assert messages == before  # 要送給模型的那一份不能動到


@pytest.mark.parametrize(
    "said",
    [
        "data:image/png;base64,iVBORw0KGgo=",  # 很短的例子，寫程式時常見
        "怎麼把檔案變成 ;base64, 的字",
        {"media_type": "image/png", "data": "short"},
        {"data": PICTURE},  # 不知道是什麼的，不猜
        {"type": "url", "url": "https://example.com/a.png"},
        None, 3, 1.5, True, [], {},
    ],
)  # fmt: skip
def test_everything_else_is_kept_as_it_is(said: Any) -> None:
    assert without_pictures({"x": [said]}) == {"x": [said]}


def test_the_log_has_the_words_but_not_the_picture(written: io.StringIO) -> None:
    content = [{"type": "text", "text": "櫻花"}, {"type": "image_url", "image_url": {"url": URL}}]
    payload = {"model": "m", "messages": [{"role": "user", "content": content}] * 20}
    proxy_service.log_payload("r1", AgentIdentity(agent_id="A"), "m", payload)
    line = written.getvalue()
    kept = json.loads(line)["payload"]["messages"]
    assert len(kept) == 20 and kept[0]["content"][0]["text"] == "櫻花"
    assert NOTE in line and PICTURE[:200] not in line and len(line) < 10_000


def test_a_very_long_line_does_not_hold_up_the_turn() -> None:
    began = time.perf_counter()
    for text in (URL[:30] * 100_000, "data:image/png;" + "a;" * 500_000, "data:" * 500_000,
                 f"data:image/png;base64,{PICTURE * 1000}"):  # fmt: skip
        without_pictures({"messages": [text]})
    assert time.perf_counter() - began < 5
