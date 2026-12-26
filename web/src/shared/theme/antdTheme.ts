import { theme, type ThemeConfig } from "antd";

import { FONT_FAMILY, PALETTES, type ThemeMode } from "./tokens";

const buildTheme = (mode: ThemeMode): ThemeConfig => {
  const COLORS = PALETTES[mode];
  return {
    algorithm: mode === "dark" ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: COLORS.accent,
      colorInfo: COLORS.info,
      colorSuccess: COLORS.success,
      colorWarning: COLORS.warning,
      colorError: COLORS.error,
      colorBgBase: COLORS.bg,
      colorBgContainer: COLORS.surface,
      colorBgElevated: COLORS.elevated,
      colorBorder: COLORS.border,
      colorBorderSecondary: COLORS.borderSoft,
      colorText: COLORS.text,
      colorTextSecondary: COLORS.muted,
      // Màu gốc của giao diện sáng khá đậm (để chữ dễ đọc), antd tự pha nền từ đó ra màu xỉn
      ...(mode === "light" && {
        colorSuccessBg: "#eefbe7",
        colorSuccessBorder: "#a9dc92",
        colorWarningBg: "#fff7e6",
        colorWarningBorder: "#ffd591",
        colorInfoBg: "#e8f4fd",
        colorInfoBorder: "#9fd0f0",
      }),
      fontFamily: FONT_FAMILY,
      borderRadius: 10,
      borderRadiusLG: 16,
      controlHeight: 38,
      controlHeightLG: 46,
      wireframe: false,
    },
    components: {
      Layout: { bodyBg: "transparent", headerBg: "transparent", siderBg: COLORS.sider },
      Menu: {
        darkItemBg: "transparent",
        darkSubMenuItemBg: "transparent",
        darkItemColor: COLORS.muted,
        darkItemHoverColor: COLORS.text,
        darkItemSelectedBg: "rgba(255, 106, 43, 0.14)",
        darkItemSelectedColor: "#ffffff",
        itemBg: "transparent",
        subMenuItemBg: "transparent",
        itemColor: COLORS.muted,
        itemHoverColor: COLORS.text,
        itemHoverBg: `rgba(${COLORS.tint}, 0.04)`,
        itemSelectedBg: "rgba(255, 106, 43, 0.14)",
        itemSelectedColor: COLORS.text,
        itemBorderRadius: 10,
        itemHeight: 44,
        itemMarginInline: 12,
      },
      Table: {
        headerBg: `rgba(${COLORS.tint}, 0.02)`,
        headerColor: COLORS.muted,
        rowHoverBg: "rgba(255, 106, 43, 0.06)",
        borderColor: COLORS.borderSoft,
      },
      Modal: { contentBg: COLORS.elevated, headerBg: COLORS.elevated },
      Input: { activeShadow: "0 0 0 3px rgba(255, 106, 43, 0.18)" },
      Select: { optionSelectedBg: "rgba(255, 106, 43, 0.16)" },
      Button: { fontWeight: 600, primaryShadow: "0 8px 24px rgba(255, 46, 126, 0.28)" },
      Dropdown: { controlItemBgHover: `rgba(${COLORS.tint}, 0.05)` },
    },
  };
};

export const STUDIO_THEMES: Record<ThemeMode, ThemeConfig> = {
  dark: buildTheme("dark"),
  light: buildTheme("light"),
};
