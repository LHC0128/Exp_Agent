import type { components } from "../../types/openapi";

type Schemas = components["schemas"];

export type WiringEndpoint = Schemas["WiringEndpoint"];
export type WiringLink = Schemas["WiringLink"];
export type WiringSetting = Schemas["WiringSetting"];
export type WiringPlan = Schemas["WiringPlan"];
export type WiringTarget = Schemas["WiringTarget"];
export type WiringObject = Schemas["WiringObject"];
export type WiringSettingSpec = Schemas["WiringSettingSpec"];
export type WiringResponse = Schemas["WiringResponse"];
export type WiringRevision = Schemas["WiringRevision"];
export type WiringDiff = Schemas["WiringDiff"];
export type WiringSettingChange = Schemas["WiringSettingChange"];
export type WiringChecklist = Schemas["WiringChecklist"];
export type WiringChecklistItem = Schemas["WiringChecklistItem"];
export type WiringComparison = Schemas["WiringComparison"];
export type WiringBody = Schemas["WiringBody"];
export type ExperimentWiringDiff = Schemas["ExperimentWiringDiff"];
export type DevicePortProfile = Schemas["DevicePortProfile"];
export type PhysicalPort = Schemas["PhysicalPort"];
export type PortMode = Schemas["PortMode"];
export type DevicePortsResponse = Schemas["DevicePortsResponse"];

export type LinkKind = "cable" | "internal";

/** 编辑器内部统一使用补齐默认值的连线；服务端序列化会省略未填写的线缆、备注和空标签。 */
export type Link = {
  a: WiringEndpoint;
  b: WiringEndpoint;
  kind: LinkKind;
  label: string;
  cable: string | null;
  note: string | null;
};

/** 一份接线：连线加设置。当前接线、片段与目标的独有部分同构。 */
export type Plan = { links: Link[]; settings: WiringSetting[] };

/** 实验目标：按顺序使用的片段加本实验独有的连线与设置。 */
export type TargetPlan = Plan & { use: string[] };

export type Draft = { current: Plan; fragments: Record<string, Plan>; targets: Record<string, TargetPlan> };

export const emptyPlan = (): Plan => ({ links: [], settings: [] });
export const emptyTarget = (): TargetPlan => ({ use: [], links: [], settings: [] });

export function normalizeLink(link: WiringLink): Link {
  return {
    a: { device: link.a.device, port: link.a.port },
    b: { device: link.b.device, port: link.b.port },
    kind: link.kind === "internal" ? "internal" : "cable",
    label: link.label ?? "",
    cable: link.cable ?? null,
    note: link.note ?? null,
  };
}

export function normalizePlan(plan: WiringPlan | null | undefined): Plan {
  return {
    links: (plan?.links ?? []).map(normalizeLink),
    settings: (plan?.settings ?? []).map(setting => ({ device: setting.device, item: setting.item, value: setting.value })),
  };
}

export function normalizeDraft(source: Pick<WiringResponse, "current" | "fragments" | "targets">): Draft {
  const fragments: Record<string, Plan> = {};
  for (const [name, plan] of Object.entries(source.fragments ?? {})) fragments[name] = normalizePlan(plan);
  const targets: Record<string, TargetPlan> = {};
  for (const [id, target] of Object.entries(source.targets ?? {})) {
    targets[id] = { use: [...(target.use ?? [])], ...normalizePlan(target) };
  }
  return { current: normalizePlan(source.current), fragments, targets };
}

/** 端口身份用不含歧义的分隔符拼接，供画布与集合索引使用。 */
export const endpointKey = (endpoint: WiringEndpoint) => `${endpoint.device}\u0000${endpoint.port}`;

/** 与服务端一致的连线身份：类型加无序端点对。 */
export function linkKey(link: Pick<Link, "a" | "b" | "kind">): string {
  const ends = [endpointKey(link.a), endpointKey(link.b)].sort();
  return `${link.kind}\u0000${ends.join("\u0000")}`;
}

export function sameEndpoint(a: WiringEndpoint, b: WiringEndpoint) {
  return a.device === b.device && a.port === b.port;
}

/**
 * 器件名按拼音排序。`localeCompare` 不传 locale 时跟随运行环境的默认语言，
 * 同一份接线在中文机器与英文 CI 上会排出不同顺序。
 */
const nameCollator = new Intl.Collator("zh-Hans-CN");

export function compareNames(left: string, right: string): number {
  return nameCollator.compare(left, right);
}

/** 按 Unicode 码位比较，与服务端 `describe_chain` 的 Python `sorted()` 次序一致，前端链路文本才能与服务端逐字对上。 */
export function compareCodePoints(left: string, right: string): number {
  const a = Array.from(left);
  const b = Array.from(right);
  const shared = Math.min(a.length, b.length);
  for (let index = 0; index < shared; index += 1) {
    const difference = ((a[index] ?? "").codePointAt(0) ?? 0) - ((b[index] ?? "").codePointAt(0) ?? 0);
    if (difference !== 0) return difference;
  }
  return a.length - b.length;
}

/** 与服务端 `WiringLink.text()` 相同的单行文本。 */
export function linkText(link: Link): string {
  const arrow = link.kind === "internal" ? "→" : "↔";
  const suffix = [link.label, link.cable, link.note].filter(Boolean).map(part => ` · ${part}`).join("");
  return `${link.a.device} / ${link.a.port} ${arrow} ${link.b.device} / ${link.b.port}${suffix}`;
}

export function settingText(setting: WiringSetting): string {
  return `${setting.device} / ${setting.item} = ${setting.value}`;
}

export function settingKey(setting: WiringSetting) {
  return `${setting.device}\u0000${setting.item}`;
}

/** 空字符串按未填写处理，避免把空白线缆或备注写回清单。 */
export const optionalText = (value: string) => value.trim() || null;
