"""權限表的位元組（ADR-0353 PR 4c-2）：加一條、拿掉同一條，別人的項目一個位元組都不變。"""

from __future__ import annotations

import pytest
from touka_local import acl

# 形狀照 2026-12-09 在這台電腦讀到的 WinSta0（識別碼換成假的）
ME = "S-1-5-21-1111111111-2222222222-3333333333-1001"
LOGON = "S-1-5-5-0-466918"
APPS, TIGHT_APPS = "S-1-15-2-1", "S-1-15-2-2"
SYSTEM, ADMINS = "S-1-5-18", "S-1-5-32-544"
STATION = [
    (0, 0x04, 0x30, ME),
    (0, 0x0B, 0xF0000000, LOGON),
    (0, 0x04, 0xF037F, LOGON),
    (0, 0x0B, 0xC0000000 | 0x13F, ADMINS),
    (0, 0x0B, 0xF0000000, SYSTEM),
    (0, 0x0B, 0xA0000000, TIGHT_APPS),
    (0, 0x04, 0x20327, TIGHT_APPS),
    (0, 0x0B, 0xA0000000, APPS),
    (0, 0x04, 0x20327, APPS),
]


def _entry(kind: int, flags: int, mask: int, sid: str) -> bytes:
    body = mask.to_bytes(4, "little") + acl.sid_bytes(sid)
    return bytes((kind, flags)) + (len(body) + 4).to_bytes(2, "little") + body


def _table(rows: list[tuple[int, int, int, str]], *, spare: int = 0) -> bytes:
    """``spare``：權限表後面沒用到的空間，Windows 讀出來的常常有。"""
    body = b"".join(_entry(*row) for row in rows)
    size = 8 + len(body) + spare
    head = b"\x02\x00" + size.to_bytes(2, "little") + len(rows).to_bytes(2, "little") + b"\0\0"
    return head + body + b"\xcc" * spare


def _descriptor(table: bytes | None, *, label: bytes = b"") -> bytes:
    """像 Windows 讀出來的那樣：擁有者、群組、（標籤、）權限表都在後面。"""
    owner, group = acl.sid_bytes(ME), acl.sid_bytes(ADMINS)
    control = 0x8000 | (0x0004 if table is not None else 0) | (0x0010 if label else 0)
    at = 20
    places = []
    for part in (owner, group, label, table or b""):
        places.append(at if part else 0)
        at += len(part)
    head = b"\x01\x00" + control.to_bytes(2, "little")
    return (
        head
        + b"".join(place.to_bytes(4, "little") for place in places)
        + owner
        + group
        + label
        + (table or b"")
    )


@pytest.mark.parametrize(
    "text", [ME, LOGON, APPS, SYSTEM, "S-1-15-2-" + "-".join(["4294967295"] * 7)]
)
def test_an_identifier_survives_the_round_trip(text: str) -> None:
    assert acl.sid_text(acl.sid_bytes(text)) == text


@pytest.mark.parametrize(
    "text", ["", "S-2-5-18", "S-1-5", "S-1-5-x", "S-1-5-4294967296", "S-1-5-18-"]
)
def test_a_broken_identifier_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="identifier"):
        acl.sid_bytes(text)


def test_adding_and_taking_out_leaves_everything_else_as_it_was() -> None:
    before = acl.entries(_table(STATION, spare=40))
    mine = acl.allow(ME, 0x20327)
    assert mine not in before
    added = acl.entries(acl.table([*before, mine]))
    assert added[:-1] == before
    assert added[-1] == mine
    assert acl.entries(acl.table([entry for entry in added if entry != mine])) == before


def test_another_entry_for_the_same_person_is_not_mine() -> None:
    """WinSta0 本來就有一條給使用者本人的：權利不同、旗標不同都不是我加的那一條。"""
    mine = acl.allow(ME, 0x20327)
    others = [_entry(0, 0x04, 0x20327, ME), _entry(0, 0, 0x20326, ME), _entry(1, 0, 0x20327, ME)]
    assert mine not in others


@pytest.mark.parametrize("spare", [0, 12])
def test_the_table_is_read_out_of_a_descriptor(spare: int) -> None:
    table = _table(STATION, spare=spare)
    read = acl.table_in(_descriptor(table, label=_table([(0x11, 0, 1, "S-1-16-8192")])))
    assert read is not None
    assert acl.entries(read) == acl.entries(table)


def test_no_table_at_all_is_not_an_empty_one() -> None:
    """沒有權限表等於誰都可以；空的權限表等於誰都不行。"""
    assert acl.table_in(_descriptor(None)) is None
    empty = acl.table_in(_descriptor(_table([])))
    assert empty is not None
    assert acl.entries(empty) == []


def test_only_the_table_is_swapped() -> None:
    label = _table([(0x11, 0, 1, "S-1-16-4096")])
    wanted = acl.table([acl.allow(APPS, 1)])
    made = acl.with_table(_descriptor(_table(STATION), label=label), wanted)
    assert acl.table_in(made) == wanted
    assert acl.parts_of(made)[:3] == (acl.sid_bytes(ME), acl.sid_bytes(ADMINS), label)


def test_what_a_new_desktop_would_get() -> None:
    """沒有指定權限的新桌面，拿到的是 WinSta0 上會往下傳的那幾條，換成桌面的權利。"""
    got = acl.entries(acl.desktop_default(_table(STATION)))
    assert got == [
        acl.allow(LOGON, 0xF01FF),
        # 一般的權利留下桌面認得的，加上通用的讀取與執行換算出來的
        acl.allow(ADMINS, 0x201FF),
        acl.allow(SYSTEM, 0xF01FF),
        acl.allow(TIGHT_APPS, 0x20141),
        acl.allow(APPS, 0x20141),
    ]


def test_a_deny_that_is_passed_down_stays_a_deny() -> None:
    (entry,) = acl.entries(acl.desktop_default(_table([(1, 0x0B, 0x10000000, APPS)])))
    assert entry[0] == 1


@pytest.mark.parametrize(
    "broken",
    [
        b"",
        b"\x02\x00\x08\x00\x01\x00\x00\x00",
        _table(STATION)[:-4],
        b"\x02\x00\x10\x00\x01\x00\x00\x00" + b"\x00\x00\x03\x00" + b"\0" * 4,
    ],
)
def test_a_broken_table_is_refused(broken: bytes) -> None:
    with pytest.raises(ValueError, match="permission"):
        acl.entries(broken)
