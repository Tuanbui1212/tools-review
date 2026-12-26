"""Hai request cùng lúc ở M01–M02: đăng nhập, làm mới token, khoá, mời, chuyển owner, từ điển.

Mỗi request có phiên DB riêng. `Meet` giữ 2 luồng ở đúng khe hở "đã đọc, chưa ghi"; nếu code khoá
dòng (FOR UPDATE) thì luồng sau không tới được chỗ hẹn, luồng đầu tự đi tiếp sau WAIT giây.
"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from argon2 import PasswordHasher
from conftest import DEFAULT_PASSWORD, auth
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.core import security
from app.db.session import get_db
from app.main import app
from app.models.project import Project, ProjectInvitation, ProjectMember
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.project_glossary_repository import ProjectGlossaryRepository
from app.repositories.project_invitation_repository import ProjectInvitationRepository
from app.repositories.project_member_repository import ProjectMemberRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.services import auth_service

V1 = "/api/v1"
WAIT = 2


@pytest.fixture(autouse=True)
def _fast_hash(monkeypatch):
    cheap = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(security, "_hasher", cheap)


@pytest.fixture
def client(db_engine, db_session):
    maker = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    def per_request():
        with maker() as db:
            yield db

    app.dependency_overrides[get_db] = per_request
    yield TestClient(app)
    app.dependency_overrides.clear()


class Meet:
    """Điểm hẹn của 2 luồng, chỉ dùng một lần."""

    def __init__(self) -> None:
        self.barrier = threading.Barrier(2)

    def __call__(self) -> None:
        try:
            self.barrier.wait(timeout=WAIT)
        except threading.BrokenBarrierError:
            pass


def meet_after(monkeypatch, target, name: str, when=lambda *a, **k: True) -> None:
    """Hai luồng cùng gọi xong target.name rồi mới được chạy tiếp."""
    meet = Meet()
    original = getattr(target, name)

    def wrapper(*args, **kwargs):
        result = original(*args, **kwargs)
        if when(*args, **kwargs):
            meet()
        return result

    monkeypatch.setattr(target, name, wrapper)


def together(*calls) -> list:
    with ThreadPoolExecutor(len(calls)) as pool:
        return [f.result(timeout=30) for f in [pool.submit(c) for c in calls]]


def codes(responses) -> list[int]:
    return sorted(r.status_code for r in responses)


def new_project(client, headers) -> int:
    res = client.post(f"{V1}/projects", json={"name": "Truyện"}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def live_tokens(db_session, user_id: int) -> int:
    db_session.expire_all()
    rows = db_session.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)
        )
    )
    return len(rows.all())


# ============================================================== đăng nhập / token


def test_parallel_logins_leave_one_session(client, make_user, db_session, monkeypatch) -> None:
    """D053: 1 phiên Web / tài khoản, kể cả khi 2 máy đăng nhập cùng lúc."""
    user = make_user("alice")
    meet_after(monkeypatch, auth_service, "verify_password")
    body = {"identifier": "alice", "password": DEFAULT_PASSWORD}
    results = together(*[lambda: client.post(f"{V1}/auth/login", json=body)] * 2)
    assert codes(results) == [200, 200]
    assert live_tokens(db_session, user.id) == 1
    alive = [client.get(f"{V1}/auth/me", headers=auth(r.json())).status_code for r in results]
    assert sorted(alive) == [200, 401]


def test_parallel_wrong_passwords_are_all_counted(
    client, make_user, db_session, monkeypatch
) -> None:
    user = make_user("alice")
    meet_after(monkeypatch, auth_service, "verify_password")
    body = {"identifier": "alice", "password": "sai"}
    results = together(*[lambda: client.post(f"{V1}/auth/login", json=body)] * 2)
    assert codes(results) == [401, 401]
    db_session.refresh(user)
    assert user.failed_login_count == 2


def test_parallel_refresh_gives_one_new_token(
    client, make_user, login, db_session, monkeypatch
) -> None:
    """Refresh token chỉ dùng được 1 lần: hai request cùng lúc không được cùng thành công."""
    make_user("alice")
    body = {"refresh_token": login("alice")["refresh_token"]}
    meet_after(monkeypatch, RefreshTokenRepository, "get_by_hash")
    results = together(*[lambda: client.post(f"{V1}/auth/refresh", json=body)] * 2)
    assert codes(results) == [200, 401]


@pytest.mark.parametrize("action", ["lock", "reset-password"])
def test_refresh_during_lock_or_reset_does_not_survive(
    client, make_user, login, db_session, monkeypatch, action
) -> None:
    """Token đổi đúng lúc bị khoá / đặt lại mật khẩu không được sống sót."""
    make_user("admin1", "admin")
    user = make_user("alice")
    admin = auth(login("admin1"))
    body = {"refresh_token": login("alice")["refresh_token"]}

    def revoke() -> None:
        data = {"new_password": "mat-khau-moi"} if action == "reset-password" else None
        res = client.post(f"{V1}/users/{user.id}/{action}", json=data, headers=admin)
        assert res.status_code in (200, 204)

    original = RefreshTokenRepository.add
    thread = threading.Thread(target=revoke)

    def add(self, entity):
        if thread.ident is None:
            thread.start()
            thread.join(timeout=WAIT)
        return original(self, entity)

    monkeypatch.setattr(RefreshTokenRepository, "add", add)
    client.post(f"{V1}/auth/refresh", json=body)
    thread.join(timeout=15)
    assert live_tokens(db_session, user.id) == 0


# ============================================================== tài khoản


def test_parallel_create_same_username(client, make_user, login, monkeypatch) -> None:
    make_user("admin1", "admin")
    admin = auth(login("admin1"))
    meet_after(monkeypatch, UserRepository, "get_by_username")
    body = {"username": "newbie", "password": DEFAULT_PASSWORD, "system_role": "sub"}

    def create(email, username="newbie"):
        data = body | {"email": email, "username": username}
        return lambda: client.post(f"{V1}/users", json=data, headers=admin)

    results = together(create("a@example.com"), create("b@example.com", "NEWBIE"))
    assert codes(results) == [201, 409]


def test_parallel_change_to_same_email(client, make_user, login, monkeypatch) -> None:
    make_user("admin1", "admin")
    a, b = make_user("a01"), make_user("b01")
    admin = auth(login("admin1"))
    meet_after(monkeypatch, UserRepository, "get_by_email")
    body = {"email": "same@example.com"}
    results = together(
        *[
            lambda uid=u.id: client.patch(f"{V1}/users/{uid}", json=body, headers=admin)
            for u in (a, b)
        ]
    )
    assert codes(results) == [200, 409]


def test_two_admins_locking_each_other_keep_one(
    client, make_user, login, db_session, monkeypatch
) -> None:
    a, b = make_user("admin1", "admin"), make_user("admin2", "admin")
    ha, hb = auth(login("admin1")), auth(login("admin2"))
    meet_after(monkeypatch, UserRepository, "count_active_admins")
    results = together(
        lambda: client.post(f"{V1}/users/{b.id}/lock", headers=ha),
        lambda: client.post(f"{V1}/users/{a.id}/lock", headers=hb),
    )
    assert all(r.status_code < 500 for r in results)
    db_session.expire_all()
    active = db_session.scalars(
        select(User).where(User.system_role == "admin", User.status == "active")
    )
    assert len(active.all()) == 1


# ============================================================== dự án


@pytest.fixture
def project(client, make_user, login):
    make_user("owner")
    headers = auth(login("owner"))
    return new_project(client, headers), headers


def _add_member(db_session, project_id: int, user: User) -> None:
    db_session.add(ProjectMember(project_id=project_id, user_id=user.id, role="member"))
    db_session.commit()


def test_parallel_invites_create_one_invitation(
    client, make_user, project, db_session, monkeypatch
) -> None:
    pid, headers = project
    make_user("guest")
    meet_after(monkeypatch, ProjectInvitationRepository, "get_pending")
    body = {"identifier": "guest"}
    url = f"{V1}/projects/{pid}/invitations"
    results = together(*[lambda: client.post(url, json=body, headers=headers)] * 2)
    assert len(db_session.scalars(select(ProjectInvitation)).all()) == 1
    assert codes(results) == [201, 409]


def test_parallel_accept_and_decline_agree(
    client, make_user, login, project, db_session, monkeypatch
) -> None:
    pid, headers = project
    guest = make_user("guest")
    guest_h = auth(login("guest"))
    url = f"{V1}/projects/{pid}/invitations"
    inv = client.post(url, json={"identifier": "guest"}, headers=headers).json()["id"]
    meet_after(monkeypatch, ProjectInvitationRepository, "get_with_details")

    def respond(accept):
        body = {"accept": accept}
        url = f"{V1}/invitations/{inv}/respond"
        return lambda: client.post(url, json=body, headers=guest_h)

    results = together(respond(True), respond(False))
    assert all(r.status_code < 500 for r in results)
    db_session.expire_all()
    status = db_session.get(ProjectInvitation, inv).status
    joined = db_session.get(ProjectMember, (pid, guest.id)) is not None
    assert joined == (status == "accepted")
    assert len([r for r in results if r.status_code == 204]) == 1


def test_accept_and_revoke_have_one_winner(
    client, make_user, login, project, db_session, monkeypatch
) -> None:
    pid, headers = project
    guest = make_user("guest")
    guest_h = auth(login("guest"))
    url = f"{V1}/projects/{pid}/invitations"
    inv = client.post(url, json={"identifier": "guest"}, headers=headers).json()["id"]
    meet_after(monkeypatch, ProjectMemberRepository, "get_membership")
    accept = f"{V1}/invitations/{inv}/respond"
    results = together(
        lambda: client.post(accept, json={"accept": True}, headers=guest_h),
        lambda: client.delete(f"{url}/{inv}", headers=headers),
    )
    assert codes(results) == [204, 400]
    db_session.expire_all()
    status = db_session.get(ProjectInvitation, inv).status
    joined = db_session.get(ProjectMember, (pid, guest.id)) is not None
    assert (results[0].status_code == 204) == joined == (status == "accepted")
    assert status in ("accepted", "revoked")


def test_double_accept_is_not_500(client, make_user, login, project, monkeypatch) -> None:
    pid, headers = project
    make_user("guest")
    guest_h = auth(login("guest"))
    url = f"{V1}/projects/{pid}/invitations"
    inv = client.post(url, json={"identifier": "guest"}, headers=headers).json()["id"]
    meet_after(monkeypatch, ProjectMemberRepository, "get_membership")
    url = f"{V1}/invitations/{inv}/respond"
    results = together(*[lambda: client.post(url, json={"accept": True}, headers=guest_h)] * 2)
    assert 204 in codes(results) and codes(results)[1] in (204, 400, 409)


def test_parallel_ownership_transfers_leave_one_owner(
    client, make_user, project, db_session, monkeypatch
) -> None:
    """Hai lệnh chuyển quyền cùng lúc: chỉ một người giữ vai trò owner (D058)."""
    pid, headers = project
    users = [make_user("u01"), make_user("u02")]
    for user in users:
        _add_member(db_session, pid, user)
    ids = {u.id for u in users}
    meet_after(monkeypatch, UserRepository, "get", when=lambda _self, id_: id_ in ids)
    url = f"{V1}/projects/{pid}"
    results = together(
        *[
            lambda uid=u.id: client.patch(url, json={"owner_id": uid}, headers=headers)
            for u in users
        ]
    )
    assert all(r.status_code < 500 for r in results)
    db_session.expire_all()
    owners = db_session.scalars(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == pid, ProjectMember.role == "owner"
        )
    ).all()
    assert owners == [db_session.get(Project, pid).owner_id]


def test_transfer_while_member_is_removed_is_not_500(
    client, make_user, project, db_session, monkeypatch
) -> None:
    pid, headers = project
    user = make_user("u01")
    _add_member(db_session, pid, user)
    original = ProjectMemberRepository.get_membership
    started = threading.Event()
    removed: list = []

    def remove() -> None:
        url = f"{V1}/projects/{pid}/members/{user.id}"
        removed.append(client.delete(url, headers=headers))

    thread = threading.Thread(target=remove)

    def get_membership(self, project_id, user_id):
        result = original(self, project_id, user_id)
        if user_id == user.id and not started.is_set():
            started.set()
            thread.start()
            thread.join(timeout=WAIT)
        return result

    monkeypatch.setattr(ProjectMemberRepository, "get_membership", get_membership)
    res = client.patch(f"{V1}/projects/{pid}", json={"owner_id": user.id}, headers=headers)
    thread.join(timeout=15)
    assert res.status_code in (200, 400, 409), res.text
    assert removed[0].status_code in (204, 400, 403, 404, 409)


# ============================================================== từ điển


def test_parallel_create_same_term(client, project) -> None:
    pid, headers = project
    url = f"{V1}/projects/{pid}/glossaries"
    body = {"term_source": "a", "term_target": "b"}
    results = together(*[lambda: client.post(url, json=body, headers=headers)] * 4)
    assert codes(results) == [201, 409, 409, 409]


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_edit_term_deleted_meanwhile_is_not_500(
    client, project, db_engine, monkeypatch, method
) -> None:
    """Người A bấm lưu / xoá đúng lúc người B vừa xoá mục đó."""
    pid, headers = project
    url = f"{V1}/projects/{pid}/glossaries"
    body = {"term_source": "a", "term_target": "b"}
    gid = client.post(url, json=body, headers=headers).json()["id"]
    original = ProjectGlossaryRepository.get_by_id

    def get_by_id(self, glossary_id):
        item = original(self, glossary_id)
        with db_engine.begin() as conn:
            conn.execute(text("DELETE FROM project_glossaries WHERE id = :id"), {"id": gid})
        return item

    monkeypatch.setattr(ProjectGlossaryRepository, "get_by_id", get_by_id)
    data = {"term_target": "c"} if method == "PUT" else None
    res = client.request(method, f"{url}/{gid}", json=data, headers=headers)
    assert res.status_code in (204, 404, 409), res.text


# ============================================================== thứ tự khoá


def test_mixed_writes_on_one_project_do_not_deadlock(
    client, make_user, login, project, db_session
) -> None:
    """Mời, nhận, xoá thành viên, chuyển owner, đăng nhập, khoá dồn dập vào cùng vài dòng.

    PostgreSQL phát hiện deadlock thì huỷ một bên (Main trả 503), nên mọi mã >= 500 đều là lỗi.
    """
    pid, _ = project
    make_user("admin1", "admin")
    admin = auth(login("admin1"))
    guests = [make_user(f"guest{i}") for i in range(3)]
    boss = db_session.get(Project, pid).owner_id
    tokens = [auth(login(g.username)) for g in guests]
    url = f"{V1}/projects/{pid}"
    seen: list[tuple[str, int]] = []

    def run(name, method, path, headers=None, body=None):
        res = client.request(method, path, json=body, headers=headers)
        seen.append((name, res.status_code))
        return res

    def invite_and_accept(i):
        for _ in range(4):
            run("mời", "POST", f"{url}/invitations", admin, {"identifier": guests[i].username})
            mine = run("lời mời", "GET", f"{V1}/invitations/me", tokens[i])
            for inv in mine.json() if mine.status_code == 200 else []:
                respond = f"{V1}/invitations/{inv['id']}/respond"
                run("nhận", "POST", respond, tokens[i], {"accept": True})

    def remove(i):
        for _ in range(4):
            run("xoá", "DELETE", f"{url}/members/{guests[i].id}", admin)

    def transfer():
        for target in (guests[0].id, boss, guests[1].id, boss):
            run("chuyển", "PATCH", url, admin, {"owner_id": target})

    def sessions():
        body = {"identifier": "guest2", "password": DEFAULT_PASSWORD}
        for action in ("lock", "unlock", "lock", "unlock"):
            run("đăng nhập", "POST", f"{V1}/auth/login", None, body)
            run(action, "POST", f"{V1}/users/{guests[2].id}/{action}", admin)

    jobs = [lambda i=i: invite_and_accept(i) for i in range(3)]
    jobs += [lambda i=i: remove(i) for i in range(3)] + [transfer, sessions, sessions]
    with ThreadPoolExecutor(len(jobs)) as pool:
        for future in [pool.submit(job) for job in jobs]:
            future.result(timeout=60)
    assert [s for s in seen if s[1] >= 500] == []
    assert {"nhận", "chuyển"} <= {name for name, status in seen if status in (200, 204)}
    db_session.expire_all()
    owners = db_session.scalars(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == pid, ProjectMember.role == "owner"
        )
    ).all()
    assert owners == [db_session.get(Project, pid).owner_id]
