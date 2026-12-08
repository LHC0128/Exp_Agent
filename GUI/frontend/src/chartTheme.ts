import { useEffect, useState } from "react";

import type { Theme } from "./theme";

/** 亮色主题的取值；tokens.css 未加载（如单元测试）时作为回退。 */
const LIGHT_FALLBACK = {
  text: "#374151", muted: "#5b6472", axis: "#d5dae1", grid: "#e3e6eb", surface: "#ffffff",
  accent: "#1f4fb0", accentSoft: "#eaf0fc", danger: "#d92d20",
};
const SERIES_FALLBACK = ["#1f4fb0", "#d9730d", "#6d28d9", "#be185d", "#0f766e", "#65730f"];

export type ChartColors = typeof LIGHT_FALLBACK;

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

/** 跟随根元素 data-theme 变化重新渲染，供需要把颜色交给 canvas 的组件使用。 */
export function useThemeName(): Theme {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(currentTheme()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return theme;
}

function cssVar(name: string, fallback: string) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

export function chartColors(): ChartColors {
  return {
    text: cssVar("--text-3", LIGHT_FALLBACK.text),
    muted: cssVar("--muted", LIGHT_FALLBACK.muted),
    axis: cssVar("--border-strong", LIGHT_FALLBACK.axis),
    grid: cssVar("--border", LIGHT_FALLBACK.grid),
    surface: cssVar("--surface", LIGHT_FALLBACK.surface),
    accent: cssVar("--accent", LIGHT_FALLBACK.accent),
    accentSoft: cssVar("--accent-soft", LIGHT_FALLBACK.accentSoft),
    danger: cssVar("--danger-2", LIGHT_FALLBACK.danger),
  };
}

/** 当前主题的默认曲线色（十六进制），用户自选颜色不经过这里。 */
export function seriesPalette(): string[] {
  return SERIES_FALLBACK.map((fallback, index) => cssVar(`--series-${index + 1}`, fallback));
}
