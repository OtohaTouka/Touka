"""一鍵更新的判斷（ADR-0358 B）：要不要提供、什麼時候查、人按了之後放好並換上。不碰視窗。

- 連線與寫檔在背景執行緒，一次一件；結果放在那件工作自己的盒子裡，``tick``（視窗的執行緒）才拿出來。
  換了分支就不看舊的盒子。
- 換指標只在 ``tick`` 裡，而且只在人按過「更新到 X」（``agree``）之後；自動檢查走不到那裡。
- 完全不看 Touka 說什麼。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from touka_local import versions
from touka_local.approval import APPROVE_DELAY_SECONDS
from touka_local.errors import Refused
from touka_local.fsops import place_files
from touka_local.updater import (
    CHECK_SECONDS,
    FETCH_SECONDS,
    Mismatch,
    NotPublished,
    Session,
    Unreachable,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from touka_local.fsops import Clock
    from touka_local.rollback import VersionBook
    from touka_local.update_choices import UpdateChoices
    from touka_local.updater import Release
    from touka_local.versions import Manifest

logger = logging.getLogger(__name__)

CHECKING: Final = "checking"
BRINGING: Final = "bringing"
# 查成功：整個判斷都做完了
LATEST: Final = "latest"
OLDER: Final = "older"
SWAPPED: Final = "swapped"
OFFER: Final = "offer"
REINSTALL: Final = "reinstall"
WEAKER: Final = "weaker"
ANSWERED: Final = frozenset({LATEST, OLDER, SWAPPED, OFFER, REINSTALL, WEAKER})
# 沒查成，或沒換成（另外三種是 updater 的例外自己帶的 kind）
BEHIND: Final = "behind"
NO_ROOM: Final = "no_room"
STUCK: Final = "stuck"
BROKEN: Final = "broken"
# 只在內部用：放好了等著換上；按下時官方剛換了版本，要重查
PLACED: Final = "placed"
CHANGED: Final = "changed"
# 通知
QUIET: Final = "quiet"
UNREADABLE: Final = "unreadable"

DAY_SECONDS: Final = 24 * 60 * 60.0
RETRY_SECONDS: Final = 30 * 60.0
QUIET_SECONDS: Final = 7 * DAY_SECONDS


@dataclass(frozen=True)
class Plan:
    """可以換上的那一版。人按下去之後就照這一份，不再變。"""

    release: Release
    data: bytes
    mine: Manifest
    manifest: Manifest

    @property
    def one_way(self) -> bool:
        """更新之後換不回現在這一版。"""
        return self.manifest.state_format != self.mine.state_format


@dataclass(frozen=True)
class Outcome:
    """一件工作的結果。"""

    kind: str
    version: str = ""
    plan: Plan | None = None


def survey(session: Session, mine: Manifest, swappable: str | None, *, own_python: bool) -> Outcome:
    """這個分支建議的版本要不要提供。``swappable`` 是「換回」按鈕現在換得過去的那一版。"""
    release = session.look()
    version = release.version
    theirs, ours = versions.release_key(version), versions.release_key(mine.version)
    if theirs <= ours:
        return Outcome(LATEST if theirs == ours else OLDER, version)
    if release.digest == swappable:
        return Outcome(SWAPPED, version)
    try:
        data = session.read_manifest(release)
    except Unreachable:
        return Outcome(BEHIND, version)
    try:
        manifest = versions.parse_manifest(data)
    except versions.VersionUnusable:
        return Outcome(REINSTALL, version)
    problem = versions.upgrade_problem(mine, manifest)
    if manifest.layout != versions.LAYOUT or problem == versions.SWITCH_PYTHON or not own_python:
        return Outcome(REINSTALL, version)
    if problem is not None:
        return Outcome(WEAKER, version)
    return Outcome(OFFER, version, Plan(release, data, mine, manifest))


def bring(session: Session, plan: Plan, helper_dir: Path) -> Outcome:
    """下載並放好，還沒換上。先重讀一次建議的版本：剛撤回的不裝。"""
    release = plan.release
    try:
        if session.look() != release:
            return Outcome(CHANGED)
        files = session.fetch(release, plan.manifest)
    except Unreachable:
        return Outcome(BEHIND, release.version)
    folder = helper_dir / versions.folder_name(release.digest)
    try:
        place_files(folder, {versions.MANIFEST_FILE: plan.data, **files})
        versions.verify(helper_dir, release.digest)
    except (OSError, versions.VersionUnusable):
        logger.exception("%s could not be put in place", release.version)
        return Outcome(NO_ROOM, release.version)
    return Outcome(PLACED, release.version, plan)


def _finished(work: Callable[[], Outcome]) -> Outcome:
    """不管出什麼事都有結果，畫面才離得開「檢查中」。"""
    try:
        return work()
    except (NotPublished, Unreachable, Mismatch) as exc:
        logger.warning("checking for an update: %s", exc.kind, exc_info=exc.__cause__)
        return Outcome(exc.kind)
    except Exception:
        logger.exception("the update check failed")
        return Outcome(BROKEN)


class UpdateDesk:
    """``tick``、``check``、``choose``、``agree`` 都在視窗的執行緒上呼叫。"""

    def __init__(
        self,
        *,
        book: VersionBook,
        choices: UpdateChoices,
        helper_dir: Path,
        python_dir: Path,
        spawn: Callable[[Callable[[], None]], None],
        clock: Clock,
        connect: Callable[[str, float], Session] = Session,
    ) -> None:
        self._book = book
        self.choices = choices
        self._helper = helper_dir
        self._python = python_dir
        self._spawn = spawn
        self._clock = clock
        self._connect = connect
        self.working = ""
        self.outcome: Outcome | None = None
        self._box: list[Outcome] = []
        self._auto = False
        self._next_auto = clock()
        self._offered_at = 0.0
        self._told: set[str] = set()
        # 上一次檢查就連不上
        self._offline = False
        # 要發的通知，視窗拿走就沒了
        self.notices = [] if choices.readable else [Outcome(UNREADABLE)]

    # --- 給視窗看的 ---

    @property
    def settled(self) -> bool:
        """換過版本，等人重開：這次執行不再查、也不再換。"""
        return self._book.switched is not None

    def pressable(self) -> Plan | None:
        """現在按得下去的「更新到 X」。剛出現時先不能按：連按「檢查更新」不會誤按到它。"""
        waited = self._clock() - self._offered_at >= APPROVE_DELAY_SECONDS
        ready = waited and not self.working and not self.settled
        return self.outcome.plan if self.outcome is not None and ready else None

    # --- 人按的 ---

    def choose(self, *, branch: str, auto: bool) -> None:
        """改設定；存不進去丟 ``OSError``。換分支會丟掉正在查的結果、馬上重查。"""
        if self.working == BRINGING:
            return
        moved = branch != self.choices.branch
        self.choices.choose(branch=branch, auto=auto)
        if moved:
            self.working, self.outcome, self._box = "", None, []
            self.check()

    def agree(self, plan: Plan) -> None:
        """「更新到 X」：只有按鈕叫得到。問的時候畫面換成別的版本了，就不算。"""
        if self.pressable() is plan:
            self._start(BRINGING, FETCH_SECONDS, lambda session: bring(session, plan, self._helper))

    def check(self, *, auto: bool = False) -> None:
        """「檢查更新」，或時間到了自己查。"""
        if self.working or self.settled:
            return
        self._auto = auto
        self.outcome = None
        self._next_auto = self._clock() + RETRY_SECONDS
        found, mine = self._book.offer(), self._book.mine()
        if mine is None:
            self._checked(Outcome(STUCK))
            return
        swaps = found is not None and versions.switch_problem(mine, found.other) is None
        swappable = found.digest if found is not None and swaps else None
        own_python = self._python.resolve() == (self._helper / f"python-{mine.python}").resolve()
        self._start(
            CHECKING,
            CHECK_SECONDS,
            lambda session: survey(session, mine, swappable, own_python=own_python),
        )

    def _start(self, kind: str, seconds: float, work: Callable[[Session], Outcome]) -> None:
        box: list[Outcome] = []
        branch = self.choices.branch

        def job() -> Outcome:
            with self._connect(branch, seconds) as session:
                return work(session)

        self.working, self._box = kind, box
        try:
            self._spawn(lambda: box.append(_finished(job)))
        except RuntimeError:
            logger.exception("the update check could not start")
            box.append(Outcome(BROKEN))

    def tick(self, *, busy: bool) -> None:
        """視窗每隔一下呼叫。``busy``：有對話框開著，先不換版本。"""
        if self.working and self._box and not (busy and self._box[0].kind == PLACED):
            kind, outcome = self.working, self._box[0]
            self.working, self._box = "", []
            if kind == BRINGING:
                self._brought(outcome)
            else:
                self._checked(outcome)
        if self.choices.auto and self._clock() >= self._next_auto:
            self.check(auto=True)

    def _brought(self, outcome: Outcome) -> None:
        # 每天那一次剛好這時候到了也先等：不然沒換成的原因馬上被「正在查」蓋掉
        self._next_auto = max(self._next_auto, self._clock() + RETRY_SECONDS)
        if outcome.kind == CHANGED:
            self.check()
        elif outcome.kind != PLACED or outcome.plan is None:
            self.outcome = outcome
        else:
            try:
                self._book.adopt(outcome.plan.release.digest)
            except Refused as exc:
                self.outcome = Outcome(exc.code, outcome.version)

    def _checked(self, outcome: Outcome) -> None:
        self.outcome = outcome
        self._offered_at = self._clock()
        answered = outcome.kind in ANSWERED
        wait = DAY_SECONDS if answered or outcome.kind == NotPublished.kind else RETRY_SECONDS
        self._next_auto = self._clock() + wait
        if answered:
            self.choices.note(checked=True)
        # 剛開機、剛醒來常常還沒有網路：第一次連不上先不提醒，30 分鐘後再連不上才算
        first, self._offline = not self._offline, outcome.kind == Unreachable.kind
        if not self._auto:
            return
        if outcome.kind in (OFFER, REINSTALL) and outcome.version not in self._told:
            self._told.add(outcome.version)
            self.notices.append(outcome)
        waiting = first and self._offline
        if not answered and not waiting and self.choices.quiet_for() >= QUIET_SECONDS:
            self.choices.note(checked=False)
            self.notices.append(Outcome(QUIET))
