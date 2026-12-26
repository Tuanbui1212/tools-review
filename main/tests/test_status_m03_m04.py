"""Ma trận mã trạng thái HTTP của M03 (chapter, trang ảnh, upload, link ảnh).

Mỗi API được gọi với mọi vai trò và mọi kiểu dữ liệu sai có thể gặp; lỗi nào cũng phải có thân
{"error": {"code", "message", "details"}} và không để lại dữ liệu dở / file mồ côi.
Upload: test_status_m03_m04_upload.py; task, WebSocket: ..._tasks.py; chạy đua: ..._races.py.

Khác các file test cũ: mỗi request dùng một DB session riêng (như khi chạy thật), nên lỗi do session
dùng lại dữ liệu cũ cũng bị phát hiện.
"""

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.session import get_db
from app.integrations.file_storage import (
    MemoryStorage,
    StorageUnavailableError,
    UnconfiguredStorage,
)
from app.main import app
from app.models.chapter import Chapter, ChapterPage
from app.models.material_file import MaterialFile
from app.models.pipeline_task import PipelineTask
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.repositories.chapter_page_repository import ChapterPageRepository
from app.repositories.user_repository import UserRepository
from app.services import image_ingest_service
from app.services import pipeline_task_service as pts
from app.services.chapter_service import ChapterService

API = "/api/v1"
HUGE = 10**30  # vượt BIGINT của PostgreSQL
ROLES_OK = ("admin", "root", "owner", "member")
ROLES_HIDDEN = ("root2", "outsider")


# --------------------------------------------------------------------------- dữ liệu mẫu


def img(color: str = "red", fmt: str = "JPEG", size: tuple[int, int] = (60, 80)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def make_zip(items: list[tuple[str, bytes]], method: int = zipfile.ZIP_STORED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as zf:
        for name, content in items:
            zf.writestr(name, content)
    return buf.getvalue()


def image_files(*items: tuple[str, bytes]) -> list:
    return [("files", (name, content, "image/jpeg")) for name, content in items]


def zip_file(content: bytes) -> dict:
    return {"file": ("chap.zip", content, "application/zip")}


def check_error(res, status: int, code: str | None = None) -> dict:
    """Đúng mã HTTP và đúng định dạng lỗi chung."""
    assert res.status_code == status, res.text[:500]
    body = res.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details"}
    assert isinstance(error["code"], str) and error["code"]
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], dict)
    if code is not None:
        assert error["code"] == code, error
    return error


# --------------------------------------------------------------------------- môi trường test


@dataclass
class World:
    """1 dự án của `owner` (do `root` tạo tài khoản), có `member`; `outsider`, `root2` ở ngoài."""

    engine: Engine
    client: TestClient
    storage: MemoryStorage
    users: dict[str, int] = field(default_factory=dict)
    headers: dict[str, dict] = field(default_factory=dict)
    project_id: int = 0
    counter: int = 0

    @property
    def h(self) -> dict:
        return self.headers["owner"]

    def session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    def call(self, method: str, path: str, role: str | None = "owner", **kwargs):
        headers = self.headers[role] if role else {}
        return self.client.request(method, API + path, headers=headers, **kwargs)

    def new_chapter(self, pages: int = 0, number: int | None = None) -> int:
        self.counter += 1
        res = self.call(
            "POST",
            f"/projects/{self.project_id}/chapters",
            json={"chapter_number": number or 100 + self.counter},
        )
        assert res.status_code == 201, res.text
        chapter_id = res.json()["id"]
        if pages:
            self.upload(chapter_id, pages)
        return chapter_id

    def upload(self, chapter_id: int, pages: int) -> list[dict]:
        colors = ["blue", "green", "yellow", "purple", "orange"]
        res = self.call(
            "POST",
            f"/chapters/{chapter_id}/upload-images",
            files=image_files(*[(f"{i}.jpg", img(colors[i % 5])) for i in range(1, pages + 1)]),
        )
        assert res.status_code == 200, res.text
        return res.json()

    def pages(self, chapter_id: int) -> list[dict]:
        res = self.call("GET", f"/chapters/{chapter_id}/pages")
        assert res.status_code == 200, res.text
        return res.json()

    def add_task(
        self,
        chapter_id: int | None,
        status: str = "processing",
        task_type: str = "ai.extract_panels",
    ) -> str:
        self.counter += 1
        task_id = f"task-{self.counter}"
        with self.session() as db:
            db.add(
                PipelineTask(
                    task_id=task_id,
                    project_id=self.project_id,
                    chapter_id=chapter_id,
                    task_type=task_type,
                    queue_name="panel_queue",
                    status=status,
                    progress=40,
                )
            )
            db.commit()
        return task_id

    def set_project_archived(self) -> None:
        with self.session() as db:
            db.execute(
                update(Project).where(Project.id == self.project_id).values(deleted_at=func.now())
            )
            db.commit()

    def live_files(self) -> set[str]:
        return {r for r in self.storage.files if self.storage.is_live(r)}

    def assert_consistent(self, chapter_id: int, pages: int) -> None:
        """Số trang liên tục 1..N, total_pages khớp, mỗi file sống có đúng 1 trang trỏ tới."""
        with self.session() as db:
            rows = db.scalars(
                select(ChapterPage)
                .where(ChapterPage.chapter_id == chapter_id)
                .order_by(ChapterPage.page_number)
            ).all()
            chapter = db.get(Chapter, chapter_id)
            assert [r.page_number for r in rows] == list(range(1, pages + 1))
            assert chapter.total_pages == pages
            all_refs = set(db.scalars(select(ChapterPage.file_path)).all())
        assert self.live_files() == all_refs


def build_world(client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    storage = MemoryStorage()
    for target in (
        "app.services.image_ingest_service.get_file_storage",
        "app.services.storage_cleanup_service.get_file_storage",
        "app.services.pipeline_task_service.get_file_storage",
    ):
        monkeypatch.setattr(target, lambda: storage)
    # Không bắn tiến độ lên Redis thật (WebSocket dev có thể đang nghe cùng tên kênh)
    monkeypatch.setattr(pts.PipelineTaskService, "_publish_event", lambda self, task: None)
    monkeypatch.setattr(pts, "redis_publisher", lambda url: lambda channel, message: None)

    def per_request_session() -> Iterator[Session]:
        with Session(engine, autoflush=False, expire_on_commit=False) as db:
            yield db

    app.dependency_overrides[get_db] = per_request_session
    world = World(engine, client, storage)
    roles = {
        "admin": "admin",
        "root": "root",
        "root2": "root",
        "owner": "sub",
        "member": "sub",
        "outsider": "sub",
    }
    with world.session() as db:
        for name, role in roles.items():
            user = User(
                email=f"{name}@example.com",
                username=name,
                password_hash="x",
                system_role=role,
                status="active",
                failed_login_count=0,
                session_version_web=0,
                session_version_app=0,
                created_by=world.users.get("root") if name == "owner" else None,
            )
            db.add(user)
            db.commit()
            world.users[name] = user.id
            token = create_access_token(user.id, role, "web", 0)
            world.headers[name] = {"Authorization": f"Bearer {token}"}
        project = Project(
            name="Ma trận",
            comic_type="manga",
            reading_direction="rtl",
            owner_id=world.users["owner"],
        )
        db.add(project)
        db.flush()
        for name in ("owner", "member"):
            db.add(ProjectMember(project_id=project.id, user_id=world.users[name], role=name))
        db.commit()
        world.project_id = project.id
    return world


@pytest.fixture
def world(client: TestClient, db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(client, db_engine, monkeypatch)


# --------------------------------------------------------------------------- danh sách API


@dataclass(frozen=True)
class Target:
    """Các mã số dùng để ghép đường dẫn khi gọi 1 API."""

    project: object
    chapter: object
    page: object = 1
    page_ids: tuple = (1,)


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str
    ok: int
    write: bool = False
    needs_pages: int = 0

    def call(self, world: World, target: Target, role: str | None = "owner"):
        path = self.path.format(p=target.project, c=target.chapter, g=target.page)
        kwargs: dict = {}
        if self.path.endswith("upload-images"):
            kwargs["files"] = image_files(("n.jpg", img("black")))
        elif self.path.endswith("upload-zip"):
            kwargs["files"] = zip_file(make_zip([("n.jpg", img("black"))]))
        elif self.path.endswith("reorder"):
            kwargs["json"] = {"page_ids": list(target.page_ids)}
        elif self.method == "POST":
            world.counter += 1
            kwargs["json"] = {"chapter_number": 5000 + world.counter}
        elif self.method == "PATCH":
            kwargs["json"] = {"title": "Tên mới"}
        return world.call(self.method, path, role, **kwargs)


ENDPOINTS = {
    "list_chapters": Endpoint("GET", "/projects/{p}/chapters", 200),
    "create_chapter": Endpoint("POST", "/projects/{p}/chapters", 201, write=True),
    "get_chapter": Endpoint("GET", "/chapters/{c}", 200),
    "update_chapter": Endpoint("PATCH", "/chapters/{c}", 200, write=True),
    "delete_chapter": Endpoint("DELETE", "/chapters/{c}", 204, write=True),
    "upload_images": Endpoint("POST", "/chapters/{c}/upload-images", 200, write=True),
    "upload_zip": Endpoint("POST", "/chapters/{c}/upload-zip", 200, write=True),
    "list_pages": Endpoint("GET", "/chapters/{c}/pages", 200),
    "reorder": Endpoint("PUT", "/chapters/{c}/pages/reorder", 200, write=True, needs_pages=2),
    "delete_page": Endpoint("DELETE", "/chapters/{c}/pages/{g}", 204, write=True, needs_pages=2),
    "clear_pages": Endpoint("DELETE", "/chapters/{c}/pages", 204, write=True),
    "page_file": Endpoint("GET", "/chapters/{c}/pages/{g}/file", 200, needs_pages=1),
}
CHAPTER_ENDPOINTS = [n for n, e in ENDPOINTS.items() if "{c}" in e.path]


def fresh_target(world: World, endpoint: Endpoint) -> Target:
    chapter_id = world.new_chapter()
    ids = [p["id"] for p in world.upload(chapter_id, 2)] if endpoint.needs_pages else [1]
    return Target(world.project_id, chapter_id, ids[0], tuple(reversed(ids)))


# --------------------------------------------------------------------------- 200/401/403/404 quyền


@pytest.mark.parametrize("name", ENDPOINTS)
def test_every_role(world: World, name: str) -> None:
    endpoint = ENDPOINTS[name]
    for role in ROLES_OK:
        res = endpoint.call(world, fresh_target(world, endpoint), role)
        if name == "delete_chapter" and role == "member":
            check_error(res, 403, "forbidden")
        else:
            assert res.status_code == endpoint.ok, f"{role}: {res.text[:300]}"

    target = fresh_target(world, endpoint)
    for role in ROLES_HIDDEN:  # không lộ sự tồn tại của dự án
        code = "chapter_not_found" if "{c}" in endpoint.path else "project_not_found"
        check_error(endpoint.call(world, target, role), 404, code)

    anonymous = endpoint.call(world, target, None)
    code = "media_link_expired" if name == "page_file" else "not_authenticated"
    check_error(anonymous, 401, code)
    assert anonymous.headers["www-authenticate"] == "Bearer"
    world.headers["bad"] = {"Authorization": "Bearer khong-phai-token"}
    check_error(endpoint.call(world, target, "bad"), 401, "invalid_token")


def test_locked_user_and_replaced_session_are_rejected(world: World) -> None:
    path = f"/projects/{world.project_id}/chapters"
    with world.session() as db:
        db.get(User, world.users["member"]).status = "locked"
        db.get(User, world.users["owner"]).session_version_web = 3
        db.commit()
    check_error(world.call("GET", path, "member"), 401, "invalid_token")
    check_error(world.call("GET", path, "owner"), 401, "session_replaced")


# ---------------------------------------------------------------- 404 / 405 / 422 đường dẫn


@pytest.mark.parametrize("name", ENDPOINTS)
def test_missing_ids(world: World, name: str) -> None:
    endpoint = ENDPOINTS[name]
    code = "chapter_not_found" if "{c}" in endpoint.path else "project_not_found"
    for bad_id in (0, -1, 999_999, 2**63 - 1):
        check_error(endpoint.call(world, Target(bad_id, bad_id)), 404, code)
    for bad_id in ("abc", "1.5", "%00"):
        check_error(endpoint.call(world, Target(bad_id, bad_id)), 422, "validation_error")


@pytest.mark.parametrize("name", ENDPOINTS)
def test_huge_ids(world: World, name: str) -> None:
    res = ENDPOINTS[name].call(world, Target(HUGE, HUGE))
    check_error(res, 404 if res.status_code == 404 else 422)


@pytest.mark.parametrize("name", CHAPTER_ENDPOINTS)
def test_soft_deleted_chapter_is_gone(world: World, name: str) -> None:
    endpoint = ENDPOINTS[name]
    target = fresh_target(world, endpoint)
    assert world.call("DELETE", f"/chapters/{target.chapter}").status_code == 204
    check_error(endpoint.call(world, target), 404, "chapter_not_found")
    # Admin cũng không thấy chapter đã xoá
    check_error(endpoint.call(world, target, "admin"), 404, "chapter_not_found")


@pytest.mark.parametrize("name", ENDPOINTS)
def test_archived_project_is_view_only(world: World, name: str) -> None:
    endpoint = ENDPOINTS[name]
    target = fresh_target(world, endpoint)
    before = world.live_files()
    world.set_project_archived()
    res = endpoint.call(world, target)
    if endpoint.write:
        check_error(res, 409, "project_archived")
    else:
        assert res.status_code == endpoint.ok, res.text
    assert world.live_files() == before


def test_page_of_another_chapter(world: World) -> None:
    mine, other = world.new_chapter(pages=1), world.new_chapter(pages=2)
    foreign = world.pages(other)[0]["id"]
    for page_id in (foreign, 0, -5, 999_999):
        path = f"/chapters/{mine}/pages/{page_id}"
        check_error(world.call("DELETE", path), 404, "page_not_found")
        check_error(world.call("GET", f"{path}/file"), 404, "page_not_found")
    ids = [world.pages(mine)[0]["id"], foreign]
    res = world.call("PUT", f"/chapters/{mine}/pages/reorder", json={"page_ids": ids})
    check_error(res, 400, "invalid_page_ids")
    assert len(world.pages(other)) == 2


@pytest.mark.parametrize(("method", "suffix"), [("DELETE", ""), ("GET", "/file")])
def test_huge_page_id(world: World, method: str, suffix: str) -> None:
    res = world.call(method, f"/chapters/{world.new_chapter()}/pages/{HUGE}{suffix}")
    check_error(res, 404 if res.status_code == 404 else 422)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "/projects/1/chapters"),
        ("DELETE", "/projects/1/chapters"),
        ("POST", "/chapters/1"),
        ("PUT", "/chapters/1"),
        ("GET", "/chapters/1/upload-images"),
        ("PUT", "/chapters/1/upload-zip"),
        ("POST", "/chapters/1/pages"),
        ("POST", "/chapters/1/pages/reorder"),
        ("PATCH", "/chapters/1/pages/1"),
        ("POST", "/chapters/1/pages/1/file"),
    ],
)
def test_wrong_method(world: World, method: str, path: str) -> None:
    check_error(world.call(method, path), 405, "method_not_allowed")


# --------------------------------------------------------------------------- tạo / sửa chapter


@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        None,
        {"chapter_number": 0},
        {"chapter_number": -1},
        {"chapter_number": 1.5},
        {"chapter_number": "một"},
        {"chapter_number": None},
        {"chapter_number": [1]},
        {"chapter_number": 7, "title": "x" * 256},
        {"chapter_number": 7, "title": 5},
        {"chapter_number": 2**31},
        {"chapter_number": HUGE},
        pytest.param({"chapter_number": 7, "title": "a\0b"}),
    ],
)
def test_create_chapter_bad_body(world: World, body) -> None:
    folders = len(world.storage.nodes)
    path = f"/projects/{world.project_id}/chapters"
    check_error(world.call("POST", path, json=body), 422)
    assert world.call("GET", path).json() == {"items": [], "total": 0}
    assert len(world.storage.nodes) == folders


@pytest.mark.parametrize(
    "body",
    [
        {"chapter_number": 0},
        {"title": "x" * 256},
        {"status": "khac"},
        {"status": 1},
        [],
        {"chapter_number": 2**31},
        {"title": "a\0"},
    ],
)
def test_update_chapter_bad_body(world: World, body) -> None:
    chapter_id = world.new_chapter(number=3)
    before = world.call("GET", f"/chapters/{chapter_id}").json()
    check_error(world.call("PATCH", f"/chapters/{chapter_id}", json=body), 422)
    assert world.call("GET", f"/chapters/{chapter_id}").json() == before


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{hong",
        b"\xff\xfe",
        b'{"chapter_number": NaN}',
        b'{"chapter_number": 1e400}',
        pytest.param(
            b'{"chapter_number": 7, "title": "\\ud800"}',
        ),
    ],
)
def test_create_chapter_bad_json(world: World, raw: bytes) -> None:
    headers = {**world.h, "Content-Type": "application/json"}
    res = world.client.post(
        f"{API}/projects/{world.project_id}/chapters", content=raw, headers=headers
    )
    check_error(res, 422, "validation_error")


def test_chapter_limits_and_duplicate_number(world: World) -> None:
    path = f"/projects/{world.project_id}/chapters"
    title = "Tập ợ 😀 <script>'; DROP TABLE chapters;--".ljust(255, "x")
    res = world.call("POST", path, json={"chapter_number": 2**31 - 1, "title": title})
    assert res.status_code == 201 and res.json()["title"] == title
    folders = len(world.storage.nodes)
    res = world.call("POST", path, json={"chapter_number": 2**31 - 1})
    check_error(res, 409, "chapter_number_exists")
    assert len(world.storage.nodes) == folders  # không tạo thêm thư mục Drive

    other = world.new_chapter(number=5)
    res = world.call("PATCH", f"/chapters/{other}", json={"chapter_number": 2**31 - 1})
    check_error(res, 409, "chapter_number_exists")
    assert world.call("GET", f"/chapters/{other}").json()["chapter_number"] == 5
    # Đổi về chính số của nó: không phải trùng
    res = world.call("PATCH", f"/chapters/{other}", json={"chapter_number": 5, "title": ""})
    assert res.status_code == 200 and res.json()["title"] == ""


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("page=0", 422),
        ("page=-1", 422),
        ("page=x", 422),
        ("page_size=0", 422),
        ("page_size=101", 422),
        ("page=1&page_size=100", 200),
        ("page=999999", 200),
        ("status=khong-co", 200),
        ("status=draft", 200),
        pytest.param(f"page={2**63}", 422),
        pytest.param("status=%00", 422),
    ],
)
def test_list_chapters_query(world: World, query: str, status: int) -> None:
    world.new_chapter()
    res = world.call("GET", f"/projects/{world.project_id}/chapters?{query}")
    if status != 200:
        check_error(res, status)
        return
    assert res.status_code == 200, res.text
    assert res.json()["total"] == (0 if "khong-co" in query else 1)
    assert len(res.json()["items"]) == (0 if "khong-co" in query or "999999" in query else 1)


# --------------------------------------------------------------------------- sắp xếp / xoá trang


def test_reorder_bad_lists(world: World) -> None:
    chapter_id = world.new_chapter(pages=3)
    a, b, c = (p["id"] for p in world.pages(chapter_id))
    path = f"/chapters/{chapter_id}/pages/reorder"
    for body in ({}, {"page_ids": []}, {"page_ids": "x"}, {"page_ids": ["x"]}, {"page_ids": None}):
        check_error(world.call("PUT", path, json=body), 422, "validation_error")
    for ids in ([a], [a, a, a], [a, b, c, 999_999], [a, b, HUGE], [-1, b, c]):
        check_error(world.call("PUT", path, json={"page_ids": ids}), 400, "invalid_page_ids")
    assert [p["id"] for p in world.pages(chapter_id)] == [a, b, c]

    # Danh sách cũ: người khác vừa xoá 1 trang -> từ chối, không đổi thứ tự
    assert world.call("DELETE", f"/chapters/{chapter_id}/pages/{b}").status_code == 204
    res = world.call("PUT", path, json={"page_ids": [c, b, a]})
    check_error(res, 400, "invalid_page_ids")
    assert [p["id"] for p in world.pages(chapter_id)] == [a, c]
    world.assert_consistent(chapter_id, 2)


def test_reorder_with_repeated_id(world: World) -> None:
    chapter_id = world.new_chapter(pages=2)
    a, b = (p["id"] for p in world.pages(chapter_id))
    path = f"/chapters/{chapter_id}/pages/reorder"
    res = world.call("PUT", path, json={"page_ids": [a, b, a]})
    assert [p["page_number"] for p in world.pages(chapter_id)] == [1, 2]
    check_error(res, res.status_code if res.status_code in (400, 422) else 400)


def test_delete_and_clear_pages(world: World) -> None:
    chapter_id = world.new_chapter(pages=3)
    middle = world.pages(chapter_id)[1]["id"]
    path = f"/chapters/{chapter_id}/pages"
    assert world.call("DELETE", f"{path}/{middle}").status_code == 204
    world.assert_consistent(chapter_id, 2)
    check_error(world.call("DELETE", f"{path}/{middle}"), 404, "page_not_found")
    for _ in range(2):  # xoá lần 2 khi đã trống vẫn 204
        res = world.call("DELETE", path)
        assert res.status_code == 204 and res.content == b""
    world.assert_consistent(chapter_id, 0)
    assert world.call("GET", f"/chapters/{chapter_id}").json()["status"] == "draft"


# --------------------------------------------------------------------------- 409 chapter_busy


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_busy_chapter_blocks_every_write(world: World, status: str) -> None:
    chapter_id = world.new_chapter(pages=2)
    ids = tuple(p["id"] for p in world.pages(chapter_id))
    task_id = world.add_task(chapter_id, status)
    target = Target(world.project_id, chapter_id, ids[0], ids)
    for name in ("upload_images", "upload_zip", "reorder", "delete_page", "clear_pages"):
        error = check_error(ENDPOINTS[name].call(world, target), 409, "chapter_busy")
        assert error["details"]["task_id"] == task_id
    check_error(ENDPOINTS["delete_chapter"].call(world, target), 409, "chapter_busy")
    for name in ("get_chapter", "list_pages", "page_file"):  # xem vẫn được
        assert ENDPOINTS[name].call(world, target).status_code == 200
    world.assert_consistent(chapter_id, 2)


# --------------------------------------------------------------------------- link ảnh có chữ ký


def test_signed_link_tampering(world: World) -> None:
    chapter_id = world.new_chapter(pages=2)
    first, second = world.pages(chapter_id)
    path, query = first["file_url"].split("?")
    params = dict(parse_qsl(query))
    assert world.client.get(first["file_url"]).status_code == 200

    def changed(**kwargs) -> str:
        return f"{path}?{urlencode({**params, **kwargs})}"

    bad_links = [
        path,
        changed(sig="abc"),
        changed(sig=""),
        changed(exp=int(params["exp"]) + 3600),
        changed(exp="9" * 5000),
        changed(exp="abc"),
        changed(v="khac"),
        changed(v="\0"),
        changed(u=world.users["admin"]),
        changed(u=HUGE),
        first["file_url"].replace(f"/{first['id']}/file", f"/{second['id']}/file"),
    ]
    for link in bad_links:
        check_error(world.client.get(link), 401, "media_link_expired")
    # Header Bearer vẫn dùng được dù chữ ký sai
    assert world.client.get(changed(sig="abc"), headers=world.h).status_code == 200


def test_signed_link_with_non_ascii_signature(world: World) -> None:
    page = world.pages(world.new_chapter(pages=1))[0]
    link = page["file_url"].split("&sig=")[0] + "&sig=%C3%A9"
    check_error(world.client.get(link), 401, "media_link_expired")


# --------------------------------------------------------------------------- 500 / 503


def test_drive_fails_in_the_middle_of_an_upload(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapter_id = world.new_chapter(pages=1)
    real_save = world.storage.save
    broken = {"on": True}

    def flaky(content, filename, mime_type, folder):
        if broken["on"] and filename.startswith("page_0003"):
            raise StorageUnavailableError("storage_unavailable", "Google Drive mất kết nối")
        return real_save(content, filename, mime_type, folder)

    monkeypatch.setattr(world.storage, "save", flaky)
    photos = [("1.jpg", img("black")), ("2.jpg", img("white")), ("3.jpg", img("pink"))]
    path = f"/chapters/{chapter_id}"
    res = world.call("POST", f"{path}/upload-images", files=image_files(*photos))
    check_error(res, 503, "storage_unavailable")
    world.assert_consistent(chapter_id, 1)
    res = world.call("POST", f"{path}/upload-zip", files=zip_file(make_zip(photos)))
    check_error(res, 503, "storage_unavailable")
    world.assert_consistent(chapter_id, 1)

    broken["on"] = False  # Drive có lại: tải lại được, số trang nối tiếp
    assert (
        world.call("POST", f"{path}/upload-images", files=image_files(*photos)).status_code == 200
    )
    world.assert_consistent(chapter_id, 4)


def test_database_lost_while_saving_pages(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    chapter_id = world.new_chapter(pages=1)
    real = ChapterPageRepository.add_pages_bulk

    def lost(self, chapter, pages):
        for page in pages:
            self.db.add(page)
        self.db.flush()
        raise OperationalError("COMMIT", {}, ConnectionResetError("server closed the connection"))

    monkeypatch.setattr(ChapterPageRepository, "add_pages_bulk", lost)
    path = f"/chapters/{chapter_id}/upload-images"
    res = world.call("POST", path, files=image_files(("a.jpg", img())))
    check_error(res, 503, "database_unavailable")
    assert res.headers["retry-after"] == "30"
    monkeypatch.setattr(ChapterPageRepository, "add_pages_bulk", real)
    world.assert_consistent(chapter_id, 1)
    with world.session() as db:
        assert db.scalar(select(func.count()).select_from(MaterialFile)) == 1


def test_connection_pool_exhausted(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def exhausted(*_a, **_k):
        raise PoolTimeoutError("QueuePool limit of size 5 overflow 10 reached")

    monkeypatch.setattr(UserRepository, "get", exhausted)
    res = world.call("GET", f"/projects/{world.project_id}/chapters")
    check_error(res, 503, "database_unavailable")


def test_drive_not_configured(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    chapter_id = world.new_chapter(pages=2)
    page = world.pages(chapter_id)[0]
    monkeypatch.setattr(
        image_ingest_service, "get_file_storage", lambda: UnconfiguredStorage("test")
    )
    # Tạo / xem / sửa thông tin chapter không cần Drive
    empty = world.new_chapter()
    assert world.call("GET", f"/chapters/{chapter_id}/pages").status_code == 200
    assert world.call("PATCH", f"/chapters/{empty}", json={"chapter_number": 77}).status_code == 200
    for suffix, files in (
        ("upload-images", image_files(("a.jpg", img()))),
        ("upload-zip", zip_file(make_zip([("a.jpg", img())]))),
    ):
        res = world.call("POST", f"/chapters/{empty}/{suffix}", files=files)
        check_error(res, 503, "storage_not_configured")
        assert world.pages(empty) == []
    assert world.client.get(page["file_url"]).status_code in (404, 503)
    # Xoá vẫn được, file ở lại Drive cho batch dọn
    assert world.call("DELETE", f"/chapters/{chapter_id}/pages/{page['id']}").status_code == 204
    assert world.call("DELETE", f"/chapters/{chapter_id}").status_code == 204


def test_view_image_when_drive_fails(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    page = world.pages(world.new_chapter(pages=1))[0]

    def down(ref):
        raise StorageUnavailableError("storage_unavailable", "Google Drive quá tải")

    real = world.storage.read
    monkeypatch.setattr(world.storage, "read", down)
    check_error(world.client.get(page["file_url"]), 503, "storage_unavailable")
    monkeypatch.setattr(world.storage, "read", real)
    world.storage.files.clear()  # file bị xoá thẳng trên Drive
    check_error(world.client.get(page["file_url"]), 404, "page_file_not_found")


def test_delete_when_drive_is_down_still_finishes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapter_id = world.new_chapter(pages=2)
    page_id = world.pages(chapter_id)[0]["id"]

    def down(ref, reason):
        raise StorageUnavailableError("storage_unavailable", "Google Drive mất kết nối")

    monkeypatch.setattr(world.storage, "trash", down)
    assert world.call("DELETE", f"/chapters/{chapter_id}/pages/{page_id}").status_code == 204
    assert [p["page_number"] for p in world.pages(chapter_id)] == [1]
    assert world.call("DELETE", f"/chapters/{chapter_id}/pages").status_code == 204
    assert world.call("DELETE", f"/chapters/{chapter_id}").status_code == 204
    check_error(world.call("GET", f"/chapters/{chapter_id}"), 404, "chapter_not_found")


def test_unexpected_error_uses_common_body(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*_a, **_k):
        raise RuntimeError("chi tiết nội bộ")

    monkeypatch.setattr(ChapterService, "list_chapters", crash)
    res = world.call("GET", f"/projects/{world.project_id}/chapters")
    error = check_error(res, 500, "internal_error")
    assert error["details"]["request_id"] == res.headers["x-request-id"]
    assert "nội bộ" not in res.text


# --------------------------------------------------------------------------- thư mục trên Drive


def _chapter_folders(world: World) -> list[str]:
    return [
        ref
        for ref, node in world.storage.nodes.items()
        if node.is_folder and node.name.startswith("Chapter_") and not world.storage.is_trashed(ref)
    ]


def test_deleted_chapter_folder_goes_to_trash_and_can_come_back(world: World) -> None:
    chapter_id = world.new_chapter(pages=2, number=9)
    with world.session() as db:
        folder = db.get(Chapter, chapter_id).storage_dir
    origin, files = world.storage.parent_of(folder), world.live_files()
    assert world.call("DELETE", f"/chapters/{chapter_id}").status_code == 204
    assert world.live_files() == set() and world.storage.is_trashed(folder)
    (item,) = world.storage.list_trash()
    assert item.ref == folder and item.reason == f"chapter_deleted:{chapter_id}"
    assert item.trashed_at is not None

    # Chapter mới cùng số: thư mục mới, không đụng thư mục cũ
    again = world.new_chapter(pages=1, number=9)
    with world.session() as db:
        assert db.get(Chapter, again).storage_dir != folder
    world.storage.restore(folder)
    assert world.storage.parent_of(folder) == origin and files <= world.live_files()


def test_renumber_conflict_found_by_database(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.new_chapter(number=2)
    chapter_id = world.new_chapter(number=1)
    monkeypatch.setattr(ChapterService, "_ensure_number_free", lambda *a, **k: None)
    res = world.call("PATCH", f"/chapters/{chapter_id}", json={"chapter_number": 2})
    check_error(res, 409)


def test_failed_renumber_keeps_drive_folder_name(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.new_chapter(number=2)
    chapter_id = world.new_chapter(number=1)
    # Người khác tạo chapter 2 ngay sau bước kiểm tra trùng
    monkeypatch.setattr(ChapterService, "_ensure_number_free", lambda *a, **k: None)
    world.call("PATCH", f"/chapters/{chapter_id}", json={"chapter_number": 2})
    with world.session() as db:
        chapter = db.get(Chapter, chapter_id)
        assert chapter.chapter_number == 1
        assert world.storage.nodes[chapter.storage_dir].name == "Chapter_1"


def test_rejected_upload_leaves_no_orphan_folder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    chapter_id = world.new_chapter()
    with world.session() as db:  # lúc tạo chapter Drive lỗi nên chưa có thư mục
        db.execute(update(Chapter).values(storage_dir=None))
        db.commit()
    before = len(_chapter_folders(world))
    for _ in range(3):
        res = world.call(
            "POST", f"/chapters/{chapter_id}/upload-images", files=image_files(("a.jpg", b"rac"))
        )
        check_error(res, 400, "invalid_upload")
    assert len(_chapter_folders(world)) == before
