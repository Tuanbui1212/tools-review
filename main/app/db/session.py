from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

engine = create_engine(
    get_settings().database_url,
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


# Kết nối riêng để ghi nhật ký hoạt động (app.core.audit): không giành kết nối với request đang
# chạy, và bỏ cuộc nhanh khi DB lỗi vì mất 1 dòng log vẫn hơn làm chậm người dùng.
audit_engine = create_engine(
    get_settings().database_url,
    pool_pre_ping=True,
    pool_size=3,
    max_overflow=7,
    pool_timeout=3,
    connect_args={"connect_timeout": 2, "options": "-c statement_timeout=3000"},
)
AuditSessionLocal = sessionmaker(bind=audit_engine)
