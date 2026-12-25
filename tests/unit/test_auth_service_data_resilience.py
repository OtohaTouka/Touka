"""Unit tests for AuthService data-resilience fixes (TDD).

Covers two complementary bugs in auth_service.py:
1. _read_users silently swallowed all exceptions and returned [] — the caller
   (_atomic_users_write) then overwrote users.json with {"users": []}, wiping
   all accounts.  Fix: raise ToukaException(PERSISTENCE_ERROR) instead.
2. _write_users used direct write_bytes() on the target file — a mid-write
   crash produced a partial / zero-byte file, which triggered bug 1 on next
   boot.  Fix: write to .tmp first, then Path.replace() (atomic rename).

Red/Green table (before fix → after fix):
  test_read_users_raises_on_corrupted_json              RED → GREEN
  test_read_users_raises_on_empty_file                  RED → GREEN
  test_read_users_returns_empty_when_missing            GREEN → GREEN  (regression guard)
  test_atomic_write_does_not_overwrite_on_corrupted_read  RED → GREEN
  test_write_leaves_no_tmp_file_on_success              RED → GREEN
  test_write_does_not_corrupt_file_when_exception_in_tmp_write  RED → GREEN
"""

from __future__ import annotations

import errno
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.user import User
from src.services import auth_service
from src.services.auth_service import AuthService
from src.services.resource_manager import resource_manager

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_auth(tmp_path: Path) -> tuple[AuthService, Path]:
    """Return (AuthService, users_file_path) isolated under tmp_path."""
    users_file = tmp_path / "users.json"
    return AuthService(users_file_path=str(users_file)), users_file


def _write_valid_users(users_file: Path) -> None:
    """Write a minimal valid users.json with one user (round-trip safe)."""
    data = {
        "users": [
            {
                "id": "test-uuid-001",
                "email": "survivor@touka.io",
                "role": "normal",
                "hashed_password": "$2b$12$fakehashfakehashfakehash",
                "status": "active",
                "owned_agents": [],
            }
        ]
    }
    users_file.write_bytes(json.dumps(data).encode("utf-8"))


# ---------------------------------------------------------------------------
# Test 1 — _read_users raises on corrupted JSON
# ---------------------------------------------------------------------------


def test_read_users_raises_on_corrupted_json(tmp_path: Path) -> None:
    """_read_users must raise ToukaException(PERSISTENCE_ERROR) when JSON is malformed.

    Before fix: silently returns [].
    After fix:  raises so _atomic_users_write never reaches _write_users.
    """
    auth, users_file = _make_auth(tmp_path)
    users_file.write_bytes(b"{ this is not valid json !!!")

    with pytest.raises(ToukaException) as exc_info:
        auth._read_users()  # noqa: SLF001

    assert exc_info.value.code == ErrorCode.PERSISTENCE_ERROR


# ---------------------------------------------------------------------------
# Test 2 — _read_users raises on empty file
# ---------------------------------------------------------------------------


def test_read_users_raises_on_empty_file(tmp_path: Path) -> None:
    """Empty file (e.g. mid-write crash) is not a valid JSON document — must raise.

    Before fix: silently returns [].
    After fix:  raises ToukaException(PERSISTENCE_ERROR).
    """
    auth, users_file = _make_auth(tmp_path)
    users_file.write_bytes(b"")

    with pytest.raises(ToukaException) as exc_info:
        auth._read_users()  # noqa: SLF001

    assert exc_info.value.code == ErrorCode.PERSISTENCE_ERROR


# ---------------------------------------------------------------------------
# Test 3 — _read_users returns [] when file does not exist (regression guard)
# ---------------------------------------------------------------------------


def test_read_users_returns_empty_when_missing(tmp_path: Path) -> None:
    """File-not-exists is the legitimate fresh-install state — must return [].

    This is existing correct behaviour and must not be broken by the fix.
    """
    auth, users_file = _make_auth(tmp_path)
    assert not users_file.exists()

    result = auth._read_users()  # noqa: SLF001

    assert result == []


# ---------------------------------------------------------------------------
# Test 4 — _atomic_users_write does NOT overwrite file on corrupted read
# ---------------------------------------------------------------------------


def test_atomic_write_does_not_overwrite_on_corrupted_read(tmp_path: Path) -> None:
    """When users.json is corrupted, _atomic_users_write must not silently erase it.

    Before fix:
      _read_users() returns [] → mutate_fn([]) runs → _write_users([]) overwrites
      with {"users": []} → all accounts gone.
    After fix:
      _read_users() raises ToukaException → Python propagates before _write_users
      is reached → file content is untouched.
    """
    auth, users_file = _make_auth(tmp_path)
    original_content = b"{ corrupted json !!!"
    users_file.write_bytes(original_content)

    with pytest.raises(ToukaException) as exc_info:
        auth._atomic_users_write(lambda users: None)  # noqa: SLF001

    assert users_file.read_bytes() == original_content, (
        "users.json must not be overwritten when _read_users raises"
    )
    assert exc_info.value.code == ErrorCode.PERSISTENCE_ERROR


# ---------------------------------------------------------------------------
# Test 5 — _write_users leaves no .tmp file on success
# ---------------------------------------------------------------------------


def test_write_leaves_no_tmp_file_on_success(tmp_path: Path) -> None:
    """After a successful _write_users, the sibling .tmp file must not exist.

    Path.replace() moves .tmp → target atomically, so no orphaned .tmp remains.
    Before fix: no .tmp was ever created (direct write), so this also fails if
    the new mechanism is absent.
    """
    auth, users_file = _make_auth(tmp_path)
    _write_valid_users(users_file)

    users = auth._read_users()  # noqa: SLF001
    auth._write_users(users)  # noqa: SLF001

    tmp_file = users_file.with_suffix(".tmp")
    assert not tmp_file.exists(), (
        f"Sibling .tmp must be cleaned up after successful write, but {tmp_file} exists"
    )
    assert users_file.exists(), "Target users.json must exist after write"


# ---------------------------------------------------------------------------
# Test 6 — _write_users does not corrupt target when tmp write raises
# ---------------------------------------------------------------------------


def test_write_does_not_corrupt_file_when_exception_in_tmp_write(tmp_path: Path) -> None:
    """If write_bytes() raises during the .tmp step, the target file is untouched.

    Before fix (direct write_bytes on target): a mid-write OSError leaves the
    target partially written / zero-byte.
    After fix (tmp + replace): the target is replaced ONLY after tmp write
    succeeds, so an I/O error on the tmp step leaves the original intact.
    """
    auth, users_file = _make_auth(tmp_path)
    _write_valid_users(users_file)
    original_content = users_file.read_bytes()

    users = auth._read_users()  # noqa: SLF001

    with (
        patch.object(Path, "write_bytes", side_effect=OSError("Simulated disk full")),
        pytest.raises(OSError, match="Simulated disk full"),
    ):
        auth._write_users(users)  # noqa: SLF001

    assert users_file.read_bytes() == original_content, (
        "Target users.json must remain unchanged when the .tmp write step raises"
    )


@pytest.mark.parametrize("existing_users", [False, True])
def test_admin_password_delivery_failure_never_commits_users(
    tmp_path: Path,
    existing_users: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An undelivered credential must not commit an unreachable administrator."""
    auth, users_file = _make_auth(tmp_path)
    if existing_users:
        _write_valid_users(users_file)
    before = users_file.read_bytes() if existing_users else None
    error: ToukaException | None = None
    with (
        patch(
            "src.services.auth_service.get_initial_admin_password_file",
            return_value=tmp_path / "INITIAL_ADMIN_PASSWORD",
        ),
        patch(
            "src.services.auth_service.resource_manager.write_file_text",
            side_effect=OSError("private-path-sentinel"),
        ),
    ):
        try:
            auth.ensure_admin_user(["owned-synthetic-agent"])
        except ToukaException as caught:
            error = caught
    # Observable bytes/absence come first: the RED must demonstrate the unwanted commit.
    if existing_users:
        assert users_file.read_bytes() == before
    else:
        assert not users_file.exists()
    assert error is not None
    assert error.code == ErrorCode.PERSISTENCE_ERROR
    assert "private-path-sentinel" not in str(error)
    assert "private-path-sentinel" not in caplog.text


# ---------------------------------------------------------------------------
# 登入寫使用者檔搬進執行緒後，讀和寫會同時發生；換檔的那一瞬間 Windows 不讓讀（ADR-0380）
# ---------------------------------------------------------------------------


def _refuse_reads(
    monkeypatch, times: int, error: OSError | None = None
) -> list[float]:
    """前 ``times`` 次讀檔被拒；回等待的紀錄（不真的等）."""
    waits: list[float] = []
    real, left = Path.read_bytes, [times]

    def read_bytes(self: Path) -> bytes:
        if self.name == "users.json" and left[0]:
            left[0] -= 1
            raise error or PermissionError(13, "being replaced")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(time, "sleep", waits.append)
    return waits


@pytest.fixture
def auth(tmp_path: Path) -> AuthService:
    service = AuthService(str(tmp_path / "users.json"))
    service._write_users([User(id="u1", email="u1@example.com", hashed_password="h")])
    return service


def test_a_read_during_a_replace_waits_and_tries_again(auth, monkeypatch) -> None:
    waits = _refuse_reads(monkeypatch, 2)
    assert [u.id for u in auth.get_all_users()] == ["u1"]
    assert len(waits) == 2


def test_a_file_that_stays_closed_is_still_an_error(auth, monkeypatch) -> None:
    waits = _refuse_reads(monkeypatch, 10**6)
    with pytest.raises(ToukaException) as raised:
        auth.get_all_users()
    assert raised.value.code == ErrorCode.PERSISTENCE_ERROR
    assert 0 < sum(waits) < 1  # 不會把事件迴圈卡很久


# ---------------------------------------------------------------------------
# 從 Windows 掛進容器的資料夾，換檔的那一瞬間檔案會看成不在（ADR-0380 決定 12 的修訂）。
# 這裡用「先刪掉、過一下才換過去」重現，讀的人要等換完，不能當成還沒有人註冊
# ---------------------------------------------------------------------------


@pytest.fixture
def slow_swap(auth, monkeypatch) -> Iterator[threading.Event]:
    """另一條執行緒正在換檔，檔案這時看不到；回「換檔可以做完了」的開關."""
    gone, finish = threading.Event(), threading.Event()
    real = resource_manager.move_file

    def move_file(src: Path, dst: Path) -> None:
        Path(dst).unlink()
        gone.set()
        finish.wait(10)
        real(src, dst)

    monkeypatch.setattr(resource_manager, "move_file", move_file)
    writer = threading.Thread(target=auth._write_users, args=(auth.get_all_users(),))
    writer.start()
    assert gone.wait(10)
    yield finish
    finish.set()
    writer.join(10)


@pytest.mark.parametrize(
    ("ask", "expected"),
    [
        (lambda service: [u.id for u in service.get_all_users()], ["u1"]),
        (lambda service: service.any_claimed_user(), True),
        (lambda service: service.get_user_by_id("u1") is not None, True),
    ],
    ids=["all-users", "still-claimed", "one-user"],
)
def test_a_file_that_is_gone_during_the_swap_is_not_an_empty_list(
    auth, slow_swap, ask, expected
) -> None:
    """這個程式還沒讀到過帳號時（剛啟動）也一樣，所以靠的是鎖，不是「讀到過」的記號."""
    auth_service._files_with_users.clear()
    answers: list[object] = []
    fresh = AuthService(str(auth.users_file_path))  # 平常幾乎每次查帳號都是新的物件
    reader = threading.Thread(target=lambda: answers.append(ask(fresh)))
    reader.start()
    reader.join(0.3)
    assert answers == []  # 還在等換檔做完，沒有先回答
    slow_swap.set()
    reader.join(10)
    assert answers == [expected]


def test_the_swap_waits_until_a_read_is_done(auth, monkeypatch) -> None:
    reading, finish, moved = threading.Event(), threading.Event(), threading.Event()
    real_read, real_move = Path.read_bytes, resource_manager.move_file

    def read_bytes(self: Path) -> bytes:
        if self.name == "users.json" and threading.current_thread() is reader:
            reading.set()
            finish.wait(10)
        return real_read(self)

    def move_file(src: Path, dst: Path) -> None:
        moved.set()
        real_move(src, dst)

    users = auth.get_all_users()
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(resource_manager, "move_file", move_file)
    reader = threading.Thread(target=auth.get_all_users)
    reader.start()
    assert reading.wait(10)
    writer = threading.Thread(target=auth._write_users, args=(users,))
    writer.start()
    assert not moved.wait(0.3)
    finish.set()
    reader.join(10)
    writer.join(10)
    assert moved.is_set()


def test_a_file_that_disappears_later_is_an_error_not_a_fresh_install(auth) -> None:
    """鎖只管 Proxy 自己；別的程式把檔案拿走時，寧可這一次失敗，也不能重新打開首次安裝."""
    assert auth.any_claimed_user()
    auth.users_file_path.unlink()
    fresh = AuthService(str(auth.users_file_path))
    with pytest.raises(ToukaException) as raised:
        fresh.any_claimed_user()
    assert raised.value.code == ErrorCode.PERSISTENCE_ERROR
    newcomer = User(id="u2", email="b@example.com", hashed_password="x")
    with pytest.raises(ToukaException):
        fresh._atomic_users_write(lambda users: users.append(newcomer))
    assert not auth.users_file_path.exists()  # 沒有用只剩新帳號的清單蓋過去


@pytest.mark.parametrize("code", [errno.ENOENT, errno.ENODATA], ids=["gone", "no-data"])
def test_a_file_another_program_is_replacing_is_read_again(auth, monkeypatch, code) -> None:
    """看得到檔案、讀的時候剛好不在：稍等再讀，不報錯（掛進容器的資料夾量到的兩種錯誤）."""
    waits = _refuse_reads(monkeypatch, 1, OSError(code, "being replaced"))
    assert [u.id for u in auth.get_all_users()] == ["u1"]
    assert len(waits) == 1
