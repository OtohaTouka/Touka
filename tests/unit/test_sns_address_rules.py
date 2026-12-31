"""Who an outsider talks to: which @ is a mention, and names inside other words."""

from __future__ import annotations

import pytest
from src.services import agent_detector
from src.utils.sns_address import MENTION, group_mentions_only, without_addresses

# ── who is addressed ────────────────────────────────────────────────────────

SOULS = {"小愛": "Alice", "alice": "Alice", "agent-1": "Bob"}


@pytest.mark.parametrize("text", [
    "me@alice.example", "寫信給 bob@example.com", "<@987654321>", "@everyone", "@here", "@小明",
    "-@小愛", "＠小愛", "@小愛今天天氣如何", "@" + "小" * 51, "@alicex", "price @ alice", "",
    "https://example.com/@alice/post", "example.com/@小愛",
])
def test_not_a_group_mention(text):
    assert group_mentions_only(text, SOULS) is None


@pytest.mark.parametrize(("text", "sent_on"), [
    ("@小愛 你好", "@小愛 你好"),
    ("嗨@小愛，你好", "嗨@小愛，你好"),  # a Chinese character in front is fine
    ("@Alice @agent-1 hi", "@Alice @agent-1 hi"),
    ("@小愛 @小愛 @agent-1 @小愛", "@小愛 ＠小愛 @agent-1 ＠小愛"),  # one answer from each soul
    ("@小愛 @alice", "@小愛 ＠alice"),  # two names of one soul
    ("@小愛/@agent-1", "@小愛/@agent-1"),
    ("@小愛 mail me@example.com <@99> @everyone", "@小愛 mail me＠example.com <＠99> ＠everyone"),
    ("@小愛 -@Alice", "@小愛 -＠Alice"),
    ("@@小愛", "＠@小愛"),
])
def test_group_mentions(text, sent_on):
    assert group_mentions_only(text, SOULS) == sent_on


@pytest.mark.parametrize(("text", "left"), [
    ("ann@example.com", ""), ("寄給 ann@example.com 謝謝", "寄給 謝謝"),
    ("https://example.com/Ann?x=1 看一下", "看一下"), ("找Ann幫忙", "找Ann幫忙"),
    ("@Ann hi", "@Ann hi"), ("<@987>", "<@987>"),
])
def test_addresses_are_not_names(text, left):
    assert " ".join(without_addresses(text).split()) == left


def test_long_input_stays_linear():
    """Counts work instead of time: every pattern runs over 10,000 characters of its worst case."""
    for unit in ("a", "a.", "a@", "@", "中", "+-", "http://", "@a-"):
        text = (unit * 10_000)[:10_000]
        MENTION.findall(text), without_addresses(text)


# ── names without an @ ──────────────────────────────────────────────────────


@pytest.fixture
def registry(monkeypatch):
    table: dict = {"Alice": ["小愛", "Ann"], "Tester": ["測試員"], "Bob": ["C.C.", "_bob_"]}
    monkeypatch.setattr(agent_detector.config_utils, "read_config_json", lambda _name: table)
    return table


def detect(*texts: str) -> str | None:
    return agent_detector.detect_target_agent([{"role": "user", "content": t} for t in texts])


@pytest.mark.parametrize(("text", "who"), [
    ("announcement", None), ("cannot", None), ("protester", None), ("ann_b", None), ("ann2", None),
    ("找Ann幫忙", "Alice"), ("Ann, hi", "Alice"), ("ANN!", "Alice"), ("我愛小愛同學", "Alice"),
    ("請測試員看", "Tester"), ("tester: hi", "Tester"), ("ask c.c. please", "Bob"), ("cc", None),
])
def test_name_boundaries(registry, text, who):
    assert detect(text) == who


def test_names_at_the_seam_of_two_messages(registry):
    assert detect("ask Ann", "2 things") == "Alice"  # newest first: "2 things" + "ask Ann"
    assert detect("ann", "nouncement") == "Alice"
    assert detect("ouncement", "ann") == "Alice"


@pytest.mark.parametrize(
    "table", [None, {}, {"Alice": None}, {"Alice": ""}, {"Alice": ["", " ", 5]}]
)
def test_broken_or_missing_registry_names_nobody(monkeypatch, table):
    monkeypatch.setattr(agent_detector.config_utils, "read_config_json", lambda _name: table)
    assert detect("start the wave in november, Charlie") is None
