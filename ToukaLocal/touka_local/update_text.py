"""更新列、確認框與通知的文字（ADR-0358 B）。不碰視窗。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from touka_local import update_desk, versions
from touka_local.updater import Mismatch, NotPublished, Unreachable
from touka_local.view import clean_reason, refusal_text

if TYPE_CHECKING:
    from touka_local.update_desk import Outcome, Plan, UpdateDesk

UPDATE_LABEL: Final = "更新"
CHECK_LABEL: Final = "檢查更新"
BRANCH_LABEL: Final = "跟哪個分支："
AUTO_LABEL: Final = "自動檢查"
UPDATE_CONFIRM_TITLE: Final = "更新小幫手"
CHOICES_NOT_SAVED: Final = "更新的設定存不進去，照舊。"
_UNREADABLE: Final = "更新的設定讀不懂，已改成不自動檢查。請重新選分支、勾「自動檢查」"
_WORKING: Final = {
    update_desk.CHECKING: "正在查有沒有新版……",
    update_desk.BRINGING: "正在下載並核對新版……",
}
_OUTCOMES: Final = {
    update_desk.LATEST: "已經是最新版（{branch} 上是 {version}）",
    update_desk.OLDER: "{branch} 上是 {version}，比現在這一版舊，不會換",
    update_desk.SWAPPED: "{version} 你換掉過。要再試，按上面的「換回 {version}」，或等下一版",
    update_desk.OFFER: "有新版 {version}",
    update_desk.REINSTALL: "有新版 {version}，這次要用一行指令重裝。" + versions.REINSTALL_HELP,
    update_desk.WEAKER: (
        "{branch} 上的 {version} 少了現在這一版的安全修補，或讀不懂現在的紀錄，所以不提供更新"
    ),
    NotPublished.kind: "{branch} 還沒有可以更新的版本",
    Unreachable.kind: "連不上 GitHub，不知道有沒有新版",
    update_desk.BEHIND: "有新版 {version}，但下載不到。請晚一點再按「檢查更新」",
    Mismatch.kind: "GitHub 給的內容和官方紀錄不符，沒有更新。請晚一點再按「檢查更新」",
    update_desk.NO_ROOM: "新版 {version} 放不進來（磁碟滿了或被防毒擋住）。處理好再按「檢查更新」",
    update_desk.STUCK: (
        "現在查不了：這一版的檔案不完整，或已經裝了別的版本。結束小幫手再打開，會看到現在的情況"
    ),
    update_desk.BROKEN: "查更新時出了問題，細節在紀錄檔 helper.log",
}
_FROM_DEV: Final = "。小幫手是照 dev 的頁面裝的話，請把分支選成 dev"
_PROTOCOL: Final = (
    "・這一版要配新版的 Touka：Touka 更新過就直接按，還沒的話先更新 Touka，不然會連不上"
)
_LEASE: Final = "・更新後租約會結束，要重新開"
_ONE_WAY: Final = "・更新後不能換回現在這一版"
_UNITS: Final = ((24 * 60 * 60, "天"), (60 * 60, "小時"), (60, "分鐘"))


def _offer_text(plan: Plan) -> str:
    mine, new = plan.mine, plan.manifest
    notes = (
        (new.protocol != mine.protocol, _PROTOCOL),
        (new.security_level != mine.security_level, _LEASE),
        (plan.one_way, _ONE_WAY),
    )
    lines = [f"這版改了什麼：{clean_reason(plan.release.summary)}"]
    return "\n".join(lines + [note for wanted, note in notes if wanted])


def _ago_text(seconds: float | None) -> str:
    """不換算成當地時鐘（小幫手載入不到時間的 SSOT）。"""
    if seconds is None:
        return "還沒查成功過"
    for size, unit in _UNITS:
        if seconds >= size:
            return f"上次查到：{int(seconds // size)} {unit}前"
    return "上次查到：剛剛"


def update_text(desk: UpdateDesk) -> str:
    """更新列。換過版本、等人重開時是空的：版本列會說。"""
    if desk.settled:
        return ""
    lines = []
    outcome, branch = desk.outcome, desk.choices.branch
    if desk.working:
        lines.append(_WORKING[desk.working])
    elif outcome is not None:
        words = _OUTCOMES.get(outcome.kind) or refusal_text(outcome.kind)
        text = words.format(branch=branch, version=outcome.version)
        if outcome.kind == NotPublished.kind and branch != "dev":
            text += _FROM_DEV
        lines.append(text)
        if outcome.plan is not None:
            lines.append(_offer_text(outcome.plan))
    if not desk.choices.readable:
        lines.append(_UNREADABLE)
    lines.append(_ago_text(desk.choices.checked_ago()))
    return "\n".join(lines)


def update_button_text(outcome: Outcome | None) -> str:
    """按鈕寫清楚會換成哪一版。"""
    return f"更新到 {outcome.version}" if outcome is not None and outcome.plan else UPDATE_LABEL


def update_confirm_text(plan: Plan) -> str:
    """換不回來的更新才問。"""
    return (
        f"要更新到 {plan.release.version} 嗎？\n\n"
        f"新版存紀錄的方式不同，更新之後不能換回 {plan.mine.version}。"
    )


def update_notice_text(outcome: Outcome) -> str:
    """Windows 通知：只寫版號，不放 GitHub 上的說明。"""
    if outcome.kind == update_desk.QUIET:
        return "已經 7 天查不到小幫手有沒有新版。打開小幫手看原因"
    if outcome.kind == update_desk.UNREADABLE:
        return "小幫手的更新設定讀不懂，已改成不自動檢查。打開小幫手重新選"
    if outcome.kind == update_desk.REINSTALL:
        return f"小幫手有新版 {outcome.version}，這次要重裝。打開小幫手看怎麼做"
    return f"小幫手有新版 {outcome.version}。打開小幫手，按「更新到 {outcome.version}」"
