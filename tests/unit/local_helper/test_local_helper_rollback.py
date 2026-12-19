"""換回上一版：能不能換、換之前重新看一次、寫不進去時照實說（ADR-0358）。不碰 Tk，哪裡都跑得到。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from touka_local import rollback, versions, view
from touka_local.errors import Refused
from touka_local.rollback import VERSION_CHANGED, VERSION_WRITE, VersionBook
from touka_local.versions import Pointer
from touka_local.view import refusal_text, switch_button_text, switch_confirm_text, version_text

if TYPE_CHECKING:
    from conftest import VersionMaker


class Two:
    """裝過兩版的小幫手，現在跑的是新的那版。"""

    def __init__(self, maker: VersionMaker, **older: object) -> None:
        self.helper = maker.helper
        self.maker = maker
        self.old = maker.add("old", **{"version": "0.9.0", **older})
        self.new = maker.add("new", version="0.9.1", security_level=2)
        maker.point(self.new, self.old)
        self.book = VersionBook(maker.helper, self.new)

    def pointer(self) -> Pointer:
        return versions.read_pointer(self.helper)

    def refused(self, offer: rollback.Offer) -> str:
        before = self.pointer()
        with pytest.raises(Refused) as caught:
            self.book.switch_to(offer)
        assert self.pointer() == before
        assert self.book.switched is None
        return caught.value.code


def _offer(book: VersionBook) -> rollback.Offer:
    offer = book.offer()
    assert offer is not None
    return offer


def test_switching_swaps_the_two_versions(maker: VersionMaker) -> None:
    two = Two(maker)
    offer = _offer(two.book)
    assert (offer.mine.version, offer.other.version) == ("0.9.1", "0.9.0")
    two.book.switch_to(offer)
    assert two.pointer() == Pointer(two.old, two.new)
    assert versions.open_current(two.helper).name == versions.folder_name(two.old)
    assert two.book.switched == offer.other


def test_nothing_more_until_the_helper_is_opened_again(maker: VersionMaker) -> None:
    two = Two(maker)
    offer = _offer(two.book)
    two.book.switch_to(offer)
    assert two.book.offer() is None
    with pytest.raises(Refused) as caught:
        two.book.switch_to(offer)
    assert caught.value.code == VERSION_CHANGED
    # 重開之後，換回去的那版可以再換回來
    again = VersionBook(two.helper, two.old)
    assert _offer(again).other.version == "0.9.1"


def test_no_offer_without_a_version_before(maker: VersionMaker) -> None:
    digest = maker.add()
    maker.point(digest)
    assert VersionBook(maker.helper, digest).offer() is None
    # 不是從版本資料夾跑起來的
    assert VersionBook(maker.helper, None).offer() is None


def test_a_version_installed_meanwhile_is_not_undone(maker: VersionMaker) -> None:
    """小幫手開著時有人裝了 0.9.2：按「換回 0.9.0」不能寫到已經不是那樣的指標上。"""
    two = Two(maker)
    offer = _offer(two.book)
    newest = maker.add("newest", version="0.9.2")
    maker.point(newest, two.new)
    assert two.refused(offer) == VERSION_CHANGED
    assert two.book.offer() is None


def test_another_version_before_is_not_what_the_person_saw(maker: VersionMaker) -> None:
    two = Two(maker)
    offer = _offer(two.book)
    maker.point(two.new, maker.add("other", version="0.8.9"))
    assert two.refused(offer) == VERSION_CHANGED


def test_a_version_damaged_meanwhile_is_not_opened(maker: VersionMaker) -> None:
    two = Two(maker)
    offer = _offer(two.book)
    (two.helper / versions.folder_name(two.old) / "touka_local" / "app.py").write_bytes(b"x")
    assert two.refused(offer) == VERSION_CHANGED


@pytest.mark.parametrize(
    ("older", "problem"),
    [
        ({"state_format": 2}, versions.SWITCH_STATE),
        ({"python": "3.14.9"}, versions.SWITCH_PYTHON),
        ({"python_sha256": "0" * 64}, versions.SWITCH_PYTHON),
    ],
)
def test_versions_that_do_not_fit_are_refused(
    maker: VersionMaker, older: dict[str, object], problem: str
) -> None:
    two = Two(maker, **older)
    assert two.refused(_offer(two.book)) == problem


@pytest.mark.parametrize("why", ["layout", "file", "folder"])
def test_a_version_that_cannot_be_checked_is_said(maker: VersionMaker, why: str) -> None:
    """裝過更新的版本、修的是啟動檔（``LAYOUT`` 加一），或那一版壞了：警告不能跟著按鈕一起不見。"""
    two = Two(maker, **({"layout": versions.LAYOUT + 1} if why == "layout" else {}))
    folder = two.helper / versions.folder_name(two.old)
    if why == "file":
        (folder / "touka_local" / "app.py").unlink()
    elif why == "folder":
        folder.rename(two.helper / "gone")
    assert two.book.offer() is None
    assert two.book.trouble == rollback.OTHER_BROKEN
    assert "可能少了它的安全修補" in version_text("0.9.1", None, two.book)


@pytest.mark.parametrize("why", ["file", "pointer", "file, no other version"])
def test_this_version_being_broken_is_not_blamed_on_the_other(
    maker: VersionMaker, why: str
) -> None:
    two = Two(maker)
    if why == "file, no other version":
        maker.point(two.new)
    if why != "pointer":
        (two.helper / versions.folder_name(two.new) / "touka_local" / "app.py").unlink()
    else:
        (two.helper / versions.POINTER_FILE).write_bytes(b"{")
    assert two.book.offer() is None
    text = version_text("0.9.1", None, two.book)
    assert "這一版的檔案或紀錄不完整" in text
    assert versions.REINSTALL_HELP in text


def test_a_version_installed_meanwhile_is_said(maker: VersionMaker) -> None:
    two = Two(maker)
    maker.point(maker.add("newest", version="0.9.2"), two.new)
    assert two.book.offer() is None
    assert "已經裝了別的版本" in version_text("0.9.1", None, two.book)


def test_every_trouble_has_words() -> None:
    known = {rollback.OTHER_BROKEN, rollback.THIS_BROKEN, rollback.REPLACED}
    assert set(view._VERSION_TROUBLE) == known


def test_nothing_is_said_without_another_version(maker: VersionMaker) -> None:
    digest = maker.add()
    maker.point(digest)
    book = VersionBook(maker.helper, digest)
    assert version_text("0.9.0", book.offer(), book) == "小幫手 0.9.0"


def test_a_failed_write_is_said(maker: VersionMaker, monkeypatch: pytest.MonkeyPatch) -> None:
    two = Two(maker)

    def full(_path: object, _text: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(rollback, "durable_replace_text", full)
    assert two.refused(_offer(two.book)) == VERSION_WRITE


def test_the_words_follow_what_is_on_the_disk(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """寫檔說失敗，但讀得到的已經是換過的那份：照讀到的說。"""
    two = Two(maker)

    def half(_path: object, _text: str) -> None:
        maker.point(two.old, two.new)
        raise OSError("scanner")

    monkeypatch.setattr(rollback, "durable_replace_text", half)
    two.book.switch_to(_offer(two.book))
    assert two.book.switched is not None


# --- 給人看的字 ---


def test_the_confirm_says_what_is_lost(maker: VersionMaker) -> None:
    text = switch_confirm_text(_offer(Two(maker, protocol=4).book))
    for needed in ("換回小幫手 0.9.0", "再打開才生效", "安全修補", "租約會結束", "連不上 Touka"):
        assert needed in text


def test_the_confirm_says_nothing_extra_for_an_equal_version(maker: VersionMaker) -> None:
    text = switch_confirm_text(_offer(Two(maker, security_level=2).book))
    for extra in ("安全修補", "租約", "連不上"):
        assert extra not in text


def test_going_forward_ends_the_lease_without_a_warning(maker: VersionMaker) -> None:
    text = switch_confirm_text(_offer(Two(maker, security_level=3).book))
    assert "租約會結束" in text
    assert "安全修補" not in text


@pytest.mark.parametrize("level", [1, 2])
def test_the_row_of_the_newer_version(maker: VersionMaker, level: int) -> None:
    two = Two(maker, security_level=level)
    offer = _offer(two.book)
    assert version_text("0.9.1", offer, two.book) == "小幫手 0.9.1"
    assert switch_button_text(offer) == "換回 0.9.0"
    two.book.switch_to(offer)
    assert "已換成 0.9.0" in version_text("0.9.1", two.book.offer(), two.book)


def test_the_row_of_the_older_version_names_the_newer(maker: VersionMaker) -> None:
    two = Two(maker)
    maker.point(two.old, two.new)
    book = VersionBook(two.helper, two.old)
    text = version_text("0.9.0", _offer(book), book)
    assert "少了 0.9.1 的安全修補" in text


@pytest.mark.parametrize("code", [VERSION_CHANGED, VERSION_WRITE, versions.SWITCH_STATE])
def test_every_refusal_has_words(code: str) -> None:
    assert refusal_text(code) != refusal_text("no such code")


@pytest.mark.parametrize("code", [versions.SWITCH_PYTHON, versions.SWITCH_STATE])
def test_what_needs_a_reinstall_says_where(code: str) -> None:
    assert versions.REINSTALL_HELP in refusal_text(code)


# --- 換上剛下載好的新版（ADR-0358 B）。呼叫的人說什麼都不信，只看磁碟上核對過的 ---


def _newest(two: Two, **fields: object) -> str:
    """從 GitHub 放好、還沒換上的那一版。兩版的清單除了 ``fields`` 都一樣。"""
    return two.maker.add("newest", **{"version": "0.9.2", "security_level": 2, **fields})


def _not_adopted(two: Two, digest: str) -> str:
    before = two.pointer()
    with pytest.raises(Refused) as caught:
        two.book.adopt(digest)
    assert two.pointer() == before
    assert two.book.switched is None
    assert (two.helper / versions.folder_name(two.old)).is_dir()
    return caught.value.code


def test_a_new_version_takes_over_and_this_one_can_come_back(maker: VersionMaker) -> None:
    two = Two(maker)
    newest = _newest(two)
    two.book.adopt(newest)
    assert two.pointer() == Pointer(newest, two.new)
    assert two.book.switched is not None
    assert two.book.switched.version == "0.9.2"
    folders = {entry.name for entry in two.helper.iterdir() if entry.is_dir()}
    assert folders == {versions.folder_name(newest), versions.folder_name(two.new)}
    # 重開之前不再換
    assert _not_adopted_again(two, newest) == VERSION_CHANGED


def _not_adopted_again(two: Two, digest: str) -> str:
    with pytest.raises(Refused) as caught:
        two.book.adopt(digest)
    return caught.value.code


@pytest.mark.parametrize(
    "fields",
    [
        {"version": "0.9.1"},
        {"version": "0.9.0"},
        {"version": "0.8.10"},
        {"security_level": 1},
        {"python": "3.14.9"},
        {"python_sha256": "0" * 64},
        {"layout": versions.LAYOUT + 1},
    ],
)
def test_only_a_real_upgrade_takes_over(maker: VersionMaker, fields: dict[str, object]) -> None:
    two = Two(maker)
    assert _not_adopted(two, _newest(two, **fields)) == VERSION_CHANGED


def test_a_version_that_reads_fewer_records_does_not_take_over(maker: VersionMaker) -> None:
    two = Two(maker)
    two.new = maker.add("new", version="0.9.1", security_level=2, state_format=2)
    maker.point(two.new, two.old)
    two.book = VersionBook(maker.helper, two.new)
    assert _not_adopted(two, _newest(two)) == VERSION_CHANGED


@pytest.mark.parametrize("why", ["damaged", "missing", "installed meanwhile", "pointer broken"])
def test_the_disk_is_checked_again_before_taking_over(maker: VersionMaker, why: str) -> None:
    two = Two(maker)
    newest = _newest(two)
    if why == "damaged":
        (two.helper / versions.folder_name(newest) / "touka_local" / "app.py").write_bytes(b"x")
    elif why == "missing":
        newest = "0" * 64
    elif why == "installed meanwhile":
        maker.point(maker.add("other", version="0.9.5"), two.new)
    else:
        (two.helper / versions.POINTER_FILE).write_bytes(b"{")
        assert _not_adopted_again(two, newest) == VERSION_CHANGED
        return
    assert _not_adopted(two, newest) == VERSION_CHANGED


def test_the_version_before_coming_back_as_an_update_is_not_deleted(maker: VersionMaker) -> None:
    """換回過一次之後，那一版重新下載再換上：它同時是「原本的上一版」。"""
    two = Two(maker)
    newest = _newest(two)
    maker.point(two.new, newest)
    two.book.adopt(newest)
    assert two.pointer() == Pointer(newest, two.new)
    assert versions.open_current(two.helper).name == versions.folder_name(newest)


def test_a_pointer_that_cannot_be_written_keeps_both(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    two = Two(maker)

    def full(_path: object, _text: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(rollback, "durable_replace_text", full)
    assert _not_adopted(two, _newest(two)) == VERSION_WRITE


def test_a_locked_old_folder_does_not_undo_the_update(
    maker: VersionMaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    two = Two(maker)
    newest = _newest(two)

    def locked(_folder: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(rollback, "remove_tree", locked)
    two.book.adopt(newest)
    assert two.pointer() == Pointer(newest, two.new)
