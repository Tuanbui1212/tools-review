"""Lệnh quản trị cho Main.

python -m app.cli create-admin --username admin --email admin@example.com
python -m app.cli seed-dev        # tạo tài khoản mẫu, chỉ dùng khi phát triển
"""

import argparse
import getpass
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from crt_shared.audit_log import write_audit
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.dependencies import get_user_service
from app.core.errors import AppError
from app.core.security import hash_password
from app.db.session import SessionLocal
from app.repositories.user_repository import UserRepository
from app.schemas.user import UserCreate

# Tài khoản mẫu để phát triển. Mật khẩu ghi công khai trong README, nên lệnh seed-dev
# từ chối chạy khi ENVIRONMENT=production.
DEV_ACCOUNTS = (
    ("admin", "password", "admin", "Quản trị"),
    ("root1", "password", "root", "Root Một"),
    ("sub1", "password", "sub", "Sub Một"),
    ("sub2", "password", "sub", "Sub Hai"),
)


def _log(db: Session, action: str, message: str, **fields) -> None:
    """Ghi nhật ký hoạt động (M14). Lỗi ghi không làm hỏng lệnh đã chạy xong."""
    try:
        write_audit(db, action, message, actor_type="system", actor_name="CLI", **fields)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        print(f"Không ghi được nhật ký hoạt động: {type(exc).__name__}", file=sys.stderr)


def _create_admin(args: argparse.Namespace) -> int:
    password = getpass.getpass("Mật khẩu: ")
    if password != getpass.getpass("Nhập lại mật khẩu: "):
        print("Hai lần nhập mật khẩu không khớp.", file=sys.stderr)
        return 1
    try:
        data = UserCreate(
            username=args.username,
            email=args.email,
            password=password,
            display_name=args.display_name,
            system_role="admin",
        )
    except ValidationError as exc:
        print("Dữ liệu không hợp lệ:", file=sys.stderr)
        for error in exc.errors():  # không in cả `exc`: trong đó có mật khẩu vừa nhập
            print(f"- {error['loc'][0]}: {error['msg']}", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        try:
            user = get_user_service(db).bootstrap_admin(data)
        except AppError as exc:
            print(exc.message, file=sys.stderr)
            _log(
                db,
                "system.create_admin",
                f"Tạo admin “{data.username}” bằng lệnh thất bại: {exc.message}",
                result="failed",
                error_code=exc.code,
                target_type="user",
                target_name=data.username,
            )
            return 1
        _log(
            db,
            "system.create_admin",
            f"Tạo admin “{user.username}” bằng lệnh",
            target_type="user",
            target_id=user.id,
            target_name=user.username,
        )
    print(f"Đã tạo admin '{user.username}' (id={user.id}).")
    return 0


def _seed_dev(_: argparse.Namespace) -> int:
    if get_settings().environment == "production":
        print("Không được tạo tài khoản mẫu khi ENVIRONMENT=production.", file=sys.stderr)
        return 1

    with SessionLocal() as db:
        users = UserRepository(db)
        service = get_user_service(db)
        admin = None
        root = None  # sub mẫu do root1 tạo để root1 thấy dự án của chúng (D060)
        created_names: list[str] = []
        updated_names: list[str] = []
        for username, password, role, display_name in DEV_ACCOUNTS:
            existing = users.get_by_username(username)
            if existing is not None:
                existing.password_hash = hash_password(password)
                existing.failed_login_count = 0
                existing.login_locked_until = None
                db.commit()
                updated_names.append(username)
                print(f"- {username}: đã cập nhật mật khẩu '{password}'")
                admin = admin or (existing if existing.system_role == "admin" else None)
                root = root or (existing if existing.system_role == "root" else None)
                continue
            data = UserCreate(
                username=username,
                email=f"{username}@example.com",
                password=password,
                display_name=display_name,
                system_role=role,
            )
            try:
                if role == "admin":
                    admin = service.bootstrap_admin(data)
                elif role == "sub" and root is not None:
                    service.create_user(root, data)
                elif admin is not None:
                    created = service.create_user(admin, data)
                    if role == "root":
                        root = created
                else:
                    print(f"- {username}: bỏ qua vì chưa có admin để tạo", file=sys.stderr)
                    continue
                created_names.append(username)
            except AppError as exc:
                print(f"- {username}: không tạo được ({exc.message})", file=sys.stderr)
                continue
            print(f"- {username} ({role}): đã tạo, mật khẩu {password}")
        _log(
            db,
            "system.seed_dev",
            f"Tạo tài khoản mẫu bằng lệnh: {len(created_names)} tạo mới, "
            f"{len(updated_names)} đặt lại mật khẩu",
            detail={"created": created_names, "updated": updated_names},
        )
    return 0


def _auth_google_drive(args: argparse.Namespace) -> int:
    client_id = getattr(args, "client_id", None) or input("Nhập Google Drive Client ID: ").strip()
    client_secret = (
        getattr(args, "client_secret", None) or input("Nhập Google Drive Client Secret: ").strip()
    )

    if not client_id or not client_secret:
        print("Lỗi: Client ID và Client Secret không được để trống.", file=sys.stderr)
        return 1

    try:
        from pathlib import Path

        from google_auth_oauthlib.flow import InstalledAppFlow

        client_type = "web" if getattr(args, "is_web", False) else "installed"
        client_config = {
            client_type: {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost:8080/", "http://127.0.0.1:8080/"],
            }
        }
        flow = InstalledAppFlow.from_client_config(
            client_config,
            scopes=["https://www.googleapis.com/auth/drive"],
        )

        port = getattr(args, "port", None) or 8080
        # CHỈ để run_local_server tạo link đăng nhập (1 link, 1 mã `state`). Trước đây tự tạo
        # thêm 1 link bằng authorization_url() rồi mở link đó: run_local_server lại tạo link thứ
        # hai với `state` khác -> Google trả về theo link đầu -> lỗi "mismatching_state".
        prompt_message = (
            "\n" + "=" * 70 + "\nĐANG MỞ TRÌNH DUYỆT ĐĂNG NHẬP GOOGLE DRIVE...\n"
            "NẾU TRÌNH DUYỆT CHƯA TỰ MỞ, HÃY MỞ ĐƯỜNG LINK NÀY (chỉ dùng link này):\n{url}\n"
            + "=" * 70
            + "\n"
        )
        oauth_kwargs = {
            "prompt": "consent",
            "access_type": "offline",
            "authorization_prompt_message": prompt_message,
            "success_message": "Đã xác thực Google Drive. Có thể đóng tab này.",
            "open_browser": True,
        }
        try:
            creds = flow.run_local_server(port=port, **oauth_kwargs)
        except OSError:
            print(f"Port {port} đang bận, thử với port ngẫu nhiên...", flush=True)
            creds = flow.run_local_server(port=0, **oauth_kwargs)

        if not creds.refresh_token:
            print(
                "Cảnh báo: Không nhận được refresh_token. Hãy chắc chắn bạn đã chọn 'Cho phép'.",
                file=sys.stderr,
                flush=True,
            )
            return 1

        print("\n" + "=" * 60)
        print(" XÁC THỰC GOOGLE DRIVE THÀNH CÔNG!")
        print("=" * 60)
        print(f"GOOGLE_DRIVE_CLIENT_ID={client_id}")
        print(f"GOOGLE_DRIVE_CLIENT_SECRET={client_secret}")
        print(f"GOOGLE_DRIVE_REFRESH_TOKEN={creds.refresh_token}")
        print("STORAGE_BACKEND=google_drive")

        # Tự động tạo thư mục gốc ComicReviewTool_5TB
        from crt_shared.google_drive import GoogleDriveClient

        drive = GoogleDriveClient(client_id, client_secret, creds.refresh_token)
        root_id = drive.find_or_create_folder("ComicReviewTool_5TB")
        print(f"GOOGLE_DRIVE_ROOT_FOLDER_ID={root_id}")
        print("=" * 60)

        env_path = Path(".env")
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()
            config_map = {
                "STORAGE_BACKEND": "google_drive",
                "GOOGLE_DRIVE_CLIENT_ID": client_id,
                "GOOGLE_DRIVE_CLIENT_SECRET": client_secret,
                "GOOGLE_DRIVE_REFRESH_TOKEN": creds.refresh_token,
                "GOOGLE_DRIVE_ROOT_FOLDER_ID": root_id,
            }
            new_lines = []
            handled_keys = set()
            for line in lines:
                matched = False
                for k, v in config_map.items():
                    if line.startswith(f"{k}=") or line.startswith(f"#{k}="):
                        new_lines.append(f"{k}={v}")
                        handled_keys.add(k)
                        matched = True
                        break
                if not matched:
                    new_lines.append(line)
            for k, v in config_map.items():
                if k not in handled_keys:
                    new_lines.append(f"{k}={v}")

            env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            print("ĐÃ TỰ ĐỘNG CẬP NHẬT FILE .ENV THÀNH CÔNG!")
        return 0
    except Exception as e:
        print(f"Lỗi trong quá trình xác thực: {e}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    create_admin = commands.add_parser("create-admin", help="Tạo tài khoản admin")
    create_admin.add_argument("--username", required=True)
    create_admin.add_argument("--email", required=True)
    create_admin.add_argument("--display-name")
    create_admin.set_defaults(handler=_create_admin)

    seed_dev = commands.add_parser("seed-dev", help="Tạo tài khoản mẫu (chỉ khi phát triển)")
    seed_dev.set_defaults(handler=_seed_dev)

    auth_gdrive = commands.add_parser(
        "auth-google-drive", help="Xác thực OAuth2 kết nối 5TB Google Drive"
    )
    auth_gdrive.add_argument("--client-id", help="Google Cloud OAuth Client ID")
    auth_gdrive.add_argument("--client-secret", help="Google Cloud OAuth Client Secret")
    auth_gdrive.add_argument(
        "--is-web", action="store_true", help="Nếu OAuth client tạo dưới dạng Web Application"
    )
    auth_gdrive.set_defaults(handler=_auth_google_drive)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
