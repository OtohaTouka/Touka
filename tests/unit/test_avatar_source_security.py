"""靈魂的形象來源（ADR-0351；禁令 20 對應安全測試）.

- 誰能設：人類，而且擁有這個靈魂（或人類管理員）；專案必須是設的人自己的、在專用空間裡。
  靈魂、管理員代打、別人的專案、一般專案、不認得或不是正式寫法的靈魂一律拒絕。
- 一個靈魂、一位人類一列；別人設的看不到。
- 清單：``touka-avatar/index.jsx`` 與同一層的圖片（png、jpg、webp），不讀子資料夾；
  ``since`` 和現在的版本相同時不回內容；圖片太大、太多、合計太大、不是圖片、硬連結、連結、
  名稱不是 UTF-8 都略過並說原因（硬連結不佔張數）；形象資料夾或入口是連結整個不能用。
- 圖片端點：只給目前清單裡的名稱（略過的也不給）；``hash`` 不符 409，之後的清單拿到新編號
  （原地改寫再改回修改時間也一樣）；回應不讓瀏覽器猜類型、不快取。
- 每次讀都重查專案：根檢查不過、兩次讀到的根不同、資料夾不見、被別的專案綁著都不用。
- 專案頁說得出哪些靈魂的形象放在這個專案（ADR-0378）。
- 失效：刪專案、刪使用者的專案（連那位人類的孤兒列）、專案換主人（同編號重建）、搬出專用空間、
  重置、同名重建、還原、刪靈魂（解除綁定）；換家不影響。刪靈魂前的檢查不數形象來源。
- 同時數：清單每人同時一個、圖片每人同時 4 個，滿了 429。

全部在 ``tmp_path`` 與這個測試自己的資料庫；端點直接呼叫函式，不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import CORE_ROUTERS
from src.models.avatar import AvatarSourceRequest
from src.models.identity import AgentIdentity
from src.routers import avatar, ui_sessions
from src.services import avatar_source, project_images
from src.services.isolation import profiles, project_binding
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.project_root_gate import ProjectRootVerdict
from src.services.resource_manager import resource_manager
from src.utils import avatar_sources_db
from src.utils.async_db import get_async_db, init_db_async, session_service
from src.utils.one_at_a_time import KeyBusyError, OneAtATime

from tests.support.session_scope import seed

if TYPE_CHECKING:
    from pathlib import Path

SOUL_ID = "AvatarSoul"
OWNER = AgentIdentity(
    agent_id="avOwner", human_role="normal", is_human=True, owned_agents=[SOUL_ID]
)
CO_OWNER = AgentIdentity(
    agent_id="avCoOwner", human_role="normal", is_human=True, owned_agents=[SOUL_ID]
)
STRANGER = AgentIdentity(agent_id="avStranger", human_role="normal", is_human=True)
ADMIN_ASSUMING = AgentIdentity(
    agent_id="avOwner", human_role="admin", is_human=False, owned_agents=[SOUL_ID]
)
SOUL = AgentIdentity.for_role(agent_id=SOUL_ID, role="Owner", is_human=False, capabilities=[])
P, P_CO, P_OUT = "p_avatar", "p_co_owner", "p_outside"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x02" * 64
ENTRY = "export default function Avatar() { return <div>hi</div>; }\n"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
async def space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """專用空間裡有兩個專案（主人各一）與一個一般專案；回形象資料夾."""
    db_path = tmp_path / "avatar.db"
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: db_path)
    await init_db_async()
    workspace = (tmp_path / "workspace").resolve()
    anchor = workspace / PROJECT_ROOT_NAME
    roots = {P: anchor / "girl", P_CO: anchor / "co", P_OUT: workspace / "plain"}
    for root in roots.values():
        (root / avatar_source.AVATAR_DIR).mkdir(parents=True)
    owners = {P: OWNER.agent_id, P_CO: CO_OWNER.agent_id, P_OUT: OWNER.agent_id}
    async with get_async_db() as conn:
        for project_id, root in roots.items():
            await conn.execute(
                "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
                "VALUES (?, ?, ?, ?, ?)",
                (project_id, project_id, str(root), owners[project_id], 1),
            )
        await conn.commit()
    monkeypatch.setattr(project_binding, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(profiles, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(resource_manager, "_get_workspace_root", AsyncMock(return_value=workspace))
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.setattr(avatar, "_MANIFEST_PER_PERSON", OneAtATime())
    monkeypatch.setattr(avatar, "_IMAGES_PER_PERSON", OneAtATime(limit=avatar.MAX_IMAGE_READS))
    monkeypatch.setattr(avatar_source, "_HASHES", avatar_source.HashCache())

    def passport(raw: str) -> dict[str, Any] | None:
        if raw in (SOUL_ID, f"ToukaSoul{SOUL_ID}"):
            return {"agent_id": SOUL_ID, "is_toukasoul": True}
        return {"agent_id": raw, "is_toukasoul": False} if raw == "SomeModel" else None

    monkeypatch.setattr(avatar.agent_service, "identify_agent", passport)
    folder = roots[P] / avatar_source.AVATAR_DIR
    (folder / avatar_source.AVATAR_ENTRY).write_bytes(ENTRY.encode("utf-8"))
    (folder / "a.png").write_bytes(PNG)
    (folder / "b.jpg").write_bytes(JPG)
    return folder


async def _refused(call: Any) -> ToukaException:
    with pytest.raises(ToukaException) as caught:
        await call
    return caught.value


def _is(error: ToukaException, code: ErrorCode) -> bool:
    return error.error_id == ToukaException(code).error_id


async def _set(identity: AgentIdentity = OWNER, project_id: str = P, soul: str = SOUL_ID) -> Any:
    return await avatar.put_avatar_source(
        AvatarSourceRequest(agent_id=soul, project_id=project_id), identity
    )


# --- 設定與讀取 -------------------------------------------------------------------------------


async def test_the_owner_sets_the_source_and_reads_the_manifest(space: Path):
    view = await _set()
    assert (view.agent_id, view.project_id) == (SOUL_ID, P)
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert (manifest.agent_id, manifest.project_id, manifest.changed) == (SOUL_ID, P, True)
    assert manifest.content == ENTRY
    assert {i.name: (i.size, i.hash) for i in manifest.images} == {
        "a.png": (len(PNG), _sha(PNG)),
        "b.jpg": (len(JPG), _sha(JPG)),
    }
    assert manifest.skipped == []
    same = await avatar.get_avatar(OWNER, agent=SOUL_ID, since=manifest.version)
    assert (same.version, same.changed, same.content, same.images) == (
        manifest.version,
        False,
        None,
        [],
    )


async def test_changing_an_image_changes_the_version_and_its_hash(space: Path):
    await _set()
    first = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    newer = PNG + b"\x03"
    (space / "a.png").write_bytes(newer)
    stat = (space / "a.png").stat()
    os.utime(space / "a.png", ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    second = await avatar.get_avatar(OWNER, agent=SOUL_ID, since=first.version)
    assert second.changed and second.version != first.version
    assert {i.name: i.hash for i in second.images}["a.png"] == _sha(newer)


async def test_an_image_rewritten_in_place_with_its_old_time_still_gets_a_new_hash(space: Path):
    await _set()
    first = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    stat = (space / "a.png").stat()
    newer = PNG[:-1] + b"\x09"  # 大小不變
    with (space / "a.png").open("r+b") as handle:
        handle.write(newer)
    os.utime(space / "a.png", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    error = await _refused(
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="a.png", image_hash=_sha(PNG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_CHANGED)
    again = await avatar.get_avatar(OWNER, agent=SOUL_ID)  # 畫面不帶 since 重抓
    assert {i.name: i.hash for i in again.images}["a.png"] == _sha(newer) != _sha(PNG)
    image = await avatar.get_avatar_image(
        OWNER, agent=SOUL_ID, name="a.png", image_hash=_sha(newer)
    )
    assert image.body == newer
    if os.name != "nt":  # POSIX 的 ctime 改不回去，版本馬上變；Windows 的 ctime 是建立時間
        assert again.version != first.version


async def test_unchanged_images_are_not_read_again(space: Path, monkeypatch: pytest.MonkeyPatch):
    await _set()
    await avatar.get_avatar(OWNER, agent=SOUL_ID)
    reads: list[tuple[str, ...]] = []
    real = project_images.read_project_image

    def counting(root: str, parts: tuple[str, ...]) -> project_images.ProjectImage:
        reads.append(parts)
        return real(root, parts)

    monkeypatch.setattr(avatar_source, "read_project_image", counting)
    again = await avatar.get_avatar(OWNER, agent=SOUL_ID)  # 沒帶 since：照樣回整份
    assert again.changed and {i.name for i in again.images} == {"a.png", "b.jpg"}
    assert reads == []


async def test_subfolders_and_other_files_are_ignored(space: Path):
    (space / "nested").mkdir()
    (space / "nested" / "c.png").write_bytes(PNG)
    (space / "notes.txt").write_text("hello", encoding="utf-8")
    await _set()
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert {i.name for i in manifest.images} == {"a.png", "b.jpg"}
    assert manifest.skipped == []


async def test_bad_images_are_skipped_with_a_reason(space: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(project_images, "MAX_PROJECT_IMAGE_BYTES", len(PNG) + 8)
    (space / "big.png").write_bytes(PNG + b"\x00" * 64)
    (space / "fake.png").write_bytes(JPG)
    os.link(space / "b.jpg", space / "twin.jpg")
    await _set()
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    skipped = {s.name: s.reason for s in manifest.skipped}
    assert skipped == {
        "big.png": "too_large",
        "fake.png": "not_image",
        "b.jpg": "hidden",
        "twin.jpg": "hidden",
    }
    assert [i.name for i in manifest.images] == ["a.png"]


async def test_hard_links_do_not_take_a_slot(space: Path, monkeypatch: pytest.MonkeyPatch):
    os.link(space / "a.png", space / "0.png")  # 排在前面
    monkeypatch.setattr(avatar_source, "MAX_AVATAR_IMAGES", 1)
    await _set()
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert [i.name for i in manifest.images] == ["b.jpg"]
    assert {s.name: s.reason for s in manifest.skipped} == {"0.png": "hidden", "a.png": "hidden"}


async def test_a_name_that_is_not_utf8_is_skipped_without_breaking_the_listing(space: Path):
    # Linux 是位元組 0xff，Windows 是孤立代理字元；兩邊讀回來都是 \udcff
    (space / "\udcff.png").write_bytes(PNG)
    await _set()
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    shown = json.loads(manifest.model_dump_json())  # 回應要編得出來（原本整份 500）
    assert shown["skipped"] == [{"name": "\\udcff.png", "reason": "invalid"}]
    assert [i["name"] for i in shown["images"]] == ["a.png", "b.jpg"]


async def test_too_many_or_too_much_is_skipped(space: Path, monkeypatch: pytest.MonkeyPatch):
    for n in range(3):
        (space / f"x{n}.png").write_bytes(PNG)
    monkeypatch.setattr(avatar_source, "MAX_AVATAR_IMAGES", 3)
    await _set()
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert [i.name for i in manifest.images] == ["a.png", "b.jpg", "x0.png"]
    assert {s.name: s.reason for s in manifest.skipped} == {
        "x1.png": "too_many",
        "x2.png": "too_many",
    }
    error = await _refused(  # 略過的圖不給
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="x1.png", image_hash=_sha(PNG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_NOT_FOUND)
    monkeypatch.setattr(avatar_source, "MAX_AVATAR_IMAGES", 60)
    monkeypatch.setattr(avatar_source, "MAX_AVATAR_TOTAL_BYTES", len(PNG) * 2)
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert [i.name for i in manifest.images] == ["a.png", "b.jpg"]
    assert {s.reason for s in manifest.skipped} == {"total_too_large"}
    error = await _refused(
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="x0.png", image_hash=_sha(PNG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_NOT_FOUND)


async def test_the_folder_may_hold_exactly_the_limit(space: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(avatar_source, "MAX_AVATAR_DIR_ENTRIES", 4)  # 入口、兩張圖、再一個
    (space / "notes.txt").write_text("hi", encoding="utf-8")
    await _set()
    assert len((await avatar.get_avatar(OWNER, agent=SOUL_ID)).images) == 2
    (space / "more.txt").write_text("hi", encoding="utf-8")
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    assert error.detail.get("reason") == "folder_too_large"


def _symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("這台機器不能建 symlink（Windows 要開發人員模式）；Linux CI 會跑")


@pytest.mark.parametrize(
    ("what", "reason"),
    [("folder", "folder_unreadable"), ("entry", "entry_unreadable"), ("image", None)],
)
async def test_links_are_not_followed(space: Path, what: str, reason: str | None):
    await _set()
    if what == "folder":
        real = space.parent / "real-avatar"
        space.rename(real)
        _symlink(space, real)
    elif what == "entry":
        (space / avatar_source.AVATAR_ENTRY).rename(space / "real.jsx")
        _symlink(space / avatar_source.AVATAR_ENTRY, space / "real.jsx")
    else:
        _symlink(space / "c.png", space / "a.png")
    if reason is not None:
        error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
        assert _is(error, ErrorCode.AVATAR_SOURCE_UNAVAILABLE)
        assert error.detail.get("reason") == reason
        return
    manifest = await avatar.get_avatar(OWNER, agent=SOUL_ID)
    assert {s.name: s.reason for s in manifest.skipped} == {"c.png": "link"}
    error = await _refused(
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="c.png", image_hash=_sha(PNG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_NOT_FOUND)


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("no_entry", "missing_entry"),
        ("no_folder", "missing_folder"),
        ("big_entry", "entry_too_large"),
        ("binary_entry", "entry_not_text"),
    ],
)
async def test_a_broken_folder_says_why(
    space: Path, monkeypatch: pytest.MonkeyPatch, setup: str, reason: str
):
    await _set()
    entry = space / avatar_source.AVATAR_ENTRY
    if setup == "no_entry":
        entry.unlink()
    elif setup == "no_folder":
        for child in space.iterdir():
            child.unlink()
        space.rmdir()
    elif setup == "big_entry":
        monkeypatch.setattr(avatar_source, "MAX_AVATAR_ENTRY_BYTES", 8)
    else:
        entry.write_bytes(b"\xff\xfe\x00bad")
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    assert _is(error, ErrorCode.AVATAR_SOURCE_UNAVAILABLE)
    assert error.detail.get("reason") == reason


# --- 圖片端點 ---------------------------------------------------------------------------------


async def test_an_image_comes_back_as_bytes_that_the_browser_must_not_sniff(space: Path):
    await _set()
    response = await avatar.get_avatar_image(
        OWNER, agent=SOUL_ID, name="b.jpg", image_hash=_sha(JPG)
    )
    assert response.body == JPG
    assert response.media_type == "image/jpeg"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


async def test_a_changed_image_is_a_conflict(space: Path):
    await _set()
    error = await _refused(
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="a.png", image_hash=_sha(JPG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_CHANGED)


@pytest.mark.parametrize(
    "name",
    ["c.png", "index.jsx", "../a.png", "nested/c.png", ".git", "A.PNG", "", "a.png/"],
)
async def test_only_names_in_the_current_listing(space: Path, name: str):
    (space / "nested").mkdir()
    (space / "nested" / "c.png").write_bytes(PNG)
    await _set()
    error = await _refused(
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name=name, image_hash=_sha(PNG))
    )
    assert _is(error, ErrorCode.AVATAR_IMAGE_NOT_FOUND)


# --- 誰能設、誰能看 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "identity", [STRANGER, SOUL, ADMIN_ASSUMING], ids=["stranger", "soul", "assuming"]
)
async def test_only_a_human_who_owns_the_soul_may_set_it(space: Path, identity: AgentIdentity):
    error = await _refused(_set(identity))
    assert _is(error, ErrorCode.AUTH_PERMISSION_DENIED)


@pytest.mark.parametrize("soul", ["Nobody", f"ToukaSoul{SOUL_ID}", "SomeModel"])
async def test_only_a_known_soul_written_its_canonical_way(space: Path, soul: str):
    error = await _refused(_set(soul=soul))
    assert _is(error, ErrorCode.AUTH_PERMISSION_DENIED)


async def test_only_your_own_project(space: Path):
    error = await _refused(_set(CO_OWNER, P))  # 共同擁有靈魂，但專案是別人的
    assert _is(error, ErrorCode.AUTH_PERMISSION_DENIED)
    error = await _refused(_set(OWNER, "p_missing"))
    assert _is(error, ErrorCode.AUTH_PERMISSION_DENIED)


async def test_only_projects_in_the_dedicated_space(space: Path):
    error = await _refused(_set(OWNER, P_OUT))
    assert _is(error, ErrorCode.VALIDATION_ERROR)
    assert error.detail.get("reason") == "not_dedicated_space"


async def test_each_person_sees_only_their_own_setting(space: Path):
    await _set()
    error = await _refused(avatar.get_avatar(CO_OWNER, agent=SOUL_ID))
    assert _is(error, ErrorCode.AVATAR_SOURCE_NOT_SET)
    (space.parent.parent / "co" / avatar_source.AVATAR_DIR / avatar_source.AVATAR_ENTRY).write_text(
        "export default () => null;\n", encoding="utf-8"
    )
    await _set(CO_OWNER, P_CO)
    assert (await avatar.get_avatar(CO_OWNER, agent=SOUL_ID)).project_id == P_CO
    assert (await avatar.get_avatar(OWNER, agent=SOUL_ID)).project_id == P


@pytest.mark.parametrize(
    "identity", [STRANGER, SOUL, ADMIN_ASSUMING], ids=["stranger", "soul", "assuming"]
)
async def test_reading_needs_the_same_owner(space: Path, identity: AgentIdentity):
    await _set()
    for call in (
        avatar.get_avatar(identity, agent=SOUL_ID),
        avatar.get_avatar_image(identity, agent=SOUL_ID, name="a.png", image_hash=_sha(PNG)),
        avatar.delete_avatar_source(identity, agent=SOUL_ID),
    ):
        assert _is(await _refused(call), ErrorCode.AUTH_PERMISSION_DENIED)


async def _kept_in(project_id: str) -> list[str]:
    """專案頁說改到電腦上之後形象會不見的靈魂（主人是管理員時）."""
    owner = OWNER.model_copy(update={"human_role": "admin"})
    place = await ui_sessions.get_project_place(project_id, owner)
    assert place.leaving is not None
    return place.leaving.avatar_of


async def test_the_project_page_knows_whose_look_is_kept_in_the_project(space: Path):
    """只說自己設的、還有效的、用這個專案的（ADR-0378）."""

    async def sql(statement: str, *values: str) -> None:
        async with get_async_db() as conn:
            await conn.execute(statement, values)
            await conn.commit()

    assert await _kept_in(P) == []
    await _set(CO_OWNER, P_CO)
    await sql("UPDATE avatar_sources SET project_id = ?", P)  # 別人設的，專案後來換了主人
    assert await _kept_in(P) == []
    await sql("UPDATE projects SET owner_user_id = ?", OWNER.agent_id)
    await _set(project_id=P_CO)
    assert (await _kept_in(P), await _kept_in(P_CO)) == ([], [SOUL_ID])
    await _set()
    assert (await _kept_in(P), await _kept_in(P_CO)) == ([SOUL_ID], [])
    await sql("UPDATE avatar_sources SET scope_version = 0")
    assert await _kept_in(P) == []


async def test_not_set_yet_and_cleared(space: Path):
    assert _is(
        await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID)), ErrorCode.AVATAR_SOURCE_NOT_SET
    )
    await _set()
    assert (await avatar.delete_avatar_source(OWNER, agent=SOUL_ID)).removed is True
    assert (await avatar.delete_avatar_source(OWNER, agent=SOUL_ID)).removed is False
    assert _is(
        await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID)), ErrorCode.AVATAR_SOURCE_NOT_SET
    )


# --- 每次讀都重查專案 --------------------------------------------------------------------------


async def _unavailable_because() -> str | None:
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    assert _is(error, ErrorCode.AVATAR_SOURCE_UNAVAILABLE)
    return error.detail.get("reason")


async def test_a_root_the_gate_refuses_is_not_used(space: Path, monkeypatch: pytest.MonkeyPatch):
    await _set()

    async def refused(project_id: str, identity: Any, *, structural: bool) -> ProjectRootVerdict:
        assert (project_id, identity, structural) == (P, OWNER, True)
        return ProjectRootVerdict(str(space.parent), False, "project_linked")

    monkeypatch.setattr(avatar, "check_project_root", refused)
    assert await _unavailable_because() == "root_refused"


async def test_a_root_changed_between_the_two_reads_is_not_used(
    space: Path, monkeypatch: pytest.MonkeyPatch
):
    await _set()
    plain = space.parent.parent.parent / "plain"

    async def moved(_project_id: str, _identity: Any, *, structural: bool) -> ProjectRootVerdict:
        assert structural
        return ProjectRootVerdict(str(plain), False, None)  # 根檢查自己讀到的已經是別的根

    monkeypatch.setattr(avatar, "check_project_root", moved)
    assert await _unavailable_because() == "root_refused"
    error = await _refused(_set())
    assert _is(error, ErrorCode.AUTH_PERMISSION_DENIED)


async def test_a_folder_another_project_also_claims_is_not_used(space: Path):
    await _set()
    async with get_async_db() as conn:
        await conn.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, ?)",
            ("p_twin", "p_twin", str(space.parent), OWNER.agent_id, 1),
        )
        await conn.commit()
    assert await _unavailable_because() == "folder_taken"
    error = await _refused(_set())
    assert _is(error, ErrorCode.PROJECT_FOLDER_TAKEN)


async def test_a_folder_that_is_gone_is_not_used(space: Path):
    await _set()
    shutil.rmtree(space.parent)
    assert await _unavailable_because() == "folder_missing"
    error = await _refused(_set())
    assert _is(error, ErrorCode.PROJECT_FOLDER_MISSING)


async def test_the_project_is_checked_again_when_the_row_is_written(space: Path):
    async with get_async_db() as conn:
        await conn.execute("DELETE FROM projects WHERE id = ?", (P,))
        await conn.commit()
    assert await avatar_sources_db.set_source(SOUL_ID, OWNER.agent_id, P, 1) is None
    assert await avatar_sources_db.set_source(SOUL_ID, CO_OWNER.agent_id, P_CO, 1) is not None
    assert await avatar_sources_db.set_source(SOUL_ID, OWNER.agent_id, P_CO, 1) is None


# --- 什麼時候失效 ------------------------------------------------------------------------------


async def _not_set() -> bool:
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    return _is(error, ErrorCode.AVATAR_SOURCE_NOT_SET)


async def test_deleting_the_project_forgets_the_source(space: Path):
    await _set()
    await ui_sessions.delete_project(P, OWNER)
    assert await _not_set()


async def test_clearing_a_users_projects_forgets_their_sources(space: Path):
    await _set()
    async with get_async_db() as conn:  # 設定和刪專案同時發生留下的孤兒列（指到已經沒有的專案）
        await conn.execute(
            "INSERT INTO avatar_sources (agent_id, owner_user_id, project_id, scope_version, "
            "updated_at) VALUES (?, ?, ?, 1, 1)",
            ("OtherSoul", OWNER.agent_id, "p_gone"),
        )
        await conn.commit()
    await session_service.clear_projects_owned_by(OWNER.agent_id)
    assert await _not_set()
    async with get_async_db() as conn, conn.execute("SELECT COUNT(*) FROM avatar_sources") as cur:
        assert (await cur.fetchone())[0] == 0


async def test_a_project_rebuilt_by_someone_else_is_not_used(space: Path):
    await _set()
    async with get_async_db() as conn:
        await conn.execute(
            "UPDATE projects SET owner_user_id = ? WHERE id = ?", (CO_OWNER.agent_id, P)
        )
        await conn.commit()
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    assert _is(error, ErrorCode.AVATAR_SOURCE_UNAVAILABLE)
    assert error.detail.get("reason") == "not_your_project"


async def test_a_project_moved_out_of_the_space_is_not_used(space: Path):
    await _set()
    plain = space.parent.parent.parent / "plain"
    async with get_async_db() as conn:
        await conn.execute("UPDATE projects SET root_path = ? WHERE id = ?", (str(plain), P))
        await conn.commit()
    error = await _refused(avatar.get_avatar(OWNER, agent=SOUL_ID))
    assert _is(error, ErrorCode.AVATAR_SOURCE_UNAVAILABLE)
    assert error.detail.get("reason") == "not_dedicated_space"
    assert await _kept_in(P) == []  # 已經讀不到了，不說改到電腦上之後才會不見


async def test_reset_purges_the_source_and_deleting_the_soul_does_not_wait_for_it(space: Path):
    await _set()
    # 別人（共同擁有者、人類管理員）設的列不該擋主人刪靈魂
    assert await session_service.count_agent_home_records(SOUL) == 0
    records = await session_service.list_agent_home_records(SOUL)
    assert [(r["agent_id"], r["project_id"]) for r in records["avatar_sources"]] == [(SOUL_ID, P)]
    assert await session_service.purge_agent_home_records(SOUL) == 1
    assert await _not_set()


async def test_a_new_soul_with_the_same_name_or_a_restore_starts_without_a_source(space: Path):
    await _set()
    await session_service.invalidate_agent_sessions(SOUL)
    assert await _not_set()
    await _set()
    await session_service.invalidate_restored_sessions()
    assert await _not_set()
    await _set()  # 失效的列可以重新設
    assert (await avatar.get_avatar(OWNER, agent=SOUL_ID)).project_id == P


async def test_releasing_a_deleted_soul_forgets_the_source(space: Path):
    await _set()
    await session_service.release_agent_sessions(SOUL)
    assert (await session_service.list_agent_home_records(SOUL))["avatar_sources"] == []


async def test_a_person_can_export_every_row_they_set(space: Path):
    await _set()
    await avatar_sources_db.set_source("OtherSoul", OWNER.agent_id, P, 2)  # 不是自己擁有的靈魂也算
    await avatar_sources_db.set_source(SOUL_ID, CO_OWNER.agent_id, P_CO, 3)
    await session_service.invalidate_restored_sessions()  # 失效的列也匯出
    rows = await avatar_sources_db.list_person_sources(OWNER.agent_id)
    assert [(r["agent_id"], r["project_id"], r["scope_version"]) for r in rows] == [
        (SOUL_ID, P, 0),
        ("OtherSoul", P, 0),
    ]


async def test_moving_home_keeps_the_source(space: Path):
    await _set()
    await seed("home1", identity=SOUL)
    await seed("home2", identity=SOUL)
    assert await session_service.set_home("home1", SOUL, True)
    assert await session_service.set_home("home2", SOUL, True)
    assert (await avatar.get_avatar(OWNER, agent=SOUL_ID)).project_id == P


# --- 同時數與掛載 ------------------------------------------------------------------------------


async def test_a_busy_person_gets_429(space: Path, monkeypatch: pytest.MonkeyPatch):
    await _set()

    async def busy(key: str, work: Any) -> Any:
        work.close()
        raise KeyBusyError(key)

    monkeypatch.setattr(avatar._MANIFEST_PER_PERSON, "run", busy)
    monkeypatch.setattr(avatar._IMAGES_PER_PERSON, "run", busy)
    for call in (
        avatar.get_avatar(OWNER, agent=SOUL_ID),
        avatar.get_avatar_image(OWNER, agent=SOUL_ID, name="a.png", image_hash=_sha(PNG)),
    ):
        assert _is(await _refused(call), ErrorCode.AVATAR_SOURCE_BUSY)


async def test_at_most_four_images_per_person_at_once():
    limit = OneAtATime(limit=4)
    gate = asyncio.Event()

    async def wait() -> str:
        await gate.wait()
        return "done"

    running = [asyncio.ensure_future(limit.run("me", wait())) for _ in range(4)]
    await asyncio.sleep(0)
    with pytest.raises(KeyBusyError):
        await limit.run("me", wait())
    assert await limit.run("you", asyncio.sleep(0, "other person")) == "other person"
    gate.set()
    assert await asyncio.gather(*running) == ["done"] * 4
    assert await limit.run("me", asyncio.sleep(0, "free again")) == "free again"


def test_the_router_is_mounted_with_its_limits_and_image_types():
    assert avatar.router in CORE_ROUTERS
    assert (avatar._MANIFEST_PER_PERSON._limit, avatar._IMAGES_PER_PERSON._limit) == (1, 4)
    route = next(r for r in avatar.router.routes if getattr(r, "path", "") == "/ui/avatar/image")
    assert set(route.responses[200]["content"]) == {"image/png", "image/jpeg", "image/webp"}
