"""專案的「給審查員的規則」（``projects.reviewer_rules``）讀寫（第 22 項 E3，ADR-0340）.

- 只有專用端點（``routers/project_rules.py``）寫；``/projects/save`` 的 UPDATE 不碰這一欄，存專案
  不會把規則洗掉。誰能寫由端點判斷（人類專案主人或人類管理員，禁令 70）。
- Auto 審查員的專案規則檢查讀它；讀不到（資料庫錯誤）直接丟例外，由審查員轉人。
- 上限在存的時候擋（``MAX_REVIEWER_RULES_CHARS``），讀的時候不截斷。空白規則存成 NULL＝沒設。
"""

from __future__ import annotations

from typing import Final

from src.utils.async_db import get_async_db

MAX_REVIEWER_RULES_CHARS: Final = 8000

_READ = "SELECT reviewer_rules FROM projects WHERE id = ?"
_WRITE = "UPDATE projects SET reviewer_rules = ? WHERE id = ?"


async def read_reviewer_rules(project_id: str) -> str | None:
    """這個專案的規則；專案不存在或沒設回 None."""
    async with get_async_db() as db, db.execute(_READ, (project_id,)) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return None
    value = row[0]
    return value if isinstance(value, str) and value.strip() else None


async def write_reviewer_rules(project_id: str, rules: str) -> bool:
    """存規則（只有空白＝清掉）；專案不存在回 False、不新建."""
    stored = rules if rules.strip() else None
    async with get_async_db() as db:
        cursor = await db.execute(_WRITE, (stored, project_id))
        await db.commit()
        return cursor.rowcount > 0
