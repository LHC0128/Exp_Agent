import type { components } from "../../types/openapi";

type Schemas = components["schemas"];
export type WiringLink = Schemas["WiringLink"];
export type WiringPlan = Schemas["WiringPlan"];
export type WiringSetting = Schemas["WiringSetting"];
export type WiringChecklist = Schemas["WiringChecklist"];
export type WiringChecklistItem = Schemas["WiringChecklistItem"];

/** 操作清单的一步：在哪台仪器或器件上做什么。 */
export type ChecklistStep = { device: string; item: WiringChecklistItem };
export type ChecklistSection = { action: WiringChecklistItem["action"]; title: string; steps: ChecklistStep[] };

const SECTION_TITLES = [["remove", "要拆"], ["add", "要接"], ["set", "要设置"]] as const;

/** 服务端按仪器分组的清单改按动作分段：先拆、再接、最后设置；段内保持服务端的仪器顺序，空段不列。 */
export function checklistSections(checklist: WiringChecklist): ChecklistSection[] {
  const steps = (checklist.groups ?? []).flatMap(group => (group.items ?? []).map(item => ({ device: group.device, item })));
  return SECTION_TITLES
    .map(([action, title]) => ({ action, title, steps: steps.filter(step => step.item.action === action) }))
    .filter(section => section.steps.length > 0);
}

/** 与服务端一致的连线身份：类型加无序端点对。 */
export function linkKey(link: Pick<WiringLink, "a" | "b" | "kind">): string {
  const ends = [link.a, link.b].map(end => `${end.device}\u0000${end.port}`).sort();
  return [link.kind, ...ends].join("\u0000");
}

const settingKey = (setting: WiringSetting) => `${setting.device}\u0000${setting.item}`;

/** 内部信号的单行文本，写法与服务端 `WiringLink.text()` 相同。 */
export function internalLinkText(link: WiringLink): string {
  const suffix = [link.label, link.note].filter(Boolean).map(part => ` · ${part}`).join("");
  return `${link.a.device} / ${link.a.port} → ${link.b.device} / ${link.b.port}${suffix}`;
}

/** 把勾选的清单项落到当前接线：拆去连线、接上连线、改写设置；未勾选的部分保持原样。 */
export function applyChecklistItems(current: WiringPlan, items: WiringChecklistItem[]): WiringPlan {
  const removed = new Set(items.flatMap(item => item.action === "remove" && item.link ? [linkKey(item.link)] : []));
  const links = (current.links ?? []).filter(link => !removed.has(linkKey(link)));
  const settings = [...(current.settings ?? [])];
  for (const { action, link, setting } of items) {
    if (action === "add" && link && !links.some(existing => linkKey(existing) === linkKey(link))) links.push(link);
    if (action === "set" && setting) {
      const index = settings.findIndex(existing => settingKey(existing) === settingKey(setting));
      if (index < 0) settings.push(setting);
      else settings[index] = setting;
    }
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
