"""``--shard i/n``: run only this machine's share of the test files (ADR-0360).

A file's shard is a checksum of its path, so it never depends on which other files a
machine collected. Splitting by position would: one file less on one machine shifts all
files behind it, and some would then run nowhere while every shard stays green.
"""

from __future__ import annotations

import argparse
import re
import zlib

import pytest

_SHARD = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")
_REPORT = pytest.StashKey[str]()


def parse_shard(text: str) -> tuple[int, int]:
    """``"2/4"`` -> ``(2, 4)``; anything else stops pytest before it collects."""
    match = _SHARD.fullmatch(text)
    index, count = (int(part) for part in match.groups()) if match else (0, 0)
    if not 1 <= index <= count:
        message = f"expected I/N with 1 <= I <= N, got {text!r}"
        raise argparse.ArgumentTypeError(message)
    return index, count


def shard_of(path: str, count: int) -> int:
    """The shard (1 to ``count``) that runs ``path`` (relative to the root, with ``/``)."""
    return zlib.crc32(path.encode("utf-8")) % count + 1


def _file_of(item: pytest.Item) -> str:
    return item.nodeid.split("::", 1)[0]


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--shard``; without it the whole selection runs, as before."""
    parser.addoption(
        "--shard",
        type=parse_shard,
        metavar="I/N",
        help="run share I of N; every test file belongs to exactly one share",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep this shard's files. An empty shard is an error, never a pass."""
    shard = config.getoption("--shard")
    if shard is None:
        return
    index, count = shard
    files = {_file_of(item) for item in items}
    mine = {path for path in files if shard_of(path, count) == index}
    if not mine:
        message = f"shard {index}/{count} has no test file to run"
        raise pytest.UsageError(message)
    config.stash[_REPORT] = f"shard {index}/{count}: {len(mine)} of {len(files)} test files"
    config.hook.pytest_deselected(items=[item for item in items if _file_of(item) not in mine])
    items[:] = [item for item in items if _file_of(item) in mine]


def pytest_report_collectionfinish(config: pytest.Config) -> str | None:
    """Say how many of the collected files this shard runs."""
    return config.stash.get(_REPORT, None)
