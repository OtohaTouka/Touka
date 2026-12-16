"""更新列、確認框、通知的文字（ADR-0358 B）。哪裡都跑得到。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from test_local_helper_update_desk import Desk
from touka_local import rollback, update_desk, update_text, versions
from touka_local.update_choices import UpdateChoices
from touka_local.update_desk import DAY_SECONDS, Outcome
from touka_local.updater import Mismatch, NotPublished, Unreachable
from touka_local.view import refusal_text

if TYPE_CHECKING:
    from conftest import VersionMaker


def _shown(desk: Desk) -> str:
    return update_text.update_text(desk.desk)


def test_an_offer_says_what_changes(maker: VersionMaker) -> None:
    desk = Desk(maker)
    desk.github.publish("0.10.1")
    desk.check()
    text = _shown(desk)
    assert text.splitlines() == ["有新版 0.10.1", "這版改了什麼：0.10.1 改了什麼", "上次查到：剛剛"]
    assert update_text.update_button_text(desk.desk.outcome) == "更新到 0.10.1"


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"protocol": 6}, "還沒的話先更新 Touka"),
        ({"security_level": 2}, "租約會結束"),
        ({"state_format": 2}, "不能換回"),
    ],
)
def test_an_offer_warns_only_about_what_applies(
    maker: VersionMaker, fields: dict[str, Any], words: str
) -> None:
    desk = Desk(maker)
    desk.github.publish("0.10.1", **fields)
    desk.check()
    warnings = [line for line in _shown(desk).splitlines() if line.startswith("・")]
    assert len(warnings) == 1
    assert words in warnings[0]


def test_the_summary_cannot_hide_anything(maker: VersionMaker) -> None:
    """只有一行，看不見的字元換成記號。"""
    desk = Desk(maker)
    release = desk.github.publish("0.10.1")
    bad = type(release)(release.commit, release.digest, release.version, "a\n\n假的一行\u202eb")
    desk.github.releases["dev"] = bad
    desk.check()
    assert "這版改了什麼：a 假的一行⍰b" in _shown(desk).splitlines()


def test_main_without_a_release_points_to_dev(maker: VersionMaker) -> None:
    desk = Desk(maker, branch="main")
    desk.check()
    assert "main 還沒有可以更新的版本" in _shown(desk)
    assert "把分支選成 dev" in _shown(desk)
    desk.desk.choose(branch="dev", auto=True)
    desk.work()
    desk.tick()
    assert "dev 還沒有可以更新的版本" in _shown(desk)
    assert "選成" not in _shown(desk)


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (5, "剛剛"),
        (60, "1 分鐘前"),
        (3599, "59 分鐘前"),
        (3 * 3600 + 5, "3 小時前"),
        (2 * DAY_SECONDS, "2 天前"),
    ],
)
def test_how_long_ago_it_looked(maker: VersionMaker, seconds: float, words: str) -> None:
    desk = Desk(maker)
    assert "還沒查成功過" in _shown(desk)
    desk.github.publish("0.10.0")
    desk.check()
    desk.later(seconds)
    assert f"上次查到：{words}" in _shown(desk)


def test_what_is_going_on_is_said(maker: VersionMaker) -> None:
    desk = Desk(maker)
    desk.github.publish("0.10.1")
    desk.desk.check()
    assert "正在查" in _shown(desk)
    desk.work()
    desk.tick()
    desk.desk.agree(desk.plan())
    assert "正在下載" in _shown(desk)
    desk.work()
    desk.tick()
    # 換好了：版本列會說「結束小幫手再打開才生效」
    assert _shown(desk) == ""


def test_unreadable_settings_are_said_until_someone_decides(maker: VersionMaker) -> None:
    desk = Desk(maker)
    (maker.helper / "update.json").write_text("{", encoding="utf-8")
    desk.choices = UpdateChoices(maker.helper, lambda: desk.time)
    desk.open()
    desk.check()
    assert "已改成不自動檢查" in _shown(desk)
    desk.desk.choose(branch="dev", auto=True)
    assert "不自動檢查" not in _shown(desk)


def test_every_result_has_words() -> None:
    kinds = {*update_desk.ANSWERED, update_desk.BEHIND, update_desk.NO_ROOM, update_desk.BROKEN}
    kinds.add(update_desk.STUCK)
    kinds |= {NotPublished.kind, Unreachable.kind, Mismatch.kind}
    assert set(update_text._OUTCOMES) == kinds
    assert versions.REINSTALL_HELP in update_text._OUTCOMES[update_desk.REINSTALL]
    for code in (rollback.VERSION_CHANGED, rollback.VERSION_WRITE):
        assert refusal_text(code) != refusal_text("no such code")


def test_a_refused_switch_is_explained(maker: VersionMaker) -> None:
    desk = Desk(maker)
    desk.desk.outcome = Outcome(rollback.VERSION_WRITE, "0.10.1")
    assert refusal_text(rollback.VERSION_WRITE) in _shown(desk)


def test_notices_never_carry_words_from_github(maker: VersionMaker) -> None:
    desk = Desk(maker)
    desk.github.publish("0.10.1")
    outcome = desk.check()
    text = update_text.update_notice_text(outcome)
    assert "0.10.1" in text
    assert "改了什麼" not in text
    assert "重裝" in update_text.update_notice_text(Outcome(update_desk.REINSTALL, "0.10.1"))
    assert "7 天" in update_text.update_notice_text(Outcome(update_desk.QUIET))
    assert "讀不懂" in update_text.update_notice_text(Outcome(update_desk.UNREADABLE))


def test_the_button_names_the_version_only_when_there_is_one() -> None:
    assert update_text.update_button_text(None) == "更新"
    assert update_text.update_button_text(Outcome(update_desk.REINSTALL, "0.10.1")) == "更新"
