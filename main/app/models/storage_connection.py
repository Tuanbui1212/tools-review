from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin


class StorageConnection(IdMixin, TimestampMixin, Base):
    """Tài khoản Google Drive admin liên kết trên Web (D079). Mỗi provider 1 dòng.

    Worker và batch đọc bảng này qua crt_shared.drive_credentials.
    """

    __tablename__ = "storage_connections"

    provider: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    refresh_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    account_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    root_folder_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    connected_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
