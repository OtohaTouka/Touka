"""要不要提供更新、什麼時候查、換上（ADR-0358 B）。不碰 Tk，不連外，哪裡都跑得到。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from touka_local import update_choices, update_desk, versions
from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.rollback import VERSION_CHANGED, VersionBook
from touka_local.update_choices import UpdateChoices
from touka_local.update_desk import (
    ANSWERED,
    DAY_SECONDS,
    QUIET_SECONDS,
    RETRY_SECONDS,
    Outcome,
    Plan,
    UpdateDesk,
)
from touka_local.updater import Mismatch, NotPublished, Release, Unreachable
from touka_local.versions import Pointer

if TYPE_CHECKING:
    from collections.abc import Callable

    from conftest import VersionMaker

COMMIT = "c" * 40


class GitHub:
    """假的工作階段：每個分支建議一個版本。"""

    def __init__(self, maker: VersionMaker) -> None:
        self.maker = maker
        self.releases: dict[str, Release] = {}
        self.manifests: dict[str, bytes] = {}
        self.files: dict[str, dict[str, bytes]] = {}
        self.opened: list[tuple[str, float]] = []
        self.asked: list[str] = []
        # 步驟 → 要丟的例外
        self.broken: dict[str, BaseException] = {}

    def publish(self, version: str, branch: str = "dev", **fields: Any) -> Release:
        files = self.maker.contents(f"github {version}")
        data = json.dumps(self.maker.manifest(files, version=version, **fields)).encode()
        release = Release(COMMIT, versions.digest_of(data), version, f"{version} 改了什麼")
        self.releases[branch] = release
        self.manifests[release.digest], self.files[release.digest] = data, files
        return release

    def __call__(self, branch: str, seconds: float) -> GitHub:
        self.opened.append((branch, seconds))
        self.branch = branch
        return self

    def __enter__(self) -> GitHub:
        return self

    def __exit__(self, *_exc: object) -> None:
        return

    def _step(self, name: str) -> None:
        self.asked.append(name)
        if name in self.broken:
            raise self.broken[name]

    def look(self) -> Release:
        self._step("look")
        if self.branch not in self.releases:
            raise NotPublished
        return self.releases[self.branch]

    def read_manifest(self, release: Release) -> bytes:
        self._step("manifest")
        return self.manifests[release.digest]

    def fetch(self, release: Release, _manifest: object) -> dict[str, bytes]:
        self._step("fetch")
        return self.files[release.digest]


class Desk:
    """跑著 0.10.0、上一版 0.9.0 的小幫手；背景工作要 ``work()`` 才跑。"""

    def __init__(self, maker: VersionMaker, branch: str = "dev", **mine: Any) -> None:
        self.helper = maker.helper
        self.maker = maker
        self.old = maker.add("old", version="0.9.0")
        self.running = maker.add("mine", **{"version": "0.10.0", **mine})
        maker.point(self.running, self.old)
        self.github = GitHub(maker)
        self.now = 1000.0
        self.time = 5_000_000.0
        self.jobs: list[Callable[[], None]] = []
        self.book = VersionBook(maker.helper, self.running)
        self.choices = UpdateChoices(maker.helper, lambda: self.time)
        if branch != self.choices.branch:
            self.choices.choose(branch=branch, auto=True)
        self.python = maker.helper / "python-3.14.10"
        self.open()

    def open(self) -> None:
        self.desk = UpdateDesk(
            book=self.book,
            choices=self.choices,
            helper_dir=self.helper,
            python_dir=self.python,
            spawn=self.jobs.append,
            clock=lambda: self.now,
            connect=self.github,  # type: ignore[arg-type]
        )

    def work(self) -> None:
        while self.jobs:
            self.jobs.pop(0)()

    def tick(self, *, busy: bool = False) -> None:
        self.desk.tick(busy=busy)

    def later(self, seconds: float) -> None:
        self.now += seconds
        self.time += seconds

    def check(self) -> Outcome:
        """人按「檢查更新」，等到有結果。"""
        self.desk.check()
        self.work()
        self.tick()
        assert self.desk.outcome is not None
        return self.desk.outcome

    def plan(self) -> Plan:
        self.later(APPROVE_DELAY_SECONDS)
        plan = self.desk.pressable()
        assert plan is not None
        return plan

    def press(self) -> None:
        self.desk.agree(self.plan())
        self.work()
        self.tick()

    def notices(self) -> list[tuple[str, str]]:
        """拿走要發的通知。"""
        taken = [(notice.kind, notice.version) for notice in self.desk.notices]
        self.desk.notices.clear()
        return taken

    def pointer(self) -> Pointer:
        return versions.read_pointer(self.helper)


@pytest.fixture
def desk(maker: VersionMaker) -> Desk:
    return Desk(maker)


# --- 要不要提供 ---


def test_a_newer_version_is_offered_then_installed(desk: Desk) -> None:
    release = desk.github.publish("0.10.1")
    assert desk.check().kind == update_desk.OFFER
    desk.press()
    assert desk.pointer() == Pointer(release.digest, desk.running)
    assert versions.open_current(desk.helper).name == versions.folder_name(release.digest)
    assert desk.book.switched is not None
    # 原本的上一版刪掉，正在跑的留著
    assert not (desk.helper / versions.folder_name(desk.old)).exists()
    assert (desk.helper / versions.folder_name(desk.running)).is_dir()


@pytest.mark.parametrize(
    ("version", "kind"),
    [
        ("0.10.0", update_desk.LATEST),
        ("0.9.9", update_desk.OLDER),
        ("0.9.10", update_desk.OLDER),
        ("0.10.1", update_desk.OFFER),
        ("0.11.0", update_desk.OFFER),
        ("1.0.0", update_desk.OFFER),
    ],
)
def test_versions_are_compared_as_numbers(desk: Desk, version: str, kind: str) -> None:
    desk.github.publish(version)
    outcome = desk.check()
    assert (outcome.kind, outcome.version) == (kind, version)
    assert (desk.desk.outcome is not None and desk.desk.outcome.plan is not None) == (
        kind == update_desk.OFFER
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"layout": versions.LAYOUT + 1},
        {"python": "3.14.11"},
        {"python_sha256": "0" * 64},
        {"a later field": 1},
    ],
)
def test_what_needs_a_reinstall_is_not_offered(desk: Desk, fields: dict[str, Any]) -> None:
    desk.github.publish("0.10.1", **fields)
    assert desk.check().kind == update_desk.REINSTALL
    assert desk.desk.pressable() is None


def test_another_python_means_a_reinstall(desk: Desk) -> None:
    """用自己的 Python 裝的（進階安裝）：清單寫的 Python 不是正在跑的那一個。"""
    desk.python = desk.helper.parent / "python-3.14.10"
    desk.open()
    desk.github.publish("0.10.1")
    assert desk.check().kind == update_desk.REINSTALL


@pytest.mark.parametrize("field", ["security_level", "state_format"])
def test_a_branch_that_is_behind_on_safety_is_not_offered(maker: VersionMaker, field: str) -> None:
    desk = Desk(maker, **{field: 3})
    desk.github.publish("0.10.1", **{field: 2})
    assert desk.check().kind == update_desk.WEAKER
    desk.github.publish("0.10.1", **{field: 4})
    assert desk.check().kind == update_desk.OFFER


def test_the_version_just_switched_away_from_is_not_pushed_again(maker: VersionMaker) -> None:
    desk = Desk(maker)
    release = desk.github.publish("0.10.1")
    desk.check()
    desk.press()
    # 重開之後跑新版，人換回來
    again = VersionBook(desk.helper, release.digest)
    offer = again.offer()
    assert offer is not None
    again.switch_to(offer)
    desk.book = VersionBook(desk.helper, desk.running)
    desk.open()
    assert desk.check().kind == update_desk.SWAPPED
    assert desk.notices() == []
    # 那一版壞了，「換回」按不了：重新下載放好，不能叫人按一個不存在的按鈕
    broken = desk.helper / versions.folder_name(release.digest) / "touka_local" / "app.py"
    broken.unlink()
    assert desk.check().kind == update_desk.OFFER
    desk.press()
    assert desk.pointer() == Pointer(release.digest, desk.running)
    assert versions.open_current(desk.helper).name == versions.folder_name(release.digest)


def test_a_swap_that_does_not_fit_is_an_ordinary_update(maker: VersionMaker) -> None:
    desk = Desk(maker)
    release = desk.github.publish("0.10.1", state_format=2)
    digest = maker.add("github 0.10.1", version="0.10.1", state_format=2)
    assert digest == release.digest
    maker.point(desk.running, digest)
    assert desk.check().kind == update_desk.OFFER
    desk.press()
    assert desk.pointer().current == release.digest
    assert (desk.helper / versions.folder_name(digest)).is_dir()


@pytest.mark.parametrize("why", ["replaced", "broken", "not installed"])
def test_nothing_is_looked_up_when_this_version_is_not_the_current_one(
    desk: Desk, maker: VersionMaker, why: str
) -> None:
    if why == "replaced":
        maker.point(desk.old, desk.running)
    elif why == "broken":
        (desk.helper / versions.folder_name(desk.running) / "touka_local" / "app.py").unlink()
    else:
        desk.book = VersionBook(desk.helper, None)
        desk.open()
    desk.desk.check()
    assert desk.jobs == []
    assert desk.desk.working == ""
    assert desk.desk.outcome == Outcome(update_desk.STUCK)


# --- 失敗 ---


@pytest.mark.parametrize(
    ("step", "error", "kind"),
    [
        ("look", Unreachable(), Unreachable.kind),
        ("look", Mismatch(), Mismatch.kind),
        ("look", AttributeError("x"), update_desk.BROKEN),
        ("manifest", Unreachable(), update_desk.BEHIND),
        ("manifest", Mismatch(), Mismatch.kind),
    ],
)
def test_a_failed_check_always_ends(desk: Desk, step: str, error: Exception, kind: str) -> None:
    desk.github.publish("0.10.1")
    desk.github.broken[step] = error
    assert desk.check().kind == kind
    assert desk.desk.working == ""
    del desk.github.broken[step]
    assert desk.check().kind == update_desk.OFFER


@pytest.mark.parametrize(
    ("step", "error", "kind"),
    [
        ("look", Unreachable(), update_desk.BEHIND),
        ("look", NotPublished(), NotPublished.kind),
        ("fetch", Unreachable(), update_desk.BEHIND),
        ("fetch", Mismatch(), Mismatch.kind),
        ("fetch", KeyError("x"), update_desk.BROKEN),
    ],
)
def test_a_failed_download_changes_nothing(
    desk: Desk, step: str, error: Exception, kind: str
) -> None:
    release = desk.github.publish("0.10.1")
    desk.check()
    desk.github.broken[step] = error
    desk.press()
    assert desk.desk.outcome is not None
    assert desk.desk.outcome.kind == kind
    assert desk.pointer() == Pointer(desk.running, desk.old)
    assert not (desk.helper / versions.folder_name(release.digest)).exists()


@pytest.mark.parametrize("why", ["write", "check"])
def test_a_full_disk_is_not_called_a_network_problem(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    desk.github.publish("0.10.1")
    desk.check()

    def place(_folder: object, _files: object) -> None:
        if why == "write":
            raise OSError("disk full")

    monkeypatch.setattr(update_desk, "place_files", place)
    desk.press()
    assert desk.desk.outcome == Outcome(update_desk.NO_ROOM, "0.10.1")
    assert desk.pointer().current == desk.running


def test_a_thread_that_cannot_start_is_said(desk: Desk) -> None:
    def full(_work: object) -> None:
        raise RuntimeError("can't start new thread")

    desk.desk._spawn = full
    desk.desk.check()
    desk.tick()
    assert desk.desk.outcome == Outcome(update_desk.BROKEN)
    assert desk.desk.working == ""


# --- 人按了才換 ---


def test_checking_never_downloads_or_switches(desk: Desk) -> None:
    desk.github.publish("0.10.1")
    for _ in range(3):
        desk.later(DAY_SECONDS)
        desk.tick()
        desk.work()
        desk.tick()
    assert desk.github.asked == ["look", "manifest"] * 3
    assert desk.pointer() == Pointer(desk.running, desk.old)


def test_the_background_never_writes_the_pointer(desk: Desk) -> None:
    release = desk.github.publish("0.10.1")
    desk.check()
    desk.desk.agree(desk.plan())
    desk.work()
    assert (desk.helper / versions.folder_name(release.digest)).is_dir()
    assert desk.pointer().current == desk.running
    # 有對話框開著就等
    desk.tick(busy=True)
    assert desk.pointer().current == desk.running
    assert desk.desk.working == update_desk.BRINGING
    desk.tick()
    assert desk.pointer().current == release.digest


def test_the_button_waits_a_moment(desk: Desk) -> None:
    desk.github.publish("0.10.1")
    outcome = desk.check()
    assert outcome.plan is not None
    assert desk.desk.pressable() is None
    desk.desk.agree(outcome.plan)
    assert desk.jobs == []
    desk.later(APPROVE_DELAY_SECONDS)
    assert desk.desk.pressable() is outcome.plan


def test_a_version_withdrawn_meanwhile_is_not_installed(desk: Desk) -> None:
    """昨天查到 0.10.1，今天改發 0.10.2：按下去不能照裝 0.10.1。"""
    desk.github.publish("0.10.1")
    desk.check()
    newest = desk.github.publish("0.10.2")
    desk.press()
    assert "fetch" not in desk.github.asked
    assert desk.pointer().current == desk.running
    # 自動重查，換成新的那一版等人按
    desk.work()
    desk.tick()
    assert desk.plan().release == newest


def test_what_was_shown_when_pressed_is_what_counts(desk: Desk) -> None:
    """確認框開著時重查過：答「是」的是舊的那一版，不算。"""
    desk.github.publish("0.10.1")
    desk.check()
    shown = desk.plan()
    desk.github.publish("0.10.2")
    desk.check()
    desk.later(APPROVE_DELAY_SECONDS)
    desk.desk.agree(shown)
    assert desk.jobs == []


def test_nothing_more_after_switching(desk: Desk) -> None:
    desk.github.publish("0.10.1")
    desk.check()
    desk.press()
    desk.github.publish("0.10.2")
    desk.desk.check()
    desk.later(DAY_SECONDS)
    desk.tick()
    assert desk.jobs == []
    assert desk.desk.pressable() is None


def test_another_install_meanwhile_wins(desk: Desk, maker: VersionMaker) -> None:
    desk.github.publish("0.10.1")
    desk.check()
    other = maker.add("other", version="0.10.5")
    desk.desk.agree(desk.plan())
    desk.work()
    maker.point(other, desk.running)
    desk.tick()
    assert desk.pointer() == Pointer(other, desk.running)
    assert desk.desk.outcome == Outcome(VERSION_CHANGED, "0.10.1")


# --- 分支 ---


def test_another_branch_drops_what_was_found(desk: Desk) -> None:
    desk.github.publish("0.10.1", "dev")
    desk.check()
    desk.desk.choose(branch="main", auto=True)
    assert desk.desk.outcome is None
    desk.work()
    desk.tick()
    assert desk.desk.outcome == Outcome(NotPublished.kind)
    assert [branch for branch, _ in desk.github.opened] == ["dev", "main"]


def test_a_late_answer_for_the_other_branch_is_dropped(desk: Desk) -> None:
    desk.github.publish("0.10.1", "dev")
    desk.desk.check()
    late = desk.jobs.pop()
    desk.desk.choose(branch="main", auto=True)
    desk.work()
    late()
    desk.tick()
    assert desk.desk.outcome == Outcome(NotPublished.kind)


def test_the_branch_cannot_change_while_downloading(desk: Desk) -> None:
    release = desk.github.publish("0.10.1")
    desk.check()
    desk.desk.agree(desk.plan())
    desk.desk.choose(branch="main", auto=True)
    assert desk.choices.branch == "dev"
    desk.work()
    desk.tick()
    assert desk.pointer().current == release.digest


def test_only_the_automatic_switch_does_not_look_again(desk: Desk) -> None:
    desk.desk.choose(branch="dev", auto=False)
    assert desk.jobs == []
    desk.later(DAY_SECONDS)
    desk.tick()
    assert desk.jobs == []


# --- 什麼時候查 ---


def _ticks_until_a_check(desk: Desk) -> float:
    started = desk.now
    while not desk.jobs:
        desk.later(60)
        desk.tick()
    return desk.now - started


def _automatic(desk: Desk) -> Outcome:
    desk.tick()
    desk.work()
    desk.tick()
    assert desk.desk.outcome is not None
    return desk.desk.outcome


def test_it_looks_at_the_start_and_once_a_day(desk: Desk) -> None:
    desk.github.publish("0.10.0")
    assert _automatic(desk).kind == update_desk.LATEST
    assert _ticks_until_a_check(desk) == DAY_SECONDS


@pytest.mark.parametrize("error", [Unreachable(), Mismatch(), ValueError("x")])
def test_a_failure_is_tried_again_soon(desk: Desk, error: Exception) -> None:
    desk.github.broken["look"] = error
    _automatic(desk)
    assert _ticks_until_a_check(desk) == RETRY_SECONDS


def test_a_branch_without_a_release_is_asked_once_a_day(desk: Desk) -> None:
    assert _automatic(desk).kind == NotPublished.kind
    assert _ticks_until_a_check(desk) == DAY_SECONDS


def test_why_a_download_failed_stays_when_the_daily_check_is_due(desk: Desk) -> None:
    """每天那一次剛好在下載時到了：失敗的原因不能馬上被「正在查」蓋掉。"""
    desk.github.publish("0.10.1")
    desk.check()
    plan = desk.plan()
    desk.later(DAY_SECONDS - 60)
    desk.desk.agree(plan)
    desk.later(60)
    desk.github.broken["fetch"] = Unreachable()
    desk.work()
    desk.tick()
    assert desk.desk.outcome == Outcome(update_desk.BEHIND, "0.10.1")
    assert _ticks_until_a_check(desk) == RETRY_SECONDS


def test_a_failed_download_is_not_looked_up_again_before_the_day_is_over(desk: Desk) -> None:
    """按下去才失敗的，等人再按。"""
    desk.github.publish("0.10.1")
    desk.check()
    checked = desk.now
    desk.github.broken["fetch"] = Unreachable()
    desk.press()
    _ticks_until_a_check(desk)
    assert 0 <= desk.now - checked - DAY_SECONDS < 60


def test_a_new_version_is_told_once(desk: Desk) -> None:
    desk.github.publish("0.10.1")
    _automatic(desk)
    assert desk.notices() == [("offer", "0.10.1")]
    desk.later(DAY_SECONDS)
    _automatic(desk)
    assert desk.notices() == []
    desk.github.publish("0.10.2", python="3.14.11")
    desk.later(DAY_SECONDS)
    _automatic(desk)
    assert desk.notices() == [("reinstall", "0.10.2")]


def test_looking_by_hand_tells_nothing(desk: Desk) -> None:
    desk.github.publish("0.10.1")
    desk.check()
    assert desk.notices() == []


# --- 一直查不到 ---


def _notices(desk: Desk) -> list[str]:
    return [kind for kind, _version in desk.notices()]


@pytest.mark.parametrize(
    "step",
    [
        "unreachable",
        "only the first answer",
        "nothing published",
        "wrong content",
        "this one broke",
    ],
)
def test_a_week_without_an_answer_is_said_once_a_week(desk: Desk, step: str) -> None:
    if step == "only the first answer":
        desk.github.publish("0.10.1")
        desk.github.broken["manifest"] = Unreachable()
    elif step == "this one broke":
        (desk.helper / versions.folder_name(desk.running) / "touka_local" / "app.py").unlink()
    elif step != "nothing published":
        desk.github.broken["look"] = Unreachable() if step == "unreachable" else Mismatch()
    told = []
    for day in range(22):
        # 每天開機，半小時後再試一次
        _automatic(desk)
        desk.later(RETRY_SECONDS)
        _automatic(desk)
        if _notices(desk):
            told.append(day)
        desk.choices = UpdateChoices(desk.helper, lambda: desk.time)
        desk.later(DAY_SECONDS - RETRY_SECONDS)
        desk.open()
    assert told == [7, 14, 21]


def test_a_computer_that_was_off_looks_before_it_complains(desk: Desk) -> None:
    desk.github.publish("0.10.0")
    _automatic(desk)
    desk.later(QUIET_SECONDS * 2)
    desk.open()
    assert _automatic(desk).kind == update_desk.LATEST
    assert _notices(desk) == []


@pytest.mark.parametrize("restarted", [True, False])
def test_waking_up_without_a_network_is_not_a_week_without_an_answer(
    desk: Desk, restarted: bool
) -> None:
    """放長假回來，開機或醒來的那一刻還沒有網路：不能馬上說 7 天查不到。"""
    desk.github.publish("0.10.0")
    _automatic(desk)
    desk.later(QUIET_SECONDS * 2)
    if restarted:
        desk.open()
    desk.github.broken["look"] = Unreachable()
    _automatic(desk)
    assert _notices(desk) == []
    desk.later(RETRY_SECONDS)
    _automatic(desk)
    assert _notices(desk) == [update_desk.QUIET]


def test_a_clock_that_ran_ahead_does_not_hide_the_silence(desk: Desk) -> None:
    """電腦時間曾經快 60 天，那時查成功過；校正後一直連不上，不能等到 67 天才說。"""
    desk.time += 60 * DAY_SECONDS
    desk.choices.choose(branch="dev", auto=True)
    desk.choices.note(checked=True)
    desk.choices.note(checked=False)
    desk.time -= 60 * DAY_SECONDS
    desk.github.broken["look"] = Unreachable()
    _automatic(desk)
    desk.later(RETRY_SECONDS)
    _automatic(desk)
    assert _notices(desk) == [update_desk.QUIET]


def test_an_answer_starts_the_week_again(desk: Desk) -> None:
    desk.later(QUIET_SECONDS - DAY_SECONDS)
    desk.github.publish("0.10.0")
    _automatic(desk)
    assert desk.choices.checked_ago() == 0
    desk.github.broken["look"] = Unreachable()
    desk.later(QUIET_SECONDS - DAY_SECONDS)
    _automatic(desk)
    assert _notices(desk) == []
    assert desk.choices.checked_ago() == QUIET_SECONDS - DAY_SECONDS


def test_another_branch_starts_the_week_again(desk: Desk) -> None:
    desk.github.publish("0.10.0")
    _automatic(desk)
    desk.later(QUIET_SECONDS)
    desk.desk.choose(branch="main", auto=True)
    assert desk.choices.checked_ago() is None
    desk.work()
    desk.tick()
    desk.later(DAY_SECONDS)
    _automatic(desk)
    assert _notices(desk) == []


def test_only_whole_answers_count(desk: Desk) -> None:
    assert ANSWERED.isdisjoint(
        {
            NotPublished.kind,
            Unreachable.kind,
            update_desk.BEHIND,
            Mismatch.kind,
            update_desk.BROKEN,
        }
    )
    desk.github.publish("0.10.1")
    desk.github.broken["manifest"] = Unreachable()
    desk.check()
    assert desk.choices.checked_ago() is None


# --- 設定檔 ---


def _file(maker: VersionMaker) -> Any:
    return maker.helper / update_choices.UPDATE_FILE


def _open(maker: VersionMaker, now: float = 5.0) -> UpdateChoices:
    return UpdateChoices(maker.helper, lambda: now)


def test_no_file_means_main_and_automatic(maker: VersionMaker) -> None:
    choices = _open(maker)
    assert (choices.branch, choices.auto, choices.readable) == ("main", True, True)
    # 第一次啟動就是「多久沒查到」的起點
    assert _open(maker, 8.0).quiet_for() == 3.0


def test_choices_survive_a_restart(maker: VersionMaker) -> None:
    _open(maker).choose(branch="dev", auto=False)
    again = _open(maker)
    assert (again.branch, again.auto, again.readable) == ("dev", False, True)


def test_a_later_field_is_not_unreadable(maker: VersionMaker) -> None:
    """從以後的新版換回來：自動檢查不能就此關掉。"""
    _open(maker).choose(branch="dev", auto=True)
    payload = json.loads(_file(maker).read_text(encoding="utf-8"))
    _file(maker).write_text(json.dumps({**payload, "later": 1}), encoding="utf-8")
    again = _open(maker)
    assert (again.branch, again.auto, again.readable) == ("dev", True, True)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{",
        '{"branch": "wt/x", "auto": true}',
        '{"branch": "dev", "auto": 1}',
        '{"auto": true}',
        '{"branch": "dev", "auto": true, "checked_at": "x"}',
        '{"branch": "dev", "auto": true, "checked_at": true}',
        '{"branch": "dev", "auto": true, "warned_at": NaN}',
        '{"branch": ["dev"], "auto": true}',
        '{"branch": "dev", "auto": true, "warned_at": 1' + "0" * 400 + "}",
        pytest.param('{"branch": ' + "[" * 200_000, id="deeply nested"),
    ],
)
def test_an_unreadable_file_stops_the_automatic_check_until_someone_decides(
    maker: VersionMaker, text: str
) -> None:
    desk = Desk(maker)
    _file(maker).write_text(text, encoding="utf-8")
    desk.choices = UpdateChoices(maker.helper, lambda: desk.time)
    desk.open()
    assert (desk.choices.branch, desk.choices.auto, desk.choices.readable) == ("main", False, False)
    # 主視窗平常收著：不說的話，人不知道自動檢查關掉了
    assert desk.notices() == [(update_desk.UNREADABLE, "")]
    desk.later(DAY_SECONDS)
    desk.tick()
    assert desk.jobs == []
    # 按「檢查更新」不能順手把檔案寫好：提醒會不見，自動檢查還是關著
    desk.github.publish("0.10.0", "main")
    desk.check()
    assert _file(maker).read_text(encoding="utf-8") == text
    assert not _open(maker).readable
    desk.desk.choose(branch="dev", auto=True)
    assert _open(maker).readable


def test_deciding_again_starts_the_week(maker: VersionMaker) -> None:
    """讀不懂之後重新決定，分支剛好沒換：從那時起算 7 天，不能馬上說 7 天查不到。"""
    _file(maker).write_text("{", encoding="utf-8")
    _open(maker).choose(branch="main", auto=True)
    assert _open(maker, 8.0).quiet_for() == 3.0


def test_a_clock_that_was_wrong_is_not_believed(maker: VersionMaker) -> None:
    _open(maker, 10 * DAY_SECONDS).note(checked=True)
    assert _open(maker, 10 * DAY_SECONDS - 60).checked_ago() == 0
    assert _open(maker, 1.0).checked_ago() is None
    assert _open(maker, 1.0).quiet_for() > QUIET_SECONDS


def test_a_setting_that_cannot_be_saved_is_said(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_path: object, _text: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(update_choices, "durable_write_text", full)
    with pytest.raises(OSError, match="disk full"):
        desk.desk.choose(branch="main", auto=False)
    assert (desk.choices.branch, desk.choices.auto) == ("dev", True)
    # 記時間存不進去不擋檢查
    desk.github.publish("0.10.0")
    assert desk.check().kind in ANSWERED
