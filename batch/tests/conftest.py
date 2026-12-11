"""Test batch trên PostgreSQL thật (DB test chung với Main, schema do Alembic của Main tạo).

Đổi địa chỉ bằng TEST_DATABASE_URL. Không kết nối được / chưa có bảng (chưa chạy test Main hoặc
`alembic upgrade head` lần nào) thì các test cần DB được bỏ qua.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from crt_shared.file_storage import MemoryStorage
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.orm import Session

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://crt:crt@127.0.0.1:5432/crt_test"
)


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    engine = create_engine(TEST_DATABASE_URL, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Không kết nối được PostgreSQL test: {exc}")
    if not {"pipeline_tasks", "chapters", "projects"} <= tables:
        pytest.skip("DB test chưa có schema: chạy `alembic upgrade head` (hoặc test Main) trước")
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Session]:
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE project_invitations, project_members, projects, refresh_tokens, users "
                "RESTART IDENTITY CASCADE"
            )
        )
    with Session(db_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def storage() -> MemoryStorage:
    return MemoryStorage()


@pytest.fixture
def project(db: Session) -> int:
    user_id = db.execute(
        text(
            "INSERT INTO users (email, username, password_hash, system_role) "
            "VALUES ('b@example.test', 'batch', 'x', 'root') RETURNING id"
        )
    ).scalar_one()
    project_id = db.execute(
        text("INSERT INTO projects (name, owner_id) VALUES ('P', :u) RETURNING id"), {"u": user_id}
    ).scalar_one()
    db.commit()
    return project_id
