"""用量紀錄讀不出來時，舊的累計不會被蓋掉（ADR-0361 修訂）.

花費總量上限靠這份累計：暫時打不開就先不記；整份壞掉留備份再重新累計；只有一個用途壞掉時，
其他用途的累計不動。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.services.autonomy import autonomy_service
from src.services.resource_manager import resource_manager
from src.services.telemetry import accumulate_token_usage

from tests.support.locked_file import lock

if TYPE_CHECKING:
    from collections.abc import Iterator

SOUL = AgentIdentity.for_role(agent_id="UsageKeeper", role="Owner")
OLD = {"claude": {"prompt_tokens": 1000, "completion_tokens": 10, "total_cost_usd": 5.0}}


@pytest.fixture
def record() -> Iterator[Path]:
    """這個靈魂的用量紀錄；測完連備份一起拿掉."""
    path = Path(resource_manager.get_stats_path(SOUL)) / "token_usage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    yield path
    for name in (path, _backup(path)):
        name.unlink(missing_ok=True)


def _backup(path: Path) -> Path:
    return path.with_name("token_usage.json.bak")


def _spend(provider: str = "claude") -> None:
    accumulate_token_usage(SOUL, provider, {"prompt_tokens": 1}, model="m")


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_record_that_cannot_be_opened_right_now_is_left_alone(
    record: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    record.write_text(json.dumps(OLD), encoding="utf-8")
    before = record.read_bytes()

    with monkeypatch.context() as patch:
        lock(patch, record)
        _spend()

    assert record.read_bytes() == before
    assert not _backup(record).exists()
    assert "UsageKeeper" in caplog.text
    _spend()
    assert _read(record)["claude"]["prompt_tokens"] == 1001


@pytest.mark.parametrize("text", [json.dumps(OLD)[:-3], "[]", ""], ids=["half", "list", "empty"])
def test_a_broken_record_is_kept_aside_before_starting_over(record: Path, text: str) -> None:
    record.write_text(text, encoding="utf-8")

    _spend()

    assert _backup(record).read_text(encoding="utf-8") == text
    assert _read(record)["claude"]["prompt_tokens"] == 1


@pytest.mark.parametrize("broken", [
    "not an object",
    3,
    {"prompt_tokens": None},
    {"completion_tokens": "7"},
    {"prompt_tokens": 7, "total_cost_usd": [1]},
], ids=["text", "number", "null-count", "text-count", "list-cost"])
def test_one_broken_entry_does_not_reset_the_others(record: Path, broken: object) -> None:
    document = {**OLD, "gemini": broken}
    record.write_text(json.dumps(document), encoding="utf-8")

    _spend("gemini")

    assert _read(_backup(record)) == document
    assert _read(record)["claude"] == OLD["claude"]
    rebuilt = _read(record)["gemini"]
    assert isinstance(rebuilt["prompt_tokens"], int)
    assert isinstance(rebuilt["completion_tokens"], int)
    assert isinstance(rebuilt["total_cost_usd"], float)


def test_a_broken_count_does_not_take_the_cost_with_it(record: Path) -> None:
    """同一個用途裡只丟壞的那一欄：花費一起歸零，總量上限就多放行一段."""
    spent = {"prompt_tokens": None, "completion_tokens": 4, "total_cost_usd": 5.0, "note": "kept"}
    record.write_text(json.dumps({"claude": spent}), encoding="utf-8")

    _spend()

    entry = _read(record)["claude"]
    assert (entry["prompt_tokens"], entry["completion_tokens"], entry["note"]) == (1, 4, "kept")
    assert entry["total_cost_usd"] >= 5.0


def test_a_broken_entry_nobody_uses_now_is_not_touched(record: Path) -> None:
    record.write_text(json.dumps({**OLD, "gemini": "not an object"}), encoding="utf-8")

    _spend()

    assert _read(record)["claude"]["prompt_tokens"] == 1001
    assert _read(record)["gemini"] == "not an object"
    assert not _backup(record).exists()


@pytest.mark.parametrize("cost", [None, "5", {}])
def test_one_broken_cost_does_not_hide_what_the_others_spent(record: Path, cost: object) -> None:
    """花費總量上限看的是加總：一個用途壞掉就當成沒花過，上限就不會擋了."""
    document = {**OLD, "gemini": {"total_cost_usd": cost}, "grok": 3}
    record.write_text(json.dumps(document), encoding="utf-8")
    assert autonomy_service.get_total_cost_usd(SOUL) == 5.0


def test_an_older_record_without_every_field_goes_on(record: Path) -> None:
    record.write_text(json.dumps({"claude": {"prompt_tokens": 4}}), encoding="utf-8")
    _spend()
    assert _read(record)["claude"]["prompt_tokens"] == 5
    assert not _backup(record).exists()


def test_a_soul_without_a_record_starts_from_nothing(record: Path) -> None:
    _spend()

    assert _read(record)["claude"]["prompt_tokens"] == 1
    assert not _backup(record).exists()
