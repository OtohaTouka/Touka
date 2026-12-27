"""下載備份要再輸入一次登入密碼：先驗密碼，才看檔名、才加密（ADR-0108 修訂）.

走真的登入卡與 ``POST /system/backups/{filename}/download``；備份夾在暫存區。
"""

from __future__ import annotations

import io
import logging
import zipfile
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest
import pyzipper
from fastapi.testclient import TestClient
from src.main import app
from src.routers import system
from src.services import identity_router
from src.services.auth_service import AuthService

from tests.helpers.step_up_users import PW, isolated_users, real_login

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from httpx import Response

ZIP_LOCK = "synthetic-pass-phrase"
OTHER_PW = "OtherAdminPass123!"
CONTENT = b"synthetic-backup-content"
SOUL = "BackupTestSoul"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with zipfile.ZipFile(tmp_path / "Touka_Backup_x.zip", "w") as archive:
        archive.writestr("data/x.txt", CONTENT)
    monkeypatch.setattr(system, "_get_backup_dir", lambda: tmp_path)
    monkeypatch.setattr(identity_router.soul_service, "is_toukasoul", lambda who: who == SOUL)
    with isolated_users():
        yield TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def encrypt(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """加密照做，但記得有沒有被叫到."""
    spy = Mock(side_effect=system.encrypt_backup_zip)
    monkeypatch.setattr(system, "encrypt_backup_zip", spy)
    return spy


def download(
    client: TestClient, token: str, filename: str = "Touka_Backup_x.zip", *,
    acting_as: str | None = None, **body: Any,
) -> Response:  # fmt: skip
    headers = {"Authorization": f"Bearer {token}"}
    if acting_as:
        headers["X-Agent-ID"] = acting_as
    return client.post(
        f"/system/backups/{filename}/download",
        json={"passphrase": ZIP_LOCK, **body},
        headers=headers,
    )


def code(reply: Response) -> tuple[int, str]:
    return reply.status_code, reply.json()["detail"]["code"]


@pytest.mark.parametrize("body", [{}, {"current_password": ""}], ids=["missing", "empty"])
def test_a_download_without_the_login_password_is_refused(
    client: TestClient, encrypt: Mock, body: dict[str, str]
) -> None:
    _, _, token = real_login("boss@test.com", role="admin")

    reply = download(client, token, **body)

    assert reply.status_code == 422
    assert "current_password" in reply.text
    encrypt.assert_not_called()


@pytest.mark.parametrize("filename", ["Touka_Backup_x.zip", "not-there.zip"])
@pytest.mark.parametrize("acting_as", [None, SOUL], ids=["self", "as-a-soul"])
def test_a_wrong_password_stops_before_the_file_is_looked_at(
    client: TestClient, encrypt: Mock, caplog: pytest.LogCaptureFixture,
    filename: str, acting_as: str | None,
) -> None:  # fmt: skip
    """403 不是 401：前端遇到 401 會續期重送、再驗一次密碼；有沒有這個檔也不說."""
    _, _, token = real_login("boss@test.com", role="admin")

    with caplog.at_level(logging.WARNING, logger=system.__name__):
        reply = download(client, token, filename, acting_as=acting_as, current_password="wrong")

    assert code(reply) == (403, "AUTH_REAUTH_FAILED")
    encrypt.assert_not_called()
    assert "downloaded" not in caplog.text


@pytest.mark.parametrize("acting_as", [None, SOUL], ids=["self", "as-a-soul"])
def test_the_password_and_the_record_are_those_of_the_person_logged_in(
    client: TestClient, encrypt: Mock, caplog: pytest.LogCaptureFixture, acting_as: str | None
) -> None:
    user_id, _, token = real_login("boss@test.com", role="admin")

    with caplog.at_level(logging.WARNING, logger=system.__name__):
        reply = download(client, token, acting_as=acting_as, current_password=PW)

    assert reply.status_code == 200, reply.text
    with pyzipper.AESZipFile(io.BytesIO(reply.content)) as archive:
        archive.setpassword(ZIP_LOCK.encode())
        assert archive.read("data/x.txt") == CONTENT
    encrypt.assert_called_once()
    lines = [r.getMessage() for r in caplog.records if "downloaded" in r.getMessage()]
    assert len(lines) == 1
    assert user_id in lines[0]
    assert not [text for text in (PW, ZIP_LOCK) if text in caplog.text]


def test_someone_who_is_not_an_admin_is_refused_even_with_the_right_password(
    client: TestClient, encrypt: Mock
) -> None:
    _, _, token = real_login("plain@test.com")

    reply = download(client, token, current_password=PW)

    assert code(reply) == (403, "AUTH_ADMIN_REQUIRED")
    encrypt.assert_not_called()


def test_another_admin_password_does_not_open_it(client: TestClient, encrypt: Mock) -> None:
    """驗的是登入的這個人，不是任何一個管理員."""
    AuthService().create_user("other@test.com", OTHER_PW, role="admin")
    _, _, token = real_login("boss@test.com", role="admin")

    reply = download(client, token, current_password=OTHER_PW)

    assert code(reply) == (403, "AUTH_REAUTH_FAILED")
    encrypt.assert_not_called()
