"""讀 git 的物件：loose、pack（idx v2）、OFS／REF delta；commit 與 tree 解析.

repo 是代理人寫得到的，這裡讀的全是不可信的資料，而且**不跑 git**（跑 git 會讓 repo 的設定
執行程式）：

- I/O 只經呼叫端給的 ``GitFiles``（``ResourceManager`` 的不跟隨連結方法），這裡不碰檔案系統。
- 每個物件讀完都驗 SHA-1（delta 重組後驗最後的結果），只回驗過的內容。
- 解壓有 ``max_length``；物件、delta 結果、一條鏈的 delta 總量有上限；
  delta 鏈 ≤ ``MAX_DELTA_DEPTH``；偏移查邊界；tree 項目與遞迴層數有上限。
- 只支援 SHA-1、idx v2、pack v2／v3；其他格式是 ``GIT_UNSUPPORTED``。

壞掉的是 ``GIT_INVALID``、太大的是 ``GIT_TOO_LARGE``、太深（delta 鏈、tree 層數）的是
``GIT_TOO_DEEP``、找不到的是 ``GIT_MISSING``；路上有連結由 RM 丟 ``GIT_LINK``。refs、config 也用
同一個例外與代碼。
"""

from __future__ import annotations

import hashlib
import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import IO, TYPE_CHECKING, Protocol, Self

if TYPE_CHECKING:
    from pathlib import Path

GIT_INVALID = "git_invalid"
GIT_UNSUPPORTED = "git_unsupported"
GIT_TOO_LARGE = "git_too_large"
GIT_TOO_DEEP = "git_too_deep"
GIT_MISSING = "git_missing"
GIT_LINK = "git_link"

MAX_OBJECT_BYTES = 32 * 1024 * 1024  # 一個物件（含 delta 的中間結果）
MAX_CHAIN_BYTES = 64 * 1024 * 1024  # 一條 delta 鏈裡所有 delta 加起來
MAX_DELTA_DEPTH = 1000
MAX_TREE_ENTRIES = 200_000
MAX_TREE_DEPTH = 64
MAX_PACKS = 256
MAX_IDX_BYTES = 64 * 1024 * 1024
MAX_COMMIT_PARENTS = 256
MAX_NAME_BYTES = 4096

_READ_CHUNK = 64 * 1024
_LOOSE_HEADER_BYTES = 32  # 「commit <最多 16 位數>」加 NUL
_PACK_FILES_PER_PACK = 8  # .pack、.idx、.rev、.bitmap、.keep、.promisor、.mtimes…
_PACK_KINDS = {1: "commit", 2: "tree", 3: "blob", 4: "tag"}
_OFS_DELTA, _REF_DELTA = 6, 7
_OID = re.compile(r"[0-9a-f]{40}")
_PACK_NAME = re.compile(r"pack-[0-9a-f]{40}")
_LOOSE_HEADER = re.compile(rb"(commit|tree|blob|tag) (0|[1-9][0-9]{0,15})")
_TREE_MODE = re.compile(rb"[1-7][0-7]{4,5}")
_TREE_MODES = {
    0o40000: "tree",
    0o100644: "file",
    0o100755: "file",
    0o100664: "file",
    0o120000: "link",
    0o160000: "submodule",
}
_SHA1 = 20
_IDX_MAGIC = b"\xfftOc"
_IDX_HEAD = 8 + 256 * 4
_IDX_PER_OBJECT = _SHA1 + 4 + 4  # 編號、CRC、偏移
_LARGE_OFFSET = 0x80000000
_PACK_HEAD = struct.Struct(">4sII")


class GitReadError(Exception):
    """git 的資料讀不了；``reason`` 是代碼（``GIT_*``）."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class GitFiles(Protocol):
    """讀 repo 檔案的方法（``ResourceManager`` 實作）；``parts`` 是相對專案根的段落，不跟隨連結."""

    def git_read(self, root: Path | str, parts: tuple[str, ...], max_bytes: int) -> bytes | None:
        """整個檔案；不存在回 None，超過 ``max_bytes`` 丟 ``GIT_TOO_LARGE``."""
        ...

    def git_list(
        self, root: Path | str, parts: tuple[str, ...], max_entries: int
    ) -> list[tuple[str, str]] | None:
        """資料夾第一層的（名稱, 種類）；不存在回 None."""
        ...

    def git_pack(self, root: Path | str, parts: tuple[str, ...]) -> tuple[IO[bytes], int]:
        """開檔給隨機讀取，回（檔案, 大小）；呼叫端負責關閉."""
        ...


@dataclass(frozen=True)
class GitObject:
    """驗過雜湊的物件."""

    kind: str
    data: bytes


@dataclass(frozen=True)
class TreeEntry:
    """tree 的一項；``name`` 是一段（不含斜線）."""

    mode: int
    name: bytes
    oid: str

    @property
    def kind(self) -> str:
        """``tree``、``file``、``link`` 或 ``submodule``."""
        return _TREE_MODES[self.mode]


@dataclass(frozen=True)
class Commit:
    """commit 的欄位；``time`` 是 committer 的 epoch 秒，看不懂時是 None."""

    tree: str
    parents: tuple[str, ...]
    author: str
    committer: str
    time: int | None
    message: str

    @property
    def subject(self) -> str:
        """訊息的第一行."""
        return self.message.split("\n", 1)[0].strip()


def object_id(kind: str, data: bytes) -> str:
    """物件編號：種類、空格、大小、NUL 加內容的 SHA-1."""
    header = f"{kind} {len(data)}".encode() + b"\0"
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def check_oid(oid: str) -> str:
    """40 個小寫十六進位才收（也擋住拼進路徑的 ``..``）."""
    if not isinstance(oid, str) or not _OID.fullmatch(oid):
        raise GitReadError(GIT_INVALID)
    return oid


def _verify(kind: str, data: bytes, oid: str) -> GitObject:
    if object_id(kind, data) != oid:
        raise GitReadError(GIT_INVALID)
    return GitObject(kind, data)


def parse_loose(raw: bytes, oid: str, max_bytes: int) -> GitObject:
    """解析 loose 物件（整個檔案）：解壓、核對宣告的大小、驗雜湊."""
    stream = zlib.decompressobj()
    try:
        head = stream.decompress(raw, _LOOSE_HEADER_BYTES)
        nul = head.find(b"\0")
        match = _LOOSE_HEADER.fullmatch(head, 0, nul) if nul >= 0 else None
        if match is None:
            raise GitReadError(GIT_INVALID)
        kind, size = match.group(1).decode(), int(match.group(2))
        if size > max_bytes:
            raise GitReadError(GIT_TOO_LARGE)
        body = head[nul + 1 :]
        if len(body) <= size:
            body += stream.decompress(stream.unconsumed_tail, size + 1 - len(body))
    except zlib.error as exc:
        raise GitReadError(GIT_INVALID) from exc
    if len(body) != size or not stream.eof or stream.unused_data:
        raise GitReadError(GIT_INVALID)
    return _verify(kind, body, oid)


# --- delta -------------------------------------------------------------------------------------


def _delta_varint(delta: bytes, pos: int) -> tuple[int, int]:
    value, shift = 0, 0
    while True:
        if shift > 63:
            raise GitReadError(GIT_INVALID)
        byte = delta[pos]
        value |= (byte & 0x7F) << shift
        pos, shift = pos + 1, shift + 7
        if not byte & 0x80:
            return value, pos


def _copy(base: bytes, delta: bytes, op: int, pos: int) -> tuple[bytes, int]:
    offset = size = 0
    for i in range(4):
        if op & (1 << i):
            offset |= delta[pos] << (8 * i)
            pos += 1
    for i in range(3):
        if op & (0x10 << i):
            size |= delta[pos] << (8 * i)
            pos += 1
    size = size or 0x10000
    if offset + size > len(base):
        raise GitReadError(GIT_INVALID)
    return base[offset : offset + size], pos


def _apply(base: bytes, delta: bytes, limit: int) -> bytes:
    source, pos = _delta_varint(delta, 0)
    target, pos = _delta_varint(delta, pos)
    if source != len(base):
        raise GitReadError(GIT_INVALID)
    if target > limit:
        raise GitReadError(GIT_TOO_LARGE)
    out = bytearray()
    while pos < len(delta):
        op = delta[pos]
        pos += 1
        if op & 0x80:
            piece, pos = _copy(base, delta, op, pos)
        elif op:
            piece = delta[pos : pos + op]
            if len(piece) != op:
                raise GitReadError(GIT_INVALID)
            pos += op
        else:
            raise GitReadError(GIT_INVALID)  # 保留的指令
        out += piece
        if len(out) > target:
            raise GitReadError(GIT_INVALID)
    if len(out) != target:
        raise GitReadError(GIT_INVALID)
    return bytes(out)


def apply_delta(base: bytes, delta: bytes, *, limit: int) -> bytes:
    """套用 git 的 delta；結果超過 ``limit`` 丟 ``GIT_TOO_LARGE``，任何越界都是 ``GIT_INVALID``."""
    try:
        return _apply(base, delta, limit)
    except IndexError as exc:
        raise GitReadError(GIT_INVALID) from exc


# --- pack 與 idx -------------------------------------------------------------------------------


def _idx_shape(data: bytes) -> tuple[int, int]:
    """讀 idx v2 的（物件數, 大偏移數）；檢查碼、fanout、長度不對就丟."""
    if data[:4] != _IDX_MAGIC:
        raise GitReadError(GIT_UNSUPPORTED)  # v1 沒有開頭標記
    if len(data) < _IDX_HEAD + 2 * _SHA1 or struct.unpack_from(">I", data, 4)[0] != 2:
        raise GitReadError(GIT_UNSUPPORTED if len(data) >= 8 else GIT_INVALID)
    if hashlib.sha1(data[:-_SHA1], usedforsecurity=False).digest() != data[-_SHA1:]:
        raise GitReadError(GIT_INVALID)
    fanout = struct.unpack_from(">256I", data, 8)
    if any(fanout[i] > fanout[i + 1] for i in range(255)):
        raise GitReadError(GIT_INVALID)
    count = fanout[255]
    rest = len(data) - _IDX_HEAD - count * _IDX_PER_OBJECT - 2 * _SHA1
    if rest < 0 or rest % 8:
        raise GitReadError(GIT_INVALID)
    offsets = struct.unpack_from(f">{count}I", data, _IDX_HEAD + count * (_SHA1 + 4))
    if sum(1 for value in offsets if value & _LARGE_OFFSET) != rest // 8:
        raise GitReadError(GIT_INVALID)
    return count, rest // 8


@dataclass
class PackIndex:
    """idx v2：依編號找 pack 裡的偏移."""

    data: bytes
    count: int
    large: int

    @classmethod
    def parse(cls, data: bytes) -> PackIndex:
        """解析並檢查整份 idx."""
        count, large = _idx_shape(data)
        return cls(data, count, large)

    @property
    def pack_sha(self) -> bytes:
        """記在 idx 裡的 pack 檢查碼."""
        return self.data[-2 * _SHA1 : -_SHA1]

    def _name(self, i: int) -> bytes:
        start = _IDX_HEAD + i * _SHA1
        return self.data[start : start + _SHA1]

    def lookup(self, oid: str) -> int | None:
        """``oid`` 在 pack 裡的偏移；沒有回 None."""
        key, first = bytes.fromhex(oid), int(oid[:2], 16)
        lo = struct.unpack_from(">I", self.data, 4 + 4 * first)[0] if first else 0
        hi = struct.unpack_from(">I", self.data, 8 + 4 * first)[0]
        while lo < hi:
            mid = (lo + hi) // 2
            name = self._name(mid)
            if name == key:
                return self._offset(mid)
            lo, hi = (mid + 1, hi) if name < key else (lo, mid)
        return None

    def _offset(self, i: int) -> int:
        base = _IDX_HEAD + self.count * (_SHA1 + 4)
        value = struct.unpack_from(">I", self.data, base + 4 * i)[0]
        if not value & _LARGE_OFFSET:
            return value
        j = value & ~_LARGE_OFFSET
        if j >= self.large:
            raise GitReadError(GIT_INVALID)
        return struct.unpack_from(">Q", self.data, base + 4 * self.count + 8 * j)[0]


@dataclass
class _Pack:
    """一個 pack：第一次讀才開檔（開檔時核對檔頭、物件數與 idx 記下的檢查碼）."""

    files: GitFiles
    root: Path | str
    parts: tuple[str, ...]
    index: PackIndex
    handle: IO[bytes] | None = None
    size: int = 0

    def _open(self) -> IO[bytes]:
        handle, size = self.files.git_pack(self.root, self.parts)
        self.handle, self.size = handle, size
        if size < _PACK_HEAD.size + _SHA1:
            raise GitReadError(GIT_INVALID)
        signature, version, count = _PACK_HEAD.unpack(self._at(handle, 0, _PACK_HEAD.size))
        if signature != b"PACK":
            raise GitReadError(GIT_INVALID)
        if version not in (2, 3):
            raise GitReadError(GIT_UNSUPPORTED)
        if (
            count != self.index.count
            or self._at(handle, size - _SHA1, _SHA1) != self.index.pack_sha
        ):
            raise GitReadError(GIT_INVALID)
        return handle

    @staticmethod
    def _at(handle: IO[bytes], offset: int, size: int) -> bytes:
        handle.seek(offset)
        return handle.read(size)

    def read_at(self, offset: int, size: int) -> bytes:
        """``offset`` 起最多 ``size`` 位元組（不超過檢查碼之前）."""
        handle = self.handle if self.handle is not None else self._open()
        end = min(offset + size, self.size - _SHA1)
        return self._at(handle, offset, max(end - offset, 0))

    def close(self) -> None:
        """關檔（沒開過就不做事）."""
        if self.handle is not None:
            self.handle.close()
            self.handle = None


@dataclass(frozen=True)
class _Entry:
    code: int
    size: int
    data_at: int
    base_offset: int = 0
    base_id: str = ""


def _entry_at(pack: _Pack, offset: int) -> _Entry:
    """讀 pack 項目的檔頭（種類、大小，delta 的 base）."""
    raw = pack.read_at(offset, 32)
    if offset < _PACK_HEAD.size or not raw:
        raise GitReadError(GIT_INVALID)
    try:
        byte, pos = raw[0], 1
        code, size, shift = (byte >> 4) & 7, byte & 0x0F, 4
        while byte & 0x80:
            if pos >= 10:
                raise GitReadError(GIT_INVALID)
            byte, pos = raw[pos], pos + 1
            size, shift = size | (byte & 0x7F) << shift, shift + 7
        return _with_base(raw, pos, _Entry(code, size, offset))
    except IndexError as exc:
        raise GitReadError(GIT_INVALID) from exc


def _with_base(raw: bytes, pos: int, entry: _Entry) -> _Entry:
    if entry.code in _PACK_KINDS:
        return _Entry(entry.code, entry.size, entry.data_at + pos)
    if entry.code == _REF_DELTA:
        base = raw[pos : pos + _SHA1]
        if len(base) != _SHA1:
            raise GitReadError(GIT_INVALID)
        return _Entry(entry.code, entry.size, entry.data_at + pos + _SHA1, base_id=base.hex())
    if entry.code != _OFS_DELTA:
        raise GitReadError(GIT_INVALID)
    byte, start = raw[pos], pos
    distance, pos = byte & 0x7F, pos + 1
    while byte & 0x80:
        if pos - start >= 9:
            raise GitReadError(GIT_INVALID)
        byte, pos = raw[pos], pos + 1
        distance = ((distance + 1) << 7) | (byte & 0x7F)
    base = entry.data_at - distance
    if distance == 0 or base < _PACK_HEAD.size:
        raise GitReadError(GIT_INVALID)
    return _Entry(entry.code, entry.size, entry.data_at + pos, base_offset=base)


def _inflate(pack: _Pack, pos: int, size: int, limit: int) -> bytes:
    """解壓 pack 裡從 ``pos`` 開始的 zlib 資料，結果必須剛好 ``size``；讀進的壓縮資料也有上限."""
    if size > limit:
        raise GitReadError(GIT_TOO_LARGE)
    stream, out, budget = zlib.decompressobj(), bytearray(), 2 * size + 4096
    try:
        while not stream.eof:
            chunk = pack.read_at(pos, min(_READ_CHUNK, budget))
            if not chunk:
                raise GitReadError(GIT_INVALID)
            pos, budget = pos + len(chunk), budget - len(chunk)
            out += stream.decompress(chunk, size + 1 - len(out))
            if len(out) > size:
                raise GitReadError(GIT_INVALID)
    except zlib.error as exc:
        raise GitReadError(GIT_INVALID) from exc
    if len(out) != size:
        raise GitReadError(GIT_INVALID)
    return bytes(out)


# --- 物件庫 ------------------------------------------------------------------------------------


@dataclass
class ObjectStore:
    """一個 repo 的物件庫（``objects`` 是相對專案根的 ``<commondir>/objects`` 段落）.

    一次呼叫用一個、用完關閉（``with``）；pack 清單與 idx 第一次需要時才讀。不讀 alternates。
    """

    files: GitFiles
    root: Path | str
    objects: tuple[str, ...]
    _packs: list[_Pack] | None = field(default=None, init=False)

    def __enter__(self) -> Self:
        """進入時不做事."""
        return self

    def __exit__(self, *_exc_info: object) -> None:
        """關掉開過的 pack."""
        self.close()

    def close(self) -> None:
        """關掉開過的 pack."""
        for pack in self._packs or ():
            pack.close()

    def read(
        self, oid: str, *, kind: str | None = None, max_bytes: int = MAX_OBJECT_BYTES
    ) -> GitObject:
        """讀一個物件並驗雜湊；``kind`` 給了就要相同."""
        check_oid(oid)
        found = self._read_loose(oid, max_bytes)
        if found is None:
            located = self._locate(oid)
            if located is None:
                raise GitReadError(GIT_MISSING)
            found = self._read_packed(*located, oid, max_bytes)
        if kind is not None and found.kind != kind:
            raise GitReadError(GIT_INVALID)
        return found

    def _read_loose(self, oid: str, max_bytes: int) -> GitObject | None:
        compressed_limit = max_bytes + max_bytes // 256 + 1024
        raw = self.files.git_read(self.root, (*self.objects, oid[:2], oid[2:]), compressed_limit)
        return None if raw is None else parse_loose(raw, oid, max_bytes)

    def _load_packs(self) -> list[_Pack]:
        folder = (*self.objects, "pack")
        listed = self.files.git_list(self.root, folder, MAX_PACKS * _PACK_FILES_PER_PACK) or []
        names = {name for name, kind in listed if kind == "file"}
        stems = sorted(
            name[:-4]
            for name in names
            if name.endswith(".idx")
            and _PACK_NAME.fullmatch(name[:-4])
            and name[:-4] + ".pack" in names
        )
        if len(stems) > MAX_PACKS:
            raise GitReadError(GIT_TOO_LARGE)
        packs = []
        for stem in stems:
            data = self.files.git_read(self.root, (*folder, stem + ".idx"), MAX_IDX_BYTES)
            if data is None:
                raise GitReadError(GIT_INVALID)  # 列出之後被拿走
            packs.append(
                _Pack(self.files, self.root, (*folder, stem + ".pack"), PackIndex.parse(data))
            )
        return packs

    def _locate(self, oid: str) -> tuple[_Pack, int] | None:
        if self._packs is None:
            self._packs = self._load_packs()
        for pack in self._packs:
            offset = pack.index.lookup(oid)
            if offset is not None:
                return pack, offset
        return None

    def _read_packed(self, pack: _Pack, offset: int, oid: str, max_bytes: int) -> GitObject:
        """從 pack 讀，delta 一路找到 base 再依序套回去；最後的結果驗雜湊."""
        deltas: list[bytes] = []
        total = 0
        while True:
            if len(deltas) > MAX_DELTA_DEPTH:
                raise GitReadError(GIT_TOO_DEEP)
            entry = _entry_at(pack, offset)
            limit = max_bytes if not deltas else MAX_OBJECT_BYTES
            if entry.code in _PACK_KINDS:
                kind, data = (
                    _PACK_KINDS[entry.code],
                    _inflate(pack, entry.data_at, entry.size, limit),
                )
                break
            delta = _inflate(pack, entry.data_at, entry.size, MAX_OBJECT_BYTES)
            total += len(delta)
            if total > MAX_CHAIN_BYTES:
                raise GitReadError(GIT_TOO_LARGE)
            deltas.append(delta)
            if entry.code == _OFS_DELTA:
                offset = entry.base_offset
                continue
            base = self._ref_base(entry.base_id)
            if isinstance(base, GitObject):
                kind, data = base.kind, base.data
                break
            pack, offset = base
        for i, delta in enumerate(reversed(deltas)):
            data = apply_delta(
                data, delta, limit=max_bytes if i == len(deltas) - 1 else MAX_OBJECT_BYTES
            )
        return _verify(kind, data, oid)

    def _ref_base(self, base_id: str) -> GitObject | tuple[_Pack, int]:
        """REF delta 的 base：loose 的直接讀（驗過），在 pack 裡的回位置（同一個迴圈繼續）."""
        found = self._read_loose(base_id, MAX_OBJECT_BYTES)
        if found is not None:
            return found
        located = self._locate(base_id)
        if located is None:
            raise GitReadError(GIT_MISSING)
        return located


# --- tree 與 commit ----------------------------------------------------------------------------


def _tree_entry(data: bytes, pos: int) -> tuple[TreeEntry, int]:
    space = data.find(b" ", pos, pos + 8)
    if space < 0 or _TREE_MODE.fullmatch(data, pos, space) is None:
        raise GitReadError(GIT_INVALID)
    mode = int(data[pos:space], 8)
    nul = data.find(b"\0", space + 1, space + 2 + MAX_NAME_BYTES)
    if mode not in _TREE_MODES or nul < 0:
        raise GitReadError(GIT_INVALID)
    name, end = data[space + 1 : nul], nul + 1 + _SHA1
    if name in {b"", b".", b".."} or b"/" in name or end > len(data):
        raise GitReadError(GIT_INVALID)
    return TreeEntry(mode, name, data[nul + 1 : end].hex()), end


def parse_tree(data: bytes, *, max_entries: int = MAX_TREE_ENTRIES) -> tuple[TreeEntry, ...]:
    """解析 tree 物件的項目；名稱是空的、``.``、``..`` 或含斜線都是 ``GIT_INVALID``."""
    entries: list[TreeEntry] = []
    pos = 0
    while pos < len(data):
        if len(entries) >= max_entries:
            raise GitReadError(GIT_TOO_LARGE)
        entry, pos = _tree_entry(data, pos)
        entries.append(entry)
    return tuple(entries)


def flatten_tree(
    store: ObjectStore,
    tree_id: str,
    *,
    max_entries: int = MAX_TREE_ENTRIES,
    max_depth: int = MAX_TREE_DEPTH,
) -> dict[bytes, tuple[int, str]]:
    """整棵 tree 展開成（``/`` 分隔的路徑 → (模式, 編號)），只列非 tree 的項目.

    走過的項目（含子 tree）總數 ≤ ``max_entries``，同一個子 tree 被引用很多次也算很多次；
    層數 ≤ ``max_depth``。
    """
    out: dict[bytes, tuple[int, str]] = {}
    parsed: dict[str, tuple[TreeEntry, ...]] = {}
    stack, seen = [(b"", tree_id, 0)], 0
    while stack:
        prefix, oid, depth = stack.pop()
        if depth > max_depth:
            raise GitReadError(GIT_TOO_DEEP)
        if oid not in parsed:
            parsed[oid] = parse_tree(store.read(oid, kind="tree").data, max_entries=max_entries)
        seen += len(parsed[oid])
        if seen > max_entries:
            raise GitReadError(GIT_TOO_LARGE)
        for entry in parsed[oid]:
            if entry.kind == "tree":
                stack.append((prefix + entry.name + b"/", entry.oid, depth + 1))
            else:
                out[prefix + entry.name] = (entry.mode, entry.oid)
    return out


def _commit_time(committer: bytes) -> int | None:
    parts = committer.rsplit(b" ", 2)
    return int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None


def parse_commit(data: bytes) -> Commit:
    """解析 commit 物件：第一行一定是唯一的 ``tree``，``parent`` 都是合法編號."""
    head, separator, body = data.partition(b"\n\n")
    lines = head.split(b"\n")
    if not separator or not lines[0].startswith(b"tree "):
        raise GitReadError(GIT_INVALID)
    values: dict[bytes, list[bytes]] = {}
    for line in lines:
        if not line.startswith(b" "):  # 空白開頭是上一行的延續（gpgsig）
            key, _space, value = line.partition(b" ")
            values.setdefault(key, []).append(value)
    trees, parents = values.get(b"tree", []), values.get(b"parent", [])
    if len(trees) != 1 or len(parents) > MAX_COMMIT_PARENTS:
        raise GitReadError(GIT_INVALID)
    tree_id, parent_ids = (
        trees[0].decode("ascii", "replace"),
        [p.decode("ascii", "replace") for p in parents],
    )
    for oid in (tree_id, *parent_ids):
        check_oid(oid)
    author = values.get(b"author", [b""])[0]
    committer = values.get(b"committer", [b""])[0]
    return Commit(
        tree_id,
        tuple(parent_ids),
        author.decode("utf-8", "replace"),
        committer.decode("utf-8", "replace"),
        _commit_time(committer),
        body.decode("utf-8", "replace"),
    )
