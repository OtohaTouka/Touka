"""讀專案裡的圖片（ADR-0351；形象來源、之後的生圖參考圖與看圖共用）.

- 只收 png、jpg、webp：副檔名和檔頭都要對，而且兩者是同一種（``a.png`` 裝 JPEG 不收）。
- 不跟隨連結、路上有連結不收；硬連結（``st_nlink > 1``）、金鑰類檔名當成看不到。
- 單張上限 ``MAX_PROJECT_IMAGE_BYTES``（一處定義），超過不收。
- 回內容、媒體類型與 sha256；被拒時 ``ProjectImageError.reason`` 只是代碼，不帶路徑。

全部在 ``tmp_path``；不碰 ``data/``。
"""

from __future__ import annotations

import hashlib
import os
import sys
from typing import TYPE_CHECKING

import pytest
from src.services import project_images
from src.services.project_images import ProjectImageError, image_kind, read_project_image

if TYPE_CHECKING:
    from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 32


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    (folder / "art").mkdir(parents=True)
    return folder


def _reason(root: Path, *parts: str) -> str:
    with pytest.raises(ProjectImageError) as refused:
        read_project_image(str(root), parts)
    assert str(root) not in str(refused.value)
    return refused.value.reason


@pytest.mark.parametrize(
    ("name", "data", "media"),
    [
        ("face.png", PNG, "image/png"),
        ("face.jpg", JPG, "image/jpeg"),
        ("face.jpeg", JPG, "image/jpeg"),
        ("face.webp", WEBP, "image/webp"),
        ("FACE.PNG", PNG, "image/png"),
    ],
)
def test_reads_png_jpg_and_webp_with_their_hash(root: Path, name: str, data: bytes, media: str):
    (root / "art" / name).write_bytes(data)
    image = read_project_image(str(root), ("art", name))
    assert (image.data, image.media_type) == (data, media)
    assert image.digest == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("face.png", JPG),  # 副檔名和檔頭不是同一種
        ("face.jpg", PNG),
        ("face.png", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
        ("face.png", b""),
        ("face.gif", b"GIF89a" + b"\x00" * 16),  # 不在名單
        ("face.svg", b"<svg/>"),
        ("face", PNG),
    ],
)
def test_wrong_header_or_suffix_is_not_an_image(root: Path, name: str, data: bytes):
    (root / "art" / name).write_bytes(data)
    assert _reason(root, "art", name) == "not_image"


def test_image_kind_only_knows_the_three_suffixes():
    assert image_kind("a.PNG") == "png"
    assert image_kind("a.jpeg") == "jpg"
    assert image_kind("a.webp") == "webp"
    assert image_kind("a.gif") is None
    assert image_kind("png") is None


def test_missing_file(root: Path):
    assert _reason(root, "art", "none.png") == "missing"


def test_over_the_size_limit_is_refused(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(project_images, "MAX_PROJECT_IMAGE_BYTES", 40)
    (root / "art" / "big.png").write_bytes(PNG + b"\x00" * 40)
    assert _reason(root, "art", "big.png") == "too_large"
    (root / "art" / "small.png").write_bytes(PNG[:40])
    assert read_project_image(str(root), ("art", "small.png")).media_type == "image/png"


def test_a_hardlinked_image_is_hidden(root: Path):
    original = root / "art" / "face.png"
    original.write_bytes(PNG)
    os.link(original, root / "art" / "copy.png")
    assert _reason(root, "art", "copy.png") == "hidden"
    assert _reason(root, "art", "face.png") == "hidden"  # 兩個名字都有 nlink 2


def test_private_key_content_is_hidden_even_with_an_image_suffix(root: Path):
    (root / "art" / "key.png").write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
    assert _reason(root, "art", "key.png") in {"hidden", "not_image"}


def _can_symlink(tmp_path: Path) -> bool:
    probe = tmp_path / "probe_link"
    try:
        probe.symlink_to(tmp_path)
    except OSError:
        return False
    probe.unlink()
    return True


def test_links_are_refused_on_the_way_and_at_the_end(root: Path, tmp_path: Path):
    if not _can_symlink(tmp_path):
        pytest.skip("symlinks need developer mode on this Windows machine")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "face.png").write_bytes(PNG)
    (root / "art" / "link.png").symlink_to(outside / "face.png")
    (root / "linked").symlink_to(outside, target_is_directory=True)
    assert _reason(root, "art", "link.png") == "link"
    assert _reason(root, "linked", "face.png") == "link"


@pytest.mark.parametrize(
    "parts", [("..", "face.png"), ("art", "..", "face.png"), (".git", "face.png"), ("",), ()]
)
def test_unsafe_parts_are_invalid(root: Path, parts: tuple[str, ...]):
    (root / "art" / "face.png").write_bytes(PNG)
    assert _reason(root, *parts) == "invalid"


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names exist only on Windows")
def test_short_names_are_invalid_on_windows(root: Path):
    (root / "art" / "face.png").write_bytes(PNG)
    assert _reason(root, "ART~1", "face.png") == "invalid"
