"""權限表的位元組（ADR-0353 PR 4c-2）：拆開、加一條、拿掉一條，不經過文字來回轉換。

改的是 Windows 共用的東西（這次登入的 WinSta0）：別人的項目一個位元組都不能變，轉不成文字的也要
原樣留著。這裡只算，讀和寫在 ``cage_launch_api.py``。
"""

from __future__ import annotations

import re
from typing import Final

_SID: Final = re.compile(r"S-1-(\d{1,10})((?:-\d{1,10}){1,15})")
_BROKEN_SID: Final = "not an identifier"
_BROKEN_TABLE: Final = "not a permission table"
_ALLOW: Final = 0
_TABLE_HEAD: Final = 8
_ENTRY_HEAD: Final = 8
_DESCRIPTOR_HEAD: Final = 20
_SELF_RELATIVE: Final = 0x8000
_HAS_TABLE: Final = 0x0004
# 沿用到裡面的東西（物件、容器）
_PASSED_DOWN: Final = 0x01 | 0x02
_PROTECTED: Final = 0x1000
# 通用的讀、寫、執行、全部，換成桌面與視窗站自己的權利（Desktop／Window Station Security）
_GENERIC: Final = (0x80000000, 0x40000000, 0x20000000, 0x10000000)
DESK_RIGHTS: Final = (0x20041, 0x200BE, 0x20100, 0xF01FF)
STATION_MAPPING: Final = (0x20303, 0x2001C, 0x20060, 0xF037F)
_SPECIFIC_RIGHTS: Final = 0x01FFFFFF


def sid_bytes(text: str) -> bytes:
    """``S-1-…`` 的二進位。"""
    found = _SID.fullmatch(text)
    parts = [int(part) for part in found[2].split("-")[1:]] if found else []
    if found is None or any(part > 0xFFFFFFFF for part in parts):
        raise ValueError(_BROKEN_SID)
    head = bytes((1, len(parts))) + int(found[1]).to_bytes(6, "big")
    return head + b"".join(part.to_bytes(4, "little") for part in parts)


def sid_text(data: bytes) -> str:
    """二進位換回 ``S-1-…``；後面多的不看。"""
    parts = [_number(data, 8 + 4 * at, 4) for at in range(data[1])]
    return "-".join(("S-1", str(int.from_bytes(data[2:8], "big")), *map(str, parts)))


def entries(table_bytes: bytes) -> list[bytes]:
    """權限表裡的每一條，原樣。"""
    found, at = [], _TABLE_HEAD
    if len(table_bytes) < _TABLE_HEAD:
        raise ValueError(_BROKEN_TABLE)
    for _ in range(_number(table_bytes, 4, 2)):
        size = _number(table_bytes, at + 2, 2)
        if size < _ENTRY_HEAD or at + size > len(table_bytes):
            raise ValueError(_BROKEN_TABLE)
        found.append(table_bytes[at : at + size])
        at += size
    return found


def table(rows: list[bytes]) -> bytes:
    """把每一條組回一張權限表。"""
    body = b"".join(rows)
    size = (_TABLE_HEAD + len(body)).to_bytes(2, "little")
    return b"\x02\x00" + size + len(rows).to_bytes(2, "little") + b"\0\0" + body


def allow(sid: str, rights: int) -> bytes:
    """一條「允許」，不往下傳。"""
    return _entry(_ALLOW, rights, sid_bytes(sid))


def _entry(kind: int, rights: int, sid: bytes) -> bytes:
    size = _ENTRY_HEAD + len(sid)
    return bytes((kind, 0)) + size.to_bytes(2, "little") + rights.to_bytes(4, "little") + sid


def parts_of(descriptor: bytes) -> tuple[bytes, bytes, bytes, bytes | None]:
    """（擁有者、群組、標籤、權限表）；沒有的是空的，沒有權限表是 None。"""
    places = [_number(descriptor, 4 + 4 * at, 4) for at in range(4)]
    owner, group = (
        descriptor[at : at + 8 + 4 * descriptor[at + 1]] if at else b"" for at in places[:2]
    )
    label, rights = (
        descriptor[at : at + _number(descriptor, at + 2, 2)] if at else None for at in places[2:]
    )
    return owner, group, label or b"", rights


def table_in(descriptor: bytes) -> bytes | None:
    """描述元裡的權限表；None 是沒有權限表（誰都可以），不是空的。"""
    return parts_of(descriptor)[3] if _number(descriptor, 2, 2) & _HAS_TABLE else None


def with_table(descriptor: bytes, new: bytes) -> bytes:
    """換掉權限表，其他的（擁有者、群組、標籤）照舊。"""
    owner, group, label, _old = parts_of(descriptor)
    at, places = _DESCRIPTOR_HEAD, b""
    for part in (owner, group, label, new):
        places += (at if part else 0).to_bytes(4, "little")
        at += len(part)
    control = _number(descriptor, 2, 2) | _SELF_RELATIVE | _HAS_TABLE
    head = descriptor[:2] + control.to_bytes(2, "little")
    return head + places + owner + group + label + new


def descriptor(owner: str, new: bytes) -> bytes:
    """新東西的描述元：擁有者與權限表，不沿用別的。"""
    head = b"\x01\x00" + (_SELF_RELATIVE | _HAS_TABLE | _PROTECTED).to_bytes(2, "little")
    who = sid_bytes(owner)
    # 擁有者和群組是同一個；沒有標籤
    places = (_DESCRIPTOR_HEAD, _DESCRIPTOR_HEAD, 0, _DESCRIPTOR_HEAD + len(who))
    return head + b"".join(at.to_bytes(4, "little") for at in places) + who + new


def desktop_default(station: bytes) -> bytes:
    """沒有指定權限的新桌面會拿到的權限表：WinSta0（``station``）上往下傳的那幾條。"""
    made = []
    for entry in entries(station):
        rights = _number(entry, 4, 4)
        if entry[1] & _PASSED_DOWN:
            mapped = rights & _SPECIFIC_RIGHTS
            for generic, meaning in zip(_GENERIC, DESK_RIGHTS, strict=True):
                mapped |= meaning if rights & generic else 0
            made.append(_entry(entry[0], mapped, entry[_ENTRY_HEAD:]))
    return table(made)


def _number(data: bytes, at: int, size: int) -> int:
    return int.from_bytes(data[at : at + size], "little")
