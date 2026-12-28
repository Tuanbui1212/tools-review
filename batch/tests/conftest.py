"""Test batch trên PostgreSQL thật (DB test, schema do Alembic của Main tạo), Drive giả lập.

Đổi địa chỉ bằng TEST_DATABASE_URL. Không kết nối được / chưa có bảng (chưa chạy test Main hoặc
`alembic upgrade head` lần nào) thì các test cần DB được bỏ qua.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from crt_shared.file_storage import MemoryStorage
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import Settings
from app.queue import QueueSnapshot
from app.runner import BatchRunner

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://crt:crt@127.0.0.1:5432/crt_test"
)


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    # Test xoá sạch bảng: không bao giờ chạy trên DB không phải DB test
    assert "test" in (make_url(TEST_DATABASE_URL).database or ""), "Tên DB test phải chứa 'test'"
    options = {"connect_timeout": 3, "options": "-c synchronous_commit=off"}  # test nhanh hơn
    engine = create_engine(TEST_DATABASE_URL, connect_args=options)
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Không kết nối được PostgreSQL test: {exc}")
    if not {"batch_runs", "material_files", "projects", "audit_logs"} <= tables:
        pytest.skip("DB test chưa có schema mới: chạy `alembic upgrade head` (hoặc test Main)")
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Session]:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE audit_logs, batch_runs, storage_daily_stats, project_invitations, "
                "project_members, projects, refresh_tokens, users RESTART IDENTITY CASCADE"
            )
        )
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage()


class Env:
    """Tạo dữ liệu mẫu bằng SQL + 1 BatchRunner với Redis / worker giả."""

    def __init__(self, db: Session, engine: Engine, storage: MemoryStorage) -> None:
        self.db, self.engine, self.storage = db, engine, storage
        self.published: list[tuple[str, str]] = []
        self.revoked: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.snapshot: QueueSnapshot | None = QueueSnapshot()
        self.user_id = self.scalar(
            "INSERT INTO users (email, username, password_hash, system_role) "
            "VALUES ('b@example.test', 'batch', 'x', 'root') RETURNING id"
        )
        self.runner = self.new_runner()

    def new_runner(self, storage: Any = None, **settings: Any) -> BatchRunner:
        return BatchRunner(
            Settings(_env_file=None, **settings),
            session_factory=lambda: Session(self.engine, expire_on_commit=False),
            storage=storage if storage is not None else self.storage,
            leader_connect=self.engine.connect,
            publisher=lambda ch, msg: self.published.append((ch, msg)),
            revoke=self.revoked.append,
            send=lambda name, **kw: self.sent.append({"name": name, **kw}),
            inspect=lambda queues: self.snapshot,
        )

    def scalar(self, sql: str, **params: Any) -> Any:
        value = self.db.execute(text(sql), params).scalar()
        self.db.commit()
        return value

    def rows(self, sql: str, **params: Any) -> list[Any]:
        rows = self.db.execute(text(sql), params).all()
        self.db.commit()
        return list(rows)

    def run(self, sql: str, **params: Any) -> None:
        self.db.execute(text(sql), params)
        self.db.commit()

    def count(self, table: str) -> int:
        return self.scalar(f"SELECT count(*) FROM {table}")

    def project(self) -> int:
        pid = self.scalar(
            "INSERT INTO projects (name, owner_id) VALUES ('P', :u) RETURNING id", u=self.user_id
        )
        self.run(
            "INSERT INTO project_members (project_id, user_id, role) VALUES (:p, :u, 'owner')",
            p=pid,
            u=self.user_id,
        )
        self.run(
            "INSERT INTO project_invitations (project_id, invitee_user_id, invited_by)"
            " VALUES (:p, :u, :u)",
            p=pid,
            u=self.user_id,
        )
        self.run(
            "INSERT INTO project_glossaries (project_id, term_source, term_target, category)"
            " VALUES (:p, 'a', 'b', 'general')",
            p=pid,
        )
        self.run("INSERT INTO characters (project_id, name) VALUES (:p, 'Nhân vật 1')", p=pid)
        return pid

    def chapter(self, project_id: int, number: int = 1) -> dict[str, Any]:
        """1 chapter có 1 trang, 1 panel, 1 câu thoại, 1 task + 1 dòng lịch sử, file trên Drive."""
        folder = self.storage.chapter_folder(project_id, number, None)
        page = self.storage.save(b"page-bytes", "p.jpg", "image/jpeg", folder)
        panel = self.storage.save(
            b"panel", "x.jpg", "image/jpeg", self.storage.panels_folder(folder)
        )
        cid = self.scalar(
            "INSERT INTO chapters (project_id, chapter_number, storage_dir, total_pages, status)"
            " VALUES (:p, :n, :d, 1, 'ready') RETURNING id",
            p=project_id,
            n=number,
            d=folder,
        )
        page_id = self.scalar(
            "INSERT INTO chapter_pages (chapter_id, page_number, original_filename, file_path,"
            " file_size_bytes, width, height, mime_type, file_hash)"
            " VALUES (:c, 1, 'p.jpg', :r, 10, 100, 200, 'image/jpeg', 'h') RETURNING id",
            c=cid,
            r=page,
        )
        panel_id = self.scalar(
            "INSERT INTO chapter_panels (chapter_id, chapter_page_id, panel_number,"
            " panel_index_in_page, bbox_x, bbox_y, bbox_width, bbox_height, image_path)"
            " VALUES (:c, :g, 1, 1, 0, 0, 5, 5, :r) RETURNING id",
            c=cid,
            g=page_id,
            r=panel,
        )
        self.run(
            "INSERT INTO panel_dialogues (chapter_id, chapter_page_id, chapter_panel_id,"
            " dialogue_order, bbox_x, bbox_y, bbox_width, bbox_height, source_text, clean_text)"
            " VALUES (:c, :g, :n, 1, 0, 0, 5, 5, 'a', 'a')",
            c=cid,
            g=page_id,
            n=panel_id,
        )
        # Nhân vật và lần xuất hiện trỏ vòng vào nhau (ảnh đại diện), câu thoại trỏ tới người nói
        seen = self.scalar(
            "INSERT INTO character_appearances (chapter_id, chapter_panel_id, character_id,"
            " bbox_x, bbox_y, bbox_width, bbox_height)"
            " SELECT :c, :n, id, 0, 0, 5, 5 FROM characters WHERE project_id = :p RETURNING id",
            c=cid,
            n=panel_id,
            p=project_id,
        )
        self.run(
            "UPDATE characters SET avatar_appearance_id = :a WHERE project_id = :p",
            a=seen,
            p=project_id,
        )
        self.run(
            "UPDATE panel_dialogues SET speaker_character_id ="
            " (SELECT id FROM characters WHERE project_id = :p) WHERE chapter_id = :c",
            p=project_id,
            c=cid,
        )
        self.task(project_id, cid, f"done-{cid}", status="completed")
        self.run(
            "INSERT INTO pipeline_task_events (task_pk, event, source)"
            " SELECT id, 'created', 'main' FROM pipeline_tasks WHERE task_id = :t",
            t=f"done-{cid}",
        )
        return {"id": cid, "folder": folder, "page": page, "panel": panel}

    def task(self, project_id: int, chapter_id: int | None, task_id: str, **fields: Any) -> None:
        now = datetime.now(UTC)
        values = {
            "task_id": task_id,
            "project_id": project_id,
            "chapter_id": chapter_id,
            "task_type": "ai.extract_panels",
            "queue_name": "panel_queue",
            "status": "processing",
            "mode": "async",
            "progress": 40,
            "created_at": now,
            "updated_at": now,
            **fields,
        }
        cols = ", ".join(values)
        marks = ", ".join(f":{k}" for k in values)
        self.run(f"INSERT INTO pipeline_tasks ({cols}) VALUES ({marks})", **values)

    def soft_delete(self, table: str, item_id: int, days: float) -> None:
        self.run(
            f"UPDATE {table} SET deleted_at = now() - make_interval(secs => :s) WHERE id = :i",
            s=days * 86400,
            i=item_id,
        )


@pytest.fixture
def env(db: Session, db_engine: Engine, storage: MemoryStorage) -> Env:
    return Env(db, db_engine, storage)
