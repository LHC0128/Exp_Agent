import { Link } from "react-router-dom";

/** 设备配置的几页；端口建档有自己的地址，其余用 view 区分。 */
export const CONFIG_PAGES = [
  ["library", "设备库", "/instruments?view=library"],
  ["mapping", "物理量映射", "/instruments?view=mapping"],
  ["setups", "装置", "/instruments?view=setups"],
  ["ports", "设备端口建档", "/instruments/ports"],
] as const;

export type ConfigPage = typeof CONFIG_PAGES[number][0];

export function ConfigTabs({ current }: { current: ConfigPage }) {
  return <nav className="instrument-tabs" aria-label="设备配置">
    {CONFIG_PAGES.map(([id, label, to]) => <Link key={id} to={to} aria-current={id === current ? "page" : undefined}>{label}</Link>)}
  </nav>;
}
