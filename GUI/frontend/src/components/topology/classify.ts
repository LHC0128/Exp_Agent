import { coilSlot, type CardId } from "./geometry";
import { PUMP_CARRIER, PUMP_GATE, PUMP_LASER, PUMP_POWER } from "./pump";
import type { Coil, Experiment, Feed, Loop, Quantity, WiringStatus } from "./types";

/** 接线记录与映射的核对结果；图上用图标加文字，明细表用徽标。 */
export const WIRING_STATUS: Record<WiringStatus, { label: string; tone: string; hint: string }> = {
  consistent: { label: "接线一致", tone: "ok", hint: "接线记录和映射一致" },
  mismatch: { label: "接线对不上", tone: "bad", hint: "接线记录里，这个端口没有接到映射写的线圈" },
  unwired: { label: "没有连线", tone: "warn", hint: "接线记录里，这个端口没有连线" },
  unprofiled: { label: "无法核对", tone: "muted", hint: "这一路没有登记对应的接线端口" },
};

export const COIL_STATE: Record<Coil["state"], string> = { connected: "接着", candidate: "候选", idle: "没接" };

/** 共同外触发：不驱动线圈，列在图外的说明里。 */
export const TRIGGER_KEY = "Time_sequence_2";

type CardDef = { id: CardId; title: string; keys: string[]; drive?: boolean; note?: string };
/** 物理量在图上的位置。drive 卡片的第一个键驱动线圈，其余是附在它上面的调制。 */
const CARDS: CardDef[] = [
  { id: "pump", title: "Pump 光", keys: [PUMP_POWER, PUMP_CARRIER, PUMP_GATE, PUMP_LASER] },
  { id: "main", title: "主磁场", keys: ["main_magnetic_field"], drive: true },
  { id: "x", title: "X 方向", keys: ["X_magnetic_field", "X_magnetic_field_AM"], drive: true },
  { id: "y", title: "Y 方向", keys: ["Y_magnetic_field", "Y_magnetic_field_AM"], drive: true },
  { id: "z", title: "Z 方向", keys: ["Z_magnetic_field"], drive: true },
  { id: "heat", title: "加热", keys: ["Temp_Switch", "Heat_Control"] },
  { id: "readout", title: "读出", keys: ["lockin_demod0", "scope_waveform", "coil_current_scope"] },
  { id: "probe", title: "Probe 光", keys: ["Probe_laser_power", "Probe_AOM_Carrier", "Probe_AOM_AM"], note: "激光器不能程控" },
];

export type Card = {
  id: CardId;
  title: string;
  rows: Quantity[];
  /** 驱动线圈的那一路；不驱动线圈的卡片没有。 */
  drive?: Quantity;
  /** 图上画引线的线圈。 */
  coils: Coil[];
  /** 写在标题旁的固定事实，不是缺项。 */
  note?: string;
  /** 需要说明的缺项，如没有映射、没标线圈。 */
  notes: string[];
};

export type DiagramModel = {
  cards: Card[];
  coils: Coil[];
  trigger?: Quantity;
  otherQuantities: Quantity[];
  otherCoils: { coil: Coil; reason: string }[];
};

/** 图上用的短名：去掉括号里的补充说明。 */
export const shortLabel = (quantity: Quantity) => quantity.label.split("（", 1)[0];

export function coilName(quantity: Quantity): string {
  return (quantity.coils ?? []).map(coil => coil.label ?? `${coil.id}（台账里没有）`).join(" / ");
}

/** 把接口数据分到图上的卡片和线圈；没有图上位置的物理量与线圈单独列出。 */
export function buildDiagram(quantities: Quantity[], coils: Coil[]): DiagramModel {
  const byKey = new Map(quantities.map(item => [item.key, item]));
  const bySlot = new Map<string, Coil>();
  const otherCoils: DiagramModel["otherCoils"] = [];
  // 同一位置登记了多个线圈时画有信号的那个。
  const rank = { connected: 0, candidate: 1, idle: 2 };
  for (const coil of [...coils].sort((a, b) => rank[a.state] - rank[b.state])) {
    const slot = coilSlot(coil);
    const taken = slot && bySlot.get(slot);
    if (!slot) otherCoils.push({ coil, reason: coil.shape ? `不认识的画法 ${coil.shape}` : "没登记画法" });
    else if (taken) otherCoils.push({ coil, reason: `与 ${taken.label} 位置相同` });
    else bySlot.set(slot, coil);
  }
  const drawn = coils.filter(coil => bySlot.get(coilSlot(coil) ?? "") === coil);
  const cards = CARDS.map(({ id, title, keys, drive: drives, note }): Card => {
    const rows = keys.flatMap(key => byKey.get(key) ?? []);
    const drive = drives ? byKey.get(keys[0]) : undefined;
    const wanted = new Set((drive?.coils ?? []).map(coil => coil.id));
    const notes: string[] = [];
    if (drives && !drive || !rows.length) notes.push("这套装置没有映射");
    else if (drive && !wanted.size) notes.push("没标接哪个线圈");
    else if (drive && drive.coil_confirmed === false) notes.push("没确认");
    return { id, title: drive && wanted.size ? coilName(drive) : title, rows, drive, coils: drawn.filter(coil => wanted.has(coil.id)), notes, note };
  });
  const placed = new Set([...CARDS.flatMap(card => card.keys), TRIGGER_KEY]);
  return {
    cards, coils: drawn, trigger: byKey.get(TRIGGER_KEY),
    otherQuantities: quantities.filter(item => !placed.has(item.key)), otherCoils,
  };
}

/** 哪张卡的信号在驱动这个线圈，决定线圈颜色。 */
export function coilCard(model: DiagramModel, coil: Coil): CardId | undefined {
  return model.cards.find(card => card.coils.includes(coil))?.id;
}

/** 引线上的电阻标注；电流源直驱没有回路，返回 undefined。 */
export function resistorText(quantity: Quantity): { text: string; known: boolean; hint: string } | undefined {
  const loop = quantity.loop;
  if (!loop) return quantity.instrument === "gs200" || !quantity.coils?.length ? undefined : { text: "回路未登记", known: false, hint: "没有登记经过哪条回路" };
  if (!loop.registered) return { text: "回路未登记", known: false, hint: `台账里没有回路 ${loop.id}` };
  const series = loop.series ?? [];
  if (!series.length) return undefined;
  const hint = series.map(part => `${part.name} ${ohmText(part.ohm)}`).join(" + ");
  if (series.every(part => part.ohm === null || part.ohm === undefined)) return { text: "串联电阻未登记", known: false, hint };
  return { text: `${series.map(part => part.ohm ?? "?").join(" + ")} Ω`, known: series.every(part => typeof part.ohm === "number"), hint };
}

export const ohmText = (value: number | null | undefined) => value === null || value === undefined ? "阻值未登记" : `${value} Ω`;

export function loopStatusText(loop: Loop): string | undefined {
  const source = loop.status === "recorded" ? "有实测记录" : loop.status === "recalled" ? "凭回忆登记" : undefined;
  return [source, loop.since && `${loop.since} 起`].filter(Boolean).join("，") || undefined;
}

export function turnsText(coil: Coil): string {
  const { turns } = coil;
  if (coil.wires) return `${coil.wires} 根`;
  if (turns === null || turns === undefined) return "没登记";
  if (typeof turns === "number") return `${turns} 匝`;
  if (turns.length > 1 && turns.every(count => count === turns[0])) return `${turns.length} 组，每组 ${turns[0]} 匝`;
  return `${turns.length} 组，依次 ${turns.join(" / ")} 匝`;
}

/** 触发或时钟来源的短写：来源有映射时用它的短名，否则用器件名。 */
export function feedSource(feed: Feed, quantities: Quantity[]): string {
  return quantities.find(item => item.key === feed.key)?.short_text ?? feed.source.device;
}

/** 一路的触发与时钟说明，每条一行；接线记录里都没有时为空。 */
export function timingLines(quantity: Quantity, quantities: Quantity[]): string[] {
  const { trigger = [], clock } = quantity.timing ?? {};
  const lines = trigger.map(feed => `触发 ← ${feedSource(feed, quantities)}`);
  if (clock) lines.push(`时钟 ← ${feedSource(clock, quantities)}`);
  return lines;
}

/** 由共同外触发送到的物理量。 */
export function triggeredBy(key: string, quantities: Quantity[]): Quantity[] {
  return quantities.filter(item => (item.timing?.trigger ?? []).some(feed => feed.key === key));
}

/** 能力名去掉括号里的代码名。 */
export const capabilityText = (name: string, labels: Record<string, string>) => (labels[name] ?? name).split("（", 1)[0];

/** 把后端说明里的映射键、设备编号和代码名换成图上的名字。 */
export function plainText(text: string, quantities: Quantity[]): string {
  const names = quantities.flatMap(item => [[item.endpoint_text, item.short_text], [item.key, item.label]] as const)
    .filter(([from]) => from).sort((a, b) => b[0].length - a[0].length);
  return names.reduce((result, [from, to]) => result.split(from).join(to), text).replace(/（supports_\w+）/g, "");
}

export type ExperimentView = {
  used: Set<string>;
  /** 缺驱动能力的物理量：缺什么、怎么改。 */
  gaps: Map<string, { missing: string; fix: string }>;
};

export function experimentView(item: Experiment, quantities: Quantity[], labels: Record<string, string>): ExperimentView {
  const errors = item.errors ?? [];
  const gaps = (item.drives ?? []).filter(drive => drive.missing.length).map(drive => {
    const fix = errors.find(text => text.includes(drive.key) && text.includes("改法："))?.split("改法：")[1];
    return [drive.key, {
      missing: drive.missing.map(name => capabilityText(name, labels)).join("、"),
      fix: fix ? plainText(fix, quantities) : "换一个支持的端口",
    }] as const;
  });
  return { used: new Set(item.keys ?? []), gaps: new Map(gaps) };
}

/** 能在图上换端口的物理量：信号源通道和锁相信号输出。 */
export const canReassign = (quantity: Quantity) => quantity.endpoint?.kind === "channel" || quantity.endpoint?.kind === "signal_output";
