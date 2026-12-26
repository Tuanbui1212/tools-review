import { Tooltip } from "antd";
import type { CSSProperties } from "react";

import { useThemeMode } from "../theme/themeMode";
import { MoonIcon, SunIcon } from "./icons";

/** Nút đổi giao diện sáng / tối. `compact`: chỉ hiện biểu tượng. */
export function ThemeToggle({
  compact = false,
  className = "",
  style,
}: {
  compact?: boolean;
  className?: string;
  style?: CSSProperties;
}) {
  const { mode, toggle } = useThemeMode();
  const label = mode === "dark" ? "Giao diện sáng" : "Giao diện tối";
  const button = (
    <button
      type="button"
      className={`crt-theme-toggle ${className}`}
      style={style}
      onClick={toggle}
      aria-label={`Chuyển sang ${label.toLowerCase()}`}
    >
      {mode === "dark" ? <SunIcon /> : <MoonIcon />}
      {!compact && <span>{label}</span>}
    </button>
  );
  return compact ? (
    <Tooltip title={label} placement="right">
      {button}
    </Tooltip>
  ) : (
    button
  );
}
