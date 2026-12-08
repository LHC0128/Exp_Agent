import type { Plan, TargetPlan } from "./wiringTypes";

/** 展开后的目标：片段在前、独有部分在后；origins 记录每条连线 / 设置来自哪个片段，独有部分为 null。 */
export type ExpandedTarget = {
  plan: Plan;
  linkOrigins: (string | null)[];
  settingOrigins: (string | null)[];
  ownLinkOffset: number;
  ownSettingOffset: number;
};

/** 与服务端展开顺序一致：按 use 顺序拼接片段，缺失的片段跳过（保存时服务端会拒绝）。 */
export function expandTarget(fragments: Record<string, Plan>, target: TargetPlan): ExpandedTarget {
  const used = target.use.filter(name => fragments[name]);
  const links = used.flatMap(name => fragments[name].links);
  const settings = used.flatMap(name => fragments[name].settings);
  return {
    plan: { links: [...links, ...target.links], settings: [...settings, ...target.settings] },
    linkOrigins: [...used.flatMap(name => fragments[name].links.map(() => name)), ...target.links.map(() => null)],
    settingOrigins: [...used.flatMap(name => fragments[name].settings.map(() => name)), ...target.settings.map(() => null)],
    ownLinkOffset: links.length,
    ownSettingOffset: settings.length,
  };
}

/** 使用某片段的目标，按清单顺序。 */
export const fragmentUsers = (targets: Record<string, TargetPlan>, name: string) =>
  Object.entries(targets).filter(([, target]) => target.use.includes(name)).map(([id]) => id);

/** 勾选或取消一个片段；use 顺序跟随片段在清单里的顺序。 */
export function toggleFragment(fragments: Record<string, Plan>, target: TargetPlan, name: string, on: boolean): TargetPlan {
  const use = Object.keys(fragments).filter(item => item === name ? on : target.use.includes(item));
  // 清单里已不存在的片段名保留在末尾，交给服务端报告，不静默丢弃。
  const missing = target.use.filter(item => !fragments[item] && item !== name);
  return { ...target, use: [...use, ...missing] };
}
