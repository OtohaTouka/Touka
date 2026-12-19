"""一個檔「暫時打不開」：權限不對，或正被別的程式占著."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest


def lock(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """這個檔從現在起打不開；存在不存在照樣查得到."""
    real = Path.open

    def _open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self == path and "r" in mode:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _open)
