"""寫進 .env 的鍵與值不能斷行（2026-12-09，ADR-0352 PR 1a 審查）。

.env 一行一個設定。值裡的換行會多出一行別的設定（例如夾帶 ``TOUKA_AUTH_SECRET=...``，
下次重啟就換掉認證金鑰）；NUL 放不進行程的環境變數。設定精靈與設定頁寫入前都用這裡判斷。
"""

ENV_LINE_BREAKS = ("\r", "\n", "\0")


def breaks_env_line(text: str) -> bool:
    """``text`` 寫進 .env 的一行會斷成多行或被截斷。"""
    return any(ch in text for ch in ENV_LINE_BREAKS)
