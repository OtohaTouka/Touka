"""金鑰掃描 ``find_secrets``（git commit 前的檢查用）與 ``hard_floor.is_secret_path``.

``find_secrets`` 只回位置（字元位置與行號）與種類，不回比對到的文字。共用
``_CONTENT_SECRET_PATTERNS`` 裡 PRIVATE KEY 以外的樣式（不改那組樣式，前端
``toolRecords.ts`` 照舊相同），每次 ``re`` 呼叫只跑一段（≤ 16 KiB、重疊 4 KiB）：
``re`` 比對時不放 GIL，JWT 那條遇到特定輸入是平方時間，分段讓每一次都很短、
整個 proxy 不會卡住。PRIVATE KEY 改用找標記的線性寫法（看到 BEGIN 就算，
不要求同一段有 END）。整次掃描另有 60 秒總時限，超過丟例外（呼叫端當成拒絕）。
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import re
import threading

import pytest
from src.utils import secrets
from src.utils.hard_floor import is_secret_path
from src.utils.secrets import (
    SecretHit,
    SecretScanIncompleteError,
    find_secrets,
    redact_secrets_from_content,
)
from src.utils.time_utils import get_monotonic_ms

CHUNK, OVERLAP = secrets.SECRET_SCAN_CHUNK, secrets.SECRET_SCAN_OVERLAP
SAMPLES = {
    "bearer_token": "Bearer abcdefghijklmnopqrstuvwxyz",
    "authorization_header": "Authorization: Basic dXNlcjpwYXNz",
    "api_key": "sk-test-abcdefghijklmnop",
    "stripe_key": "sk_live_" + "a" * 20,
    "github_token": "ghp_" + "A" * 20,
    "slack_token": "xoxb-1234567890-abc",
    "aws_key": "AKIA" + "B" * 16,
    "google_key": "AIza" + "c" * 35,
    "jwt": "eyJhbGciOiJ.eyJzdWIiOiIx.c2lnbmF0dXJl",
    "private_key": "-----BEGIN RSA PRIVATE KEY-----",
}


@pytest.mark.parametrize(("kind", "sample"), list(SAMPLES.items()))
def test_each_kind_is_found_with_its_place_and_no_text(kind, sample):
    text = "line one\nline two has " + sample + " in it\n"
    hits = find_secrets(text)
    assert [(h.kind, h.line) for h in hits] == [(kind, 2)]
    assert text[hits[0].start :].startswith(sample.split()[0][:3])
    assert hits[0].start < hits[0].end <= text.index(" in it")
    # 只回位置（end 給 git_write 比對 HEAD 有沒有同一段，ADR-0341 PR 4a），不回比對到的文字
    assert set(SecretHit.__dataclass_fields__) == {"start", "line", "kind", "end"}


def test_clean_text_has_no_hits():
    assert find_secrets("nothing to see\n" * 1000) == []
    assert find_secrets("") == []
    assert find_secrets("-----BEGIN PUBLIC KEY-----\nabc\n-----END PUBLIC KEY-----") == []


def test_a_private_key_header_is_enough():
    """大的私鑰區塊會跨段：看到 BEGIN 就算，不要求 END."""
    text = "x\n" * 10 + "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "A" * (CHUNK * 3)
    assert [(h.kind, h.line) for h in find_secrets(text)] == [("private_key", 11)]


@pytest.mark.parametrize(
    "header",
    [
        "-----BEGIN PGP PRIVATE KEY BLOCK-----",
        "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
        "PuTTY-User-Key-File-3: ssh-ed25519",
        "PuTTY-User-Key-File-2: ssh-rsa",
        "-----BEGIN ED25519 PRIVATE KEY-----",
        "-----BEGIN X25519 PRIVATE KEY-----",
        "-----BEGIN OPENSSH_PRIVATE KEY-----",
        "---- BEGIN SSH2 ED25519-V1 PRIVATE KEY ----",
    ],
)
def test_pgp_ssh2_and_putty_private_keys(header):
    text = f"x\n{header}\nAAAA\n"
    hits = find_secrets(text)
    assert [(h.kind, h.line) for h in hits] == [("private_key", 2)]
    assert text[hits[0].start : hits[0].end] in header


def test_public_keys_in_those_formats_are_not_private_keys():
    text = "---- BEGIN SSH2 PUBLIC KEY ----\nAAAA\n-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    assert find_secrets(text) == []


def test_the_label_window_fits_64_characters_and_block():
    """標籤最多 64 字再接 ``PRIVATE KEY BLOCK-----``：剛好放得下；65 字就不算."""
    longest = "-----BEGIN " + "A" * 64 + "PRIVATE KEY BLOCK-----\n"
    assert [h.kind for h in find_secrets(longest)] == ["private_key"]
    assert find_secrets("-----BEGIN " + "A" * 65 + "PRIVATE KEY BLOCK-----\n") == []


def test_code_that_parses_ppk_files_is_not_a_private_key():
    """真的 .ppk 是 ``PuTTY-User-Key-File-<版本>: ``；只寫了標記字串的原始碼不算."""
    assert find_secrets('MAGIC = b"PuTTY-User-Key-File-"\nif line.startswith(MAGIC):\n') == []
    assert find_secrets("PuTTY-User-Key-File-1234: x") == []  # 版本最多 3 位數：標記長度有上限


def test_many_begin_lines_are_linear():
    """既有的 PRIVATE KEY 樣式遇到大量 BEGIN 行是平方時間（218 KiB 約 4.3 秒）；新寫法是線性.

    本機約 20 毫秒：門檻 2 秒在慢的 CI 也有很大餘裕，平方時間的寫法仍遠超過。
    """
    text = "-----BEGIN A\n" * (218 * 1024 // 13)
    started = get_monotonic_ms()
    assert find_secrets(text) == []
    assert get_monotonic_ms() - started < 2000


def test_the_linear_jwt_search_finds_the_same_places():
    """``find_secrets`` 不用 JWT 樣式本身（平方時間），改用線性的找法：位置要一模一樣."""
    long = "a" * 8
    parts = [
        "", "a", "eyJ", long, f"{long}-", f"{long}-a", "-" * 8, f"eyJ{long}", f"-eyJ{long}",
        f"aeyJ{long}", f"eyJ-eyJ{long}", f"eyJ{long}-", f"{long}-eyJa",
    ]  # fmt: skip
    # 每一節認哪些字、最少幾個字：底線與數字、差一個字就不夠長的
    seven = "a" * 7
    edges = [
        *parts, seven, f"eyJ{seven}", f"{long}-eyJ{seven}", "_0Zaaaaa", "eyJ_0Zaaaaa",
        f"eyJ{long}_", f"_eyJ{long}",
    ]  # fmt: skip
    found = 0
    for some in [*itertools.product(parts, repeat=4), *itertools.product(edges, repeat=3)]:
        for text in (".".join(some), ".".join(some[:-1]) + f"中{some[-1]}"):
            expected = [match.span() for match in secrets._JWT_PATTERN.finditer(text)]
            assert list(secrets._jwts(text)) == expected, text
            found += len(expected)
    assert found > 1000


@pytest.mark.parametrize("unit", ["-eyJ", "eyJaaaaaaaa-", "-eyJaaaaaaaa.aaaaaaaa.-"])
def test_a_jwt_flood_is_linear(unit):
    """時間和長度成正比：2 MB 約 0.2 秒，門檻在慢的 CI 也有餘裕."""
    started = get_monotonic_ms()
    with contextlib.suppress(SecretScanIncompleteError):
        find_secrets(unit * (2_000_000 // len(unit)))
    assert get_monotonic_ms() - started < 3000


def test_long_text_really_pauses_between_pieces(monkeypatch):
    """``re`` 不放 GIL，``sleep(0)`` 也讓不出來：每 64 KB 真的停一下；一段以內的不停."""
    piece, pauses = secrets.SCAN_PIECE, []
    assert piece <= 64 * 1024  # 下面都照它算，改大不會變紅；一段越長，別的工作等越久
    monkeypatch.setattr(secrets.time, "sleep", pauses.append)
    find_secrets("." * piece)
    list(secrets.scan(re.compile("短"), "." * piece))
    assert pauses == []
    find_secrets("." * (piece * 10))
    assert len(pauses) == 9 and min(pauses) >= 0.001
    pauses.clear()
    list(secrets.scan(re.compile("短"), "." * (piece * 10)))
    assert len(pauses) == 9 and min(pauses) >= 0.001


def test_scanning_in_pieces_finds_a_match_across_the_edge_once():
    piece = secrets.SCAN_PIECE
    text = "abcd" + "." * (piece - 6) + "abcd" + "." * piece + "abcd"  # 第二個跨過段落邊界
    spans = [match.span() for match in secrets.scan(re.compile("abcd|cd"), text)]
    assert spans == [(0, 4), (piece - 2, piece + 2), (2 * piece + 2, 2 * piece + 6)]
    assert [m.start() for m in secrets.scan(re.compile("abcd|cd"), text, 1)][0] == 2


def test_a_jwt_flood_stays_short_per_call(monkeypatch):
    """每次 ``re`` 只看一段（不靠計時判斷）."""
    text = "-eyJ" * (256 * 1024 // 4)
    sizes: list[int] = []
    real = secrets._chunk_hits

    def recorded(chunk: str, first: bool, last: bool) -> list[tuple[int, str]]:
        sizes.append(len(chunk))
        return real(chunk, first, last)

    monkeypatch.setattr(secrets, "_chunk_hits", recorded)
    find_secrets(text)
    assert len(sizes) > 10 and max(sizes) <= CHUNK + OVERLAP


@pytest.mark.parametrize(
    "start",
    [
        0,
        CHUNK - OVERLAP - 1,
        CHUNK - OVERLAP,
        CHUNK - OVERLAP + 1,
        CHUNK - 30,
        CHUNK - 5,
        CHUNK - 1,
        CHUNK,
        2 * (CHUNK - OVERLAP) - 3,
        2 * (CHUNK - OVERLAP) + 7,
    ],
)
def test_secrets_across_chunk_edges_are_found_once(start):
    sample = SAMPLES["github_token"]
    text = " " * start + sample + " tail " * 5000
    hits = find_secrets(text)
    assert [(h.start, h.kind) for h in hits] == [(start, "github_token")]


def test_a_secret_longer_than_the_overlap_is_found_once():
    token = "Bearer " + "t" * (OVERLAP + 1000)
    for start in (CHUNK - OVERLAP - 100, CHUNK - 50, 0):
        text = "." * start + token + " end" * 3000
        assert [(h.start, h.kind) for h in find_secrets(text)] == [(start, "bearer_token")], start


def test_a_long_token_is_found_whole_wherever_the_chunks_are_cut():
    """重疊要放得下一把長的權杖；長度寫死，重疊改小會變紅."""
    token = ".".join(["eyJ" + "a" * 40, "b" * 3_900, "c" * 40])
    for start in range(CHUNK - 4_500, CHUNK + 500, 250):
        hits = find_secrets("." * start + " " + token + " end" * 3_000)
        assert [(h.start, h.end, h.kind) for h in hits] == [
            (start + 1, start + 1 + len(token), "jwt")
        ], start


def test_a_chunk_edge_does_not_invent_word_boundaries():
    """段落從字中間開始或在字中間結束，不能多出原文沒有的命中."""
    step = CHUNK - OVERLAP
    inside_word = "a" * (step - 1) + "Z" + "sk-" + "b" * 20 + " " + "." * CHUNK
    assert find_secrets(inside_word) == []
    too_long = "." * (CHUNK - 39) + "AIza" + "c" * 60 + " " + "." * CHUNK  # 原文 64 字，不算
    assert find_secrets(too_long) == []
    aws_run = "." * (CHUNK - 20) + "AKIA" + "B" * 30 + " " + "." * CHUNK
    assert find_secrets(aws_run) == []


def test_lines_are_counted_once_for_many_hits():
    text = "".join(f"row {i}\n" if i % 7 else f"key sk-{'k' * 16}{i}\n" for i in range(5000))
    hits = find_secrets(text)
    assert [h.line for h in hits[:3]] == [1, 8, 15]
    assert len(hits) == len(range(0, 5000, 7))


def test_too_many_hits_stop_the_scan():
    """超過上限不靜默截斷：丟例外，呼叫端和逾時一樣當成拒絕（那份檔幾乎都是像金鑰的東西）."""
    line = "sk-" + "k" * 20 + "\n"
    assert len(find_secrets(line * secrets.MAX_SECRET_HITS)) == secrets.MAX_SECRET_HITS
    with pytest.raises(SecretScanIncompleteError):
        find_secrets(line * (secrets.MAX_SECRET_HITS + 1))


def test_the_total_time_limit_raises(monkeypatch):
    ticks = iter(range(0, 10**9, 7_000))
    monkeypatch.setattr(secrets, "get_monotonic_ms", lambda: float(next(ticks)))
    with pytest.raises(SecretScanIncompleteError):
        find_secrets("." * (CHUNK * 40))


async def test_the_event_loop_keeps_running_during_a_big_scan():
    """``re`` 不放 GIL：每次只跑一段，丟到執行緒時事件迴圈仍有回應.

    32 MiB（計畫寫的大小）本機約 2 秒；每段約 1 毫秒，500 毫秒的門檻在慢的 CI 也有餘裕。
    """
    text = ("normal text sk- -eyJ Bearer x\n" * 4096) * 256  # 約 32 MiB
    gaps: list[float] = []
    done = threading.Event()

    async def ticker() -> None:
        last = get_monotonic_ms()
        while not done.is_set():
            await asyncio.sleep(0.005)
            now = get_monotonic_ms()
            gaps.append(now - last)
            last = now

    async def scan() -> None:
        try:
            await asyncio.to_thread(find_secrets, text)
        finally:
            done.set()

    await asyncio.gather(ticker(), scan())
    assert len(gaps) > 5 and max(gaps) < 500


def test_the_shared_patterns_and_redaction_are_unchanged():
    assert secrets._PRIVATE_KEY_PATTERN in secrets._CONTENT_SECRET_PATTERNS
    text = "-----BEGIN EC PRIVATE KEY-----\nabc\n-----END EC PRIVATE KEY-----"
    assert redact_secrets_from_content(text) == ("<redacted>", True)


@pytest.mark.parametrize(
    "parts",
    [
        (".env",),
        ("app", ".env.local"),
        ("users.json",),
        ("deep", "Connections.JSON"),
        ("ToukaHeartbeat", "config.json"),
        ("toukaheartbeat", "config", "config.json"),
        ("local_bridge", "pairing.json"),
        ("HOOKS.json",),
        (".ENV",),
        (".env.",),  # Windows 去掉結尾的點與空白
        (".env ",),
        ("app", ".e‌nv"),  # macOS 比對名稱時忽略的字元
        ("Users.json. ",),
        ("deep", "connectıons.json"),  # 和 is_bad_part 一樣先轉大寫
    ],
)
def test_secret_paths(parts):
    assert is_secret_path(parts)


@pytest.mark.parametrize(
    "parts",
    [("src", "app.py"), ("config.json",), (".env.example",), ("pairing.json",), ("envs", "x"), ()],
)
def test_not_secret_paths(parts):
    assert not is_secret_path(parts)
