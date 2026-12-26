"""BT-03 được xoá nhật ký hoạt động quá hạn (D087)

Revision ID: 0019_audit_retention
Revises: 0018_audit_logs
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019_audit_retention"
down_revision: str | None = "0018_audit_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Vẫn cấm sửa. Chỉ xoá được dòng quá 90 ngày, trong transaction mà BT-03 đã bật cờ:
    # lệnh DELETE gõ nhầm hoặc cấu hình sai không làm mất nhật ký gần đây.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE'
                AND current_setting('crt.audit_purge', true) = 'BT-03'
                AND OLD.created_at < now() - interval '90 days'
            THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'audit_logs chỉ được thêm, không sửa / xoá';
        END $$
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs chỉ được thêm, không sửa / xoá';
        END $$
        """
    )
