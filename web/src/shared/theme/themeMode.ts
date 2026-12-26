import { createContext, useContext } from "react";

import type { ThemeMode } from "./tokens";

// index.html đọc cùng khoá này trước khi vẽ trang, để không nháy màu tối khi mở bằng giao diện sáng
export const THEME_STORAGE_KEY = "crt.theme";

export const ThemeModeContext = createContext<{ mode: ThemeMode; toggle: () => void }>({
  mode: "dark",
  toggle: () => undefined,
});

export const useThemeMode = () => useContext(ThemeModeContext);

export function readStoredMode(): ThemeMode {
  try {
    return localStorage.getItem(THEME_STORAGE_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}
