"""他的記憶頁（ADR-0403）：誰看得到、組出一整頁、做他按的那一下.

內容暫時是固定的例子，不讀記憶庫：先讓畫面接得起來。
"""

from typing import Annotated, Final

from fastapi import Depends

from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.soul_notes import NotePart, SoulNote, SoulNotes
from src.services.agent_service import agent_service
from src.services.authorization_gateway import require_authenticated
from src.utils.agent_spellings import owns

_JAN_1: Final = 1_798_765_200_000
_EXAMPLE: Final = SoulNotes(
    in_view_on=True,
    in_view_text="# USER.md：關於這位主人\n（固定的例子）\n\n# MEMORY.md：你的筆記\n（固定的例子）",
    notes=[
        SoulNote(
            id="fact_example00b",
            ids=["fact_example00a", "fact_example00b"],
            title="例子：晨跑的地方",
            away=False,
            parts=[
                NotePart(
                    id="fact_example00a", text="例子：晨跑都在學校操場", origin="he_said",
                    at=_JAN_1, state="replaced", joined=None,
                ),
                NotePart(
                    id="fact_example00b", text="例子：現在晨跑都在河濱公園", origin="he_said",
                    at=_JAN_1 + 3_600_000, state="counts", joined="changed",
                ),
            ],
        ),
        SoulNote(
            id="fact_example00c",
            ids=["fact_example00c"],
            title="",
            away=True,
            parts=[
                NotePart(
                    id="fact_example00c", text="例子：收起來的一件", origin=None,
                    at=None, state="away_by_him", joined=None,
                ),
            ],
        ),
    ],
)


def his_soul(
    soul: str, person: Annotated[AgentIdentity, Depends(require_authenticated)]
) -> AgentIdentity:
    """網址上的 ``soul`` 是他的靈魂，回正式的 ID；名冊與網址都可能還是舊寫法（端點掛 ``Depends``）.

    不是主人的人與管理員、管理員代打、靈魂自己、Debugger、沒有的靈魂都是同一個 403。
    """
    if person.is_human and owns(person.owned_agents, soul):
        passport = agent_service.identify_agent(soul)
        if passport and passport["is_toukasoul"]:
            return AgentIdentity(agent_id=passport["agent_id"])
    raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


async def page(soul: AgentIdentity, person: AgentIdentity) -> SoulNotes:
    """這個人看得到的一整頁；``soul`` 是 ``his_soul`` 回的."""
    _ = (soul, person)
    return _EXAMPLE


async def act(
    soul: AgentIdentity, person: AgentIdentity, fact_id: str, action: str
) -> SoulNotes:
    """做完回新的整頁；沒有這一件、他看不到的都是同一個 404."""
    _ = action
    now = await page(soul, person)
    if not any(fact_id in note.ids for note in now.notes):
        raise ToukaException(ErrorCode.RESOURCE_NOT_FOUND)
    return now
