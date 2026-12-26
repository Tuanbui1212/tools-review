import {
  AppShell,
  FolderIcon,
  HardDriveIcon,
  ScriptIcon,
  UserMenu,
  UsersIcon,
  useAuth,
  type ShellMenuItem,
} from "@crt/shared";
import { Outlet, useLocation, useNavigate } from "react-router-dom";

import { ConnectionBanner } from "./ConnectionBanner";

export function MainLayout() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const { pathname } = useLocation();

  const menu: ShellMenuItem[] = [
    { key: "/projects", label: "Dự án", icon: <FolderIcon /> },
  ];
  if (user && (user.system_role === "admin" || user.system_role === "root")) {
    menu.push({ key: "/users", label: "Quản lý user", icon: <UsersIcon /> });
  }
  if (user?.system_role === "admin") {
    menu.push({ key: "/storage", label: "Kho lưu trữ", icon: <HardDriveIcon /> });
    menu.push({ key: "/audit-logs", label: "Nhật ký hoạt động", icon: <ScriptIcon /> });
  }

  let selected = "/projects";
  if (pathname.startsWith("/users")) {
    selected = "/users";
  } else if (pathname.startsWith("/storage")) {
    selected = "/storage";
  } else if (pathname.startsWith("/audit-logs")) {
    selected = "/audit-logs";
  }

  return (
    <AppShell
      tagline="WEB QUẢN LÝ"
      menu={menu}
      selectedKey={selected}
      onNavigate={(key) => navigate(key)}
      sidebarUser={(collapsed) => <UserMenu collapsed={collapsed} />}
      pageKey={pathname}
    >
      <ConnectionBanner />
      <Outlet />
    </AppShell>
  );
}
