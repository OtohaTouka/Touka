"""專案的「給審查員的規則」（``projects.reviewer_rules``）讀寫（第 22 項 E3，ADR-0340）.

- 只有專用端點（``routers/project_rules.py``）寫；``/projects/save`` 的 UPDATE 不碰這一欄，存專案
  不會把規則洗掉。誰能寫由端點判斷（人類專案主人或人類管理員，禁令 70）。
- Auto 審查員的專案規則檢查讀它；讀不到（資料庫錯誤）直接丟例外，由審查員轉人。這一輪的專案也
  一樣（``read_session_project``）：``get_session_by_id`` 出錯時回 None，當成沒有專案會略過規則。
- 上限在存的時候擋（``MAX_REVIEWER_RULES_CHARS``），讀的時候不截斷。空白規則存成 NULL＝沒設。
- 規則會整段送給審查員的模型：換行與 tab 以外的看不見的字元（``utils.hidden_text``，含
  ``IGNORABLE_RANGES``）存的時候拒收、匯入時拿掉，人看不到的字不會夾帶進去。
"""

from __future__ import annotations

from typing import Final

from src.utils.async_db import get_async_db

MAX_REVIEWER_RULES_CHARS: Final = 8000
RULES_ALLOWED_SPACING: Final = "\n\r\t"  # 看不見、但規則可以有的字元（AGENTS.md 可能是 CRLF）

_READ = "SELECT reviewer_rules FROM projects WHERE id = ?"
_WRITE = "UPDATE projects SET reviewer_rules = ? WHERE id = ?"
_GENERATION = "SELECT scope_token, root_path FROM projects WHERE id = ?"
_SESSION_PROJECT = "SELECT project_id FROM user_sessions WHERE id = ?"
_PROJECT_OWNER = "SELECT owner_user_id FROM projects WHERE id = ?"


async def read_reviewer_rules(project_id: str) -> str | None:
    """這個專案的規則；專案不存在或沒設回 None."""
    async with get_async_db() as db, db.execute(_READ, (project_id,)) as cursor:
        row = await cursor.fetchone()
    if row is None:
        return None
    value = row[0]
    return value if isinstance(value, str) and value.strip() else None


async def read_session_project(session_id: str) -> str | None:
    """對話綁定的專案編號；對話不存在或沒綁回 None。資料庫讀不到時丟例外，不當成沒有專案."""
    async with get_async_db() as db, db.execute(_SESSION_PROJECT, (session_id,)) as cursor:
        row = await cursor.fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


async def read_project_owner(project_id: str) -> str | None:
    """專案主人；專案不在或沒有主人回 None。資料庫讀不到時丟例外，不當成沒有主人."""
    async with get_async_db() as db, db.execute(_PROJECT_OWNER, (project_id,)) as cursor:
        row = await cursor.fetchone()
    return row[0] if row else None


async def read_project_generation(project_id: str) -> tuple[str, str | None, str | None]:
    """（編號, 世代, 資料夾）；專案不在後兩項是 None，資料庫讀不到時丟例外.

    審批卡用（C4，ADR-0370）：編號不變，資料夾也可能改指別處，或刪掉再用同一個編號重建。
    """
    async with get_async_db() as db, db.execute(_GENERATION, (project_id,)) as cursor:
        row = await cursor.fetchone()
    return (project_id, None, None) if row is None else (project_id, row[0], row[1])


async def write_reviewer_rules(project_id: str, rules: str) -> bool:
    """存規則（只有空白＝清掉）；專案不存在回 False、不新建."""
    stored = rules if rules.strip() else None
    async with get_async_db() as db:
        cursor = await db.execute(_WRITE, (stored, project_id))
        await db.commit()
        return cursor.rowcount > 0
