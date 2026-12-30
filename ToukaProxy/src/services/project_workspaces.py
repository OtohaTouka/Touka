"""怎麼改專案的資料夾在哪裡（ADR-0378）：Touka 裡、使用者電腦上的哪幾個.

每一種改動要不要當下驗證、換不換專案世代、寫什麼，只有 ``change_of`` 回答，端點照著做。

- 會多出資料夾的（指過去、多加一個）：要是專案主人、配對的人，而且小幫手現在開著它。
- 變窄的、改回 Touka 裡：只要專案主人。不看配對，也不看他是不是管理員，不然收不回來。
- 不帶 ``place`` 的請求（只改名、舊分頁）不能改變選過電腦上資料夾的專案的位置；沒選過的舊專案
  （資料夾一直是空的）除外，填路徑就是搬回 Touka 裡。
- 舊分頁靠 ``seen`` 擋：世代、位置、清單的指紋算出來的，猜不到，也推不回去。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from src.core.exceptions import ErrorCode, ToukaException
from src.models.local_folder_souls import LocalFolderProject
from src.models.project_local_folders import ProjectFolder, ProjectFolders, ProjectPlaceView
from src.services.authorization_gateway import require_admin_human
from src.services.local_folder_access import open_folders, pairing_of
from src.services.local_folder_recheck import taken_from_project
from src.services.local_folder_souls import folder_key
from src.services.project_place import folders_of
from src.utils import async_db, away_permits_db, folder_owners_db, project_folders_db
from src.utils.review_grants_db import FOLDER_CHANGED, revoke_project
from src.utils.sent_messages_db import scope_for_write
from src.utils.time_utils import get_current_epoch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import aiosqlite

    from src.models.identity import AgentIdentity
    from src.models.project_local_folders import ProjectPlaceWish
    from src.models.projects import ProjectModel
    from src.services.local_folder_recheck import Taken

    Said = Callable[[Mapping[str, Any], str | None], dict[str, Any]]

logger = logging.getLogger(__name__)

FOLDER_REQUIRED: Final = "folder_required"
ANY_SEEN: Final = "*"  # 不比對；真的比對碼是十六進位
_SEEN_CHARS: Final = 32
_WHOLE_ROW = "SELECT * FROM projects WHERE id = ?"


class Kind(StrEnum):
    """改動的種類."""

    CREATED = "created"
    SAME = "same"
    MOVED = "moved_in_touka"
    TO_COMPUTER = "to_computer"
    TO_TOUKA = "to_touka"
    ADDED = "added"
    NARROWED = "narrowed"
    MAIN_CHANGED = "main_changed"

    @property
    def fresh(self) -> bool:
        """要當下驗證；只有不變和變窄的不用."""
        return self not in (Kind.SAME, Kind.NARROWED, Kind.MAIN_CHANGED)

    @property
    def new_scope(self) -> bool:
        """一定要換專案世代：``scope_for_write`` 只和 ``scope_root`` 比，這三種都可能一樣."""
        return self in (Kind.TO_COMPUTER, Kind.TO_TOUKA, Kind.ADDED)


@dataclass(frozen=True)
class Now:
    """專案現在的樣子，一次讀出來。``folders`` 只有選好、讀得懂時才有."""

    owner: str | None
    root: str
    touka_root: str
    listed: bool
    folders: ProjectFolders | None
    seen: str

    @property
    def on_computer(self) -> bool:
        """在使用者的電腦上（含要重新選的）."""
        return project_folders_db.on_computer(self.root, listed=self.listed)

    @property
    def last_root(self) -> str:
        """在 Touka 裡的位置；改到電腦上的是原本那個，HOME 還在那裡."""
        return self.root or self.touka_root

    def chosen_by(self, person: str | None) -> ProjectFolders | None:
        """這個人選的清單；記的是別人就不算."""
        return self.folders if self.folders and self.folders.person == person else None


@dataclass(frozen=True)
class Opened:
    """這個人的小幫手現在開著的資料夾（指紋 → 名稱）；看不到時 ``refused`` 是原因."""

    names: Mapping[str, str]
    refused: ToukaException | None = None


@dataclass(frozen=True)
class Change:
    """要寫什麼。``listing`` 是要換成的清單；``SAME`` 不碰清單，``in_touka`` 的把它刪掉."""

    kind: Kind
    root: str
    in_touka: bool
    listing: ProjectFolders | None = None
    touka_root: str = ""


def _refuse(code: ErrorCode, reason: str) -> ToukaException:
    return ToukaException(code, reason=reason)


def _only_the_owner(now: Now | None, person: str | None) -> None:
    if now is not None and now.owner is None:
        raise _refuse(ErrorCode.AUTH_PERMISSION_DENIED, "project_has_no_owner")
    if person is None or (now is not None and now.owner != person):
        raise _refuse(ErrorCode.AUTH_PERMISSION_DENIED, "not_your_project")


def _in_touka(now: Now | None, root: str) -> Change:
    if not root.strip():  # 空的代表在使用者的電腦上，不能從這裡指過去
        raise _refuse(ErrorCode.VALIDATION_ERROR, FOLDER_REQUIRED)
    if now is None:
        kind = Kind.CREATED
    elif now.on_computer:
        kind = Kind.TO_TOUKA
    else:
        kind = Kind.SAME if now.root == root else Kind.MOVED
    return Change(kind, root, in_touka=True)


def _still_there(now: Now) -> Change:
    return Change(Kind.SAME, now.root, in_touka=False, touka_root=now.touka_root)


def _may_add(new: list[str], opened: Opened) -> None:
    if opened.refused is not None:
        raise opened.refused
    if any(key not in opened.names for key in new):
        raise ToukaException(ErrorCode.LOCAL_HELPER_FOLDER_NOT_LISTED)


def _on_computer(now: Now | None, place: ProjectPlaceWish, person: str, opened: Opened) -> Change:
    before = now.chosen_by(person) if now is not None else None
    kept = {one.key: one.name for one in before.folders} if before else {}
    new = [key for key in place.folders if key not in kept]
    if now is None or not now.on_computer:
        kind = Kind.CREATED if now is None else Kind.TO_COMPUTER
        if not new:
            raise _refuse(ErrorCode.VALIDATION_ERROR, FOLDER_REQUIRED)
    elif new:
        kind = Kind.ADDED
    elif len(place.folders) < len(kept):
        kind = Kind.NARROWED
    elif place.main != (before.main if before else None):
        kind = Kind.MAIN_CHANGED
    else:
        return _still_there(now)
    if new:
        _may_add(new, opened)
    names = kept | dict(opened.names)
    folders = [ProjectFolder(key=key, name=names[key]) for key in place.folders]
    return Change(
        kind, "", in_touka=False,
        listing=ProjectFolders(person=person, folders=folders, main=place.main),
        touka_root=now.last_root if now is not None else "",
    )  # fmt: skip


def change_of(
    now: Now | None,
    root: str,
    place: ProjectPlaceWish | None,
    *,
    person: str | None,
    opened: Opened,
) -> Change:
    """這個請求是哪一種改動；不行就丟出原因。``person`` 是送出的人類，不是人類是 ``None``."""
    if place is None:
        if now is not None and now.on_computer and not root.strip():
            return _still_there(now)
        if now is not None and now.listed:  # 舊分頁還以為它在 Touka 裡
            raise ToukaException(ErrorCode.PROJECT_PLACE_CHANGED)
        return _in_touka(now, root)
    _only_the_owner(now, person)
    if place.seen != seen_of(now):
        raise ToukaException(ErrorCode.PROJECT_PLACE_CHANGED)
    if place.to == "touka":
        return _in_touka(now, root)
    return _on_computer(now, place, str(person), opened)


def folders_lost(now: Now | None, change: Change) -> list[Taken]:
    """這次改動讓專案少了哪幾個電腦上的資料夾."""
    if now is None or not (change.in_touka or change.listing):
        return []
    return taken_from_project(now.folders, change.listing)


async def refuse_moving_in(
    project_id: str, conversation: Mapping[str, Any] | None, identity: AgentIdentity
) -> None:
    """把對話搬進電腦上的專案，會替它的靈魂多給資料夾：只有專案主人能搬自己的對話.

    讀不到專案在哪裡也不行（``SYSTEM_ERROR``）。``conversation`` 是存檔前的樣子，新對話是 ``None``。
    """
    now = await now_of(project_id)
    if now is None or not now.on_computer:
        return
    person = person_of(identity)
    _only_the_owner(now, person)
    if conversation is not None and conversation.get("owner_user_id") != person:
        old = not conversation.get("owner_user_id")  # 很早以前的對話沒有記主人：開新的就好
        reason = "conversation_has_no_owner" if old else "not_your_conversation"
        raise _refuse(ErrorCode.AUTH_PERMISSION_DENIED, reason)


def refuse_if_someone_elses(now: Now | None, identity: AgentIdentity) -> None:
    """存和刪都再比一次：端點先問過能不能改，但那次讀不到主人時會當成沒有主人."""
    if now is not None and now.owner is not None and not identity.is_admin_or_debugger():
        _only_the_owner(now, person_of(identity))


def change_asked(
    now: Now | None, root: str, place: ProjectPlaceWish | None, identity: AgentIdentity
) -> Change:
    """這個人現在送來的是哪一種改動；從看小幫手到回答之間不等別的."""
    refuse_if_someone_elses(now, identity)
    opened = opened_to(identity) if place is not None else Opened({})
    return change_of(now, root, place, person=person_of(identity), opened=opened)


def seen_of(now: Now | None) -> str | None:
    """比對碼；沒有這個專案是 ``None``."""
    return None if now is None else now.seen


def _seen(token: str | None, row: aiosqlite.Row, folders: ProjectFolders | None) -> str:
    """名稱不算進去（更新名稱不是改過）；清單讀不懂時用原文."""
    listed = row["listed"] is not None
    keys: Any = [one.key for one in folders.folders] if folders else listed and row["folders"]
    parts = [token, row["root_path"], keys, listed and row["main"]]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:_SEEN_CHARS]


async def read_now(db: aiosqlite.Connection, project_id: str) -> Now | None:
    """專案現在的樣子；沒有這個專案回 None，讀不到時丟例外.

    剛還原的舊備份還沒有世代那一欄（重開才補）：那時照樣刪得掉。
    """
    row = await project_folders_db.read_place(db, project_id)
    more = await (await db.execute(_WHOLE_ROW, (project_id,))).fetchone()
    if row is None or more is None:
        return None
    folders = folders_of(project_id, row)
    return Now(
        owner=more["owner_user_id"] or None,
        root=row["root_path"] if (row["root_path"] or "").strip() else "",
        touka_root=row["touka_root"] or "",
        listed=row["listed"] is not None,
        folders=folders,
        seen=_seen(dict(more).get("scope_token"), row, folders),
    )


async def now_of(project_id: str) -> Now | None:
    """同上，自己開連線；讀不到是 ``SYSTEM_ERROR``（``place_unknown``），不當成新專案."""
    try:
        async with async_db.get_async_db() as db:
            return await read_now(db, project_id)
    except Exception as exc:
        logger.exception("Could not read where project %s is.", project_id)
        raise _refuse(ErrorCode.SYSTEM_ERROR, "place_unknown") from exc


def person_of(identity: AgentIdentity) -> str | None:
    """人類的編號；靈魂（含管理員代打）是 ``None``，名字和主人一樣也不算."""
    return identity.agent_id if identity.is_human else None


def opened_to(identity: AgentIdentity) -> Opened:
    """這個人的小幫手現在開著什麼；不能等別的（寫入前最後一刻也問它）."""
    try:
        require_admin_human(identity)
        pairing_of(identity)
    except ToukaException as exc:
        return Opened({}, exc)
    folders = open_folders()
    if folders is None:  # 離線、還沒回報：不能說成一個都沒開
        unknown = _refuse(ErrorCode.LOCAL_HELPER_FOLDER_NOT_LISTED, "folders_unknown")
        return Opened({}, unknown)
    return Opened({folder_key(one.path): one.name for one in folders})


async def settle(
    db: aiosqlite.Connection,
    project_id: str,
    root: str,
    place: ProjectPlaceWish | None,
    identity: AgentIdentity,
    seen: str | None = ANY_SEEN,
) -> Change:
    """重讀一次再判斷；``seen`` 是先前讀到的樣子，等驗證時被刪掉、改過就不照舊的寫."""
    now = await read_now(db, project_id)
    if seen not in (ANY_SEEN, seen_of(now)):
        raise ToukaException(ErrorCode.PROJECT_PLACE_CHANGED)
    return change_asked(now, root, place, identity)


async def write_listing(db: aiosqlite.Connection, project_id: str, change: Change) -> None:
    """清單那一列照改動寫好；呼叫端負責 commit."""
    if change.in_touka:
        await project_folders_db.forget(db, project_id)
    elif change.listing is not None:
        await project_folders_db.write(db, project_id, change.listing, change.touka_root)


async def write_project(
    project: ProjectModel,
    identity: AgentIdentity,
    seen: str | None = ANY_SEEN,
) -> None:
    """``seen``：檢查時看到的樣子；等驗證、清 HOME 的時候被刪掉或改過就不寫."""
    try:
        async with async_db.get_async_db() as db:
            updated_at = project.updatedAt or int(get_current_epoch() * 1000)

            # ADR-0107: attribute new projects to the creating human (JWT sub == agent_id
            # for humans). On update, owner_user_id is preserved (not in the UPDATE set).
            owner_user_id = identity.agent_id if identity.is_human else None
            # 換了資料夾就換專案世代，同一個交易裡讀和寫：先前對這個專案說的話不再算
            await db.execute("BEGIN IMMEDIATE")
            change = await settle(
                db, project.id, project.root_path, project.place, identity, seen
            )
            await folder_owners_db.note(db, project.id)  # 要放開的：更新前登記的還沒有記過
            scope_token, scope_root = await scope_for_write(
                db, project.id, change.root, renew=change.kind.new_scope
            )
            await db.execute(
                """
                INSERT INTO projects (id, name, root_path, description, owner_user_id, updatedAt,
                    scope_token, scope_root)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    root_path=excluded.root_path,
                    description=excluded.description,
                    updatedAt=excluded.updatedAt,
                    scope_token=excluded.scope_token,
                    scope_root=excluded.scope_root
            """,
                (
                    project.id,
                    project.name,
                    change.root,
                    project.description,
                    owner_user_id,
                    updated_at,
                    scope_token,
                    scope_root,
                ),
            )
            await write_listing(db, project.id, change)
            await folder_owners_db.note(db, project.id)
            await revoke_project(db, project.id, FOLDER_CHANGED, keep_scope=scope_token)
            await away_permits_db.end_if_moved(db, project.id, scope_token)  # 離開許可（ADR-0374）
            await db.commit()
    except ToukaException:
        raise
    except Exception as e:
        logger.exception("Failed to save project %s", project.id)
        raise ToukaException(ErrorCode.SYSTEM_ERROR) from e


def view_of(now: Now, person: str | None) -> ProjectPlaceView:
    """專案頁改位置要用的；只給專案主人."""
    _only_the_owner(now, person)
    chosen = now.chosen_by(person)
    return ProjectPlaceView(
        where="computer" if now.on_computer else "touka",
        chosen=bool(chosen and chosen.folders),
        folders=chosen.folders if chosen else [],
        main=chosen.main if chosen else None,
        touka_root=now.last_root,
        seen=now.seen,
    )


async def take_out(person: str, key: str) -> list[str] | None:
    """小幫手收回了這個資料夾：這個人的專案都不再用它；回從哪些拿掉（名稱），沒拿成是 ``None``."""
    try:
        return await _take_out(person, key)
    except Exception:
        logger.exception("A folder taken away is still chosen by projects.")
        return None


async def _take_out(person: str, key: str) -> list[str]:
    """清空了也留著那一列和原本在 Touka 裡的位置：檔案還在那裡，不能讓別的專案登記到它."""
    names = []
    async with async_db.get_async_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        for row in await project_folders_db.listed_rows(db):
            before = folders_of(row["project_id"], row)
            if before is None or before.person != person:
                continue
            kept = [one for one in before.folders if one.key != key]
            if len(kept) == len(before.folders):
                continue
            main = before.main if before.main != key else None
            after = ProjectFolders(person=person, folders=kept, main=main)
            await project_folders_db.write(db, row["project_id"], after, row["touka_root"] or "")
            names.append(row["name"])
        await db.commit()
    return names


async def _chosen_by(person: str) -> dict[LocalFolderProject, list[ProjectFolder]]:
    """這個人的每個專案選了哪些；讀不到時丟例外."""
    async with async_db.get_async_db() as db:
        rows = await project_folders_db.listed_rows(db)
    chosen = [(row, folders_of(row["project_id"], row)) for row in rows]
    return {
        LocalFolderProject(id=row["project_id"], name=row["name"]): listing.folders
        for row, listing in chosen
        if listing is not None and listing.person == person
    }


async def names_of(person: str) -> dict[str, list[str]]:
    """這個人選好的資料夾名稱（專案編號 → 名稱）；讀不到時丟例外."""
    chosen = await _chosen_by(person)
    return {project.id: [one.name for one in folders] for project, folders in chosen.items()}


async def projects_using(person: str) -> dict[str, list[LocalFolderProject]] | None:
    """設定頁：每個資料夾有哪些專案在用（路徑的指紋 → 專案）；讀不到是 ``None``."""
    using: dict[str, list[LocalFolderProject]] = {}
    try:
        for project, folders in (await _chosen_by(person)).items():
            for one in folders:
                using.setdefault(one.key, []).append(project)
    except Exception:
        logger.exception("Could not read which projects use the computer folders.")
        return None
    return using


async def shown_to(identity: AgentIdentity) -> Said:
    """專案清單、概覽用的：在電腦上的專案是誰的，自己的再說選了哪些。

    沒選過（含記的是別人）是空的；讀不到就沒有那一欄。別人的只說不是你的，不說是誰.
    """
    person, chosen = person_of(identity), None
    try:
        chosen = {one.id: them for one, them in (await _chosen_by(person or "")).items()}
    except Exception:
        logger.exception("Could not read the computer folders of the projects.")

    def said(project: Mapping[str, Any], owner: str | None) -> dict[str, Any]:
        if not project.get("on_computer"):
            return {}
        if not owner or owner != person:
            return {"owned_by": "someone_else" if owner else "nobody"}
        if chosen is None:
            return {"owned_by": "you"}
        folders = [one.model_dump() for one in chosen.get(project["id"], [])]
        return {"owned_by": "you", "computer_folders": folders}

    return said
