import { useCallback, useEffect, useState } from "react";

export type Theme = "light" | "dark";

/** 本机浏览器保存的界面主题；只影响显示，不进入实验参数。 */
export const THEME_STORAGE_KEY = "exp-agent:theme";

export function readStoredTheme(): Theme {
  try {
    return window.localStorage.getItem(THEME_STORAGE_KEY) === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
}

export function useTheme() {
  const [theme, setTheme] = useState<Theme>(readStoredTheme);
  useEffect(() => {
    applyTheme(theme);
    try { window.localStorage.setItem(THEME_STORAGE_KEY, theme); } catch { /* 隐私模式下只保留本次选择。 */ }
  }, [theme]);
  const toggleTheme = useCallback(() => setTheme(value => value === "dark" ? "light" : "dark"), []);
  return { theme, toggleTheme };
}
