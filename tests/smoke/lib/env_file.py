"""人工 probe 的金鑰檔位置：載入產品之前就要決定，所以這裡只用標準函式庫。"""

from __future__ import annotations

import argparse
from pathlib import Path

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[3] / "ToukaProxy" / ".env"


class EnvFileRejected(SystemExit):
    """``--env-file`` 給的不是既有的一般檔案。"""

    def __init__(self, given: str) -> None:
        super().__init__(f"--env-file 必須是既有的一般檔案：{given}")


def env_file_of(argv: list[str]) -> Path:
    """``--env-file`` 給的檔；沒給是 ``ToukaProxy/.env``。"""
    given = argparse.ArgumentParser(add_help=False)
    given.add_argument("--env-file")
    path = given.parse_known_args(argv)[0].env_file
    if path is not None and not Path(path).is_file():
        raise EnvFileRejected(path)
    return DEFAULT_ENV_FILE if path is None else Path(path).resolve(strict=True)
