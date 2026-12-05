"""讀 git 的物件（``utils/git_objects.py``）.

涵蓋 loose、pack idx v2＋pack、OFS／REF delta、commit 與 tree。repo 是代理人寫得到的，所以
解析的是不可信的資料：每個物件讀完都驗 SHA-1（delta 重組後也驗），解壓有 ``max_length``、
物件與 delta 結果有大小上限、delta 鏈 ≤ 1,000、偏移查邊界、tree 項目與遞迴層數有上限。
大部分資料用 ``tests/support/git_builders.py`` 手工組（每個欄位看得見），最後一組和真的 git
（沙盒 tmp 裡產生）逐一比對。I/O 經 ``GitFiles``：這裡用記憶體裡的替身，RM 的實作另有測試。
"""

from __future__ import annotations

import io
import struct
import tracemalloc
import zlib
from typing import TYPE_CHECKING

import pytest
from src.utils import git_objects
from src.utils.git_objects import (
    GitReadError,
    ObjectStore,
    apply_delta,
    flatten_tree,
    parse_commit,
    parse_tree,
)
from src.utils.time_utils import get_monotonic_ms

from tests.support.git_builders import (
    EMPTY_TREE,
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
from tests.support.real_git import real_git

if TYPE_CHECKING:
    from pathlib import Path

    from tests.support.real_git import RealGit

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


MIB = 1024 * 1024


def _chain_of_big_results(count: int) -> tuple[MemoryFiles, str, bytes]:
    """64 KiB 的 base；第一個 delta 複製成 32 MiB，之後每個整個複製上一個（壓縮後都很小）."""
    builder = PackBuilder()
    base = bytes(range(256)) * 256
    oid = builder.add("blob", base)
    size = git_objects.MAX_OBJECT_BYTES
    result = base * (size // len(base))
    first = delta_size(len(base)) + delta_size(size) + copy_op(0, len(base)) * (size // len(base))
    again = delta_size(size) + delta_size(size)
    again += b"".join(copy_op(at, 8 * MIB) for at in range(0, size, 8 * MIB))
    for i in range(count):
        claimed = object_id("blob", result) if i == count - 1 else f"{i + 1:040x}"
        oid = builder.add_raw(claimed, OFS_DELTA, again if i else first, extra=builder.ofs_to(oid))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    return files, oid, result


def test_a_chain_of_huge_results_is_refused_before_any_rebuild(monkeypatch):
    """每層 32 MiB 的長鏈只要很小的 pack（1,000 層以前讀一個物件約 10 秒 CPU）.

    先加總每個 delta 宣告的結果大小，超過 ``MAX_CHAIN_WORK`` 就在重組前拒絕。
    """
    count = git_objects.MAX_CHAIN_WORK // git_objects.MAX_OBJECT_BYTES + 1
    files, oid, _result = _chain_of_big_results(count)
    applied = []
    real = git_objects._apply
    monkeypatch.setattr(git_objects, "_apply", lambda *args: applied.append(1) or real(*args))
    started = get_monotonic_ms()
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_TOO_LARGE
    assert applied == []
    assert get_monotonic_ms() - started < 3000  # 本機約幾十毫秒；重組 9 層要再加約 0.1 秒以上


def test_a_chain_under_the_work_limit_is_rebuilt():
    files, oid, result = _chain_of_big_results(3)
    assert _store(files).read(oid).data == result


def test_one_store_has_a_total_work_budget():
    """一次呼叫（一個 store）解壓加重組的總量有上限，不只是每個物件（每次讀另記固定成本）."""
    files = MemoryFiles()
    first, second = files.put_loose("blob", b"a" * 600), files.put_loose("blob", b"b" * 600)
    budget = 2 * git_objects._ENTRY_WORK + 1000
    with ObjectStore(files, ROOT, OBJECTS, max_work=budget) as store:
        assert store.read(first).data == b"a" * 600
        assert _reason(lambda: store.read(second)) == git_objects.GIT_TOO_LARGE


def test_each_delta_instruction_counts_toward_the_budget():
    """一條指令在 Python 約 0.3 微秒（約等於複製 1 KiB）：結果一樣大，指令多的用掉的預算多."""
    builder = PackBuilder()
    base = builder.add("blob", b"x")
    many = b"y" * 2000
    tiny_ops = delta_size(1) + delta_size(len(many)) + b"\x01y" * len(many)
    slow = builder.add_raw(object_id("blob", many), OFS_DELTA, tiny_ops, extra=builder.ofs_to(base))
    fast = builder.add_ofs_delta(base, b"z" * 2000)  # 16 條插入
    files = MemoryFiles()
    files.put_pack(*builder.build())
    budget = MIB
    assert ObjectStore(files, ROOT, OBJECTS, max_work=budget).read(fast).data == b"z" * 2000
    store = ObjectStore(files, ROOT, OBJECTS, max_work=budget)
    assert _reason(lambda: store.read(slow)) == git_objects.GIT_TOO_LARGE


def test_resolved_bases_are_reused_within_a_store(monkeypatch):
    """兄弟物件共用一條鏈：第二個只解壓自己的 delta（很多子 tree 指同一條長鏈尾端也只重組一次）."""
    builder = PackBuilder()
    text = b"shared line\n" * 50
    oid = builder.add("blob", text)
    for step in range(5):
        text += f"step {step}\n".encode()
        oid = builder.add_ofs_delta(oid, text)
    siblings = [builder.add_ofs_delta(oid, text + f"sibling {n}\n".encode()) for n in range(2)]
    files = MemoryFiles()
    files.put_pack(*builder.build())
    inflated = []
    real = git_objects._inflate
    monkeypatch.setattr(git_objects, "_inflate", lambda *args: inflated.append(1) or real(*args))
    with _store(files) as store:
        store.read(siblings[0])
        assert len(inflated) == 7
        assert store.read(siblings[1]).data == text + b"sibling 1\n"
    assert len(inflated) == 8


def _empty_result_chain(count: int) -> tuple[MemoryFiles, str]:
    """``count`` 個結果是空的 delta 接成一條鏈：每個在 pack 裡約 12 bytes，只宣告 2 bytes."""
    builder = PackBuilder()
    oid = builder.add("blob", b"x")
    for i in range(count):
        claimed = object_id("blob", b"") if i == count - 1 else f"{i + 1:040x}"
        payload = delta_size(0 if i else 1) + delta_size(0)
        oid = builder.add_raw(claimed, OFS_DELTA, payload, extra=builder.ofs_to(oid))
    files = MemoryFiles()
    files.put_pack(*builder.build())
    return files, oid


def test_each_pack_entry_has_a_fixed_cost():
    """讀檔頭、開 zlib、套 delta、放快取都要時間：每個項目另記固定成本，空結果的長鏈才碰得到預算."""
    budget = 100 * git_objects._ENTRY_WORK
    files, oid = _empty_result_chain(300)
    store = ObjectStore(files, ROOT, OBJECTS, max_work=budget)
    assert _reason(lambda: store.read(oid)) == git_objects.GIT_TOO_LARGE
    short, short_oid = _empty_result_chain(20)
    assert ObjectStore(short, ROOT, OBJECTS, max_work=budget).read(short_oid).data == b""


def test_the_cache_has_an_entry_limit(monkeypatch):
    """0 byte 的結果也佔一筆：每筆另記固定開銷，快取筆數有上限（不然永遠不會被淘汰）."""
    monkeypatch.setattr(git_objects, "_CACHE_BYTES", 10 * git_objects._CACHE_ENTRY_BYTES)
    files, oid = _empty_result_chain(50)
    with _store(files) as store:
        assert store.read(oid).data == b""
        assert 0 < len(store._cache) <= 10


def test_looking_up_a_missing_loose_object_costs_work():
    """loose 查不到也開過一次檔：查得到、查不到都記固定成本（剩下的預算是 0 也不再查）."""
    budget = 2 * git_objects._ENTRY_WORK + 1
    with ObjectStore(MemoryFiles(), ROOT, OBJECTS, max_work=budget) as store:
        assert _reason(lambda: store.read("a" * 40)) == git_objects.GIT_MISSING
        assert _reason(lambda: store.read("a" * 40)) == git_objects.GIT_MISSING
        assert _reason(lambda: store.read("a" * 40)) == git_objects.GIT_TOO_LARGE


def test_a_loose_object_is_inflated_only_within_the_remaining_budget(monkeypatch):
    """loose 原本解壓完才記工作量：解壓上限改成剩下的預算，用完了連檔都不讀."""
    files = MemoryFiles()
    big = files.put_loose("blob", b"a" * MIB)
    asked = []
    real = files.git_read

    def recorded(root, parts, max_bytes):
        asked.append(max_bytes)
        return real(root, parts, max_bytes)

    monkeypatch.setattr(files, "git_read", recorded)
    entry = git_objects._ENTRY_WORK
    with ObjectStore(files, ROOT, OBJECTS, max_work=entry + 100) as store:
        assert _reason(lambda: store.read(big)) == git_objects.GIT_TOO_LARGE
    assert asked and asked[-1] <= git_objects._compressed_limit(100)
    asked.clear()
    with ObjectStore(files, ROOT, OBJECTS, max_work=entry) as store:
        assert _reason(lambda: store.read(big)) == git_objects.GIT_TOO_LARGE
    assert not asked


def test_reading_a_cached_object_still_costs_its_hash():
    """快取裡的物件不用解壓，但驗 SHA-1 仍要走過整份資料：每次讀都記它的大小."""
    builder = PackBuilder()
    data = bytes(range(256)) * 400
    oid = builder.add("blob", data)
    files = MemoryFiles()
    files.put_pack(*builder.build())
    store = ObjectStore(files, ROOT, OBJECTS, max_work=20 * len(data))
    with store, pytest.raises(GitReadError) as raised:
        for _ in range(40):
            store.read(oid)
    assert raised.value.reason == git_objects.GIT_TOO_LARGE


def test_objects_in_a_pack_skip_the_loose_lookup(monkeypatch):
    """和 git 同順序先查 pack：pack 裡有的（含 REF delta 的 base）不用再開一次 loose 檔."""
    builder = PackBuilder()
    text = b"packed line\n" * 20
    base = builder.add("blob", text)
    ref = builder.add_ref_delta(base, text + b"more\n")
    files = MemoryFiles()
    files.put_pack(*builder.build())
    asked = []
    real = files.git_read

    def recorded(root, parts, max_bytes):
        asked.append(tuple(parts))
        return real(root, parts, max_bytes)

    monkeypatch.setattr(files, "git_read", recorded)
    with _store(files) as store:
        assert store.read(ref).data == text + b"more\n"
    assert asked and all(parts[-2] == "pack" for parts in asked)


def _many_packs(count: int) -> tuple[MemoryFiles, str]:
    """``count`` 個 pack 各放一個小 blob；回最後一個 pack 的物件（查它要走過每個 idx）."""
    files = MemoryFiles()
    for i in range(count):
        builder = PackBuilder()
        oid = builder.add("blob", str(i).encode())
        files.put_pack(*builder.build(), name=f"pack-{i:040x}")
    return files, oid


def test_each_lookup_costs_work_for_every_pack():
    """每次查都要在每個 idx 二分搜尋：pack 越多每次越貴（不然 256 個 pack 每次讀只記約 16 KiB）."""
    budget = 2 * git_objects._ENTRY_WORK + 100 * git_objects.DELTA_OP_WORK
    one, one_oid = _many_packs(1)
    with ObjectStore(one, ROOT, OBJECTS, max_work=budget) as store:
        for _ in range(100):
            store.read(one_oid)
    many, many_oid = _many_packs(64)
    store = ObjectStore(many, ROOT, OBJECTS, max_work=budget)
    with store, pytest.raises(GitReadError) as raised:
        for _ in range(100):
            store.read(many_oid)
    assert raised.value.reason == git_objects.GIT_TOO_LARGE


def test_all_idx_files_of_a_store_share_one_limit(monkeypatch):
    """每個 idx 最多 64 MiB、最多 256 個：一個 store 讀進來的 idx 另有總量上限."""
    files = MemoryFiles()
    for letter in "ab":
        builder = PackBuilder()
        builder.add("blob", letter.encode())
        files.put_pack(*builder.build(), name="pack-" + letter * 40)
    one = len(files.files[(*OBJECTS, "pack", "pack-" + "a" * 40 + ".idx")])
    monkeypatch.setattr(git_objects, "MAX_IDX_TOTAL", 2 * one - 1)
    assert _reason(lambda: _store(files).read("c" * 40)) == git_objects.GIT_TOO_LARGE
    monkeypatch.setattr(git_objects, "MAX_IDX_TOTAL", 2 * one)
    assert _reason(lambda: _store(files).read("c" * 40)) == git_objects.GIT_MISSING


def test_reloading_packs_after_a_failure_costs_work():
    """載入 pack 失敗後，下一次讀會重讀、重驗全部 idx：每讀一份 idx 都記它的大小，重試會被擋."""
    files = MemoryFiles()
    builder = PackBuilder()
    for i in range(200):
        builder.add("blob", str(i).encode())
    files.put_pack(*builder.build(), name="pack-" + "a" * 40)
    pack, idx = builder.build()
    files.put_pack(pack, idx[:-1] + bytes([idx[-1] ^ 1]), name="pack-" + "b" * 40)
    with ObjectStore(files, ROOT, OBJECTS, max_work=10 * 2 * len(idx)) as store:
        reasons = [_reason(lambda: store.read("c" * 40)) for _ in range(20)]
    assert reasons[0] == git_objects.GIT_INVALID
    assert reasons[-1] == git_objects.GIT_TOO_LARGE


def test_a_pack_that_fails_its_checks_is_closed_at_once():
    builder = PackBuilder()
    oid = builder.add("blob", b"x")
    pack, idx = builder.build()
    files = MemoryFiles()
    files.put_pack(b"JUNK" + pack[4:], idx)
    store = _store(files)  # 不關 store：檢查沒過的檔當下就要關
    assert _reason(lambda: store.read(oid)) == git_objects.GIT_INVALID
    assert files.handles and all(handle.closed for handle in files.handles)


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

    def truncated_v2(pack, idx):
        return pack, idx[:100]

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
    assert _idx_case(truncated_v2) == git_objects.GIT_INVALID  # 是 v2、只是不完整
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
    assert apply_delta(base, delta, limit=1 << 20) == (base[:0x10000], 1)


def test_the_instruction_limit_applies_mid_delta():
    delta = delta_size(4) + delta_size(4) + insert_ops(b"a") * 4
    assert apply_delta(b"abcd", delta, limit=1024, max_ops=4) == (b"aaaa", 4)
    assert _reason(lambda: apply_delta(b"abcd", delta, limit=1024, max_ops=3)) == (
        git_objects.GIT_TOO_LARGE
    )


def test_a_copy_past_the_declared_result_is_refused_before_copying():
    """複製指令先比剩下的空間再切：結果只宣告 1 byte 時，不先切出 16 MiB."""
    base = bytes(16 * MIB)
    delta = delta_size(len(base)) + delta_size(1) + copy_op(0, 0xFFFFFF)
    tracemalloc.start()
    try:
        reason = _reason(lambda: apply_delta(base, delta, limit=MIB))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert reason == git_objects.GIT_INVALID
    assert peak < MIB


# --- tree 與 commit ------------------------------------------------------------------------

BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_a_zero_padded_tree_mode_is_read_like_git():
    """舊工具寫的 ``040000``（git fsck 只警告）照 git 讀成資料夾."""
    data = b"040000 dir\0" + bytes.fromhex(EMPTY_TREE) + b"100644 f\0" + bytes.fromhex(BLOB)
    folder, _file = parse_tree(data)
    assert (folder.mode, folder.kind, folder.name) == (TREE, "tree", b"dir")
    (padded,) = parse_tree(b"0100644 a\0" + bytes(20))
    assert (padded.mode, padded.kind) == (REGULAR, "file")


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


def test_a_flattened_path_has_a_length_limit():
    """64 層、每層名稱 4 KiB 時一條路徑就約 256 KiB：每條路徑 ≤ ``MAX_REPO_PATH_BYTES``."""
    files = MemoryFiles()
    name = b"n" * 3000
    leaf = files.put_loose("tree", tree([(REGULAR, b"f", BLOB)]))
    top = files.put_loose("tree", tree([(TREE, name, leaf)]))
    assert flatten_tree(_store(files), top) == {name + b"/f": (REGULAR, BLOB)}
    top = files.put_loose("tree", tree([(TREE, name, top)]))
    assert _reason(lambda: flatten_tree(_store(files), top)) == git_objects.GIT_TOO_LARGE


def test_all_flattened_paths_have_a_total_limit(monkeypatch):
    """約 20 萬個檔、每個路徑都長：總長另有上限（以前約 52 GB 才停，proxy 會 OOM）."""
    files = MemoryFiles()
    top = files.put_loose("tree", tree([(REGULAR, f"f{i:03}".encode(), BLOB) for i in range(30)]))
    monkeypatch.setattr(git_objects, "MAX_FLAT_PATH_BYTES", 30 * 4)
    assert len(flatten_tree(_store(files), top)) == 30
    monkeypatch.setattr(git_objects, "MAX_FLAT_PATH_BYTES", 30 * 4 - 1)
    assert _reason(lambda: flatten_tree(_store(files), top)) == git_objects.GIT_TOO_LARGE


def test_a_huge_large_offset_is_invalid():
    """idx 的大偏移表放 2**64-1：以前 ``seek`` 丟 ``ValueError``／``OverflowError`` 漏到呼叫端."""
    builder = PackBuilder()
    oid = builder.add("blob", b"far")
    pack, _idx = builder.build()
    idx = build_idx(builder.offsets, pack[-20:], force_large=True)
    files = MemoryFiles()
    files.put_pack(pack, resign(idx[:-48] + b"\xff" * 8 + idx[-40:-20]))
    with pytest.raises(GitReadError) as raised:
        _store(files).read(oid)
    assert raised.value.reason == git_objects.GIT_INVALID
    assert raised.value.__cause__ is None  # 偏移自己就查到，不是靠最外層的轉換


class _ShrunkFiles(MemoryFiles):
    """開檔後 pack 被截短：回報的大小還是原本的."""

    def git_pack(self, root, parts):
        handle, size = super().git_pack(root, parts)
        return io.BytesIO(handle.read()[:5]), size


def test_a_pack_cut_short_after_opening_is_invalid():
    builder = PackBuilder()
    oid = builder.add("blob", b"x")
    files = _ShrunkFiles()
    files.put_pack(*builder.build())
    assert _reason(lambda: _store(files).read(oid)) == git_objects.GIT_INVALID


@pytest.mark.parametrize(
    "error",
    [
        ValueError("v"),
        struct.error("s"),
        zlib.error("z"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "u"),
        OverflowError("o"),
        OSError(5, "io"),
    ],
)
def test_read_entry_points_raise_only_git_errors(error):
    """``GitFiles`` 或解析漏出的例外在讀取入口一律變成 ``GitReadError``."""

    class Broken(MemoryFiles):
        def git_read(self, root, parts, max_bytes):
            raise error

    store = _store(Broken())
    assert _reason(lambda: store.read("a" * 40)) == git_objects.GIT_INVALID
    assert _reason(lambda: flatten_tree(store, "a" * 40)) == git_objects.GIT_INVALID


def test_a_commit_is_parsed():
    signed = b"gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n"
    data = commit("1" * 40, ("2" * 40, "3" * 40), b"Subject line\n\nBody\n", extra=signed)
    found = parse_commit(data)
    assert found.tree == "1" * 40 and found.parents == ("2" * 40, "3" * 40)
    assert found.time == 1_700_000_000 and found.subject == "Subject line"
    assert found.author.startswith("A U Thor") and found.committer.startswith("C O Mitter")


def test_only_the_start_of_a_huge_commit_is_decoded():
    """一個 commit 可到 32 MiB：整份訊息不解碼、不留，作者與 committer 也只解碼開頭.

    解碼成字串最多變 4 倍（一個 BMP 以外的字），好幾個一起留著會吃掉好幾 GiB。
    """
    limit = git_objects.MAX_COMMIT_TEXT_BYTES
    emoji = "\U0001f600".encode()
    message = emoji + b"a" * (2 * limit) + b"\n\n" + emoji + b"b" * (4 * limit)
    data = commit("1" * 40, (), message)
    data = data.replace(b"author A U Thor", b"author " + b"n" * (3 * limit), 1)
    data = data.replace(b"committer C O Mitter", b"committer " + b"m" * (3 * limit), 1)
    found = parse_commit(data)
    assert found.subject == "\U0001f600" + "a" * (limit - len(emoji))
    assert found.author == "n" * limit
    assert found.committer == "m" * limit
    assert found.time == 1_700_000_000  # 時間在很長的那行最後，照樣讀得到
    assert not hasattr(found, "message")


def test_a_subject_cut_inside_a_character_is_still_text():
    limit = git_objects.MAX_COMMIT_TEXT_BYTES
    found = parse_commit(commit("1" * 40, (), b"a" + "\u4e2d".encode() * limit))
    assert found.subject.startswith("a\u4e2d")
    assert len(found.subject.encode()) <= limit + 3  # 切到半個字時補一個替代字元


def test_parsing_a_huge_commit_does_not_copy_its_message():
    data = commit("1" * 40, (), "\U0001f600".encode() + b"a" * (4 * 1024 * 1024))
    tracemalloc.start()
    try:
        parse_commit(data)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < len(data) // 4, peak


def test_a_first_line_cut_inside_blank_space_still_says_so():
    """切到上限後再去頭尾空白可能變短：仍記得被切過（``git_read`` 照它接「…」）."""
    limit = git_objects.MAX_COMMIT_TEXT_BYTES
    found = parse_commit(commit("1" * 40, (), b"a" * 900 + b" " * (2 * limit) + b"tail\n"))
    assert (found.subject, found.subject_cut) == ("a" * 900, True)
    blank = parse_commit(commit("1" * 40, (), b" " * (2 * limit) + b"tail\n"))
    assert (blank.subject, blank.subject_cut) == ("", True)
    whole = parse_commit(commit("1" * 40, (), b"a" * (limit - 1) + b"\nbody\n"))
    assert whole.subject_cut is False
    exact = parse_commit(commit("1" * 40, (), b"a" * limit))  # 剛好到上限、沒有換行：沒有切
    assert exact.subject_cut is False


def test_a_commit_without_a_blank_line_is_refused_without_copying_it():
    data = b"tree " + b"1" * 40 + b"\n" + b"x" * (4 * 1024 * 1024)
    tracemalloc.start()
    try:
        assert _reason(lambda: parse_commit(data)) == git_objects.GIT_INVALID
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < len(data) // 4, peak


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


def test_a_huge_commit_time_is_not_a_time():
    """5,000 位數字超過 ``int()`` 的位數上限：最多 12 位才算時間."""
    data = b"tree " + b"1" * 40 + b"\ncommitter C <c> " + b"9" * 5000 + b" +0800\n\nmsg\n"
    assert parse_commit(data).time is None


# --- 和真的 git 比對 -----------------------------------------------------------------------


@pytest.fixture
def git(monkeypatch, tmp_path) -> RealGit:
    """沙盒裡的 git；不自動 gc（物件要留在 loose 或剛 repack 的狀態）."""
    return real_git(monkeypatch, tmp_path / "git-home", ("gc.auto=0",))


class DiskFiles(MemoryFiles):
    """從暫存 repo 讀進記憶體（只讀 objects，測試自己的檔）."""

    def __init__(self, repo: Path) -> None:
        super().__init__()
        for path in (repo / ".git" / "objects").rglob("*"):
            if path.is_file():
                self.files[(".git", *path.relative_to(repo / ".git").parts)] = path.read_bytes()


@pytest.mark.parametrize("packed", [False, True])
def test_every_object_git_wrote_is_read_the_same(tmp_path, packed, git):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    git(repo, "init", "-q")
    text = "".join(f"line {i}\n" for i in range(400))
    for round_ in range(4):
        (repo / "src" / "a.txt").write_text(text + f"change {round_}\n", encoding="utf-8")
        (repo / f"f{round_}.bin").write_bytes(bytes(range(256)) * (round_ + 1))
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"round {round_}")
    if packed:
        git(repo, "repack", "-adf", "--depth=50", "--window=50")
    listed = git(repo, "cat-file", "--batch-all-objects", "--batch-check").stdout
    oids = [line.split()[0] for line in listed.decode().splitlines()]
    with _store(DiskFiles(repo)) as store:
        for oid in oids:
            found = store.read(oid)
            expected = git(repo, "cat-file", found.kind, oid).stdout
            assert found.data == expected, oid
        head = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
        top = parse_commit(store.read(head, kind="commit").data)
        flat = flatten_tree(store, top.tree)
    assert set(flat) == {b"src/a.txt", b"f0.bin", b"f1.bin", b"f2.bin", b"f3.bin"}
