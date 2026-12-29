"""專案裡的圖給人看（ADR-0386；禁令 20 對應安全測試）.

- 讀檔只走現有的安全讀法：不跟隨連結；硬連結、金鑰類檔名或內容、``.git`` 底下、專案外都不給，
  而且「沒變」的捷徑（204）不能比真正讀檔寬。
- 只給五種圖片：副檔名和內容要是同一種；單張 20 MB。給模型與形象的 4 MB、三種格式不變。
- 看得到專案的人才拿得到；每人同時四張；回應不快取、不讓瀏覽器猜類型、裡面的程式不能跑。

用這個測試自己的資料庫與 ``tmp_path``，不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.models.identity import AgentIdentity
from src.routers import project_files, ui_sessions
from src.services import project_images
from src.services.avatar_service import detect_image
from src.services.identity_router import get_verified_identity
from src.services.project_images import (
    MAX_SHOWN_PICTURE_BYTES,
    ProjectImageError,
    read_project_image,
    read_shown_picture,
)
from src.services.resource_manager import resource_manager
from src.utils.async_db import get_async_db, init_db_async

from tests.support.links import make_dir_link

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

OWNER = AgentIdentity.for_role(agent_id="userA", role="Base", is_human=True, capabilities=[])
OTHER = AgentIdentity.for_role(agent_id="userB", role="Base", is_human=True, capabilities=[])
ADMIN = AgentIdentity(agent_id="pictureAdmin", human_role="admin", is_human=True)
P, ELSEWHERE = "p_pictures", "p_on_computer"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x02" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x03" * 32
GIF = b"GIF89a" + b"\x04" * 32
SVG = "<?xml version='1.0'?>\n<!-- 圖 -->\n<svg xmlns='http://www.w3.org/2000/svg'/>".encode()
KINDS = [
    ("a.png", PNG, "image/png"),
    ("a.JPG", JPG, "image/jpeg"),
    ("a.jpeg", JPG, "image/jpeg"),
    ("a.webp", WEBP, "image/webp"),
    ("a.gif", GIF, "image/gif"),
    ("old.gif", b"GIF87a" + b"\x04" * 32, "image/gif"),
    ("a.svg", SVG, "image/svg+xml"),
    ("bom.svg", b"\xef\xbb\xbf" + SVG, "image/svg+xml"),
]
VERSION = "X-Touka-Image-Version"
LONG_AGO = 1_790_000_000


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = (tmp_path / "workspace" / "game").resolve()
    (folder / "renders").mkdir(parents=True)
    return folder


def _reason(root: Path, path: str, since: str | None = None) -> str:
    with pytest.raises(ProjectImageError) as caught:
        read_shown_picture(str(root), path, since)
    assert str(root) not in str(caught.value)
    return caught.value.reason


def _version_of(path: Path) -> str:
    """看得到檔案資料的人算得出來的版本（拿它來試「沒變」的捷徑）."""
    return project_images._version(path.lstat())


# --- 讀得到什麼 -------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "data", "media"), KINDS)
def test_the_five_kinds_are_shown_with_their_type(root: Path, name: str, data: bytes, media: str):
    (root / "renders" / name).write_bytes(data)
    shown = read_shown_picture(str(root), f"renders/{name}")
    assert shown is not None
    assert (shown.data, shown.media_type) == (data, media)
    assert shown.modified == pytest.approx((root / "renders" / name).stat().st_mtime)


@pytest.mark.parametrize("name", ["第 3 輪色塊.png", "with space.png", "a#b.png", "100%.png"])
def test_names_people_really_use(root: Path, name: str):
    (root / "renders" / name).write_bytes(PNG)
    shown = read_shown_picture(str(root), f"renders/{name}")
    assert shown is not None and shown.data == PNG


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.png", JPG),
        ("a.jpg", PNG),
        ("a.gif", PNG),
        ("a.png", SVG),
        ("a.svg", PNG),
        ("a.svg", b"<html><script>1</script></html>"),
        ("a.svg", b"\0" + SVG),
        ("a.svg", SVG + b"\0"),
        ("a.svg", SVG.decode().encode("utf-16")),
        ("a.svg", b"<svg>\xff</svg>"),
        ("a.svg", b" " * project_images.SVG_HEAD_BYTES + SVG),
        ("a.png", b""),
        ("a.bmp", b"BM" + b"\0" * 32),
        ("a.txt", PNG),
        ("png", PNG),
    ],
)
def test_other_content_is_not_an_image(root: Path, name: str, data: bytes):
    (root / name).write_bytes(data)
    assert _reason(root, name) == "not_image"


def test_twenty_megabytes_is_the_limit(root: Path):
    assert MAX_SHOWN_PICTURE_BYTES == 20 * 1024 * 1024
    (root / "full.png").write_bytes(PNG.ljust(MAX_SHOWN_PICTURE_BYTES, b"\0"))
    shown = read_shown_picture(str(root), "full.png")
    assert shown is not None and len(shown.data) == MAX_SHOWN_PICTURE_BYTES
    (root / "over.png").write_bytes(PNG.ljust(MAX_SHOWN_PICTURE_BYTES + 1, b"\0"))
    assert _reason(root, "over.png") == "too_large"


def test_what_the_model_and_the_avatar_get_is_unchanged(root: Path):
    """給人看的寬一點，給模型與形象的不能跟著變寬."""
    assert project_images.MAX_PROJECT_IMAGE_BYTES == 4 * 1024 * 1024
    big = PNG.ljust(project_images.MAX_PROJECT_IMAGE_BYTES + 1, b"\0")
    for name, data, reason in (
        ("a.svg", SVG, "not_image"),
        ("a.gif", GIF, "not_image"),
        ("big.png", big, "too_large"),
    ):
        (root / name).write_bytes(data)
        with pytest.raises(ProjectImageError) as caught:
            read_project_image(str(root), (name,))
        assert caught.value.reason == reason
    assert detect_image(SVG) is None and detect_image(GIF) is None


# --- 讀不到什麼 -------------------------------------------------------------------------------


def test_nothing_outside_the_project_or_private(root: Path):
    (root.parent / "other.png").write_bytes(PNG)
    (root / ".env.png").write_bytes(PNG)
    (root / ".git").mkdir()
    (root / ".git" / "a.png").write_bytes(PNG)
    (root / "folder.png").mkdir()
    key = b"-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n"
    (root / "key.png").write_bytes(key)
    (root / "key.svg").write_bytes(key + SVG)
    (root / "twin.png").write_bytes(PNG)
    os.link(root / "twin.png", root / "hard.png")
    refused = ("../other.png", str(root / "twin.png"), "/etc/a.png", "a/../b.png", "./a.png", "",
               "a//b.png", ".git/a.png", "folder.png", ".env.png", "key.png", "key.svg",
               "hard.png", "twin.png", "img~1.png", "a?.png", "a:b.png", "a\\b.png")  # fmt: skip
    for path in refused:
        assert _reason(root, path) == "not_allowed", path
    assert _reason(root, "no.png") == "missing"
    assert _reason(root, "no/such/folder.png") == "missing"


@pytest.fixture
def outside(root: Path) -> Path:
    folder = root.parent / "outside"
    folder.mkdir()
    (folder / "face.png").write_bytes(PNG)
    return folder


def test_a_linked_folder_is_not_entered(root: Path, outside: Path):
    make_dir_link(root / "linked", outside)
    assert _reason(root, "linked/face.png") == "not_allowed"
    assert _reason(root, "linked/face.png", _version_of(outside / "face.png")) == "not_allowed"


def test_a_linked_picture_is_not_followed(root: Path, outside: Path):
    try:
        (root / "link.png").symlink_to(outside / "face.png")
    except OSError:
        pytest.skip("this account cannot create links")
    assert _reason(root, "link.png") == "not_allowed"
    assert _reason(root, "link.png", _version_of(root / "link.png")) == "not_allowed"


# --- 沒變就不重傳 -----------------------------------------------------------------------------


def test_an_unchanged_picture_is_not_sent_again(root: Path):
    path = root / "a.png"
    path.write_bytes(PNG)
    first = read_shown_picture(str(root), "a.png")
    assert first is not None
    assert read_shown_picture(str(root), "a.png", first.version) is None
    assert read_shown_picture(str(root), "a.png", "something else") is not None
    path.write_bytes(PNG + b"more")
    again = read_shown_picture(str(root), "a.png", first.version)
    assert again is not None and again.data == PNG + b"more"
    assert again.version != first.version
    path.unlink()
    assert _reason(root, "a.png", again.version) == "missing"


@pytest.mark.parametrize(
    ("data", "later"),
    [
        (SVG.replace(b"svg'/>", b"SVG'/>"), 60),  # 一樣大，只改了幾個字
        (SVG + b"<!-- more -->", 0),  # 時間照舊（解壓縮、還原備份常這樣），大小不同
    ],
)
def test_either_the_time_or_the_size_is_enough_to_send_it_again(
    root: Path, data: bytes, later: int
):
    path = root / "a.svg"
    path.write_bytes(SVG)
    os.utime(path, (LONG_AGO, LONG_AGO))
    first = read_shown_picture(str(root), "a.svg")
    assert first is not None
    with path.open("r+b") as same_file:  # 不換檔案編號：只剩時間或大小看得出來
        same_file.write(data)
    os.utime(path, (LONG_AGO + later, LONG_AGO + later))
    again = read_shown_picture(str(root), "a.svg", first.version)
    assert again is not None and again.data == data != SVG


def test_a_correct_version_does_not_open_what_is_hidden(root: Path):
    """204 等於承認「你拿的版本是對的」：不給看的檔連這個都不說."""
    (root / "twin.png").write_bytes(PNG)
    os.link(root / "twin.png", root / "hard.png")
    (root / ".env.png").write_bytes(PNG)
    for name in ("hard.png", ".env.png"):
        assert _reason(root, name, _version_of(root / name)) == "not_allowed", name


def test_only_a_plain_file_can_be_unchanged(root: Path, monkeypatch: pytest.MonkeyPatch):
    """lstat 對連結回的是連結自己的資料：不能拿來說沒變（這台不能建連結也測得到）."""
    (root / "a.png").write_bytes(PNG)
    real = (root / "a.png").lstat()
    link = SimpleNamespace(
        **{name: getattr(real, name) for name in dir(real) if name.startswith("st_")}
    )
    link.st_mode = stat.S_IFLNK | 0o777
    monkeypatch.setattr(resource_manager, "project_lstat", lambda _root, _parts: link)
    assert read_shown_picture(str(root), "a.png", project_images._version(link)) is not None


def test_the_version_is_of_the_file_that_was_read(root: Path, monkeypatch: pytest.MonkeyPatch):
    """看完版本、讀檔之前檔案被換掉：回的是讀到的那一份的版本，下次才認得出換過."""
    path = root / "a.png"
    path.write_bytes(PNG)
    before = _version_of(path)
    real = resource_manager.project_lstat

    def swapped(where: str, parts: tuple[str, ...]) -> os.stat_result | None:
        info = real(where, parts)
        path.write_bytes(PNG + b"swapped")
        return info

    monkeypatch.setattr(resource_manager, "project_lstat", swapped)
    shown = read_shown_picture(str(root), "a.png", "old")
    assert shown is not None and shown.data == PNG + b"swapped"
    assert shown.version == _version_of(path) != before


# --- 端點 -------------------------------------------------------------------------------------


@pytest.fixture
async def project(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "pictures.db"
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: db_path)
    await init_db_async()
    async with get_async_db() as conn:
        for project_id, where in ((P, str(root)), (ELSEWHERE, "")):  # 空的根＝在電腦上（ADR-0378）
            await conn.execute(
                "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
                "VALUES (?, ?, ?, 'userA', 1)",
                (project_id, project_id, where),
            )
        await conn.commit()
    monkeypatch.setattr(
        resource_manager, "_get_workspace_root", AsyncMock(return_value=root.parent)
    )
    monkeypatch.setattr(resource_manager, "_is_docker", False)
    monkeypatch.setattr(ui_sessions, "_can_access_session", lambda _caller, _agent: False)
    (root / "a.png").write_bytes(PNG)
    return root


async def _refused(call: Any) -> dict[str, Any]:
    with pytest.raises(ToukaException) as caught:
        await call
    return {"status": caught.value.status_code, **caught.value.detail}


async def test_only_people_who_can_see_the_project(project: Path):
    for who in (OWNER, ADMIN):
        response = await project_files.get_project_image(P, who, path="a.png")
        assert response.body == PNG
    denied = ErrorCode.AUTH_PERMISSION_DENIED.value
    refused = await _refused(project_files.get_project_image(P, OTHER, path="a.png"))
    assert (refused["status"], refused["code"]) == (403, denied)
    async with get_async_db() as conn:
        await conn.execute("UPDATE projects SET owner_user_id = 'userB' WHERE id = ?", (P,))
        await conn.commit()
    refused = await _refused(project_files.get_project_image(P, OWNER, path="a.png"))
    assert (refused["status"], refused["code"]) == (403, denied)
    assert (await project_files.get_project_image(P, OTHER, path="a.png")).body == PNG


async def test_a_project_on_the_computer_says_so(project: Path):
    refused = await _refused(project_files.get_project_image(ELSEWHERE, OWNER, path="a.png"))
    assert refused["code"] == ErrorCode.PROJECT_ON_COMPUTER.value


async def test_the_reason_never_says_which_kind_of_private(project: Path):
    (project / ".env.png").write_bytes(PNG)
    (project / "note.txt").write_bytes(b"hello")
    (project / "big.png").write_bytes(PNG.ljust(MAX_SHOWN_PICTURE_BYTES + 1, b"\0"))
    for path, reason in (
        ("no.png", "missing"),
        ("note.txt", "not_image"),
        ("big.png", "too_large"),
        (".env.png", "not_allowed"),
        ("../a.png", "not_allowed"),
    ):
        refused = await _refused(project_files.get_project_image(P, OWNER, path=path))
        assert (refused["status"], refused["code"]) == (422, ErrorCode.VALIDATION_ERROR.value)
        assert refused["reason"] == reason, path
        assert str(project) not in str(refused)


async def test_reading_a_picture_does_not_hold_up_everyone_else(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    """20 MB 的檔要讀一下：不能在處理所有請求的那條執行緒上讀."""
    where: list[int] = []

    def read(*args: Any) -> Any:
        where.append(threading.get_ident())
        return read_shown_picture(*args)

    monkeypatch.setattr(project_files, "read_shown_picture", read)
    assert (await project_files.get_project_image(P, OWNER, path="a.png")).body == PNG
    assert len(where) == 1 and where[0] != threading.get_ident()


async def test_at_most_four_at_once_and_the_access_check_counts(
    project: Path, monkeypatch: pytest.MonkeyPatch
):
    gate = asyncio.Event()
    asked: list[str] = []

    async def slow(_project_id: str, identity: AgentIdentity) -> str:
        asked.append(identity.agent_id)
        await gate.wait()
        return str(project)

    monkeypatch.setattr(project_files, "readable_root", slow)

    def ask(who: AgentIdentity) -> asyncio.Future[Any]:
        return asyncio.ensure_future(project_files.get_project_image(P, who, path="a.png"))

    async def reached(count: int) -> None:
        while len(asked) < count:
            await asyncio.sleep(0)

    first = [ask(OWNER) for _ in range(4)]
    await asyncio.wait_for(reached(4), 10)
    fifth = _refused(project_files.get_project_image(P, OWNER, path="a.png"))
    refused = await asyncio.wait_for(fifth, 10)  # 沒有上限時會一直等，不能卡住整批測試
    assert (refused["status"], refused["code"]) == (429, ErrorCode.PROJECT_IMAGE_BUSY.value)
    other = ask(OTHER)
    await asyncio.wait_for(reached(5), 10)
    assert asked == ["userA"] * 4 + ["userB"]
    gate.set()
    assert [r.body for r in await asyncio.gather(*first, other)] == [PNG] * 5
    assert (await project_files.get_project_image(P, OWNER, path="a.png")).body == PNG


# --- 真的 HTTP 回應 ---------------------------------------------------------------------------


@pytest.fixture
def client(project: Path) -> Iterator[TestClient]:
    app.dependency_overrides[get_verified_identity] = lambda: OWNER
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_verified_identity, None)


@pytest.mark.parametrize("prefix", ["", "/v1"])
@pytest.mark.parametrize(("name", "data", "media"), KINDS)
def test_the_response_cannot_run_or_stay_anywhere(
    client: TestClient, project: Path, prefix: str, name: str, data: bytes, media: str
):
    (project / name).write_bytes(data)
    url = f"{prefix}/ui/projects/{P}/image"
    response = client.get(url, params={"path": name})
    assert (response.status_code, response.content) == (200, data)
    assert response.headers["content-type"] == media
    policy = {part.strip() for part in response.headers["content-security-policy"].split(";")}
    assert {"default-src 'none'", "sandbox"} <= policy
    assert not any("script" in part or "allow-" in part for part in policy)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    modified = parsedate_to_datetime(response.headers["last-modified"])
    real = datetime.fromtimestamp(int((project / name).stat().st_mtime), tz=UTC)
    assert modified == real
    again = client.get(url, params={"path": name, "since": response.headers[VERSION]})
    assert (again.status_code, again.content) == (204, b"")
    assert again.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("when", [-86_400, 0, 2**35, 253_402_300_799, 10**11])
def test_a_strange_file_time_still_shows_the_picture(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, when: int
):
    """檔案時間可以是任何數字；寫不進標頭的不能讓整張圖拿不到."""

    def read(*_args: Any) -> project_images.ShownPicture:
        return project_images.ShownPicture(PNG, "image/png", "v", float(when))

    monkeypatch.setattr(project_files, "read_shown_picture", read)
    response = client.get(f"/v1/ui/projects/{P}/image", params={"path": "a.png"})
    assert (response.status_code, response.content) == (200, PNG)
    assert parsedate_to_datetime(response.headers["last-modified"]).year in range(1970, 3001)


def test_without_a_login_there_is_no_picture(project: Path):
    """沒帶卡進不去（代碼看裝好了沒），壞掉的卡 401（網頁會續期再送）."""
    for headers, status in (({}, {401, 403}), ({"Authorization": "Bearer x.y.z"}, {401})):
        url = f"/v1/ui/projects/{P}/image"
        answer = TestClient(app).get(url, params={"path": "a.png"}, headers=headers)
        assert answer.status_code in status and PNG not in answer.content


def test_long_values_are_refused_before_anything_is_read(client: TestClient):
    url = f"/v1/ui/projects/{P}/image"
    assert client.get(url, params={"path": "a" * 5000 + ".png"}).status_code == 422
    assert client.get(url, params={"path": "a.png", "since": "a" * 1000}).status_code == 422
    assert client.get(url).status_code == 422


def test_the_web_page_may_read_the_version(client: TestClient):
    """網頁和後端不同來源：沒列在這裡的標頭，網頁讀不到（圖每次都會重傳）."""
    answer = client.get(
        f"/v1/ui/projects/{P}/image",
        params={"path": "a.png"},
        headers={"Origin": "http://localhost:3001"},
    )
    exposed = answer.headers["access-control-expose-headers"].lower()
    assert VERSION.lower() in exposed and "x-new-auth-token" in exposed
