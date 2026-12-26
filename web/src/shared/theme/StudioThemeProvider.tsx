import "./global.css";

import { App as AntApp, ConfigProvider } from "antd";
import viVN from "antd/locale/vi_VN";
import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";

import { STUDIO_THEMES } from "./antdTheme";
import { readStoredMode, THEME_STORAGE_KEY, ThemeModeContext } from "./themeMode";
import { PALETTES } from "./tokens";

/** Theme "Studio làm phim" dùng chung cho Web và App: tối (mặc định) hoặc sáng, nhớ theo máy. */
export function StudioThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState(readStoredMode);

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = mode;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", PALETTES[mode].bg);
    // message.* và Modal.confirm gọi trực tiếp nằm ngoài cây React: phải tự gắn theme
    ConfigProvider.config({
      holderRender: (node) => (
        <ConfigProvider locale={viVN} theme={STUDIO_THEMES[mode]}>
          {node}
        </ConfigProvider>
      ),
    });
  }, [mode]);

  // Đổi ở tab khác thì tab này đổi theo
  useEffect(() => {
    const sync = (e: StorageEvent) => {
      if (e.key === THEME_STORAGE_KEY) setMode(readStoredMode());
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);

  const toggle = useCallback(() => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // localStorage bị chặn: vẫn đổi, chỉ không nhớ cho lần sau
    }
    setMode(next);
  }, []);

  const value = useMemo(() => ({ mode, toggle }), [mode, toggle]);

  return (
    <ThemeModeContext.Provider value={value}>
      <ConfigProvider locale={viVN} theme={STUDIO_THEMES[mode]}>
        <AntApp>{children}</AntApp>
      </ConfigProvider>
    </ThemeModeContext.Provider>
  );
}
