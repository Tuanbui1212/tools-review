// Bảng màu "Studio làm phim". Giữ khớp với biến CSS trong global.css.
export type ThemeMode = "dark" | "light";

const DARK = {
  bg: "#07070b",
  sider: "#0a0a11",
  surface: "#11111a",
  elevated: "#181824",
  border: "rgba(255, 255, 255, 0.09)",
  borderSoft: "rgba(255, 255, 255, 0.06)",
  text: "#ececf1",
  muted: "#8b8b9a",
  accent: "#ff6a2b",
  accent2: "#ff2e7e",
  info: "#38bdf8",
  success: "#22c55e",
  warning: "#f59e0b",
  error: "#ef4444",
  /** Lớp phủ nhạt: trắng trên nền tối, đen trên nền sáng */
  tint: "255, 255, 255",
};

const LIGHT: typeof DARK = {
  bg: "#f4f4f7",
  sider: "#ffffff",
  surface: "#ffffff",
  elevated: "#ffffff",
  border: "rgba(20, 20, 35, 0.14)",
  borderSoft: "rgba(20, 20, 35, 0.09)",
  text: "#1b1b26",
  muted: "#5f5f70",
  accent: "#d4480b",
  accent2: "#d81b60",
  info: "#0369a1",
  success: "#15803d",
  warning: "#b45309",
  error: "#cf1322",
  tint: "20, 20, 35",
};

export const PALETTES: Record<ThemeMode, typeof DARK> = { dark: DARK, light: LIGHT };

export const FONT_FAMILY =
  '"Be Vietnam Pro", system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", sans-serif';
