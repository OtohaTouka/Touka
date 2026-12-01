"""讀 git 的物件（``utils/git_objects.py``）.

涵蓋 loose、pack idx v2＋pack、OFS／REF delta、commit 與 tree。repo 是代理人寫得到的，所以
解析的是不可信的資料：每個物件讀完都驗 SHA-1（delta 重組後也驗），解壓有 ``max_length``、
物件與 delta 結果有大小上限、delta 鏈 ≤ 1,000、偏移查邊界、tree 項目與遞迴層數有上限。
大部分資料用 ``tests/support/git_builders.py`` 手工組（每個欄位看得見），最後一組和真的 git
（沙盒 tmp 裡產生）逐一比對。I/O 經 ``GitFiles``：這裡用記憶體裡的替身，RM 的實作另有測試。
"""

from __future__ import annotations

import shutil
import struct
import zlib
from typing import TYPE_CHECKING

import pytest
from src.services import execution_broker
from src.utils import git_objects
from src.utils.git_objects import (
    GitReadError,
    ObjectStore,
    apply_delta,
    flatten_tree,
    parse_commit,
    parse_tree,
)

from tests.support.git_builders import (
    OBJECTS,
    OFS_DELTA,
    REF_DELTA,
    REGULAR,
    TREE,
    TYPE_CODES,
    MemoryFiles,
    PackBuilder,
    build_idx,
    commit,
    copy_op,
    delta_size,
    insert_ops,
    loose,
    make_delta,
    object_id,
    ofs_bytes,
    resign,
    tree,
)

if TYPE_CHECKING:
    from pathlib import Path

ROOT = "/project"  # 替身不看根


def _store(files: MemoryFiles) -> ObjectStore:
    return ObjectStore(files, ROOT, OBJECTS)


def _reason(call) -> str:
    with pytest.raises(GitReadError) as raised:
        call()
    return raised.value.reason


# --- loose ---------------------------------------------------------------------------------


def test_a_loose_object_is_read_and_checked():
    files = MemoryFiles()
    oid = files.put_loose("blob", b"hello\n")
    with _store(files) as store:
        found = store.read(oid)
    assert (found.kind, found.data) == ("blob", b"hello\n")


@pytest.mark.parametrize(
    "raw",
    [
        loose("blob", b"other"),  # 內容和編號不符
        loose("blob", b"hello\n", declared=5),  # 宣告的大小不對
        loose("blobby", b"hello\n"),  # 不認得的種類
        zlib.compress(b"blob 6hello\n"),  # 沒有 NUL
        b"not zlib at all",
        zlib.compress(b"blob 6\0hello\n")[:-3],  # 壓縮資料不完整
    ],
)
def test_broken_loose_objects_are_invalid(raw):
    files = MemoryFiles()
    oid = files.put_loose("blob", b"hello\n", raw=raw)
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_INVALID


def test_a_loose_zlib_bomb_stops_at_the_limit():
    files = MemoryFiles()
    big = b"\0" * (8 * 1024 * 1024)
    oid = files.put_loose("blob", big)
    assert len(files.files[(*OBJECTS, oid[:2], oid[2:])]) < 64 * 1024
    assert (
        _reason(lambda: _store(files).read(oid, max_bytes=1024 * 1024)) == git_objects.GIT_TOO_LARGE
    )


def test_a_missing_object_and_a_bad_id_are_told_apart():
    store = _store(MemoryFiles())
    assert _reason(lambda: store.read("a" * 40)) == git_objects.GIT_MISSING
    for bad in ("A" * 40, "a" * 39, "../" + "a" * 37, "g" * 40):
        assert _reason(lambda bad=bad: store.read(bad)) == git_objects.GIT_INVALID


def test_the_kind_must_match_when_asked():
    files = MemoryFiles()
    oid = files.put_loose("blob", b"x")
    assert _reason(lambda: _store(files).read(oid, kind="tree")) == git_objects.GIT_INVALID


# --- pack ----------------------------------------------------------------------------------


def _packed() -> tuple[MemoryFiles, PackBuilder, dict[str, str]]:
    builder = PackBuilder()
    base = builder.add("blob", b"line one\nline two\n" * 20)
    ofs = builder.add_ofs_delta(base, b"line one\nline two\n" * 20 + b"more\n")
    ofs2 = builder.add_ofs_delta(ofs, b"line one\nline two\n" * 20 + b"more\nand more\n")
    ref = builder.add_ref_delta(base, b"line one\nline two\n" * 20 + b"ref\n")
    t = builder.add("tree", tree([(REGULAR, b"a.txt", base)]))
    c = builder.add("commit", commit(t))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    return (
        files,
        builder,
        {"base": base, "ofs": ofs, "ofs2": ofs2, "ref": ref, "tree": t, "commit": c},
    )


def test_packed_objects_and_both_delta_kinds_are_rebuilt_and_checked():
    files, builder, ids = _packed()
    with _store(files) as store:
        for oid in ids.values():
            found = store.read(oid)
            assert (found.kind, found.data) == builder.contents[oid]
    assert files.opened == 1  # 同一個 store 只開一次 pack


def test_a_ref_delta_can_use_a_loose_base():
    files = MemoryFiles()
    base = files.put_loose("blob", b"base content\n" * 10)
    builder = PackBuilder()
    oid = builder.add_ref_delta(
        base, b"base content\n" * 10 + b"x\n", base_data=b"base content\n" * 10
    )
    files.put_pack(*builder.build())
    assert _store(files).read(oid).data == b"base content\n" * 10 + b"x\n"


def test_large_offsets_are_followed():
    builder = PackBuilder()
    oid = builder.add("blob", b"far")
    pack, _idx = builder.build()
    files = MemoryFiles()
    files.put_pack(pack, build_idx(builder.offsets, pack[-20:], force_large=True))
    assert _store(files).read(oid).data == b"far"


def test_a_rebuilt_delta_whose_hash_differs_is_refused():
    builder = PackBuilder()
    base = builder.add("blob", b"base\n" * 10)
    wrong = object_id("blob", b"what the index claims\n")
    delta = make_delta(b"base\n" * 10, b"something else\n")
    builder.add_raw(wrong, REF_DELTA, delta, extra=bytes.fromhex(base))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(wrong)) == git_objects.GIT_INVALID


def test_a_packed_object_whose_hash_differs_is_refused():
    builder = PackBuilder()
    claimed = object_id("blob", b"claimed")
    builder.add_raw(claimed, TYPE_CODES["blob"], b"actual!")
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(claimed)) == git_objects.GIT_INVALID


def test_a_ref_delta_loop_ends():
    """REF delta 的 base 是自己（或兩個互指）：鏈長上限讓它停下."""
    a, b = "1" * 40, "2" * 40
    builder = PackBuilder()
    delta = delta_size(1) + delta_size(1) + insert_ops(b"x")
    builder.add_raw(a, REF_DELTA, delta, extra=bytes.fromhex(b))
    builder.add_raw(b, REF_DELTA, delta, extra=bytes.fromhex(a))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(a)) == git_objects.GIT_TOO_DEEP


def test_a_long_delta_chain_is_refused():
    builder = PackBuilder()
    oid = builder.add("blob", b"0")
    for i in range(git_objects.MAX_DELTA_DEPTH + 1):
        oid = builder.add_ofs_delta(oid, str(i + 1).encode())
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_TOO_DEEP


@pytest.mark.parametrize("distance", [0, 10**6])
def test_ofs_deltas_must_point_backwards_inside_the_pack(distance):
    builder = PackBuilder()
    builder.add("blob", b"base")
    claimed = "3" * 40
    builder.add_raw(claimed, OFS_DELTA, b"\x04\x01\x01x", extra=ofs_bytes(distance))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(claimed)) == git_objects.GIT_INVALID


def test_an_entry_larger_than_declared_is_invalid():
    builder = PackBuilder()
    oid = object_id("blob", b"abcdef")
    builder.add_raw(oid, TYPE_CODES["blob"], b"abcdef", declared=3)
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_INVALID


def test_a_packed_zlib_bomb_stops_at_the_limit():
    builder = PackBuilder()
    big = b"\0" * (4 * 1024 * 1024)
    oid = builder.add("blob", big)
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert (
        _reason(lambda: _store(files).read(oid, max_bytes=64 * 1024)) == git_objects.GIT_TOO_LARGE
    )


@pytest.mark.parametrize("type_code", [0, 5])
def test_unknown_pack_entry_types_are_invalid(type_code):
    builder = PackBuilder()
    oid = "4" * 40
    builder.add_raw(oid, type_code, b"x")
    files = MemoryFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_INVALID


def _idx_case(mutate) -> str:
    builder = PackBuilder()
    oid = builder.add("blob", b"x")
    pack, idx = builder.build()
    files = MemoryFiles()
    files.put_pack(*mutate(pack, idx))
    return _reason(lambda: _store(files).read(oid))


def test_idx_and_pack_damage_has_fixed_reasons():
    def bad_checksum(pack, idx):
        return pack, idx[:-1] + bytes([idx[-1] ^ 1])

    def version_one(pack, idx):
        return pack, resign(struct.pack(">256I", *([0] * 255 + [1])) + idx[1032:-20])

    def other_version(pack, idx):
        return pack, resign(idx[:4] + struct.pack(">I", 3) + idx[8:-20])

    def fanout_down(pack, idx):
        fanout = list(struct.unpack_from(">256I", idx, 8))
        fanout[0] = 5
        return pack, resign(idx[:8] + struct.pack(">256I", *fanout) + idx[1032:-20])

    def wrong_length(pack, idx):
        return pack, resign(idx[:-20] + b"\0" * 8)

    def pack_mismatch(pack, idx):
        return pack, resign(idx[:-40] + b"\x11" * 20)

    def pack_version(pack, idx):
        body = pack[:4] + struct.pack(">I", 4) + pack[8:-20]
        return resign(body), resign(idx[:-40] + resign(body)[-20:])

    def pack_count(pack, idx):
        body = pack[:8] + struct.pack(">I", 9) + pack[12:-20]
        return resign(body), resign(idx[:-40] + resign(body)[-20:])

    def offset_past_end(pack, idx):
        names_end = 1032 + 20
        return pack, resign(
            idx[: names_end + 4] + struct.pack(">I", 10**6) + idx[names_end + 8 : -20]
        )

    assert _idx_case(bad_checksum) == git_objects.GIT_INVALID
    assert _idx_case(version_one) == git_objects.GIT_UNSUPPORTED
    assert _idx_case(other_version) == git_objects.GIT_UNSUPPORTED
    assert _idx_case(fanout_down) == git_objects.GIT_INVALID
    assert _idx_case(wrong_length) == git_objects.GIT_INVALID
    assert _idx_case(pack_mismatch) == git_objects.GIT_INVALID
    assert _idx_case(pack_version) == git_objects.GIT_UNSUPPORTED
    assert _idx_case(pack_count) == git_objects.GIT_INVALID
    assert _idx_case(offset_past_end) == git_objects.GIT_INVALID


def test_files_that_are_not_sha1_packs_are_ignored():
    files = MemoryFiles()
    builder = PackBuilder()
    oid = builder.add("blob", b"x")
    files.put_pack(*builder.build(), name="pack-" + "b" * 64)  # SHA-256 名稱
    files.files[(*OBJECTS, "pack", "notes.txt")] = b"x"
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_MISSING


def test_too_many_packs_is_too_large():
    files = MemoryFiles()
    for i in range(git_objects.MAX_PACKS + 1):
        files.files[(*OBJECTS, "pack", f"pack-{i:040x}.idx")] = b""
        files.files[(*OBJECTS, "pack", f"pack-{i:040x}.pack")] = b""
    assert _reason(lambda: _store(files).read("a" * 40)) == git_objects.GIT_TOO_LARGE


# --- delta ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("delta", "reason"),
    [
        (delta_size(4) + delta_size(2) + copy_op(3, 2), git_objects.GIT_INVALID),  # 複製超出 base
        (
            delta_size(5) + delta_size(2) + insert_ops(b"ab"),
            git_objects.GIT_INVALID,
        ),  # base 大小不符
        (delta_size(4) + delta_size(3) + insert_ops(b"ab"), git_objects.GIT_INVALID),  # 結果太短
        (delta_size(4) + delta_size(1) + insert_ops(b"ab"), git_objects.GIT_INVALID),  # 結果太長
        (delta_size(4) + delta_size(1) + b"\0", git_objects.GIT_INVALID),  # 保留的指令 0
        (delta_size(4) + delta_size(1) + b"\x05ab", git_objects.GIT_INVALID),  # 插入超出結尾
        (delta_size(4) + delta_size(1) + b"\x91", git_objects.GIT_INVALID),  # 複製參數不完整
        (b"\xff" * 12, git_objects.GIT_INVALID),  # 大小的 varint 太長
        (delta_size(4) + delta_size(10**9) + insert_ops(b"a"), git_objects.GIT_TOO_LARGE),
    ],
)
def test_bad_deltas_have_fixed_reasons(delta, reason):
    assert _reason(lambda: apply_delta(b"abcd", delta, limit=1024)) == reason


def test_a_copy_of_size_zero_means_64k():
    base = bytes(range(256)) * 256
    delta = delta_size(len(base)) + delta_size(0x10000) + bytes([0x80])
    assert apply_delta(base, delta, limit=1 << 20) == base[:0x10000]


# --- tree 與 commit ------------------------------------------------------------------------

BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_tree_entries_are_parsed():
    data = tree([(REGULAR, b"a.txt", BLOB), (TREE, b"src", "1" * 40), (0o120000, b"l", BLOB)])
    entries = parse_tree(data)
    assert [(e.mode, e.name, e.oid, e.kind) for e in entries] == [
        (REGULAR, b"a.txt", BLOB, "file"),
        (TREE, b"src", "1" * 40, "tree"),
        (0o120000, b"l", BLOB, "link"),
    ]


@pytest.mark.parametrize(
    "data",
    [
        b"100644 a/b\0" + bytes(20),  # 名稱有斜線
        b"100644 ..\0" + bytes(20),
        b"100644 .\0" + bytes(20),
        b"100644 \0" + bytes(20),  # 空名稱
        b"100644 a\0" + bytes(19),  # 編號不完整
        b"100644 a" + bytes(20),  # 沒有 NUL
        b"100645 a\0" + bytes(20),  # 不認得的模式
        b"0100644 a\0" + bytes(20),  # 開頭補零
        b"10064a a\0" + bytes(20),
    ],
)
def test_broken_trees_are_invalid(data):
    assert _reason(lambda: parse_tree(data)) == git_objects.GIT_INVALID


def test_too_many_tree_entries_is_too_large():
    data = tree([(REGULAR, f"f{i}".encode(), BLOB) for i in range(11)])
    assert _reason(lambda: parse_tree(data, max_entries=10)) == git_objects.GIT_TOO_LARGE


def _nested(depth: int) -> tuple[MemoryFiles, str]:
    files = MemoryFiles()
    blob = files.put_loose("blob", b"leaf")
    current = files.put_loose("tree", tree([(REGULAR, b"leaf.txt", blob)]))
    for i in range(depth):
        current = files.put_loose("tree", tree([(TREE, f"d{i}".encode(), current)]))
    return files, current


def test_trees_are_flattened_with_full_paths():
    files, top = _nested(2)
    with _store(files) as store:
        flat = flatten_tree(store, top)
    assert list(flat) == [b"d1/d0/leaf.txt"]
    assert flat[b"d1/d0/leaf.txt"][0] == REGULAR


def test_deep_trees_are_refused():
    files, top = _nested(git_objects.MAX_TREE_DEPTH + 1)
    assert _reason(lambda: flatten_tree(_store(files), top)) == git_objects.GIT_TOO_DEEP


def test_flattening_stops_at_the_entry_limit():
    files = MemoryFiles()
    blob = files.put_loose("blob", b"x")
    sub = files.put_loose("tree", tree([(REGULAR, f"f{i}".encode(), blob) for i in range(6)]))
    top = files.put_loose("tree", tree([(TREE, b"a", sub), (TREE, b"b", sub)]))
    assert (
        _reason(lambda: flatten_tree(_store(files), top, max_entries=10))
        == git_objects.GIT_TOO_LARGE
    )


def test_a_commit_is_parsed():
    signed = b"gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n"
    data = commit("1" * 40, ("2" * 40, "3" * 40), b"Subject line\n\nBody\n", extra=signed)
    found = parse_commit(data)
    assert found.tree == "1" * 40 and found.parents == ("2" * 40, "3" * 40)
    assert found.time == 1_700_000_000 and found.subject == "Subject line"
    assert found.author.startswith("A U Thor") and found.message == "Subject line\n\nBody\n"


@pytest.mark.parametrize(
    "data",
    [
        b"parent " + b"2" * 40 + b"\ntree " + b"1" * 40 + b"\n\nmsg",  # tree 不在第一行
        b"tree " + b"1" * 39 + b"\n\nmsg",
        b"tree " + b"1" * 40 + b"\nparent nothex\n\nmsg",
        b"tree " + b"1" * 40 + b"\ntree " + b"1" * 40 + b"\n\nmsg",  # 兩個 tree
        b"tree " + b"1" * 40,  # 沒有空行
        b"",
    ],
)
def test_broken_commits_are_invalid(data):
    assert _reason(lambda: parse_commit(data)) == git_objects.GIT_INVALID


def test_a_commit_with_an_odd_committer_has_no_time():
    data = b"tree " + b"1" * 40 + b"\ncommitter nobody\n\nmsg\n"
    assert parse_commit(data).time is None


# --- 和真的 git 比對 -----------------------------------------------------------------------

GIT = shutil.which("git")
_NEUTRAL = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "gc.auto=0",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@t",
)


def _git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    assert GIT is not None
    return execution_broker.run_sync(
        [GIT, "-C", str(repo), *_NEUTRAL, *args], capture_output=True, check=True, input=data
    ).stdout


class DiskFiles(MemoryFiles):
    """從暫存 repo 讀進記憶體（只讀 objects，測試自己的檔）."""

    def __init__(self, repo: Path) -> None:
        super().__init__()
        for path in (repo / ".git" / "objects").rglob("*"):
            if path.is_file():
                self.files[(".git", *path.relative_to(repo / ".git").parts)] = path.read_bytes()


@pytest.mark.parametrize("packed", [False, True])
def test_every_object_git_wrote_is_read_the_same(tmp_path, packed):
    if GIT is None:
        pytest.skip("git is not installed here")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    text = "".join(f"line {i}\n" for i in range(400))
    for round_ in range(4):
        (repo / "src" / "a.txt").write_text(text + f"change {round_}\n", encoding="utf-8")
        (repo / f"f{round_}.bin").write_bytes(bytes(range(256)) * (round_ + 1))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"round {round_}")
    if packed:
        _git(repo, "repack", "-adf", "--depth=50", "--window=50")
    listed = _git(repo, "cat-file", "--batch-all-objects", "--batch-check").decode().splitlines()
    oids = [line.split()[0] for line in listed]
    with _store(DiskFiles(repo)) as store:
        for oid in oids:
            found = store.read(oid)
            expected = _git(repo, "cat-file", found.kind, oid)
            assert found.data == expected, oid
        head = _git(repo, "rev-parse", "HEAD").decode().strip()
        top = parse_commit(store.read(head, kind="commit").data)
        flat = flatten_tree(store, top.tree)
    assert set(flat) == {b"src/a.txt", b"f0.bin", b"f1.bin", b"f2.bin", b"f3.bin"}
