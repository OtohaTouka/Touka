"""本人驗證測試共用的沙盒 users.json 隔離（不是測試）.

沙盒的 users.json 整個測試行程共用。本人驗證的測試會寫入「已登記」的使用者；沒還原的話，之後
別的測試檔看到「有人打開了本人驗證」，換認證金鑰、寫 ``.env``、還原都會被帳號之間的規則擋住
（ADR-0352）。進來時記下原本的內容並清空，離開時原樣放回。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from src.services.auth_service import AuthService

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def isolated_users() -> Iterator[None]:
    """清空沙盒 users.json 給一個測試用，結束後放回原本的內容（原本沒有就刪掉）."""
    path = AuthService().users_file_path
    before = path.read_bytes() if path.exists() else None
    AuthService()._atomic_users_write(lambda users: users.clear())
    try:
        yield
    finally:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
