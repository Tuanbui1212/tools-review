from collections.abc import Sequence

from sqlalchemy import case, func, or_, select

from app.models.user import User
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    model = User

    def lock(self, user_id: int) -> User | None:
        """Khoá dòng user tới hết transaction và đọc lại dữ liệu mới nhất.

        Mọi thao tác mở / kết thúc phiên phải khoá trước, nếu không 2 request cùng lúc để lại
        token sống ngoài ý muốn (D053). FOR NO KEY UPDATE: không chặn các bảng trỏ tới users.
        """
        return self.db.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )

    def lock_admins(self) -> None:
        """Khoá mọi admin (theo id, tránh deadlock) trước khi đếm admin còn hoạt động."""
        self.db.execute(
            select(User.id)
            .where(User.system_role == "admin")
            .order_by(User.id)
            .with_for_update(key_share=True)
        )

    def get_by_username(self, username: str) -> User | None:
        return self.db.scalar(select(User).where(User.username == username))

    def get_by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(User.email == email))

    def get_by_login(self, identifier: str) -> User | None:
        """Tìm theo username hoặc email (đều lưu dạng chữ thường)."""
        value = identifier.strip().lower()
        return self.db.scalar(select(User).where(or_(User.username == value, User.email == value)))

    @staticmethod
    def _matches(query: str, *, partial_email: bool = True):
        """Tìm không phân biệt hoa thường; % và _ là ký tự thường (autoescape).

        partial_email=False: email phải khớp nguyên vẹn, để không dò được email của
        người khác bằng cách gõ dần từng ký tự.
        """
        text = query.strip()
        by_email = (
            User.email.icontains(text, autoescape=True)
            if partial_email
            else func.lower(User.email) == text.lower()
        )
        return or_(
            User.username.icontains(text, autoescape=True),
            User.display_name.icontains(text, autoescape=True),
            by_email,
        )

    def search(
        self,
        *,
        visible_roles: set[str] | None,
        include_id: int | None,
        system_role: str | None,
        status: str | None,
        query: str | None,
        offset: int,
        limit: int,
    ) -> tuple[Sequence[User], int]:
        """visible_roles=None nghĩa là thấy mọi role; include_id luôn thấy (chính mình)."""
        stmt = select(User)
        if visible_roles is not None:
            condition = User.system_role.in_(visible_roles)
            if include_id is not None:
                condition = or_(condition, User.id == include_id)
            stmt = stmt.where(condition)
        if system_role:
            stmt = stmt.where(User.system_role == system_role)
        if status:
            stmt = stmt.where(User.status == status)
        if query:
            stmt = stmt.where(self._matches(query))
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        items = self.db.scalars(stmt.order_by(User.id).offset(offset).limit(limit)).all()
        return items, total

    def get_stats(
        self,
        *,
        visible_roles: set[str] | None,
        include_id: int | None,
    ) -> tuple[int, int, int]:
        """Trả về (total, active, locked) theo đúng quyền mà actor được xem."""
        stmt = select(
            func.count(User.id).label("total"),
            func.count(case((User.status == "active", User.id))).label("active"),
            func.count(case((User.status == "locked", User.id))).label("locked"),
        )
        if visible_roles is not None:
            condition = User.system_role.in_(visible_roles)
            if include_id is not None:
                condition = or_(condition, User.id == include_id)
            stmt = stmt.where(condition)
        row = self.db.execute(stmt).one()
        return row.total or 0, row.active or 0, row.locked or 0

    def count_active_admins(self, exclude_id: int | None = None) -> int:
        stmt = select(func.count()).where(User.system_role == "admin", User.status == "active")
        if exclude_id is not None:
            stmt = stmt.where(User.id != exclude_id)
        return self.db.scalar(stmt) or 0

    def search_candidates_for_project(
        self,
        project_id: int,
        query: str | None,
        offset: int,
        limit: int,
        *,
        partial_email: bool = True,
    ) -> tuple[Sequence[User], int]:
        from app.models.project import ProjectMember

        member_subquery = select(ProjectMember.user_id).where(
            ProjectMember.project_id == project_id
        )
        stmt = select(User).where(
            User.status == "active",
            User.id.not_in(member_subquery),
        )
        if query and query.strip():
            stmt = stmt.where(self._matches(query, partial_email=partial_email))
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        items = self.db.scalars(
            stmt.order_by(User.username.asc()).offset(offset).limit(limit)
        ).all()
        return items, total
