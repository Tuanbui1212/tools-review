"""Ma trận dữ liệu upload của M03: ảnh, ZIP hỏng / giả mạo / quá lớn, tên file lạ.

Lượt upload bị từ chối không được để lại trang, file hay thư mục nào.
"""

import io
import struct
import zipfile
import zlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine

from app.controllers import chapter_controller
from app.services import image_ingest_service
from tests.test_status_m03_m04 import (
    API,
    World,
    build_world,
    check_error,
    image_files,
    img,
    make_zip,
    zip_file,
)


@pytest.fixture
def world(client: TestClient, db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(client, db_engine, monkeypatch)


def png_with_size(width: int, height: int) -> bytes:
    """PNG chỉ có phần đầu khai báo kích thước (không có điểm ảnh thật)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"") + chunk(b"IEND", b"")


# ---------------------------------------------------------------- upload ảnh: dữ liệu sai


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="rong"),
        pytest.param(b"hello", id="khong-phai-anh"),
        pytest.param(b"MZ\x90\x00" + b"\0" * 200, id="exe-doi-duoi"),
        pytest.param(b"%PDF-1.7\n", id="pdf"),
        pytest.param(b"<svg xmlns='http://www.w3.org/2000/svg'/>", id="svg"),
        pytest.param(img(fmt="GIF"), id="gif"),
        pytest.param(img(fmt="BMP"), id="bmp"),
        pytest.param(img(fmt="PNG")[:33], id="png-chi-co-phan-dau"),
        pytest.param(png_with_size(30_000, 30_000), id="kich-thuoc-khong-lo"),
        pytest.param(png_with_size(2**31 - 1, 1), id="chieu-rong-toi-da"),
        pytest.param(png_with_size(0, 0), id="kich-thuoc-0"),
    ],
)
def test_bad_image_saves_nothing(world: World, content: bytes) -> None:
    """1 ảnh hỏng thì cả lượt bị từ chối, ảnh hợp lệ đi kèm cũng không được lưu dở."""
    chapter_id = world.new_chapter(pages=1)
    res = world.call(
        "POST",
        f"/chapters/{chapter_id}/upload-images",
        files=image_files(("a.jpg", img()), ("b.jpg", content)),
    )
    check_error(res, 400, "invalid_upload")
    world.assert_consistent(chapter_id, 1)


@pytest.mark.parametrize(
    ("filename", "content", "mime"),
    [
        ("noext", img(), "image/jpeg"),
        ("a.exe", img(), "image/jpeg"),
        ("a.png", img(), "image/jpeg"),
        ("a.webp", img(fmt="WEBP"), "image/webp"),
        ("../../etc/passwd.jpg", img(), "image/jpeg"),
        ("a\0b.jpg", img(), "image/jpeg"),
        ("x" * 1000 + ".jpg", img(), "image/jpeg"),
        ("ảnh số 1 😀.jpg", img(), "image/jpeg"),
        pytest.param("1²2.jpg", img(), "image/jpeg"),
    ],
)
def test_odd_filenames_are_safe(world: World, filename: str, content: bytes, mime: str) -> None:
    """Loại ảnh lấy theo nội dung, tên file lạ không làm hỏng upload và không vào đường dẫn."""
    chapter_id = world.new_chapter()
    res = world.call(
        "POST", f"/chapters/{chapter_id}/upload-images", files=image_files((filename, content))
    )
    assert res.status_code == 200, res.text
    assert res.json()[0]["mime_type"] == mime
    (ref,) = world.live_files()
    saved = world.storage.names[ref]
    assert "/" not in saved and ".." not in saved and "\0" not in saved
    assert saved.endswith((".jpg", ".png", ".webp"))
    image = world.client.get(res.json()[0]["file_url"])
    assert image.status_code == 200 and image.content == content
    assert image.headers["content-type"] == mime
    assert "private" in image.headers["cache-control"]


def test_multi_picture_jpeg_is_a_jpeg(world: World) -> None:
    buf = io.BytesIO()
    first, second = Image.new("RGB", (60, 80), "red"), Image.new("RGB", (30, 40), "blue")
    first.save(buf, format="MPO", save_all=True, append_images=[second])
    chapter_id = world.new_chapter()
    res = world.call(
        "POST",
        f"/chapters/{chapter_id}/upload-images",
        files=image_files(("IMG_1.jpg", buf.getvalue())),
    )
    assert res.status_code == 200, res.text
    assert res.json()[0]["mime_type"] == "image/jpeg"


def test_upload_malformed_requests(world: World) -> None:
    chapter_id = world.new_chapter()
    images, archive = f"/chapters/{chapter_id}/upload-images", f"/chapters/{chapter_id}/upload-zip"
    check_error(world.call("POST", images), 422, "validation_error")
    check_error(world.call("POST", images, data={"files": "abc"}), 422, "validation_error")
    check_error(world.call("POST", images, json={"files": []}), 422, "validation_error")
    res = world.call("POST", images, files=image_files(("a.jpg", img())), data={"keep_order": "zz"})
    check_error(res, 422, "validation_error")
    check_error(world.call("POST", archive), 422, "validation_error")
    for content_type in ("multipart/form-data", "multipart/form-data; boundary=x"):
        headers = {**world.h, "Content-Type": content_type}
        res = world.client.post(API + images, content=b"rac", headers=headers)
        check_error(res, 400)
    many = image_files(*[(f"{i}.jpg", b"x") for i in range(1001)])
    check_error(world.call("POST", images, files=many), 400)
    world.assert_consistent(chapter_id, 0)


def test_validation_error_does_not_echo_file_content(world: World) -> None:
    marker = "NOI-DUNG-FILE" * 1000
    res = world.call(
        "POST",
        f"/chapters/{world.new_chapter()}/upload-images",
        files=[("files", ("", marker.encode(), "image/jpeg"))],
    )
    check_error(res, 422, "validation_error")
    assert "NOI-DUNG-FILE" not in res.text and len(res.content) < 5000


def test_page_limit_per_chapter(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_ingest_service, "MAX_PAGES_PER_CHAPTER", 3)
    chapter_id = world.new_chapter(pages=2)
    path = f"/chapters/{chapter_id}"
    two = [("a.jpg", img("black")), ("b.jpg", img("white"))]
    res = world.call("POST", f"{path}/upload-images", files=image_files(*two))
    check_error(res, 400, "invalid_upload")
    res = world.call("POST", f"{path}/upload-zip", files=zip_file(make_zip(two)))
    check_error(res, 400, "invalid_upload")
    world.assert_consistent(chapter_id, 2)
    assert (
        world.call("POST", f"{path}/upload-images", files=image_files(two[0])).status_code == 200
    )  # đúng bằng giới hạn thì được
    world.assert_consistent(chapter_id, 3)


def test_payload_too_large(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    chapter_id = world.new_chapter()
    path = f"/chapters/{chapter_id}"
    size = len(img())
    monkeypatch.setattr(chapter_controller, "MAX_UPLOAD_BATCH_BYTES", size * 2 - 1)
    two = image_files(("a.jpg", img()), ("b.jpg", img()))
    check_error(world.call("POST", f"{path}/upload-images", files=two), 413, "upload_too_large")
    monkeypatch.setattr(chapter_controller, "MAX_IMAGE_SIZE_BYTES", size - 1)
    check_error(world.call("POST", f"{path}/upload-images", files=two), 413, "file_too_large")
    monkeypatch.setattr(chapter_controller, "MAX_ZIP_SIZE_BYTES", 10)
    archive = zip_file(make_zip([("a.jpg", img())]))
    check_error(world.call("POST", f"{path}/upload-zip", files=archive), 413, "file_too_large")
    world.assert_consistent(chapter_id, 0)


# --------------------------------------------------------------------------- upload ZIP


def _patched_zip(kind: str) -> bytes:
    """ZIP mở được mục lục nhưng hỏng / không hỗ trợ khi giải nén."""
    photo = [("1.jpg", img(size=(300, 300)))]
    if kind in ("co-mat-khau", "kieu-nen-la"):
        data = bytearray(make_zip(photo))
        central = data.find(b"PK\x01\x02")
        if kind == "co-mat-khau":
            data[6] |= 1
            data[central + 8] |= 1
        else:
            data[8] = data[central + 10] = 97
        return bytes(data)
    method = {"hong-deflate": zipfile.ZIP_DEFLATED, "hong-lzma": zipfile.ZIP_LZMA}.get(
        kind, zipfile.ZIP_BZIP2
    )
    data = bytearray(make_zip(photo, method))
    start = data.find(b"1.jpg") + 5 + (4 if kind == "hong-lzma" else 0)
    data[start : start + 20] = b"\xff" * 20
    return bytes(data)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="rong"),
        pytest.param(b"hello", id="khong-phai-zip"),
        pytest.param(make_zip([("1.jpg", img())])[:-30], id="bi-cat-cut"),
        pytest.param(make_zip([]), id="zip-khong-co-file"),
        pytest.param(make_zip([("a.txt", b"x"), ("Thumbs.db", b"x")]), id="khong-co-anh"),
        pytest.param(make_zip([("1.jpg", img()), ("2.jpg", b"rac")]), id="anh-gia"),
        pytest.param(make_zip([("1.jpg", img()), ("2.jpg", b"")]), id="anh-rong"),
        pytest.param(
            make_zip([("1.jpg", b"\0" * 5_000_000)], zipfile.ZIP_DEFLATED), id="zip-bomb-ti-le"
        ),
        pytest.param(_patched_zip("co-mat-khau"), id="co-mat-khau"),
        pytest.param(_patched_zip("kieu-nen-la"), id="kieu-nen-la"),
        pytest.param(_patched_zip("hong-deflate"), id="hong-deflate"),
        pytest.param(_patched_zip("hong-lzma"), id="hong-lzma"),
        pytest.param(_patched_zip("hong-bzip2"), id="hong-bzip2"),
    ],
)
def test_bad_zip_saves_nothing(world: World, content: bytes) -> None:
    chapter_id = world.new_chapter(pages=1)
    res = world.call("POST", f"/chapters/{chapter_id}/upload-zip", files=zip_file(content))
    check_error(res, 400, "invalid_upload")
    world.assert_consistent(chapter_id, 1)


def test_zip_total_size_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_ingest_service, "MAX_UNCOMPRESSED_SIZE_BYTES", 100)
    chapter_id = world.new_chapter()
    content = make_zip([("1.jpg", img())])
    res = world.call("POST", f"/chapters/{chapter_id}/upload-zip", files=zip_file(content))
    check_error(res, 400, "invalid_upload")
    world.assert_consistent(chapter_id, 0)


def test_zip_path_traversal_and_junk(world: World) -> None:
    """Đường dẫn trong ZIP bị bỏ, chỉ giữ tên file; file rác hệ điều hành bị lọc."""
    chapter_id = world.new_chapter()
    content = make_zip(
        [
            ("tap 1/10.jpg", img("green")),
            ("tap 1/2.JPG", img("blue")),
            ("/etc/cron.d/1.png", img(fmt="PNG")),
            ("../../root/x.txt", b"x"),
            ("__MACOSX/._1.jpg", b"rac"),
            ("tap 1/.an.jpg", b"rac"),
            ("tap 1/desktop.ini", b"rac"),
        ]
    )
    res = world.call("POST", f"/chapters/{chapter_id}/upload-zip", files=zip_file(content))
    assert res.status_code == 200, res.text
    assert [p["original_filename"] for p in res.json()] == ["1.png", "2.JPG", "10.jpg"]
    assert all("/" not in world.storage.names[r] for r in world.live_files())
    world.assert_consistent(chapter_id, 3)


def test_zip_entries_with_dot_slash_prefix(world: World) -> None:
    content = make_zip([("./1.jpg", img()), ("./2.jpg", img("blue"))])
    res = world.call("POST", f"/chapters/{world.new_chapter()}/upload-zip", files=zip_file(content))
    assert res.status_code == 200, res.text
    assert len(res.json()) == 2
