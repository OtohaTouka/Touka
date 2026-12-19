"""手工組 git 的檔案格式（物件、pack、idx、index），讀 git 的測試共用.

每個欄位看得見，才能組出壞掉或惡意的版本；格式見 git 的 ``Documentation/gitformat-pack.txt`` 與
``gitformat-index.txt``。只產生 bytes，不碰檔案系統、不跑 git。
"""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import dataclass, field

from src.utils import git_objects
from src.utils.git_objects import GitReadError

TYPE_CODES = {"commit": 1, "tree": 2, "blob": 3, "tag": 4}
OFS_DELTA, REF_DELTA = 6, 7
REGULAR, EXECUTABLE, LINK, GITLINK, TREE = 0o100644, 0o100755, 0o120000, 0o160000, 0o40000
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
OBJECTS = (".git", "objects")


def object_id(kind: str, data: bytes) -> str:
    header = f"{kind} {len(data)}".encode() + b"\0"
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def loose(kind: str, data: bytes, *, declared: int | None = None) -> bytes:
    size = len(data) if declared is None else declared
    return zlib.compress(f"{kind} {size}".encode() + b"\0" + data)


def tree(entries: list[tuple[int, bytes, str]]) -> bytes:
    return b"".join(
        f"{mode:o} ".encode() + name + b"\0" + bytes.fromhex(oid) for mode, name, oid in entries
    )


def commit(
    tree_id: str,
    parents: tuple[str, ...] = (),
    message: bytes = b"subject\n\nbody\n",
    *,
    when: int = 1_700_000_000,
    extra: bytes = b"",
) -> bytes:
    lines = [f"tree {tree_id}".encode()]
    lines += [f"parent {p}".encode() for p in parents]
    lines.append(f"author A U Thor <a@example.com> {when} +0800".encode())
    lines.append(f"committer C O Mitter <c@example.com> {when} +0800".encode())
    return b"\n".join(lines) + b"\n" + extra + b"\n" + message


def delta_size(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def copy_op(offset: int, size: int) -> bytes:
    op, tail = 0x80, bytearray()
    for i in range(4):
        if (offset >> (8 * i)) & 0xFF:
            op |= 1 << i
            tail.append((offset >> (8 * i)) & 0xFF)
    for i in range(3):
        if (size >> (8 * i)) & 0xFF:
            op |= 0x10 << i
            tail.append((size >> (8 * i)) & 0xFF)
    return bytes([op]) + bytes(tail)


def insert_ops(data: bytes) -> bytes:
    return b"".join(
        bytes([len(data[i : i + 127])]) + data[i : i + 127] for i in range(0, len(data), 127)
    )


def make_delta(base: bytes, result: bytes) -> bytes:
    """結果開頭和 base 相同的部分用複製，其他用插入."""
    same = 0
    while same < min(len(base), len(result)) and base[same] == result[same]:
        same += 1
    body = (copy_op(0, same) if same else b"") + insert_ops(result[same:])
    return delta_size(len(base)) + delta_size(len(result)) + body


def _entry_header(type_code: int, size: int) -> bytes:
    out = bytearray([(type_code << 4) | (size & 0x0F)])
    size >>= 4
    while size:
        out[-1] |= 0x80
        out.append(size & 0x7F)
        size >>= 7
    return bytes(out)


def ofs_bytes(distance: int) -> bytes:
    out = [distance & 0x7F]
    distance >>= 7
    while distance:
        distance -= 1
        out.insert(0, 0x80 | (distance & 0x7F))
        distance >>= 7
    return bytes(out)


@dataclass
class PackBuilder:
    """依序加入項目，``build`` 回（pack, idx）；``ids`` 是每個項目在 idx 裡登記的編號."""

    entries: list[tuple[str, bytes]] = field(default_factory=list)  # (登記的編號, 項目 bytes)
    offsets: dict[str, int] = field(default_factory=dict)
    contents: dict[str, tuple[str, bytes]] = field(default_factory=dict)
    _size: int = 12

    def _append(self, oid: str, entry: bytes) -> str:
        self.offsets[oid] = self._size
        self.entries.append((oid, entry))
        self._size += len(entry)
        return oid

    def add(self, kind: str, data: bytes) -> str:
        oid = object_id(kind, data)
        self.contents[oid] = (kind, data)
        return self._append(oid, _entry_header(TYPE_CODES[kind], len(data)) + zlib.compress(data))

    def add_ofs_delta(self, base: str, result: bytes) -> str:
        kind, base_data = self.contents[base]
        oid = object_id(kind, result)
        self.contents[oid] = (kind, result)
        delta = make_delta(base_data, result)
        head = _entry_header(OFS_DELTA, len(delta)) + ofs_bytes(self._size - self.offsets[base])
        return self._append(oid, head + zlib.compress(delta))

    def add_ref_delta(
        self, base: str, result: bytes, *, kind: str = "blob", base_data: bytes | None = None
    ) -> str:
        if base_data is None:
            kind, base_data = self.contents[base]
        oid = object_id(kind, result)
        self.contents[oid] = (kind, result)
        delta = make_delta(base_data, result)
        head = _entry_header(REF_DELTA, len(delta)) + bytes.fromhex(base)
        return self._append(oid, head + zlib.compress(delta))

    def add_raw(
        self,
        oid: str,
        type_code: int,
        payload: bytes,
        *,
        declared: int | None = None,
        extra: bytes = b"",
        compressed: bytes | None = None,
    ) -> str:
        size = len(payload) if declared is None else declared
        body = zlib.compress(payload) if compressed is None else compressed
        return self._append(oid, _entry_header(type_code, size) + extra + body)

    def ofs_to(self, oid: str) -> bytes:
        """下一個項目到 ``oid`` 的 OFS 距離編碼（組壞的 delta 用）."""
        return ofs_bytes(self._size - self.offsets[oid])

    def build(self, *, version: int = 2) -> tuple[bytes, bytes]:
        body = b"PACK" + struct.pack(">II", version, len(self.entries))
        body += b"".join(entry for _oid, entry in self.entries)
        pack = body + hashlib.sha1(body, usedforsecurity=False).digest()
        return pack, build_idx(self.offsets, pack[-20:])


def build_idx(offsets: dict[str, int], pack_sha: bytes, *, force_large: bool = False) -> bytes:
    names = sorted(offsets)
    fanout = [0] * 256
    for oid in names:
        fanout[int(oid[:2], 16)] += 1
    total = 0
    for i in range(256):
        total += fanout[i]
        fanout[i] = total
    small, large = [], []
    for oid in names:
        offset = offsets[oid]
        if force_large or offset >= 0x80000000:
            small.append(0x80000000 | len(large))
            large.append(offset)
        else:
            small.append(offset)
    body = b"\xfftOc" + struct.pack(">I", 2) + struct.pack(">256I", *fanout)
    body += b"".join(bytes.fromhex(oid) for oid in names)
    body += bytes(4 * len(names))  # CRC（不驗）
    body += struct.pack(f">{len(small)}I", *small) + struct.pack(f">{len(large)}Q", *large)
    body += pack_sha
    return body + hashlib.sha1(body, usedforsecurity=False).digest()


def resign(body_without_trailer: bytes) -> bytes:
    """重算 SHA-1 檢查碼（idx、index、pack 都是最後 20 位元組）."""
    digest = hashlib.sha1(body_without_trailer, usedforsecurity=False).digest()
    return body_without_trailer + digest


def index_entry(
    path: bytes,
    mode: int = REGULAR,
    *,
    oid: str = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
    stage: int = 0,
    extended: int = 0,
    assume: bool = False,
    stat: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7, 8, 9),
) -> bytes:
    """v2／v3 項目.

    stat 依序：ctime 秒、ctime 奈秒、mtime 秒、mtime 奈秒、dev、ino、uid、gid、size。
    """
    c_s, c_ns, m_s, m_ns, dev, ino, uid, gid, size = stat
    flags = (stage << 12) | min(len(path), 0xFFF) | (0x8000 if assume else 0)
    if extended:
        flags |= 0x4000
    head = struct.pack(">10I", c_s, c_ns, m_s, m_ns, dev, ino, mode, uid, gid, size)
    head += bytes.fromhex(oid) + struct.pack(">H", flags)
    if extended:
        head += struct.pack(">H", extended)
    total = (len(head) + len(path) + 8) & ~7
    return head + path + b"\0" * (total - len(head) - len(path))


def index_file(entries: list[bytes], *, version: int = 2, extensions: bytes = b"") -> bytes:
    body = b"DIRC" + struct.pack(">II", version, len(entries)) + b"".join(entries) + extensions
    return resign(body)


class MemoryFiles:
    """``GitFiles`` 的記憶體替身：``files`` 是（段落 → bytes）."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, ...], bytes] = {}
        self.opened = 0
        self.handles: list[io.BytesIO] = []  # 開過的 pack（看有沒有關）

    def put_loose(
        self, kind: str, data: bytes, *, oid: str | None = None, raw: bytes | None = None
    ) -> str:
        oid = oid or object_id(kind, data)
        self.files[(*OBJECTS, oid[:2], oid[2:])] = raw if raw is not None else loose(kind, data)
        return oid

    def put_pack(self, pack: bytes, idx: bytes, name: str = "pack-" + "a" * 40) -> None:
        self.files[(*OBJECTS, "pack", name + ".pack")] = pack
        self.files[(*OBJECTS, "pack", name + ".idx")] = idx

    def git_read(self, root, parts, max_bytes):
        data = self.files.get(tuple(parts))
        if data is not None and len(data) > max_bytes:
            raise GitReadError(git_objects.GIT_TOO_LARGE)
        return data

    def git_list(self, root, parts, max_entries):
        parts = tuple(parts)
        names = sorted(
            {k[len(parts)] for k in self.files if k[: len(parts)] == parts and len(k) > len(parts)}
        )
        if not names:
            return None
        return [(n, "dir" if (*parts, n) not in self.files else "file") for n in names]

    def git_pack(self, root, parts):
        data = self.files[tuple(parts)]
        self.opened += 1
        self.handles.append(io.BytesIO(data))
        return self.handles[-1], len(data)
