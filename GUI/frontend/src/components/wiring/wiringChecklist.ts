import {
  linkKey, normalizeLink, settingKey,
  type Plan, type WiringChecklist, type WiringChecklistItem,
} from "./wiringTypes";

/** 清单中全部步骤，按服务端给出的分组顺序展开。 */
export const checklistItems = (checklist: WiringChecklist): WiringChecklistItem[] =>
  (checklist.groups ?? []).flatMap(group => group.items ?? []);

/** 把勾选的清单项落到当前接线：拆去连线、接上连线、改写设置；未勾选的部分保持原样。 */
export function applyChecklistItems(current: Plan, items: WiringChecklistItem[]): Plan {
  const removed = new Set(items.flatMap(item => item.action === "remove" && item.link ? [linkKey(normalizeLink(item.link))] : []));
  const links = current.links.filter(link => !removed.has(linkKey(link)));
  for (const item of items) {
    if (item.action !== "add" || !item.link) continue;
    const link = normalizeLink(item.link);
    if (!links.some(existing => linkKey(existing) === linkKey(link))) links.push(link);
  }
  let settings = [...current.settings];
  for (const item of items) {
    if (item.action !== "set" || !item.setting) continue;
    const next = { device: item.setting.device, item: item.setting.item, value: item.setting.value };
    const key = settingKey(next);
    settings = settings.some(setting => settingKey(setting) === key)
      ? settings.map(setting => settingKey(setting) === key ? next : setting)
      : [...settings, next];
  }
  return { links, settings };
}

// 勾选只记在本机浏览器：清单项 id 由内容决定，跨修订仍有效，显示时只取仍在清单里的项。
const storageKey = (target: string) => `wiring-checklist:${target}`;

export function loadTicked(target: string): string[] {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(storageKey(target)) ?? "[]");
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

export function saveTicked(target: string, ids: string[]): void {
  try {
    if (ids.length) window.localStorage.setItem(storageKey(target), JSON.stringify(ids));
    else window.localStorage.removeItem(storageKey(target));
  } catch {
    // 浏览器存储不可用时勾选只保留在本次页面中。
  }
}
