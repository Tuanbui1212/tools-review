import {
  AppShell,
  FolderIcon,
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

  let selected = "/projects";
  if (pathname.startsWith("/users")) {
    selected = "/users";
  }

  return (
    <AppShell
      tagline="WEB QUẢN LÝ"
      menu={menu}
      selectedKey={selected}
      onNavigate={(key) => navigate(key)}
      sidebarUser={(collapsed) => <UserMenu collapsed={collapsed} />}
      footer="M01 · M02 · Nền tảng & Dự án"
      pageKey={pathname}
    >
      <ConnectionBanner />
      <Outlet />
    </AppShell>
  );
}
